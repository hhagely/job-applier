"""Endpoint coverage for the resume-upload, companies, notes, and jobs-filter
routes — the API surface the audit flagged as untested. Also serves as the
regression net for the api/app.py router split.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from job_applier import contracts, profiles, resume_io, services
from job_applier.api.app import app
from job_applier.config import settings
from job_applier.models.db import (
    JobProfileLink,
    Application,
    ApplicationStatus,
    Company,
    FilterStatus,
    JobPosting,
    Resume,
    get_session,
    set_setting,
)
from job_applier.models.scoping import session_profile_id


def _engine():
    e = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(e)
    return e


@pytest.fixture
def client():
    e = _engine()

    def _dep():
        with Session(e) as s:
            yield s

    app.dependency_overrides[get_session] = _dep
    with TestClient(app) as c:
        yield c, e
    app.dependency_overrides.clear()


def _seed_job(session, *, title="Senior Engineer", company="Acme", source_id="t-1",
              ingested_at=None):
    company_row = Company(name=company)
    session.add(company_row)
    session.flush()
    j = JobPosting(
        source="test",
        source_id=source_id,
        url="https://e.com/1",
        title=title,
        description="<p>x</p>",
        dedupe_hash=f"h-{source_id}",
        company_id=company_row.id,
    )
    session.add(j)
    session.flush()
    # In the current profile's queue: matching gave it a passed verdict.
    session.add(JobProfileLink(job_id=j.id, profile_id=session_profile_id(session, create=True)))
    if ingested_at is not None:
        j.ingested_at = ingested_at
        session.add(j)
    session.commit()
    session.refresh(j)
    return j


# ---- resume upload --------------------------------------------------------


def _upload(c, *, name="resume.pdf", content=b"%PDF-1.7 fake bytes"):
    return c.post("/api/resume", files={"file": (name, content, "application/pdf")})


def test_upload_resume_happy_path_sets_active(client, monkeypatch):
    c, e = client
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("Resume text.", 2))
    monkeypatch.setattr(resume_io, "save_pdf", lambda b, fn: "/tmp/r.pdf")

    r = _upload(c)
    assert r.status_code == 201
    body = r.json()
    assert body["is_active"] is True
    assert body["page_count"] == 2


def test_upload_resume_demotes_previous_active(client, monkeypatch):
    c, e = client
    with Session(e) as s:
        s.add(Resume(original_filename="old.pdf", pdf_path="/tmp/old.pdf",
                     extracted_text="old", is_active=True))
        s.commit()
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("New text.", 1))
    monkeypatch.setattr(resume_io, "save_pdf", lambda b, fn: "/tmp/new.pdf")

    assert _upload(c, name="new.pdf").status_code == 201
    with Session(e) as s:
        actives = s.exec(select(Resume).where(Resume.is_active == True)).all()  # noqa: E712
    assert len(actives) == 1 and actives[0].original_filename == "new.pdf"


def test_upload_resume_rejects_non_pdf(client):
    c, _ = client
    r = c.post("/api/resume", files={"file": ("resume.txt", b"hi", "text/plain")})
    assert r.status_code == 415


def test_upload_resume_rejects_empty(client):
    c, _ = client
    assert _upload(c, content=b"").status_code == 400


def test_upload_resume_rejects_too_large(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(settings, "max_resume_bytes", 4)
    assert _upload(c, content=b"way too many bytes").status_code == 413


def test_upload_resume_rejects_unreadable_pdf(client, monkeypatch):
    c, _ = client

    def _boom(b):
        raise ValueError("corrupt PDF")

    monkeypatch.setattr(resume_io, "extract_text", _boom)
    assert _upload(c).status_code == 422


def test_upload_resume_rejects_image_only_pdf(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("   ", 1))
    r = _upload(c)
    assert r.status_code == 422
    assert "image-only" in r.json()["detail"]


def test_upload_resume_disk_error_is_a_clear_failure(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("Resume text.", 1))

    def _full(b, fn):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(resume_io, "save_pdf", _full)
    r = _upload(c)
    assert r.status_code == 507
    assert "No space left" in r.json()["detail"]


def test_upload_resume_failed_commit_removes_the_saved_pdf(client, monkeypatch, tmp_path):
    c, _ = client
    saved = tmp_path / "r.pdf"
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("Resume text.", 1))

    def _save(b, fn):
        saved.write_bytes(b)
        return saved

    def _boom(*a, **k):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(resume_io, "save_pdf", _save)
    monkeypatch.setattr(profiles, "adopt_uploaded_resume", _boom)
    with pytest.raises(RuntimeError):
        _upload(c)
    assert not saved.exists()


def test_download_current_resume_404s_when_the_file_is_gone(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(resume_io, "extract_text", lambda b: ("Resume text.", 1))
    monkeypatch.setattr(resume_io, "save_pdf", lambda b, fn: "/nonexistent/r.pdf")
    assert _upload(c).status_code == 201
    r = c.get("/api/resume/current/pdf")
    assert r.status_code == 404


# ---- companies ------------------------------------------------------------


def test_list_and_block_company_round_trip(client):
    c, e = client
    with Session(e) as s:
        job = _seed_job(s)
        company_id = job.company_id

    listing = c.get("/api/companies")
    assert listing.status_code == 200
    assert any(co["id"] == company_id for co in listing.json())

    blocked = c.post(f"/api/companies/{company_id}/block")
    assert blocked.status_code == 200 and blocked.json()["is_blocked"] is True

    unblocked = c.post(f"/api/companies/{company_id}/block", params={"blocked": False})
    assert unblocked.json()["is_blocked"] is False


def test_block_unknown_company_404(client):
    c, _ = client
    assert c.post("/api/companies/9999/block").status_code == 404


# ---- notes ----------------------------------------------------------------


def test_set_notes_creates_application_row(client):
    c, e = client
    with Session(e) as s:
        job_id = _seed_job(s).id

    r = c.post(f"/api/jobs/{job_id}/notes", json={"notes": "called recruiter"})
    assert r.status_code == 200
    assert r.json()["notes"] == "called recruiter"
    with Session(e) as s:
        app_row = s.exec(select(Application).where(Application.job_id == job_id)).one()
        assert app_row.notes == "called recruiter"
        assert app_row.status == ApplicationStatus.new


def test_set_notes_unknown_job_404(client):
    c, _ = client
    assert c.post("/api/jobs/9999/notes", json={"notes": "x"}).status_code == 404


# ---- jobs list filters ----------------------------------------------------


def test_list_jobs_status_filter(client):
    c, e = client
    with Session(e) as s:
        a = _seed_job(s, title="A Engineer", source_id="a", company="Acme A")
        b = _seed_job(s, title="B Engineer", source_id="b", company="Acme B")
        s.add(Application(job_id=a.id, status=ApplicationStatus.applied))
        s.add(Application(job_id=b.id, status=ApplicationStatus.new))
        s.commit()

    applied = c.get("/api/jobs", params={"status": "applied"}).json()
    assert {j["title"] for j in applied} == {"A Engineer"}


def test_list_jobs_filters_before_pagination(client):
    """The joined-data filters must apply BEFORE limit/offset — an old `applied`
    job must still surface under ?status=applied&limit=2 even when two newer jobs
    would otherwise fill the page."""
    from datetime import datetime, timedelta, timezone

    c, e = client
    now = datetime.now(timezone.utc)
    with Session(e) as s:
        old = _seed_job(s, title="Old Applied", source_id="old", company="Old Co",
                        ingested_at=now - timedelta(days=2))
        for i in range(2):
            _seed_job(s, title=f"New {i}", source_id=f"n{i}", company=f"New {i} Co",
                      ingested_at=now - timedelta(minutes=i))
        s.add(Application(job_id=old.id, status=ApplicationStatus.applied))
        s.commit()

    result = c.get("/api/jobs", params={"status": "applied", "limit": 2}).json()
    assert {j["title"] for j in result} == {"Old Applied"}


def test_list_jobs_unscored_only_filter(client):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Unscored Engineer", source_id="u")

    unscored = c.get("/api/jobs", params={"unscored_only": True}).json()
    assert any(j["title"] == "Unscored Engineer" for j in unscored)


def _seed_status_mix(session):
    """One job per status facet, plus a never-triaged one (the `none` facet)."""
    jobs = {}
    for i, status in enumerate(ApplicationStatus):
        j = _seed_job(session, title=f"{status.value} role", source_id=f"s{i}",
                      company=f"Co {i}")
        session.add(Application(job_id=j.id, status=status))
        jobs[status.value] = j
    jobs["none"] = _seed_job(session, title="untriaged role", source_id="sx",
                             company="Co X")
    session.commit()
    return jobs


def test_list_jobs_status_accepts_multiple_facets(client):
    """The queue's status chips are multi-select, so ?status= repeats must OR."""
    c, e = client
    with Session(e) as s:
        _seed_status_mix(s)

    result = c.get("/api/jobs", params=[("status", "applied"), ("status", "screening")])
    assert {j["title"] for j in result.json()} == {"applied role", "screening role"}


def test_list_jobs_status_none_matches_untriaged(client):
    """`none` is a synthetic facet: a posting with no Application row at all."""
    c, e = client
    with Session(e) as s:
        _seed_status_mix(s)

    result = c.get("/api/jobs", params={"status": "none"}).json()
    assert {j["title"] for j in result} == {"untriaged role"}
    assert result[0]["application"] is None


def test_list_jobs_exclude_archived_drops_only_archived(client):
    c, e = client
    with Session(e) as s:
        _seed_status_mix(s)

    titles = {
        j["title"] for j in c.get("/api/jobs", params={"exclude_archived": True}).json()
    }
    assert "archived role" not in titles
    assert {"applied role", "untriaged role"} <= titles


def test_list_jobs_explicit_status_beats_exclude_archived(client):
    """Asking for archived and getting nothing back would be a trap."""
    c, e = client
    with Session(e) as s:
        _seed_status_mix(s)

    result = c.get(
        "/api/jobs", params={"status": "archived", "exclude_archived": True}
    ).json()
    assert {j["title"] for j in result} == {"archived role"}


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("platform", {"Platform Engineer"}),  # title, case-insensitive
        ("GLOBEX", {"Data Analyst"}),  # company name
        ("  globex  ", {"Data Analyst"}),  # surrounding whitespace ignored
        ("50%", {"50% Remote Designer"}),  # LIKE wildcard taken literally
        ("nomatch", set()),
        ("", {"Platform Engineer", "Data Analyst", "50% Remote Designer"}),
    ],
)
def test_list_jobs_q_matches_title_or_company(client, q, expected):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Platform Engineer", company="Initech", source_id="p")
        _seed_job(s, title="Data Analyst", company="Globex Corp", source_id="d")
        _seed_job(s, title="50% Remote Designer", company="Hooli", source_id="r")

    result = c.get("/api/jobs", params={"q": q}).json()
    assert {j["title"] for j in result} == expected


def test_list_jobs_q_combines_with_status(client):
    """A search narrows the status selection rather than replacing it."""
    c, e = client
    with Session(e) as s:
        applied = _seed_job(s, title="Acme Applied", company="Acme", source_id="aa")
        _seed_job(s, title="Acme Untriaged", company="Acme Labs", source_id="au")
        other = _seed_job(s, title="Other Applied", company="Other", source_id="oa")
        s.add(Application(job_id=applied.id, status=ApplicationStatus.applied))
        s.add(Application(job_id=other.id, status=ApplicationStatus.applied))
        s.commit()

    result = c.get("/api/jobs", params={"q": "acme", "status": "applied"}).json()
    assert {j["title"] for j in result} == {"Acme Applied"}


def test_list_jobs_q_still_honors_exclude_archived(client):
    c, e = client
    with Session(e) as s:
        _seed_status_mix(s)

    result = c.get("/api/jobs", params={"q": "role", "exclude_archived": True}).json()
    titles = {j["title"] for j in result}
    assert "archived role" not in titles
    assert "applied role" in titles


def test_list_jobs_q_length_limit(client):
    """The cap the queue's search box mirrors (QUEUE_QUERY_MAX in queueFilters.ts)."""
    c, _ = client
    at_cap = "x" * contracts.QUEUE_QUERY_MAX
    assert c.get("/api/jobs", params={"q": at_cap}).status_code == 200
    assert c.get("/api/jobs", params={"q": at_cap + "x"}).status_code == 422


def test_list_jobs_rejects_unknown_status_facet(client):
    c, _ = client
    assert c.get("/api/jobs", params={"status": "bogus"}).status_code == 422


def test_status_counts_are_whole_queue_not_one_page(client):
    """The regression this whole endpoint exists for: chip counts must not be
    computed from a limited page, or 'applied 4' sits next to a list of 52."""
    from datetime import datetime, timedelta, timezone

    c, e = client
    now = datetime.now(timezone.utc)
    with Session(e) as s:
        # 30 recent archived jobs bury 3 older applied ones — exactly the shape
        # that made the queue read "4 applied" against 52 rows in the DB.
        for i in range(30):
            j = _seed_job(s, title=f"Arch {i}", source_id=f"ar{i}", company=f"Ar {i}",
                          ingested_at=now - timedelta(minutes=i))
            s.add(Application(job_id=j.id, status=ApplicationStatus.archived))
        for i in range(3):
            j = _seed_job(s, title=f"Applied {i}", source_id=f"ap{i}",
                          company=f"Ap {i}", ingested_at=now - timedelta(days=10 + i))
            s.add(Application(job_id=j.id, status=ApplicationStatus.applied))
        s.commit()

    body = c.get("/api/jobs/status-counts").json()
    assert body["counts"]["applied"] == 3
    assert body["counts"]["archived"] == 30
    assert body["total"] == 33
    # Zero-filled so the frontend never has to supply defaults.
    assert body["counts"]["interviewing"] == 0


def test_status_counts_route_not_shadowed_by_job_id(client):
    """/api/jobs/{job_id} would swallow this path if declared first (422 on int)."""
    c, _ = client
    assert c.get("/api/jobs/status-counts").status_code == 200


def test_status_counts_counts_untriaged_as_none(client):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Untriaged", source_id="u1")

    assert c.get("/api/jobs/status-counts").json()["counts"]["none"] == 1


# ---- posting search (Ctrl/Cmd-K palette) ----------------------------------


def test_search_matches_title_and_company(client):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Staff Platform Engineer", source_id="s1", company="Acme")
        _seed_job(s, title="Designer", source_id="s2", company="Globex")

    by_title = c.get("/api/search", params={"q": "platform"}).json()
    assert [j["title"] for j in by_title] == ["Staff Platform Engineer"]

    # Company match is case-insensitive, and returns that company's postings.
    by_company = c.get("/api/search", params={"q": "globex"}).json()
    assert [j["company"]["name"] for j in by_company] == ["Globex"]


def test_search_spans_archived_and_manual_postings(client):
    """Wider than the queue on purpose: the point is to find a job you know was
    ingested, even if it was archived or routed to manual review."""
    c, e = client
    with Session(e) as s:
        archived = _seed_job(s, title="Archived Engineer", source_id="s1")
        manual = _seed_job(s, title="Manual Engineer", source_id="s2", company="Manual Co")
        link = s.exec(select(JobProfileLink).where(JobProfileLink.job_id == manual.id)).one()
        link.filter_status = FilterStatus.manual
        s.add(link)
        s.add(Application(job_id=archived.id, status=ApplicationStatus.archived))
        s.commit()

    found = {j["title"] for j in c.get("/api/search", params={"q": "engineer"}).json()}
    assert found == {"Archived Engineer", "Manual Engineer"}


def test_search_hides_duplicates_and_short_queries(client):
    c, e = client
    with Session(e) as s:
        canonical = _seed_job(s, title="Backend Engineer", source_id="s1")
        dupe = _seed_job(s, title="Backend Engineer", source_id="s2", company="Acme Dupe")
        dupe.duplicate_of = canonical.id
        s.add(dupe)
        s.commit()

    assert len(c.get("/api/search", params={"q": "backend"}).json()) == 1
    # Below the minimum term length the endpoint returns nothing rather than
    # dumping the table into the palette.
    assert c.get("/api/search", params={"q": "b"}).json() == []


def test_search_treats_wildcards_literally(client):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Engineer, 50% travel", source_id="s1")
        _seed_job(s, title="Designer", source_id="s2", company="Globex")

    assert [j["title"] for j in c.get("/api/search", params={"q": "50%"}).json()] == [
        "Engineer, 50% travel"
    ]


def test_search_ranks_exact_and_prefix_matches_first(client):
    c, e = client
    with Session(e) as s:
        _seed_job(s, title="Senior Data Engineer", source_id="s1", company="Acme")
        _seed_job(s, title="Data", source_id="s2", company="Globex")
        _seed_job(s, title="Data Scientist", source_id="s3", company="Initech")

    titles = [j["title"] for j in c.get("/api/search", params={"q": "data"}).json()]
    assert titles == ["Data", "Data Scientist", "Senior Data Engineer"]


# ---- SQLite busy-lock -> 503 handler --------------------------------------


@pytest.fixture
def quiet_client():
    """Like `client`, but returns 500 responses instead of re-raising server
    errors — so the handler's re-raise branch is observable as a response."""
    e = _engine()

    def _dep():
        with Session(e) as s:
            yield s

    app.dependency_overrides[get_session] = _dep
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _raise_operational(message: str):
    def _boom(*_a, **_k):
        raise OperationalError(
            "SELECT jobposting.id FROM jobposting", {}, sqlite3.OperationalError(message)
        )

    return _boom


@pytest.mark.parametrize(
    "message",
    [
        # SQLITE_BUSY: another connection holds the write lock.
        "database is locked",
        # SQLITE_LOCKED: a shared-cache table lock. Different wording, same
        # "come back in a moment" meaning — it used to fall through to a 500.
        "database table is locked",
    ],
)
def test_busy_database_returns_retryable_503(quiet_client, monkeypatch, message):
    monkeypatch.setattr(services, "search_jobs", _raise_operational(message))

    r = quiet_client.get("/api/search", params={"q": "engineer"})
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "2"
    assert "try again" in r.json()["detail"].lower()


def test_non_lock_database_error_is_not_masked_as_503(quiet_client, monkeypatch):
    """A schema/query bug must stay a 500. Reporting it as "the database is busy,
    try again" would send the user round a retry loop that can never succeed."""
    monkeypatch.setattr(services, "search_jobs", _raise_operational("no such table: jobposting"))

    r = quiet_client.get("/api/search", params={"q": "engineer"})
    assert r.status_code == 500
    assert "Retry-After" not in r.headers


# ---- company coverage (a /search page-load dependency) ---------------------


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("2026-08-01T12:00:00+00:00", "2026-08-01T12:00:00Z"),
        # Garbage in the free-form setting (hand-edited DB, a half-written row, a
        # future format change) degrades to "never checked" instead of 500ing the
        # endpoint — /search fetches it on load, so a failure here would lock the
        # user out of the page that resets the company list.
        ("last tuesday", None),
        ("", None),
    ],
)
def test_company_coverage_tolerates_unparseable_checked_at(client, stored, expected):
    c, e = client
    with Session(e) as s:
        set_setting(s, contracts.COMPANY_CHECKED_KEY, stored)

    r = c.get("/api/company-coverage")
    assert r.status_code == 200, r.text
    last = r.json()["last_checked_at"]
    if expected is None:
        assert last is None
    else:
        assert datetime.fromisoformat(last.replace("Z", "+00:00")) == datetime.fromisoformat(
            expected.replace("Z", "+00:00")
        )


# ---- salary -------------------------------------------------------------------


def test_job_detail_carries_the_stored_salary_or_none(client):
    c, e = client
    with Session(e) as s:
        listed = _seed_job(s, source_id="t-1")
        unlisted = _seed_job(s, source_id="t-2", company="Globex")
        listed.salary_min, listed.salary_max = 25.0, 31.5
        listed.salary_currency, listed.salary_period = "USD", "hour"
        s.add(listed)
        s.commit()
        listed_id, unlisted_id = listed.id, unlisted.id
    assert c.get(f"/api/jobs/{listed_id}").json()["salary"] == {
        "min": 25.0, "max": 31.5, "currency": "USD", "period": "hour"
    }
    assert c.get(f"/api/jobs/{unlisted_id}").json()["salary"] is None


# ---- preferences ----------------------------------------------------------


def test_preferences_default_and_round_trip(client):
    c, _ = client
    assert c.get("/api/preferences").json() == {
        "ghosted_after_days": contracts.DEFAULT_GHOSTED_AFTER_DAYS
    }
    r = c.patch("/api/preferences", json={"ghosted_after_days": 30})
    assert r.status_code == 200 and r.json()["ghosted_after_days"] == 30
    # An omitted field keeps its stored value.
    assert c.patch("/api/preferences", json={}).json()["ghosted_after_days"] == 30
    assert c.get("/api/preferences").json()["ghosted_after_days"] == 30


@pytest.mark.parametrize(
    "value",
    [contracts.MIN_GHOSTED_AFTER_DAYS - 1, contracts.MAX_GHOSTED_AFTER_DAYS + 1, "soon"],
)
def test_preferences_reject_out_of_bounds(client, value):
    c, _ = client
    assert c.patch("/api/preferences", json={"ghosted_after_days": value}).status_code == 422
    assert c.get("/api/preferences").json()["ghosted_after_days"] == (
        contracts.DEFAULT_GHOSTED_AFTER_DAYS
    )


@pytest.mark.parametrize("stored", ["", "soon", "4.5"])
def test_preferences_unparseable_stored_value_falls_back(client, stored):
    """A hand-edited AppSetting row must not take down /followups."""
    c, e = client
    with Session(e) as s:
        set_setting(s, contracts.GHOSTED_AFTER_DAYS_KEY, stored)
        s.commit()
    assert c.get("/api/preferences").json()["ghosted_after_days"] == (
        contracts.DEFAULT_GHOSTED_AFTER_DAYS
    )


def test_suggest_roles_runs_as_a_background_task(client, monkeypatch):
    """The endpoint answers at once with a task id; the CLI call happens on the
    task worker, pinned to the requesting profile, and its draft is written there."""
    from job_applier.ai import runs, suggest
    from job_applier.ai import tasks as ai_tasks
    from job_applier.api.deps import require_ai_ready

    from job_applier.models.db import SearchProfile

    c, e = client
    with Session(e) as s:
        profile = SearchProfile(name="Pat", is_active=True)
        s.add(profile)
        s.commit()
        profile_id = profile.id
    started: dict = {}

    def _fake_start(kind, total, fn, ref=None, profile_id=None):
        started.update(kind=kind, total=total, fn=fn, ref=ref, profile_id=profile_id)
        return "t-suggest"

    monkeypatch.setattr(ai_tasks, "start_task", _fake_start)
    app.dependency_overrides[require_ai_ready] = lambda: "claude"
    try:
        r = c.post("/api/ai/suggest-roles", json={})
    finally:
        app.dependency_overrides.pop(require_ai_ready, None)
    assert r.status_code == 200
    assert r.json() == {"task_id": "t-suggest"}
    assert started["kind"] == ai_tasks.SUGGEST_ROLES
    assert started["profile_id"] == profile_id
    assert started["ref"] == str(profile_id)

    calls: list = []
    monkeypatch.setattr(runs.scoring, "open_session", lambda: Session(e))
    monkeypatch.setattr(
        suggest, "suggest_roles", lambda _s, provider, model=None: calls.append(provider)
    )
    state = ai_tasks.TaskState(id="t-suggest", kind=ai_tasks.SUGGEST_ROLES, total=1)
    started["fn"](state)
    assert calls == ["claude"]
    assert state.done == 1


def test_suggest_roles_reattaches_to_a_running_task(client, monkeypatch):
    from job_applier.ai import tasks as ai_tasks
    from job_applier.api.deps import require_ai_ready

    c, _e = client
    running = ai_tasks.TaskState(id="t-running", kind=ai_tasks.SUGGEST_ROLES, total=1)
    monkeypatch.setattr(ai_tasks, "active_task", lambda kind, profile_id=None: running)
    monkeypatch.setattr(
        ai_tasks, "start_task", lambda *a, **k: pytest.fail("started a second run")
    )
    app.dependency_overrides[require_ai_ready] = lambda: "claude"
    try:
        r = c.post("/api/ai/suggest-roles", json={})
    finally:
        app.dependency_overrides.pop(require_ai_ready, None)
    assert r.status_code == 200
    assert r.json() == {"task_id": "t-running"}


def test_suggest_roles_failure_settles_the_task_as_an_error(monkeypatch):
    """A provider failure reaches the UI as the task's error text, not a stuck
    spinner."""
    from job_applier.ai import runs, suggest
    from job_applier.ai import tasks as ai_tasks

    def _boom(*a, **k):
        raise RuntimeError("CLI exited 1")

    monkeypatch.setattr(runs.scoring, "open_session", lambda: Session(_engine()))
    monkeypatch.setattr(suggest, "suggest_roles", _boom)
    state = ai_tasks.TaskState(id="t-err", kind=ai_tasks.SUGGEST_ROLES, total=1)
    ai_tasks._run(
        state, lambda st: runs.run_suggest_roles(st, provider="claude", model=None)
    )
    assert state.status == "error"
    assert state.errors == ["CLI exited 1"]
