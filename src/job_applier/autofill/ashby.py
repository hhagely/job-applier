"""Fill plans for Ashby apply pages.

Ashby's public job API doesn't list a posting's application questions, but the
GraphQL endpoint its own apply page loads them from does, with no login:

    POST https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting

Each question is a field with a ``path`` (``_systemfield_name``, a UUID for the
employer's own questions), a ``type``, and for a choice its options. On the apply
page (``jobs.ashbyhq.com/{slug}/{job_id}/application``) a text box or file input
has the path as its element id, and every question sits in a wrapper carrying
``data-field-path``, which is how the shell finds the controls that have no id
(the location search, yes/no buttons, radio options). Checked 2026-12-16.

The name question is one field (``_systemfield_name``, "Legal Name", or "Legal
First Name" when the employer adds its own last-name question). Voluntary
self-identification (EEO) questions, in the form (``_systemfield_eeoc_*``) or a
separate survey, are never filled.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import httpx

from job_applier import drafts
from job_applier.autofill import answers
from job_applier.autofill.plan import FillStep, FormUnavailable, NeedsYou

if TYPE_CHECKING:
    from job_applier.api.schemas import ApplicationInfo

FORM_API = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
APPLY_URL = "https://jobs.ashbyhq.com/{slug}/{job_id}/application"

_QUERY = """
query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {
  jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) {
    applicationForm { sections { fieldEntries { ... on FormFieldEntry { field isRequired isHidden } } } }
    surveyForms { id }
  }
}
"""

_NAME = "_systemfield_name"
_EMAIL = "_systemfield_email"
_RESUME = "_systemfield_resume"
_EEO_PREFIX = "_systemfield_eeoc"
# Answered by typing into a text box (Number and Date are left to the person:
# a salary or a start date isn't a saved detail).
_TEXT_TYPES = {"String", "Email", "Phone", "Url", "LongText"}
_CHOICE_TYPES = {"Boolean", "ValueSelect"}
_SELF_ID = "Voluntary self-identification questions"


def split_source_id(source_id: str) -> tuple[str, str]:
    """``"acme:3f2c..."`` -> ``("acme", "3f2c...")``. Raises ``ValueError`` otherwise."""
    slug, _, job_id = source_id.partition(":")
    if not slug or not job_id or "/" in slug or "/" in job_id:
        raise ValueError(f"not an Ashby source id: {source_id!r}")
    return slug, job_id


def apply_url(source_id: str) -> str:
    """The posting's application page."""
    slug, job_id = split_source_id(source_id)
    return APPLY_URL.format(slug=slug, job_id=job_id)


def fetch_questions(source_id: str, *, client: Optional[httpx.Client] = None) -> dict:
    """The posting's form: ``{"fields": [...], "has_survey": bool}``, where each
    field entry is Ashby's ``{"field": {...}, "isRequired", "isHidden"}``. Raises
    ``FormUnavailable`` when Ashby says the posting is gone, ``httpx.HTTPError``
    for anything transient."""
    slug, job_id = split_source_id(source_id)
    body = {
        "operationName": "ApiJobPosting",
        "variables": {"organizationHostedJobsPageName": slug, "jobPostingId": job_id},
        "query": _QUERY,
    }
    own = client is None
    client = client or httpx.Client(timeout=15.0, follow_redirects=True)
    try:
        resp = client.post(FORM_API, json=body)
        resp.raise_for_status()
        try:
            data = resp.json()
        except ValueError as e:  # an HTML error page, a truncated body
            raise httpx.DecodingError("Ashby returned something other than JSON") from e
    finally:
        if own:
            client.close()
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise httpx.DecodingError("Ashby returned something other than a job")
    # A failure on Ashby's side (a rate limit, an internal error) can come back
    # as a 200 with `errors` and a null posting: worth a retry, not "closed".
    if data.get("errors"):
        raise httpx.DecodingError("Ashby returned an error")
    posting = data["data"].get("jobPosting")
    if posting is None:  # what Ashby answers for a closed or unknown posting
        raise FormUnavailable("This posting is no longer open on Ashby.")
    if not isinstance(posting, dict):
        raise httpx.DecodingError("Ashby returned something other than a job")
    form = posting.get("applicationForm")
    fields = [
        entry
        for section in _dicts(form.get("sections") if isinstance(form, dict) else None)
        for entry in _dicts(section.get("fieldEntries"))
        if isinstance(entry.get("field"), dict)
    ]
    return {"fields": fields, "has_survey": bool(posting.get("surveyForms"))}


def _dicts(value: object) -> list[dict]:
    """The dict items of a list from the response; nothing for anything else,
    so a change in Ashby's shape drops a question rather than crashing."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def build_steps(
    payload: dict,
    info: ApplicationInfo,
    pdfs: dict[str, str],
    job_answers: Optional[dict[str, str]] = None,
) -> tuple[list[FillStep], list[NeedsYou]]:
    """The steps for one posting's questions, and the questions left for the
    person; the same contract as ``greenhouse.build_steps``."""
    steps: list[FillStep] = []
    needs_you: list[NeedsYou] = []
    self_id = bool(payload.get("has_survey"))

    for entry in payload.get("fields") or []:
        if entry.get("isHidden"):
            continue
        field = entry["field"]
        path = str(field.get("path") or "")
        kind = field.get("type")
        label = str(field.get("title") or "").strip()
        if not path:
            continue
        if path.startswith(_EEO_PREFIX):
            self_id = True
            continue
        step = _step_for(field, path, kind, label, info, pdfs, job_answers or {})
        if step is not None:
            steps.append(step)
        elif label:
            # A standard detail left blank (no preferred name, no phone saved)
            # is listed for the person, but it isn't a question to write an
            # answer to.
            written = (
                kind in {"String", "LongText"}
                and path not in {_NAME, _EMAIL}
                and _name_part(label, info) is None
                and not answers.is_link_question(label)
            )
            needs_you.append(
                NeedsYou(
                    label=label,
                    required=bool(entry.get("isRequired")),
                    field_id=path if written else None,
                    multiline=kind == "LongText",
                )
            )
    if self_id:
        needs_you.append(NeedsYou(label=_SELF_ID, required=False))
    return steps, needs_you


def _step_for(
    field: dict,
    path: str,
    kind: object,
    label: str,
    info: ApplicationInfo,
    pdfs: dict[str, str],
    job_answers: dict[str, str],
) -> Optional[FillStep]:
    if kind == "File":
        return _file_step(path, label, info, pdfs)
    if kind == "Location":
        if not info.city:
            return None
        match = [info.city] + ([info.state] if info.state else [])
        return FillStep(field_id=path, label=label, kind="location", value=info.city, match=match)
    if kind in _CHOICE_TYPES:
        return _choice_step(field, path, kind, label, info)
    if kind in _TEXT_TYPES:
        value = _text_value(path, kind, label, info, job_answers)
        return FillStep(field_id=path, label=label, kind="text", value=value) if value else None
    return None


def _file_step(
    path: str, label: str, info: ApplicationInfo, pdfs: dict[str, str]
) -> Optional[FillStep]:
    """The resume goes in the resume field, the cover letter in a file field
    asking for one; any other attachment ("Other documents") is the person's."""
    if path == _RESUME:
        draft_kind: Optional[drafts.DraftKind] = "resume"
    elif "cover letter" in answers.normalize(label):
        draft_kind = "cover_letter"
    else:
        draft_kind = None
    file_path = pdfs.get(draft_kind or "")
    if not (draft_kind and file_path):
        return None
    file_name = drafts.upload_filename(draft_kind, info.first_name, info.last_name)
    return FillStep(field_id=path, label=label, kind="file", value=file_path, file_name=file_name)


def _choice_step(
    field: dict, path: str, kind: object, label: str, info: ApplicationInfo
) -> Optional[FillStep]:
    """A yes/no question (two buttons) or a pick-one list (radio buttons)."""
    if kind == "Boolean":
        options = ["Yes", "No"]
    else:
        options = [
            str(v.get("label") or "")
            for v in field.get("selectableValues") or []
            if isinstance(v, dict)
        ]
    option = answers.choice_for(label, options, info)
    if not option:
        return None
    return FillStep(field_id=path, label=label, kind="choice", value=option, match=[option])


def _text_value(
    path: str, kind: object, label: str, info: ApplicationInfo, job_answers: dict[str, str]
) -> Optional[str]:
    if path == _NAME:
        # Usually "Legal Name", but an employer can relabel it "Legal First
        # Name" and ask for the last name separately. A relabeled field whose
        # part isn't saved stays empty rather than taking the full name.
        part = _name_part(label, info)
        return _full_name(info) if part is None else (part or None)
    if path == _EMAIL or kind == "Email":
        return info.email
    if kind == "Phone":
        return info.phone
    name = _name_part(label, info)
    if name is not None:
        return name or None
    return answers.text_answer_for(label, info, job_answers)


def _full_name(info: ApplicationInfo) -> Optional[str]:
    full = " ".join(p for p in (info.first_name, info.last_name) if p)
    return full or None


def _name_part(label: str, info: ApplicationInfo) -> Optional[str]:
    """The answer to an employer's own name question ("Legal Last Name",
    "Preferred First Name", "Phone number"), or None when the label isn't one.
    An empty string means it is one, but that detail isn't saved."""
    norm = answers.normalize(label)
    if norm in {"phone", "phone number", "mobile", "mobile number", "contact number"}:
        return info.phone or ""
    if any(w in norm for w in ("last name", "surname", "family name")):
        return info.last_name or ""
    if "preferred" in norm and "name" in norm:
        return info.preferred_name or info.first_name or ""
    if "first name" in norm or "given name" in norm:
        return info.first_name or ""
    if norm in {"name", "full name", "legal name", "full legal name"}:
        return _full_name(info) or ""
    return None
