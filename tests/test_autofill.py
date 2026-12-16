"""Fill plans (``autofill``): the answer matching, the Greenhouse plan built from a
recorded question payload, and ``GET /api/jobs/{id}/fill-plan``. No network: the
Greenhouse API is a recorded fixture behind ``httpx.MockTransport``."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from job_applier import autofill, drafts
from job_applier.api.app import app
from job_applier.api.schemas import ApplicationInfo, CustomAnswer
from job_applier.autofill import answers, greenhouse
from job_applier.models.db import FilterStatus, JobPosting, SearchProfile, get_session

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "greenhouse_job_questions.json").read_text()
)

INFO = ApplicationInfo(
    first_name="Ada",
    last_name="Lovelace",
    email="ada@example.com",
    phone="314-555-0123",
    city="St Louis",
    state="Missouri",
    country="United States",
    linkedin_url="https://linkedin.com/in/ada",
    us_work_authorized=True,
    needs_sponsorship=False,
    custom_answers=[CustomAnswer(question="Notice period?", answer="2 weeks")],
)
PDFS = {"resume": "/drafts/1/resume.pdf", "cover_letter": "/drafts/1/cover_letter.pdf"}


# ---------------------------------------------------------------------------
# Answer matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,expected",
    [
        ("LinkedIn Profile*", "https://linkedin.com/in/ada"),
        ("GitHub URL", None),  # not saved
        ("Website or portfolio", None),
        ("Why do you want to work here?", None),
    ],
)
def test_url_for(label, expected):
    assert answers.url_for(label, INFO) == expected


@pytest.mark.parametrize(
    "label,expected",
    [
        (
            "Will you now, or in the future, require sponsorship for employment visa status?",
            False,
        ),
        ("Are you able to work in the US without sponsorship?", True),
        # Wording a keyword match can't follow is left for the person.
        ("Do you have work authorization that does not require visa sponsorship?", None),
        ("Are you authorized to work in the US and do not require sponsorship?", None),
        ("Will you require sponsorship to work without restriction in the US?", None),
        ("Are you authorized to work here and will you need sponsorship?", None),
        ("Don't you need sponsorship?", None),
        ("Are you legally authorized to work in the United States?", True),
        (
            "Are you authorized to work in the UK?",
            None,
        ),  # another country: left for you
        ("Are you eligible to work in Canada without sponsorship?", None),
        ("Do you have a driver's license?", None),
        ("Do you have permanent work authorization to work in the U.S?", True),
        ("Do you have work authorization in the United States?", True),
    ],
)
def test_yes_no_for(label, expected):
    assert answers.yes_no_for(label, INFO) == expected


@pytest.mark.parametrize(
    "authorized,sponsorship,expected",
    [
        (True, False, True),
        (True, True, False),  # needs sponsorship later: not permanent
        (False, None, False),
        (True, None, None),  # can't tell: left for you
        (None, False, None),
    ],
)
def test_permanent_work_authorization_needs_both_answers(
    authorized, sponsorship, expected
):
    info = INFO.model_copy(
        update={"us_work_authorized": authorized, "needs_sponsorship": sponsorship}
    )
    label = "Do you have permanent work authorization to work in the U.S?"
    assert answers.yes_no_for(label, info) is expected


def test_yes_no_is_left_alone_when_unset():
    unset = INFO.model_copy(
        update={"needs_sponsorship": None, "us_work_authorized": None}
    )
    assert answers.yes_no_for("Do you require sponsorship?", unset) is None
    assert answers.yes_no_for("Are you authorized to work in the US?", unset) is None


def test_custom_answer_needs_the_same_wording():
    assert answers.custom_answer_for("Notice Period", INFO) == "2 weeks"
    assert answers.custom_answer_for("What is your notice period?", INFO) is None


@pytest.mark.parametrize(
    "options,wanted,expected",
    [
        (["Yes", "No"], True, "Yes"),
        (["Yes, I will", "No, I won't"], False, "No, I won't"),
        (["Nope", "Not sure"], False, None),
        (["2 weeks", "1 month"], "2 Weeks", "2 weeks"),
        (["Immediately"], "2 weeks", None),
    ],
)
def test_pick_option(options, wanted, expected):
    assert answers.pick_option(options, wanted) == expected


# ---------------------------------------------------------------------------
# Greenhouse plan
# ---------------------------------------------------------------------------


def test_greenhouse_plan_from_a_real_question_list():
    steps, needs_you = greenhouse.build_steps(FIXTURE, INFO, PDFS)
    by_id = {s.field_id: s for s in steps}
    assert {
        k: by_id[k].value for k in ("first_name", "last_name", "email", "phone")
    } == {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "314-555-0123",
    }
    assert by_id["resume"].kind == "file" and by_id["resume"].value == PDFS["resume"]
    assert by_id["resume"].file_name == "Ada-Lovelace-Resume.pdf"
    sponsor = by_id["question_8851857006"]
    assert (sponsor.kind, sponsor.value, sponsor.match) == ("combobox", "No", ["No"])
    assert by_id["question_8851858006"].value == "https://linkedin.com/in/ada"
    loc = by_id["candidate-location"]
    assert (loc.kind, loc.value, loc.match) == (
        "location",
        "St Louis",
        ["St Louis", "Missouri"],
    )
    assert by_id["country"].optional is True
    # Only the empty, optional preferred name is left over.
    assert [(n.label, n.required) for n in needs_you] == [
        ("Preferred First Name", False)
    ]


def test_greenhouse_plan_leaves_the_resume_to_you_without_a_draft():
    steps, needs_you = greenhouse.build_steps(FIXTURE, INFO, {})
    assert "resume" not in {s.field_id for s in steps}
    assert ("Resume/CV", True) in [(n.label, n.required) for n in needs_you]


def _cover_letter_form(required: bool) -> dict:
    question = {
        "label": "Cover Letter",
        "required": required,
        "fields": [
            {"name": "cover_letter", "type": "input_file"},
            {"name": "cover_letter_text", "type": "textarea"},
        ],
    }
    return {**FIXTURE, "questions": [*FIXTURE["questions"], question]}


def test_greenhouse_plan_attaches_the_cover_letter_when_the_form_asks():
    steps, needs_you = greenhouse.build_steps(_cover_letter_form(False), INFO, PDFS)
    letter = next(s for s in steps if s.field_id == "cover_letter")
    assert (letter.kind, letter.value) == ("file", PDFS["cover_letter"])
    assert letter.file_name == "Ada-Lovelace-Cover-Letter.pdf"
    assert "Cover Letter" not in [n.label for n in needs_you]


def test_greenhouse_plan_leaves_a_required_cover_letter_to_you_without_one():
    steps, needs_you = greenhouse.build_steps(
        _cover_letter_form(True), INFO, {"resume": PDFS["resume"]}
    )
    assert "cover_letter" not in {s.field_id for s in steps}
    assert ("Cover Letter", True) in [(n.label, n.required) for n in needs_you]


@pytest.mark.parametrize(
    "kind,first,last,expected",
    [
        ("resume", "Ada", "Lovelace", "Ada-Lovelace-Resume.pdf"),
        ("cover_letter", "Ada", "Lovelace", "Ada-Lovelace-Cover-Letter.pdf"),
        ("resume", "Mary Ann", "O'Brien-Smith", "Mary-Ann-OBrienSmith-Resume.pdf"),
        ("resume", "José", "Núñez", "José-Núñez-Resume.pdf"),
        ("resume", "../../etc", "a/b\\c", "etc-abc-Resume.pdf"),
        ("resume", None, None, "Resume.pdf"),
        ("cover_letter", "  ", "", "Cover-Letter.pdf"),
    ],
)
def test_upload_filename(kind, first, last, expected):
    assert drafts.upload_filename(kind, first, last) == expected


def test_greenhouse_plan_types_yes_or_no_into_a_one_line_yes_no_question():
    question = {
        "label": "Do you have permanent work authorization to work in the U.S?",
        "required": True,
        "fields": [{"name": "question_1", "type": "input_text"}],
    }
    essay = {**question, "fields": [{"name": "question_2", "type": "textarea"}]}
    payload = {**FIXTURE, "questions": [*FIXTURE["questions"], question, essay]}
    steps, needs_you = greenhouse.build_steps(payload, INFO, PDFS)
    by_id = {s.field_id: s for s in steps}
    assert (by_id["question_1"].kind, by_id["question_1"].value) == ("text", "Yes")
    assert "question_2" not in by_id


def test_greenhouse_plan_leaves_unanswered_questions_to_you():
    bare = ApplicationInfo(first_name="Ada")
    steps, needs_you = greenhouse.build_steps(FIXTURE, bare, PDFS)
    assert {s.field_id for s in steps} == {"first_name", "resume"}
    labels = {n.label for n in needs_you}
    assert {"Email", "Phone", "Location", "LinkedIn Profile"} <= labels


def test_greenhouse_plan_never_fills_voluntary_questions():
    payload = {**FIXTURE, "demographic_questions": {"questions": [{"label": "Gender"}]}}
    steps, needs_you = greenhouse.build_steps(payload, INFO, PDFS)
    assert "Gender" not in {s.label for s in steps}
    assert ("Voluntary self-identification questions", False) in [
        (n.label, n.required) for n in needs_you
    ]


@pytest.mark.parametrize("bad", ["acme", "acme:", ":123", "acme:12x"])
def test_split_source_id_refuses(bad):
    with pytest.raises(ValueError):
        greenhouse.split_source_id(bad)


# ---------------------------------------------------------------------------
# build_fill_plan
# ---------------------------------------------------------------------------


def _job(**kw) -> JobPosting:
    base = dict(
        id=7,
        source="greenhouse",
        source_id="solutions:4733461006",
        url="https://solutions.example/careers/1",
        title="Engineer",
        description="",
        remote=True,
        ingested_at=datetime.now(timezone.utc),
        dedupe_hash="h7",
        filter_status=FilterStatus.passed,
    )
    base.update(kw)
    return JobPosting(**base)


def _client(status: int = 200, body: object = FIXTURE) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["questions"] == "true"
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_plan_for_a_greenhouse_job_uses_the_embed_form():
    # The embed form, not the job page: a company with its own careers site has
    # the job page redirect there, with the form in an iframe the shell can't fill.
    plan = autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client())
    assert plan.supported
    assert (
        plan.apply_url
        == "https://job-boards.greenhouse.io/embed/job_app?for=solutions&token=4733461006"
    )
    assert plan.has_draft is False  # no PDFs on disk for job 7


def test_plan_for_a_closed_posting():
    plan = autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client(404, {}))
    assert not plan.supported
    assert "no longer open" in plan.reason
    assert plan.apply_url == "https://solutions.example/careers/1"


def test_plan_for_an_unsupported_site_names_it():
    plan = autofill.build_fill_plan(_job(source="workday"), INFO, profile_id=1)
    assert not plan.supported
    assert plan.reason == "Filling in applications on Workday isn't supported yet."


def test_plan_raises_on_a_transient_failure():
    with pytest.raises(httpx.HTTPError):
        autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client(503, {}))


def test_plan_attaches_existing_draft_pdfs():
    pdf = drafts.pdf_path(7, "resume", profile_id=1)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4")
    try:
        plan = autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client())
        assert plan.has_draft
        resume = next(s for s in plan.steps if s.field_id == "resume")
        assert resume.value == str(pdf.resolve())
        # No cover-letter PDF, and this form doesn't ask for one either.
        assert "cover_letter" not in {s.field_id for s in plan.steps}
    finally:
        pdf.unlink()


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(
            SearchProfile(
                name="Default", is_active=True, application_info=INFO.model_dump()
            )
        )
        s.add(_job())
        s.commit()

    def _session_dep():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _session_dep
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_api_returns_the_plan_from_the_saved_details(client, monkeypatch):
    monkeypatch.setattr(
        greenhouse, "fetch_questions", lambda source_id, client=None: FIXTURE
    )
    body = client.get("/api/jobs/7/fill-plan").json()
    assert body["supported"] is True
    assert {s["field_id"]: s["value"] for s in body["steps"]}[
        "email"
    ] == "ada@example.com"


def test_api_502s_when_the_site_is_unreachable(client, monkeypatch):
    def down(source_id, client=None):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(greenhouse, "fetch_questions", down)
    r = client.get("/api/jobs/7/fill-plan")
    assert r.status_code == 502
    assert "Try again" in r.json()["detail"]


def test_api_404s_an_unknown_job(client):
    assert client.get("/api/jobs/999/fill-plan").status_code == 404


@pytest.mark.parametrize(
    "path,kind,name",
    [
        ("resume.pdf", "resume", "Ada-Lovelace-Resume.pdf"),
        ("cover-letter.pdf", "cover_letter", "Ada-Lovelace-Cover-Letter.pdf"),
    ],
)
def test_draft_downloads_use_the_upload_name(client, path, kind, name):
    pdf = drafts.pdf_path(7, kind, profile_id=1)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4")
    try:
        r = client.get(f"/api/jobs/7/draft/{path}")
        assert r.status_code == 200
        assert name in r.headers["content-disposition"]
        assert "7" not in r.headers["content-disposition"]
    finally:
        pdf.unlink()


def test_plan_for_an_unreadable_greenhouse_id():
    job = _job(source_id="acme")
    plan = autofill.build_fill_plan(job, INFO, profile_id=1, client=_client())
    assert not plan.supported
    assert plan.reason == "This posting's Greenhouse id is unreadable."
    assert plan.apply_url == job.url


@pytest.mark.parametrize("body", [[], None, "oops"])
def test_plan_raises_when_greenhouse_sends_no_job(body):
    with pytest.raises(httpx.HTTPError):
        autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client(200, body))


def test_plan_raises_when_greenhouse_sends_something_other_than_json():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>Down for maintenance</html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.DecodingError):
        autofill.build_fill_plan(_job(), INFO, profile_id=1, client=client)


def test_api_pins_the_plan_to_the_batch_profile(client, monkeypatch):
    """A batch started under one profile keeps its details after a switch."""
    monkeypatch.setattr(greenhouse, "fetch_questions", lambda source_id, client=None: FIXTURE)
    session = next(app.dependency_overrides[get_session]())
    other = SearchProfile(
        name="Other", is_active=False, application_info={"email": "other@example.com"}
    )
    session.add(other)
    session.commit()
    first = session.exec(select(SearchProfile).where(SearchProfile.name == "Default")).one()

    def email(params):
        body = client.get("/api/jobs/7/fill-plan", params=params).json()
        return {s["field_id"]: s["value"] for s in body["steps"]}.get("email")

    assert email({}) == "ada@example.com"  # the active profile
    assert email({"profile_id": other.id}) == "other@example.com"
    assert email({"profile_id": first.id}) == "ada@example.com"
    assert client.get("/api/jobs/7/fill-plan", params={"profile_id": 999}).status_code == 404
