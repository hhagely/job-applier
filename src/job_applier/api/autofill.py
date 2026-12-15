"""Application autofill endpoints (``autofill``).

``GET /api/jobs/{id}/fill-plan`` is called by the desktop shell's main process,
which types the plan into the employer's apply page. The plan carries absolute
paths to the job's draft PDFs, so it's for the main process only: no web page
ever receives it.
"""

from __future__ import annotations

import logging

import httpx
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from job_applier import autofill, job_answers, profiles
from job_applier.api.application_info import active_application_info
from job_applier.api.deps import require_job
from job_applier.models.db import JobPosting, SearchProfile, get_session

log = logging.getLogger(__name__)

router = APIRouter(tags=["autofill"])


@router.get("/api/jobs/{job_id}/fill-plan", response_model=autofill.FillPlan)
def get_fill_plan(
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
    profile_id: Optional[int] = Query(None, gt=0),
) -> autofill.FillPlan:
    """One job's fill plan: the details and drafts of ``profile_id``, the profile
    a batch started under (so switching profiles mid-batch can't put another
    person's details on a form), else the active profile. 404 for an unknown
    profile; 502 when the ATS can't be reached (the caller may retry); a closed
    posting or unsupported site is a 200 with ``supported: false``."""
    if profile_id is not None:
        if session.get(SearchProfile, profile_id) is None:
            raise HTTPException(404, "That profile no longer exists.")
        session.info["profile_id"] = profile_id
    else:
        profile_id = profiles.ensure_profile_id(session)
    info = active_application_info(session)
    saved_answers = job_answers.by_key(session, job.id)
    # Reads only from here on; the network call holds no write lock.
    session.close()
    try:
        return autofill.build_fill_plan(
            job, info, profile_id=profile_id, job_answers=saved_answers
        )
    except httpx.HTTPError as e:
        log.warning("fill plan for job %s: ATS unreachable: %s", job.id, e)
        raise HTTPException(502, "Couldn't reach the job site to read its form. Try again.") from e
