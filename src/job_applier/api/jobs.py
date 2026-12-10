"""Job queue endpoints: listing, search, the job detail, and the per-profile
tracking state on a job (status, follow-up date, notes, unemployment log)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from job_applier import contracts, profiles, services
from job_applier.api.deps import require_job
from job_applier.api.schemas import (
    ApplicationOut,
    BulkStatusUpdate,
    BulkUnemploymentUpdate,
    FollowupUpdate,
    JobDetail,
    JobOut,
    NotesUpdate,
    OtherProfileStatus,
    StatusCountsOut,
    StatusFacet,
    StatusUpdate,
    UnemploymentUpdate,
)
from job_applier.api.serializers import active_resume_id as _active_resume_id
from job_applier.api.serializers import application_out as _application_out
from job_applier.api.serializers import job_summary as _job_summary
from job_applier.api.serializers import resume_filename_map as _resume_filename_map
from job_applier.models.db import (
    Application,
    ApplicationStatus,
    FilterStatus,
    JobPosting,
    get_session,
)

router = APIRouter(tags=["jobs"])


@router.get("/api/jobs", response_model=list[JobOut])
def list_jobs(
    status: Optional[list[StatusFacet]] = Query(None),
    filter_status: Optional[FilterStatus] = FilterStatus.passed,
    min_score: Optional[int] = None,
    unscored_only: bool = False,
    include_duplicates: bool = False,
    exclude_archived: bool = False,
    q: Optional[str] = Query(None, max_length=contracts.QUEUE_QUERY_MAX),
    limit: int = 100,
    offset: int = 0,
    session: Session = Depends(get_session),
) -> list[JobOut]:
    """The active profile's queue: postings its rules passed (``filter_status``
    is *its* verdict; ``None`` means passed or manual). ``status`` is a
    multi-select of facets, as the queue's chips are. ``q`` narrows to postings
    whose title or company contains it, on top of the other filters."""
    jobs = services.list_queue(
        session,
        filter_status=filter_status,
        statuses={s.value for s in status} if status else None,
        exclude_archived=exclude_archived,
        min_score=min_score,
        unscored_only=unscored_only,
        include_duplicates=include_duplicates,
        query=q,
        limit=limit,
        offset=offset,
    )
    resume_names = _resume_filename_map(session)
    active_id = _active_resume_id(session)
    return [_job_summary(j, resume_names, active_id) for j in jobs]


# NOTE: must stay ABOVE /api/jobs/{job_id} — FastAPI matches in declaration order,
# so a route defined after it would be swallowed by the int path param and 422.
@router.get("/api/jobs/status-counts", response_model=StatusCountsOut)
def job_status_counts(
    filter_status: Optional[FilterStatus] = FilterStatus.passed,
    include_duplicates: bool = False,
    session: Session = Depends(get_session),
) -> StatusCountsOut:
    """Per-status totals across the whole queue, for the filter chips.

    Deliberately a separate call rather than a field on /api/jobs: the chips must
    count every matching posting, while /api/jobs returns one limited page.
    """
    raw = services.queue_status_counts(
        session, filter_status=filter_status, include_duplicates=include_duplicates
    )
    counts = {StatusFacet(k): n for k, n in raw.items()}
    return StatusCountsOut(counts=counts, total=sum(counts.values()))


@router.get("/api/search", response_model=list[JobOut])
def search(
    q: str = "",
    limit: int = 20,
    session: Session = Depends(get_session),
) -> list[JobOut]:
    """Free-text lookup over ingested postings by job title or company name.

    Backs the Ctrl/Cmd-K palette, which is why it is a separate endpoint rather
    than a `q` param on /api/jobs: it intentionally ignores the queue's filters
    (archived and manual-review postings are findable too).
    """
    jobs = services.search_jobs(session, q, limit=max(1, min(limit, 50)))
    resume_names = _resume_filename_map(session)
    active_id = _active_resume_id(session)
    return [_job_summary(j, resume_names, active_id) for j in jobs]


@router.get("/api/jobs/{job_id}", response_model=JobDetail)
def get_job(
    job: JobPosting = Depends(require_job), session: Session = Depends(get_session)
) -> JobDetail:
    summary = _job_summary(
        job, _resume_filename_map(session), _active_resume_id(session)
    )
    others = [
        OtherProfileStatus(profile_id=pid, name=name, status=status)
        for pid, name, status in profiles.other_profile_statuses(session, job.id)
    ]
    return JobDetail(**summary.model_dump(), description=job.description, other_profiles=others)


# Status-transition logic lives in services (shared with the background scorer's
# auto-archive). Thin wrapper keeps the single-status endpoint's call site tidy.
_apply_status_transition = services.apply_status_transition


@router.patch("/api/jobs/{job_id}/status", response_model=ApplicationOut)
def set_status(
    body: StatusUpdate,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> ApplicationOut:
    app_row = job.application or Application(job_id=job.id)
    if body.notes is not None:
        app_row.notes = body.notes
    _apply_status_transition(
        app_row,
        new_status=body.status,
        now=datetime.now(timezone.utc),
        next_followup_at=body.next_followup_at,
        last_contact_at=body.last_contact_at,
        outcome=body.outcome,
    )
    session.add(app_row)
    session.commit()
    session.refresh(app_row)
    return _application_out(app_row)


@router.post("/api/jobs/bulk-status", response_model=list[ApplicationOut])
def set_status_bulk(body: BulkStatusUpdate, session: Session = Depends(get_session)) -> list[ApplicationOut]:
    if not body.job_ids:
        raise HTTPException(422, "job_ids must not be empty")
    try:
        results = services.bulk_set_status(
            session,
            body.job_ids,
            body.status,
            next_followup_at=body.next_followup_at,
            last_contact_at=body.last_contact_at,
            outcome=body.outcome,
        )
    except services.JobNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return [_application_out(a) for a in results]


@router.get("/api/followups", response_model=list[JobOut])
def list_followups(session: Session = Depends(get_session)) -> list[JobOut]:
    """Applications past their follow-up date without an outcome recorded yet.

    Covers any status where the user is still expecting to hear back —
    ``applied``, ``screening``, ``interviewing``. Ordered most-overdue first.
    """
    jobs = services.due_followups(session)
    resume_names = _resume_filename_map(session)
    active_id = _active_resume_id(session)
    return [_job_summary(j, resume_names, active_id) for j in jobs]


@router.post("/api/jobs/{job_id}/followup", response_model=ApplicationOut)
def set_followup(
    body: FollowupUpdate,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> ApplicationOut:
    app_row = job.application
    if app_row is None:
        raise HTTPException(
            409, "no application row yet — set a status before recording follow-ups"
        )
    if body.next_followup_at is not None:
        app_row.next_followup_at = body.next_followup_at
    if body.last_contact_at is not None:
        app_row.last_contact_at = body.last_contact_at
    if body.outcome is not None:
        app_row.outcome = body.outcome
    app_row.updated_at = datetime.now(timezone.utc)
    session.add(app_row)
    session.commit()
    session.refresh(app_row)
    return _application_out(app_row)


@router.post("/api/jobs/{job_id}/notes", response_model=ApplicationOut)
def set_notes(
    body: NotesUpdate,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> ApplicationOut:
    app_row = job.application or Application(job_id=job.id, status=ApplicationStatus.new)
    app_row.notes = body.notes
    app_row.updated_at = datetime.now(timezone.utc)
    session.add(app_row)
    session.commit()
    session.refresh(app_row)
    return _application_out(app_row)


def _mark_unemployment(job: JobPosting, *, used: bool, now: datetime) -> Application:
    """Set the unemployment flag on a job's application, creating the row if needed.

    Creates an application row if one doesn't exist yet so a job can be flagged
    before it moves through the pipeline. The timestamp records when it was
    marked and is cleared when unmarked.
    """
    app_row = job.application or Application(
        job_id=job.id, status=ApplicationStatus.new
    )
    app_row.used_for_unemployment = used
    app_row.used_for_unemployment_at = now if used else None
    app_row.updated_at = now
    return app_row


@router.post("/api/jobs/{job_id}/unemployment", response_model=ApplicationOut)
def set_unemployment(
    body: UnemploymentUpdate,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> ApplicationOut:
    """Mark (or unmark) an application as reported for an unemployment claim."""
    app_row = _mark_unemployment(
        job, used=body.used, now=datetime.now(timezone.utc)
    )
    session.add(app_row)
    session.commit()
    session.refresh(app_row)
    return _application_out(app_row)


@router.post("/api/jobs/bulk-unemployment", response_model=list[ApplicationOut])
def set_unemployment_bulk(
    body: BulkUnemploymentUpdate, session: Session = Depends(get_session)
) -> list[ApplicationOut]:
    if not body.job_ids:
        raise HTTPException(422, "job_ids must not be empty")
    now = datetime.now(timezone.utc)
    # Resolve every id BEFORE touching a single row: a 404 half-way through a
    # selection must leave nothing marked, so the user can fix the request and
    # retry without wondering which jobs already got flagged.
    jobs: list[JobPosting] = []
    for job_id in body.job_ids:
        job = session.get(JobPosting, job_id)
        if job is None:
            raise HTTPException(404, f"job {job_id} not found")
        jobs.append(job)
    results = [_mark_unemployment(j, used=body.used, now=now) for j in jobs]
    for app_row in results:
        session.add(app_row)
    session.commit()
    return [_application_out(a) for a in results]
