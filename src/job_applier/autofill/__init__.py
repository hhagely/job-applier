"""Batch application autofill: fill plans for apply pages.

``build_fill_plan`` turns one job + the profile's application details + its
draft PDFs into a ``FillPlan`` the desktop shell types into the employer's apply
page. The app never submits a form: the person reviews each page and clicks
Submit. Plan: plans/autofill/PLAN.md.

Supported today: Greenhouse. Other sources get ``supported: False`` and their
posting URL, for the person to open and fill by hand.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import httpx
from pydantic import BaseModel, Field

from job_applier import drafts
from job_applier.autofill import greenhouse
from job_applier.autofill.plan import FillPlan, FillStep, FormUnavailable, NeedsYou

if TYPE_CHECKING:
    from job_applier.api.schemas import ApplicationInfo
    from job_applier.models.db import JobPosting

__all__ = [
    "FillPlan",
    "FillStep",
    "FormUnavailable",
    "NeedsYou",
    "WrittenQuestions",
    "build_fill_plan",
    "written_questions",
]

_SOURCE_NAMES = {
    "lever": "Lever",
    "ashby": "Ashby",
    "workday": "Workday",
    "smartrecruiters": "SmartRecruiters",
    "workable": "Workable",
}


def draft_pdfs(job_id: int, profile_id: int) -> dict[str, str]:
    """The job's draft PDFs that exist, by kind, as absolute paths."""
    found = {}
    for kind in ("resume", "cover_letter"):
        path = drafts.pdf_path(job_id, kind, profile_id=profile_id)
        if path.is_file():
            found[kind] = str(path.resolve())
    return found


class _Unsupported(Exception):
    """Nothing to fill on this job's page; ``str(e)`` says why."""


def _form_payload(job: JobPosting, client: Optional[httpx.Client]) -> tuple[str, dict]:
    """The apply-page URL and question payload for a job whose form can be
    filled. Raises ``_Unsupported`` (with the reason) when it can't, and
    ``httpx.HTTPError`` when the ATS can't be reached."""
    if job.source != "greenhouse":
        site = _SOURCE_NAMES.get(job.source, "this site")
        raise _Unsupported(f"Filling in applications on {site} isn't supported yet.")
    try:
        url = greenhouse.apply_url(job.source_id)
    except ValueError:
        raise _Unsupported("This posting's Greenhouse id is unreadable.") from None
    try:
        payload = greenhouse.fetch_questions(job.source_id, client=client)
    except FormUnavailable as e:
        raise _Unsupported(str(e)) from None
    return url, payload


def build_fill_plan(
    job: JobPosting,
    info: ApplicationInfo,
    *,
    profile_id: int,
    job_answers: Optional[dict[str, str]] = None,
    client: Optional[httpx.Client] = None,
) -> FillPlan:
    """The fill plan for one job. ``job_answers`` maps a normalized question to
    the answer saved for this job (see ``JobAnswer``). Raises
    ``httpx.HTTPError`` when the ATS can't be reached (worth a retry); a closed
    posting or an unsupported site comes back as ``supported: False`` with the
    reason."""
    pdfs = draft_pdfs(job.id, profile_id)
    base = {"job_id": job.id, "has_draft": bool(pdfs)}
    try:
        url, payload = _form_payload(job, client)
    except _Unsupported as e:
        return FillPlan(**base, supported=False, reason=str(e), apply_url=job.url)
    steps, needs_you = greenhouse.build_steps(payload, info, pdfs, job_answers)
    return FillPlan(**base, supported=True, apply_url=url, steps=steps, needs_you=needs_you)


class WrittenQuestions(BaseModel):
    """The questions on a job's form that are answered by typing and that the
    application details don't settle: the ones worth drafting an answer to."""

    supported: bool
    reason: Optional[str] = None
    questions: list[NeedsYou] = Field(default_factory=list)


def written_questions(
    job: JobPosting, info: ApplicationInfo, *, client: Optional[httpx.Client] = None
) -> WrittenQuestions:
    """The typed-answer questions on ``job``'s form that the details leave open,
    in form order. The person's saved question-and-answer list is set aside here,
    so a question it answers is still listed (with that answer offered) rather
    than vanishing once saved. Raises ``httpx.HTTPError`` when the ATS can't be
    reached."""
    try:
        _url, payload = _form_payload(job, client)
    except _Unsupported as e:
        return WrittenQuestions(supported=False, reason=str(e))
    details_only = info.model_copy(update={"custom_answers": []})
    _steps, needs_you = greenhouse.build_steps(payload, details_only, {})
    return WrittenQuestions(supported=True, questions=[q for q in needs_you if q.field_id])
