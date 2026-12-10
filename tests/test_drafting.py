from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from job_applier import drafts as drafts_mod
from job_applier import pdf, services
from job_applier.ai import bans, drafting, providers, suggest
from job_applier.ai import tasks as ai_tasks
from job_applier.api.app import app
from job_applier.api.schemas import SearchProfileRecommendationIn
from job_applier.config import settings
from job_applier.contracts import AI_MODEL_KEY_LEGACY, ai_model_key
from job_applier.models.db import (
    ApplicationStatus,
    JobPosting,
    MatchScore,
    Resume,
    SearchProfile,
    get_session,
    set_setting,
)
from job_applier.models.scoping import session_profile_id

SCORE_JSON = (
    '{"score": 88, "rubric": {"skills_overlap": {"points": 28, "note": "x"}, '
    '"experience_match": {"points": 24, "note": "y"}, "role_fit": {"points": 18, "note": "z"}, '
    '"domain_fit": {"points": 8, "note": "d"}, "hard_requirements": {"points": 10, "note": "h"}}, '
    '"reasoning": "Strong after tailoring."}'
)

DRAFT_ENVELOPE = (
    '{"resume_md": "# Jane Dev\\n\\n## Skills\\n**Languages:** TypeScript, Node.js\\n", '
    '"cover_letter_md": "# Jane Dev\\n\\nDear Acme team,\\n\\nI build TypeScript services.\\n\\nSincerely,\\nJane\\n"}'
)

# Envelope whose markdown is riddled with banned characters.
DIRTY_ENVELOPE = (
    '{"resume_md": "# Jane Dev\\n\\n## Summary\\nSenior \\u2014 Staff engineer with \\u201cimpact\\u201d\\u2026\\n", '
    '"cover_letter_md": "# Jane Dev\\n\\nDear Acme team,\\n\\nRange 2020\\u20132024 \\u2013 solid.\\n\\nSincerely,\\nJane\\n"}'
)


def _engine():
    e = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(e)
    return e


def _seed_resume(session, text="TypeScript, React, Node.js. 17 years senior engineer."):
    r = Resume(original_filename="r.pdf", pdf_path="/tmp/r.pdf", extracted_text=text, is_active=True)
    session.add(r)
    session.commit()
    session.refresh(r)
    return r


def _seed_job(session, title="Senior Engineer"):
    j = JobPosting(
        source="test",
        source_id=f"t-{title}",
        url="https://e.com/1",
        title=title,
        company_name="Acme",
        description="<p>We use <b>TypeScript</b> and Node.js.</p>",
        dedupe_hash=f"h-{title}",
    )
    session.add(j)
    session.commit()
    session.refresh(j)
    return j


def _route_provider(draft_json: str):
    """Fake providers.run: score prompts get SCORE_JSON, draft prompts the envelope."""

    def _run(provider, prompt, **kwargs):
        if "skills_overlap" in prompt:  # the score.md rubric marker
            return SCORE_JSON
        return draft_json

    return _run


# ---- bans -----------------------------------------------------------------


def test_sanitize_replaces_all_banned_chars():
    dirty = "Senior — Staff “engineer’ role… 2020–2024 end"
    clean = bans.sanitize(dirty)
    assert clean == 'Senior - Staff "engineer\' role... 2020-2024 end'
    assert bans.find_banned(clean) == []


def test_find_banned_reports_present_chars():
    assert bans.find_banned("plain ascii") == []
    assert "—" in bans.find_banned("has — dash")


# ---- generate_draft -------------------------------------------------------


def test_generate_draft_saves_md_renders_pdf_and_scores(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DRAFT_ENVELOPE))
    monkeypatch.setattr(drafting, "_render_html_to_pdf", lambda html: b"%PDF-1.7 fake")

    from job_applier import drafts

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        job_id = job.id
        result = drafting.generate_draft(s, "claude", job)
        pid = session_profile_id(s)

        assert result.tailored_score == 88
        assert result.stages == ["drafting", "rendering", "scoring", "done"]

        # Markdown + (fake) PDFs on disk.
        assert "TypeScript" in (drafts.read_markdown(job_id, "resume", profile_id=pid) or "")
        assert drafts.pdf_path(job_id, "resume", profile_id=pid).read_bytes().startswith(b"%PDF")
        assert (
            drafts.pdf_path(job_id, "cover_letter", profile_id=pid).read_bytes().startswith(b"%PDF")
        )

        # A tailored score row landed via the shared upsert path.
        score = s.exec(select(MatchScore).where(MatchScore.job_id == job_id)).one()
        assert score.score == 88
        assert score.score_kind == "tailored"
        assert score.scored_by == "claude-cli"
        assert score.resume_id is None  # tailored scores carry no resume id

        # Drafting marks the job "drafted".
        s.refresh(job)
        assert job.application is not None
        assert job.application.status == ApplicationStatus.drafted


@pytest.mark.parametrize(
    "start_status,expected",
    [
        (None, ApplicationStatus.drafted),  # fresh job -> drafted
        (ApplicationStatus.interested, ApplicationStatus.drafted),  # forward move
        (ApplicationStatus.applied, ApplicationStatus.applied),  # not regressed
        (ApplicationStatus.interviewing, ApplicationStatus.interviewing),  # not regressed
    ],
)
def test_generate_draft_does_not_regress_advanced_status(
    tmp_path, monkeypatch, start_status, expected
):
    """Re-drafting a job the user has advanced past drafting must keep its status."""
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DRAFT_ENVELOPE))
    monkeypatch.setattr(drafting, "_render_html_to_pdf", lambda html: b"%PDF fake")

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        if start_status is not None:
            services.bulk_set_status(s, [job.id], start_status)
        drafting.generate_draft(s, "claude", job)
        s.refresh(job)
        assert job.application is not None
        assert job.application.status == expected


def test_generate_draft_uses_configured_timeout(tmp_path, monkeypatch):
    """Drafting runs the provider with the roomier ai_draft_timeout, not the 120s
    default — a full resume + cover letter routinely runs past two minutes."""
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(settings, "ai_draft_timeout", 555)
    monkeypatch.setattr(drafting, "_render_html_to_pdf", lambda html: b"%PDF fake")

    seen: dict[str, object] = {}

    def _run(provider, prompt, **kwargs):
        if "skills_overlap" in prompt:  # the score.md rubric marker
            return SCORE_JSON
        seen["timeout"] = kwargs.get("timeout")
        return DRAFT_ENVELOPE

    monkeypatch.setattr(providers, "run", _run)

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        drafting.generate_draft(s, "claude", job)

    assert seen["timeout"] == 555


def test_draft_character_bans_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DIRTY_ENVELOPE))
    monkeypatch.setattr(drafting, "_render_html_to_pdf", lambda html: b"%PDF fake")

    from job_applier import drafts

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        job_id = job.id
        result = drafting.generate_draft(s, "claude", job)
        assert result.sanitized is True
        pid = session_profile_id(s)

        # Persisted markdown is free of every banned character.
        for kind in ("resume", "cover_letter"):
            md = drafts.read_markdown(job_id, kind, profile_id=pid) or ""
            assert bans.find_banned(md) == [], f"{kind} still has banned chars"
        # And the substitutions actually happened.
        assert "-" in (drafts.read_markdown(job_id, "resume", profile_id=pid) or "")


def test_generate_draft_requires_active_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DRAFT_ENVELOPE))
    e = _engine()
    with Session(e) as s:
        job = _seed_job(s)  # no resume
        with pytest.raises(Exception):  # NoActiveResume
            drafting.generate_draft(s, "claude", job)


def test_generate_draft_bad_json_retries_then_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    calls = {"n": 0}

    def _run(provider, prompt, **kwargs):
        calls["n"] += 1
        return "not json at all"

    monkeypatch.setattr(providers, "run", _run)
    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        with pytest.raises(drafting.DraftingError):
            drafting.generate_draft(s, "claude", job)
    assert calls["n"] == 2  # original + one retry


# ---- suggest --------------------------------------------------------------

SUGGEST_JSON = (
    '{"role_titles": ["Senior Full-Stack Engineer", "Staff Backend Engineer"], '
    '"seniority_terms": ["senior", "staff"], "required_tech": ["typescript", "node"], '
    '"excluded_tech": ["angular"], "extracted_skills": ["TypeScript", "Node.js"], '
    '"rationale": "Strong TS/Node background."}'
)


def test_suggest_writes_draft_not_live_profile(monkeypatch):
    monkeypatch.setattr(providers, "run", lambda *a, **k: SUGGEST_JSON)
    e = _engine()
    with Session(e) as s:
        # Pre-existing live profile the suggestion must not touch.
        live = SearchProfile(
            role_titles=["Existing Role"],
            seniority_terms=["senior"],
            required_tech=["python"],
        )
        s.add(live)
        s.commit()
        _seed_resume(s)

        updated = suggest.suggest_roles(s, "claude")

        # Live fields untouched.
        assert updated.role_titles == ["Existing Role"]
        assert updated.required_tech == ["python"]
        # Recommendation stored as a draft.
        assert updated.recommendations_draft is not None
        assert updated.recommendations_draft["required_tech"] == ["typescript", "node"]
        assert "Staff Backend Engineer" in updated.recommendations_draft["role_titles"]


def test_save_recommendations_service_matches_endpoint():
    """Service and HTTP route both write only the draft, not the live fields."""
    e1, e2 = _engine(), _engine()
    rec = SearchProfileRecommendationIn(
        role_titles=["X"], required_tech=["ts"], rationale="r"
    )

    with Session(e1) as s:
        services.save_recommendations(s, rec.model_dump())
        svc = s.exec(select(SearchProfile)).one()

    def _dep():
        with Session(e2) as s:
            yield s

    app.dependency_overrides[get_session] = _dep
    with TestClient(app) as c:
        c.post("/api/search-profile/recommendations", json=rec.model_dump())
    app.dependency_overrides.clear()
    with Session(e2) as s:
        http = s.exec(select(SearchProfile)).one()

    assert svc.recommendations_draft == http.recommendations_draft
    assert svc.role_titles == http.role_titles == []  # live fields untouched


# ---- endpoints (409 guards) -----------------------------------------------


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    e = _engine()

    def _dep():
        with Session(e) as s:
            yield s

    app.dependency_overrides[get_session] = _dep
    with TestClient(app) as c:
        yield c, e
    app.dependency_overrides.clear()


def test_draft_endpoint_requires_provider(client):
    c, e = client
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        jid = job.id
    r = c.post(f"/api/jobs/{jid}/ai/draft", json={})
    assert r.status_code == 409
    assert "provider" in r.json()["detail"].lower()


def test_draft_endpoint_requires_resume(client):
    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        job = _seed_job(s)
        jid = job.id
    r = c.post(f"/api/jobs/{jid}/ai/draft", json={})
    assert r.status_code == 409
    assert "resume" in r.json()["detail"].lower()


def test_draft_endpoint_404_for_missing_job(client):
    c, _e = client
    assert c.post("/api/jobs/9999/ai/draft", json={}).status_code == 404


@pytest.mark.parametrize(
    "stored,expected",
    [
        # Nothing stored for Claude -> the CLI's own default, even though another
        # provider has a model saved. This is the bug: drafting used to read one
        # global `ai_model`, so an Ollama model chosen earlier reached
        # `claude -p ... --model llama3.1` and every draft run died.
        ({"ai_model:ollama": "llama3.1"}, None),
        ({AI_MODEL_KEY_LEGACY: "llama3.1"}, None),  # pre-namespacing install
        ({"ai_model:claude": "opus"}, "opus"),  # Claude's own choice is honored
        ({}, None),
    ],
)
def test_ai_draft_runs_with_the_selected_providers_own_model(
    client, monkeypatch, stored, expected
):
    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        for key, value in stored.items():
            set_setting(s, key, value)
        _seed_resume(s)
        job = _seed_job(s)
        jid = job.id

    started: dict = {}
    monkeypatch.setattr(
        ai_tasks,
        "start_task",
        lambda kind, total, fn, ref=None, profile_id=None: started.update(fn=fn) or "t-1",
    )
    assert c.post(f"/api/jobs/{jid}/ai/draft", json={}).status_code == 200
    assert started["fn"].keywords["model"] == expected


def test_draft_batch_runs_with_the_selected_providers_own_model(client, monkeypatch):
    from job_applier.api import ai as ai_mod

    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        set_setting(s, ai_model_key("ollama"), "llama3.1")
        _seed_resume(s)
        job = _seed_job(s)
        jid = job.id

    started: dict = {}
    monkeypatch.setattr(
        ai_mod.tasks,
        "start_task",
        lambda kind, total, fn, ref=None, profile_id=None: started.update(fn=fn) or "t-1",
    )
    assert c.post("/api/ai/draft-batch", json={"job_ids": [jid]}).status_code == 200
    assert started["fn"].keywords["model"] is None


# ---- draft save / render failure modes ------------------------------------


def _raise_oserror(*_a, **_kw):
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("path", ["draft", "draft/render"])
def test_pdf_write_failure_is_a_503_that_keeps_the_markdown(client, monkeypatch, path):
    """A full or read-only disk fails inside ``drafts.render_pdf``, not in the
    renderer, so it used to escape as an opaque 500 — the same outcome the
    ``PdfRendererUnavailable`` branch already reported deliberately as a 503."""
    c, e = client
    with Session(e) as s:
        job = _seed_job(s)
        jid = job.id
        pid = session_profile_id(s, create=True)
        s.commit()
    drafts_mod.save_markdown(jid, "# Jane Dev\n", None, profile_id=pid)  # render needs markdown

    monkeypatch.setattr(pdf, "render_to_pdf", lambda _url: b"%PDF fake")
    monkeypatch.setattr(drafts_mod, "render_pdf", _raise_oserror)

    body = {"resume_md": "# Jane Dev\n"} if path == "draft" else {}
    r = c.post(f"/api/jobs/{jid}/{path}", json=body)
    assert r.status_code == 503
    assert "resume PDF" in r.json()["detail"]
    # The contract the 503 asserts: only the PDF step failed.
    assert drafts_mod.read_markdown(jid, "resume", profile_id=pid) is not None


def test_markdown_write_failure_says_nothing_was_saved(client, monkeypatch):
    # The other half of the same contract: when the markdown write itself fails the
    # draft is NOT persisted, so the response must not claim otherwise (and must
    # still be a 503, not a 500).
    c, e = client
    with Session(e) as s:
        job = _seed_job(s)
        jid = job.id
        pid = session_profile_id(s, create=True)
        s.commit()
    monkeypatch.setattr(drafts_mod, "save_markdown", _raise_oserror)

    r = c.post(f"/api/jobs/{jid}/draft", json={"resume_md": "# Jane Dev\n"})
    assert r.status_code == 503
    assert "nothing was written" in r.json()["detail"]
    assert drafts_mod.read_markdown(jid, "resume", profile_id=pid) is None


# ---- batch draft (Draft-list header button) -------------------------------


def test_draft_batch_requires_provider(client):
    c, e = client
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        jid = job.id
    r = c.post("/api/ai/draft-batch", json={"job_ids": [jid]})
    assert r.status_code == 409
    assert "provider" in r.json()["detail"].lower()


def test_draft_batch_requires_resume(client):
    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        job = _seed_job(s)
        jid = job.id
    r = c.post("/api/ai/draft-batch", json={"job_ids": [jid]})
    assert r.status_code == 409
    assert "resume" in r.json()["detail"].lower()


def test_draft_batch_rejects_when_no_valid_jobs(client):
    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        _seed_resume(s)
    r = c.post("/api/ai/draft-batch", json={"job_ids": [9999]})
    assert r.status_code == 400


def test_draft_batch_worker_drafts_each_and_tolerates_failure(monkeypatch):
    """The worker advances one step per job and records a failing job without
    aborting the rest of the batch."""
    from job_applier.ai import scoring, tasks
    from job_applier.api import ai as ai_endpoints

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        j1 = _seed_job(s, title="Job One")
        j2 = _seed_job(s, title="Job Two")
        ids = [j1.id, j2.id]

    # The worker opens its own session on the app engine; point that at our test
    # engine and stub the actual draft so no provider/CLI is invoked.
    monkeypatch.setattr(scoring, "open_session", lambda: Session(e))

    drafted: list[int] = []

    def _fake_generate(session, provider, job, *, model=None, progress_cb=None, print_base=None):
        drafted.append(job.id)
        if job.title == "Job Two":
            raise RuntimeError("boom")

    monkeypatch.setattr(drafting, "generate_draft", _fake_generate)

    state = tasks.TaskState(id="t1", kind="draft_batch", total=len(ids))
    ai_endpoints._run_draft_batch(state, provider="claude", model=None, job_ids=ids)

    assert drafted == ids
    assert state.done == 2
    assert len(state.errors) == 1 and "boom" in state.errors[0]
    assert any("drafted" in line for line in state.results)


def test_suggest_endpoint_requires_provider(client):
    c, e = client
    with Session(e) as s:
        _seed_resume(s)
    assert c.post("/api/ai/suggest-roles", json={}).status_code == 409


# ---- in-app drafts print through the loopback print endpoint --------------


def test_ai_draft_endpoints_hand_the_worker_the_backend_base(client, monkeypatch):
    """Draft tasks print via the backend's own print.html URL: the packaged app's
    print service refuses anything else (a temp file: URL included)."""
    from job_applier.api import ai as ai_mod

    c, e = client
    with Session(e) as s:
        set_setting(s, "ai_provider", "claude")
        _seed_resume(s)
        jid = _seed_job(s).id

    started: list = []
    fake = lambda kind, total, fn, ref=None, profile_id=None: started.append(fn) or "t-1"  # noqa: E731
    monkeypatch.setattr(ai_tasks, "start_task", fake)
    monkeypatch.setattr(ai_mod.tasks, "start_task", fake)
    assert c.post(f"/api/jobs/{jid}/ai/draft", json={}).status_code == 200
    assert c.post("/api/ai/draft-batch", json={"job_ids": [jid]}).status_code == 200
    assert [fn.keywords["print_base"] for fn in started] == ["http://testserver/"] * 2


def _desktop_print_path_re():
    """The print-URL path regex desktop/util.js enforces, read from its source so
    this test fails if the backend's URL and the desktop guard ever disagree."""
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "desktop/util.js").read_text(encoding="utf-8")
    m = re.search(r"const PRINT_PATH = /(.+)/;", src)
    assert m, "PRINT_PATH not found in desktop/util.js"
    return re.compile(m.group(1).replace("\\/", "/"))


def test_generate_draft_with_a_base_prints_the_endpoint_the_desktop_guard_accepts(
    tmp_path, monkeypatch
):
    from urllib.parse import urlsplit

    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DRAFT_ENVELOPE))
    printed: list[str] = []
    monkeypatch.setattr(pdf, "render_to_pdf", lambda url: printed.append(url) or b"%PDF fake")

    def _no_temp_file(html):
        raise AssertionError("an in-app draft must not print from a temp file")

    monkeypatch.setattr(drafting, "_render_html_to_pdf", _no_temp_file)
    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        drafting.generate_draft(s, "claude", job, print_base="http://127.0.0.1:5000/")
        pid = session_profile_id(s)
        assert drafts_mod.pdf_path(job.id, "resume", profile_id=pid).exists()

    assert len(printed) == 2
    guard = _desktop_print_path_re()
    for url in printed:
        parts = urlsplit(url)
        assert (parts.scheme, parts.hostname) == ("http", "127.0.0.1")
        assert guard.fullmatch(parts.path), url
        assert parts.query == f"profile_id={pid}"


def _dirty_then_raise(session):
    """Leave ``session`` needing a rollback (a failed flush), then raise: what a
    lost "database is locked" commit looks like to the caller."""
    session.add(JobPosting(source="test", source_id="x", url="u", title=None))
    session.flush()


def test_failed_tailored_rescore_keeps_the_draft_and_the_session(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "applications_dir", tmp_path)
    monkeypatch.setattr(providers, "run", _route_provider(DRAFT_ENVELOPE))
    monkeypatch.setattr(drafting, "_render_html_to_pdf", lambda html: b"%PDF fake")

    def _broken_score(session, *a, **k):
        _dirty_then_raise(session)

    monkeypatch.setattr(drafting.scoring, "score_one", _broken_score)
    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        job = _seed_job(s)
        result = drafting.generate_draft(s, "claude", job)
        assert result.tailored_score is None
        pid = session_profile_id(s)
        assert drafts_mod.read_markdown(job.id, "resume", profile_id=pid)
        # The session is still usable (the batch worker reuses it for the next job).
        assert s.exec(select(JobPosting)).first() is not None


def test_draft_batch_keeps_going_after_a_job_leaves_the_session_dirty(monkeypatch):
    from job_applier.ai import scoring, tasks
    from job_applier.api import ai as ai_endpoints

    e = _engine()
    with Session(e) as s:
        _seed_resume(s)
        ids = [_seed_job(s, title="Job One").id, _seed_job(s, title="Job Two").id]
    monkeypatch.setattr(scoring, "open_session", lambda: Session(e))

    def _fake_generate(session, provider, job, **k):
        if job.title == "Job One":
            _dirty_then_raise(session)

    monkeypatch.setattr(drafting, "generate_draft", _fake_generate)
    state = tasks.TaskState(id="t2", kind="draft_batch", total=2)
    ai_endpoints._run_draft_batch(state, provider="claude", model=None, job_ids=ids)

    assert len(state.errors) == 1
    assert f"{ids[1]}  drafted  Job Two" in state.results
