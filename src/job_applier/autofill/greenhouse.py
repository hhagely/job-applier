"""Fill plans for Greenhouse apply pages.

The public job API lists a posting's application questions, with field names,
types and select options:

    GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?questions=true

On the hosted apply page (job-boards.greenhouse.io) each input's element id is the
API's field name (``first_name``, ``question_8851857006``), checked 2026-12-15, so
the plan can name fields by id. The plan opens the embed form, not the job page:
a company with its own careers site (Stripe, SpaceX, about 1 board in 7 sampled
2026-12-16) has the job page redirect there, where the form sits in an iframe
the shell can't reach. The embed page is the same form app with the same ids and
never redirects. The exceptions are the location search
(``candidate-location``) and a country picker the API doesn't list (``country``).

Voluntary self-identification (EEO / demographic) questions are never filled.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import httpx

from job_applier import drafts
from job_applier.autofill import answers
from job_applier.autofill.plan import FillStep, FormUnavailable, NeedsYou

if TYPE_CHECKING:
    from job_applier.api.schemas import ApplicationInfo

QUESTIONS_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"
APPLY_URL = "https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={job_id}"

# Standard fields, by API field name -> ApplicationInfo attribute.
_STANDARD = {
    "first_name": "first_name",
    "last_name": "last_name",
    "preferred_name": "preferred_name",
    "email": "email",
    "phone": "phone",
}
# File inputs -> draft kind.
_FILES: dict[str, drafts.DraftKind] = {
    "resume": "resume",
    "cover_letter": "cover_letter",
}
# Paste-instead-of-upload alternatives to the file inputs: the PDF covers them.
_SKIP = {"resume_text", "cover_letter_text"}
_TEXT_TYPES = {"input_text", "textarea"}


def split_source_id(source_id: str) -> tuple[str, str]:
    """``"acme:12345"`` -> ``("acme", "12345")``. Raises ``ValueError`` otherwise."""
    slug, _, job_id = source_id.partition(":")
    if not slug or not job_id.isdigit():
        raise ValueError(f"not a Greenhouse source id: {source_id!r}")
    return slug, job_id


def apply_url(source_id: str) -> str:
    slug, job_id = split_source_id(source_id)
    return APPLY_URL.format(slug=slug, job_id=job_id)


def fetch_questions(source_id: str, *, client: Optional[httpx.Client] = None) -> dict:
    """The posting's question payload. Raises ``FormUnavailable`` when Greenhouse
    says the posting is gone (404), ``httpx.HTTPError`` for anything transient."""
    slug, job_id = split_source_id(source_id)
    url = QUESTIONS_API.format(slug=slug, job_id=job_id)
    own = client is None
    client = client or httpx.Client(timeout=15.0, follow_redirects=True)
    try:
        resp = client.get(url, params={"questions": "true"})
        if resp.status_code == 404:
            raise FormUnavailable("This posting is no longer open on Greenhouse.")
        resp.raise_for_status()
        try:
            payload = resp.json()
        except ValueError as e:  # an HTML error page, a truncated body
            raise httpx.DecodingError("Greenhouse returned something other than JSON") from e
    finally:
        if own:
            client.close()
    if not isinstance(payload, dict):
        raise httpx.DecodingError("Greenhouse returned something other than a job")
    return payload


def build_steps(
    payload: dict,
    info: ApplicationInfo,
    pdfs: dict[str, str],
    job_answers: Optional[dict[str, str]] = None,
) -> tuple[list[FillStep], list[NeedsYou]]:
    """The steps for one posting's questions, and the questions left for the
    person. ``pdfs`` maps a draft kind ("resume", "cover_letter") to the absolute
    path of its PDF, for the ones that exist. ``job_answers`` maps a normalized
    question (``answers.normalize``) to the answer saved for this job, which
    fills that question's text field ahead of the person's general saved
    answers."""
    steps: list[FillStep] = []
    needs_you: list[NeedsYou] = []

    for q in payload.get("questions") or []:
        label = str(q.get("label") or "").strip()
        fields = q.get("fields") or []
        handled = False
        for field in fields:
            step = _step_for(field, label, info, pdfs, job_answers or {})
            if step is not None:
                steps.append(step)
                handled = True
        if not handled and label:
            text_field = None if answers.is_link_question(label) else _written_field(fields)
            needs_you.append(
                NeedsYou(
                    label=label,
                    required=bool(q.get("required")),
                    field_id=str(text_field["name"]) if text_field else None,
                    multiline=bool(text_field and text_field.get("type") == "textarea"),
                )
            )

    location = _location_step(payload, info)
    if location is not None:
        steps.append(location)
    elif _asks_location(payload):
        needs_you.append(NeedsYou(label="Location", required=True))
    if info.country:
        steps.append(
            FillStep(
                field_id="country",
                label="Country",
                kind="combobox",
                value=info.country,
                match=[info.country],
                optional=True,
            )
        )
    if payload.get("compliance") or payload.get("demographic_questions"):
        needs_you.append(
            NeedsYou(label="Voluntary self-identification questions", required=False)
        )
    return steps, needs_you


def _written_field(fields: list[dict]) -> Optional[dict]:
    """The field a question is answered in by writing, if any: a text box or
    text area that isn't a standard detail (an empty "Preferred name") or the
    paste-your-resume box (that question wants the file)."""
    for f in fields:
        name = f.get("name")
        if f.get("type") in _TEXT_TYPES and name and name not in _SKIP and name not in _STANDARD:
            return f
    return None


def _step_for(
    field: dict,
    label: str,
    info: ApplicationInfo,
    pdfs: dict[str, str],
    job_answers: dict[str, str],
) -> Optional[FillStep]:
    name = str(field.get("name") or "")
    kind = field.get("type")
    if not name or name in _SKIP:
        return None
    if kind == "input_file":
        draft_kind = _FILES.get(name)
        path = pdfs.get(draft_kind or "")
        if not (draft_kind and path):
            return None
        file_name = drafts.upload_filename(draft_kind, info.first_name, info.last_name)
        return FillStep(
            field_id=name, label=label, kind="file", value=path, file_name=file_name
        )
    if name in _STANDARD:
        value = getattr(info, _STANDARD[name])
        return (
            FillStep(field_id=name, label=label, kind="text", value=value)
            if value
            else None
        )
    if kind in _TEXT_TYPES:
        value = (
            answers.url_for(label, info)
            or job_answers.get(answers.normalize(label))
            or answers.custom_answer_for(label, info)
        )
        if value is None and kind == "input_text":
            # A yes/no question asked as a one-line text box ("Do you have
            # permanent work authorization...?"). A textarea wants more than a word.
            wanted = answers.yes_no_for(label, info)
            value = None if wanted is None else ("Yes" if wanted else "No")
        return (
            FillStep(field_id=name, label=label, kind="text", value=value)
            if value
            else None
        )
    if kind == "multi_value_single_select":
        options = [str(v.get("label") or "") for v in field.get("values") or []]
        wanted = answers.yes_no_for(label, info)
        if wanted is None:
            wanted = answers.custom_answer_for(label, info)
        option = answers.pick_option(options, wanted) if wanted is not None else None
        if option:
            return FillStep(
                field_id=name,
                label=label,
                kind="combobox",
                value=option,
                match=[option],
            )
    return None


def _asks_location(payload: dict) -> bool:
    return any(
        f.get("name") == "location"
        for q in payload.get("location_questions") or []
        for f in q.get("fields") or []
    )


def _location_step(payload: dict, info: ApplicationInfo) -> Optional[FillStep]:
    if not _asks_location(payload) or not info.city:
        return None
    match = [info.city] + ([info.state] if info.state else [])
    return FillStep(
        field_id="candidate-location",
        label="Location (City)",
        kind="location",
        value=info.city,
        match=match,
    )
