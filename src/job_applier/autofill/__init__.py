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

from job_applier import drafts
from job_applier.autofill import greenhouse
from job_applier.autofill.plan import FillPlan, FillStep, FormUnavailable, NeedsYou

if TYPE_CHECKING:
    from job_applier.api.schemas import ApplicationInfo
    from job_applier.models.db import JobPosting

__all__ = ["FillPlan", "FillStep", "FormUnavailable", "NeedsYou", "build_fill_plan"]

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


def build_fill_plan(
    job: JobPosting,
    info: ApplicationInfo,
    *,
    profile_id: int,
    client: Optional[httpx.Client] = None,
) -> FillPlan:
    """The fill plan for one job. Raises ``httpx.HTTPError`` when the ATS can't be
    reached (worth a retry); a closed posting or an unsupported site comes back as
    ``supported: False`` with the reason."""
    pdfs = draft_pdfs(job.id, profile_id)
    base = {"job_id": job.id, "has_draft": bool(pdfs)}
    if job.source != "greenhouse":
        site = _SOURCE_NAMES.get(job.source, "this site")
        return FillPlan(
            **base,
            supported=False,
            reason=f"Filling in applications on {site} isn't supported yet.",
            apply_url=job.url,
        )
    try:
        url = greenhouse.apply_url(job.source_id)
    except ValueError:
        return FillPlan(
            **base, supported=False, reason="This posting's Greenhouse id is unreadable.", apply_url=job.url
        )
    try:
        payload = greenhouse.fetch_questions(job.source_id, client=client)
    except FormUnavailable as e:
        return FillPlan(**base, supported=False, reason=str(e), apply_url=job.url)
    steps, needs_you = greenhouse.build_steps(payload, info, pdfs)
    return FillPlan(**base, supported=True, apply_url=url, steps=steps, needs_you=needs_you)
