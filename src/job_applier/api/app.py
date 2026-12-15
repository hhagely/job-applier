from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from job_applier import __version__, backup, startup
from job_applier.ai import tasks as ai_tasks
from job_applier.api import answers as answers_router
from job_applier.api import application_info as application_info_router
from job_applier.api import autofill as autofill_router
from job_applier.api import backup as backup_router
from job_applier.api import blacklist as blacklist_router
from job_applier.api import companies as companies_router
from job_applier.api import drafts as drafts_router
from job_applier.api import jobs as jobs_router
from job_applier.api import preferences as preferences_router
from job_applier.api import profile as profile_router
from job_applier.api import resume as resume_router
from job_applier.api import scores as scores_router
from job_applier.api import scrape as scrape_router
from job_applier.api import watchlist as watchlist_router
from job_applier.api.ai import router as ai_router
from job_applier.config import settings
from job_applier.updates import check_for_update


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    startup.prepare_data()
    # Off by default; when the user turned it on and one is due, write it on a
    # background thread so launch isn't held up by zipping the data.
    backup.start_auto_backup_thread()
    yield
    # Tear the background worker down on shutdown (e.g. Electron closing the app),
    # cancelling any queued task instead of leaking the thread / subprocess.
    ai_tasks.shutdown()


app = FastAPI(title="job-applier API", lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin],
    # The dev launcher / packaged shell picks free loopback ports at boot, so the
    # SvelteKit server's origin is not known ahead of time. Allow any localhost /
    # 127.0.0.1 port in addition to the statically configured web_origin.
    allow_origin_regex=r"^http://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(backup.BackupError)
async def _backup_error(_request: Request, exc: backup.BackupError):
    """Backup failures carry a message for the user: busy is a 409 (try again
    shortly), anything else a 422 (this file / folder won't do)."""
    status = 409 if isinstance(exc, backup.BackupBusy) else 422
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(ai_tasks.TasksBlocked)
async def _tasks_blocked(_request: Request, exc: ai_tasks.TasksBlocked):
    """A task was started while a restore holds the runner (``tasks.exclusive``):
    the restore is about to replace the database the task would write to."""
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(OperationalError)
async def _database_locked(_request: Request, exc: OperationalError):
    """Turn a lost race for SQLite's write lock into an actionable 503.

    SQLite allows exactly one writer at a time. Nothing here should hold the lock
    long enough for a UI mutation to exhaust ``busy_timeout`` — ingest writes in
    short batches with no transaction open across its network I/O, precisely so
    it doesn't — but this is the backstop: if some future long-running writer
    reintroduces the problem, the user gets "try again" rather than an opaque 500,
    and the cause is named in the response instead of only in a traceback.

    Matches on ``is locked`` because SQLite has two busy errors with two different
    messages: ``SQLITE_BUSY`` -> "database is locked" and ``SQLITE_LOCKED`` ->
    "database table is locked". Anything else (a missing table, a bad column) is a
    real bug and is re-raised so it stays a 500 rather than a misleading "retry".
    """
    if "is locked" not in str(exc).lower():
        raise exc
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": "2"},
        content={
            "detail": "The database is busy with a background job. Please try again."
        },
    )


# AI provider + task endpoints, and the per-concern routers split out of this
# module (resume upload, search profile, tailored drafts).
app.include_router(ai_router)
app.include_router(resume_router.router)
app.include_router(profile_router.router)
app.include_router(drafts_router.router)
app.include_router(blacklist_router.router)
app.include_router(watchlist_router.router)
app.include_router(preferences_router.router)
app.include_router(application_info_router.router)
app.include_router(autofill_router.router)
app.include_router(answers_router.router)
app.include_router(scrape_router.router)
app.include_router(backup_router.router)
app.include_router(jobs_router.router)
app.include_router(scores_router.router)
app.include_router(companies_router.router)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": __version__}


@app.get("/api/version")
def version() -> dict:
    """The single source of truth for the app version (Workstream B): the backend
    ``__version__``. The installer filename and the desktop bridge are stamped from
    this same value at build time so all three agree."""
    return {"version": __version__}


@app.get("/api/update")
def update() -> dict:
    """Compare the running version to the latest GitHub Release. Cached + fail-soft;
    returns ``update_available: False`` offline / rate-limited (Workstream E)."""
    return check_for_update()
