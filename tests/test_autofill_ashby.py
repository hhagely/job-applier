"""Ashby fill plans (``autofill.ashby``), built from a recorded form response
(horizon3ai, 2026-12-16) behind ``httpx.MockTransport``. No network."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from job_applier import autofill
from job_applier.api.schemas import ApplicationInfo, CustomAnswer
from job_applier.autofill import ashby
from job_applier.autofill.plan import FormUnavailable
from job_applier.models.db import FilterStatus, JobPosting

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "ashby_job_form.json").read_text())
SOURCE_ID = "horizon3ai:15932ce7-9093-406f-bb3b-9b3e396c4c5a"

INFO = ApplicationInfo(
    first_name="Ada",
    last_name="Lovelace",
    preferred_name="Ada",
    email="ada@example.com",
    phone="314-555-0123",
    city="St Louis",
    state="Missouri",
    linkedin_url="https://linkedin.com/in/ada",
    us_work_authorized=True,
    needs_sponsorship=False,
    custom_answers=[
        CustomAnswer(question="How did you hear about this opportunity?", answer="LinkedIn")
    ],
)
PDFS = {"resume": "/drafts/1/resume.pdf", "cover_letter": "/drafts/1/cover_letter.pdf"}


def _client(status: int = 200, body: object = FIXTURE) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        assert sent["variables"] == {
            "organizationHostedJobsPageName": "horizon3ai",
            "jobPostingId": "15932ce7-9093-406f-bb3b-9b3e396c4c5a",
        }
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _plan(info: ApplicationInfo = INFO, pdfs: dict[str, str] = PDFS, **kw):
    payload = ashby.fetch_questions(SOURCE_ID, client=_client())
    return ashby.build_steps(payload, info, pdfs, **kw)


def _entry(path: str, kind: str, title: str, required: bool = False, **field) -> dict:
    return {"field": {"path": path, "type": kind, "title": title, **field}, "isRequired": required}


# ---------------------------------------------------------------------------
# Building the plan from the recorded form
# ---------------------------------------------------------------------------


def test_routine_fields_are_filled_by_path():
    steps, _ = _plan()
    by_label = {s.label: s for s in steps}
    assert by_label["Legal Name"].value == "Ada Lovelace"
    assert by_label["Legal Name"].field_id == "_systemfield_name"
    assert by_label["Preferred Name"].value == "Ada"
    assert by_label["Email"].value == "ada@example.com"
    assert by_label["Phone"].value == "314-555-0123"
    assert by_label["LinkedIn Profile"].value == "https://linkedin.com/in/ada"
    assert all(s.kind == "text" for s in (by_label["Legal Name"], by_label["Phone"]))


def test_location_searches_the_city_and_picks_the_state():
    steps, _ = _plan()
    loc = next(s for s in steps if s.field_id == "_systemfield_location")
    assert (loc.kind, loc.value, loc.match) == ("location", "St Louis", ["St Louis", "Missouri"])


def test_resume_is_attached_under_the_persons_name():
    steps, _ = _plan()
    resume = next(s for s in steps if s.field_id == "_systemfield_resume")
    assert resume.kind == "file"
    assert resume.value == PDFS["resume"]
    assert resume.file_name == "Ada-Lovelace-Resume.pdf"


def test_yes_no_and_pick_one_questions_become_choices():
    steps, _ = _plan()
    choices = {s.label: s.value for s in steps if s.kind == "choice"}
    assert choices == {
        "Are you legally authorized to work in the United States?": "Yes",
        "Will you now, or in the future, require sponsorship for employment visa status?": "No",
        "How did you hear about this opportunity?": "LinkedIn",  # the saved answer
    }


def test_unset_details_leave_their_questions_to_the_person():
    bare = ApplicationInfo(first_name="Ada", last_name="Lovelace")
    steps, needs = _plan(bare, {})
    filled = {s.label: s.value for s in steps}
    # With no preferred name saved, the first name is what they go by.
    assert filled == {"Legal Name": "Ada Lovelace", "Preferred Name": "Ada"}
    left = {n.label for n in needs}
    assert "Are you legally authorized to work in the United States?" in left
    assert "Location" in left and "Resume" in left


def test_written_question_is_left_with_its_field():
    _, needs = _plan()
    written = [n for n in needs if n.field_id]
    assert len(written) == 1
    assert written[0].field_id == "de8897c8-b79a-4f3e-83a4-91f85a40959b"
    assert written[0].multiline and written[0].required


def test_a_saved_answer_for_the_job_fills_its_written_question():
    _, needs = _plan()
    question = next(n for n in needs if n.field_id).label
    steps, needs = _plan(job_answers={autofill.answers.normalize(question): "I led a SOC 2 audit."})
    step = next(s for s in steps if s.label == question)
    assert (step.kind, step.value) == ("text", "I led a SOC 2 audit.")
    assert all(n.label != question for n in needs)


def test_survey_is_listed_never_filled():
    _, needs = _plan()
    assert needs[-1].label == "Voluntary self-identification questions"
    assert not needs[-1].required


# ---------------------------------------------------------------------------
# Field rules not in the recorded form
# ---------------------------------------------------------------------------


def _build(*entries: dict, info: ApplicationInfo = INFO, pdfs=PDFS, survey=False):
    return ashby.build_steps({"fields": list(entries), "has_survey": survey}, info, pdfs)


def test_relabeled_name_field_takes_the_first_name():
    # Acorns: the system name field is "Legal First Name", the last name its own question.
    steps, _ = _build(
        _entry("_systemfield_name", "String", "Legal First Name"),
        _entry("a1", "String", "Legal Last Name"),
        _entry("a2", "String", "Preferred First Name"),
    )
    assert [s.value for s in steps] == ["Ada", "Lovelace", "Ada"]


def test_relabeled_name_field_without_a_first_name_stays_empty():
    # Only the last name saved: it must not land in the "Legal First Name" box.
    steps, needs = _build(
        _entry("_systemfield_name", "String", "Legal First Name", required=True),
        _entry("a1", "String", "Legal Last Name"),
        info=ApplicationInfo(last_name="Lovelace"),
    )
    assert [(s.field_id, s.value) for s in steps] == [("a1", "Lovelace")]
    assert [n.label for n in needs] == ["Legal First Name"]


def test_blank_standard_details_are_not_written_questions():
    # Nothing saved for these, so each is left for the person, but none is a
    # question to draft an answer to.
    _, needs = _build(
        _entry("_systemfield_name", "String", "Legal Name", required=True),
        _entry("p", "String", "Preferred Name"),
        _entry("l", "String", "Legal Last Name"),
        _entry("t", "String", "Phone number"),
        _entry("w", "LongText", "Why us?"),
        info=ApplicationInfo(),
    )
    assert [(n.label, n.field_id) for n in needs] == [
        ("Legal Name", None),
        ("Preferred Name", None),
        ("Legal Last Name", None),
        ("Phone number", None),
        ("Why us?", "w"),
    ]


def test_eeo_fields_in_the_form_are_never_filled():
    steps, needs = _build(
        _entry(
            "_systemfield_eeoc_gender",
            "ValueSelect",
            "Gender",
            selectableValues=[{"label": "Male"}, {"label": "Female"}],
        )
    )
    assert steps == []
    assert [n.label for n in needs] == ["Voluntary self-identification questions"]


def test_cover_letter_file_takes_the_draft_and_other_files_are_left():
    steps, needs = _build(
        _entry("c1", "File", "Cover Letter (optional)"),
        _entry("c2", "File", "Other Attachments"),
    )
    assert [(s.field_id, s.value) for s in steps] == [("c1", PDFS["cover_letter"])]
    assert [(n.label, n.field_id) for n in needs] == [("Other Attachments", None)]


def test_hidden_and_unhandled_types_are_skipped_or_left():
    steps, needs = _build(
        {**_entry("h", "String", "Internal"), "isHidden": True},
        _entry("n", "Number", "What are your salary expectations?", required=True),
        _entry("m", "MultiValueSelect", "I acknowledge", selectableValues=[{"label": "Yes"}]),
        _entry("u", "Url", "Twitter"),
    )
    assert steps == []
    assert [(n.label, n.field_id) for n in needs] == [
        ("What are your salary expectations?", None),
        ("I acknowledge", None),
        ("Twitter", None),  # a link question, not something to write
    ]


def test_pick_one_with_no_matching_option_is_left():
    steps, needs = _build(
        _entry(
            "v",
            "ValueSelect",
            "Which option best describes your situation?",
            selectableValues=[{"label": "I will not require sponsorship now or in the future."}],
        )
    )
    assert steps == []
    assert [n.label for n in needs] == ["Which option best describes your situation?"]


# ---------------------------------------------------------------------------
# Fetching the form
# ---------------------------------------------------------------------------


def test_a_closed_posting_is_unavailable():
    with pytest.raises(FormUnavailable, match="no longer open on Ashby"):
        ashby.fetch_questions(SOURCE_ID, client=_client(body={"data": {"jobPosting": None}}))


@pytest.mark.parametrize(
    "body",
    [
        {"errors": [{"message": "boom"}]},
        ["not", "a", "dict"],
        # An error on Ashby's side with a null posting is not a closed posting.
        {"data": {"jobPosting": None}, "errors": [{"message": "rate limited"}]},
        {"data": {"jobPosting": ["not", "a", "posting"]}},
    ],
)
def test_an_unexpected_response_is_a_transient_error(body):
    with pytest.raises(httpx.HTTPError):
        ashby.fetch_questions(SOURCE_ID, client=_client(body=body))


def test_an_odd_form_shape_drops_questions_instead_of_crashing():
    body = {
        "data": {
            "jobPosting": {
                "applicationForm": {
                    "sections": [
                        None,
                        {"fieldEntries": "nope"},
                        {"fieldEntries": [7, {"field": "x"}, _entry("_systemfield_email", "Email", "Email")]},
                    ]
                },
                "surveyForms": [],
            }
        }
    }
    payload = ashby.fetch_questions(SOURCE_ID, client=_client(body=body))
    assert [e["field"]["path"] for e in payload["fields"]] == ["_systemfield_email"]
    body["data"]["jobPosting"]["applicationForm"] = ["not", "a", "form"]
    assert ashby.fetch_questions(SOURCE_ID, client=_client(body=body))["fields"] == []


def test_an_html_error_page_is_a_transient_error():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text="<html>Down for maintenance</html>")
        )
    )
    with pytest.raises(httpx.DecodingError):
        ashby.fetch_questions(SOURCE_ID, client=client)


def test_a_server_error_is_a_transient_error():
    with pytest.raises(httpx.HTTPError):
        ashby.fetch_questions(SOURCE_ID, client=_client(status=503))


@pytest.mark.parametrize("bad", ["", "acme", ":abc", "acme:", "a/b:c"])
def test_split_source_id_rejects_malformed_ids(bad):
    with pytest.raises(ValueError):
        ashby.split_source_id(bad)


def test_split_source_id_keeps_branded_casing():
    assert ashby.split_source_id("Acorns:f221bf93") == ("Acorns", "f221bf93")


# ---------------------------------------------------------------------------
# build_fill_plan / written_questions dispatch
# ---------------------------------------------------------------------------


def _job() -> JobPosting:
    return JobPosting(
        id=8,
        source="ashby",
        source_id=SOURCE_ID,
        url="https://jobs.ashbyhq.com/horizon3ai/15932ce7-9093-406f-bb3b-9b3e396c4c5a",
        title="Administrator",
        description="",
        remote=True,
        ingested_at=datetime.now(timezone.utc),
        dedupe_hash="h8",
        filter_status=FilterStatus.passed,
    )


def test_fill_plan_for_an_ashby_job_opens_its_application_page():
    plan = autofill.build_fill_plan(_job(), INFO, profile_id=1, client=_client())
    assert plan.supported
    assert plan.apply_url == (
        "https://jobs.ashbyhq.com/horizon3ai/15932ce7-9093-406f-bb3b-9b3e396c4c5a/application"
    )
    assert any(s.kind == "choice" for s in plan.steps)


def test_fill_plan_for_a_closed_ashby_posting_falls_back_to_the_posting():
    client = _client(body={"data": {"jobPosting": None}})
    plan = autofill.build_fill_plan(_job(), INFO, profile_id=1, client=client)
    assert not plan.supported
    assert plan.reason == "This posting is no longer open on Ashby."
    assert plan.apply_url == _job().url


def test_written_questions_for_an_ashby_job():
    found = autofill.written_questions(_job(), INFO, client=_client())
    assert found.supported
    assert [q.field_id for q in found.questions] == ["de8897c8-b79a-4f3e-83a4-91f85a40959b"]
