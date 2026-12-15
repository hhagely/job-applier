"""Application autofill endpoints (``autofill``).

``GET /api/jobs/{id}/fill-plan`` is called by the desktop shell's main process,
which types the plan into the employer's apply page. The plan carries absolute
paths to the job's draft PDFs, so it's for the main process only: no web page
ever receives it.
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from job_applier import autofill, profiles
from job_applier.api.application_info import read_stored
from job_applier.api.deps import require_job
from job_applier.models.db import JobPosting, get_session

log = logging.getLogger(__name__)

router = APIRouter(tags=["autofill"])


@router.get("/api/jobs/{job_id}/fill-plan", response_model=autofill.FillPlan)
def get_fill_plan(
    job: JobPosting = Depends(require_job), session: Session = Depends(get_session)
) -> autofill.FillPlan:
    """The active profile's fill plan for one job. 502 when the ATS can't be
    reached (the caller may retry); a closed posting or unsupported site is a
    200 with ``supported: false``."""
    p = profiles.load_or_create_profile(session)
    info = read_stored(p.application_info)
    profile_id = p.id
    # Reads only from here on; the network call holds no write lock.
    session.close()
    try:
        return autofill.build_fill_plan(job, info, profile_id=profile_id)
    except httpx.HTTPError as e:
        log.warning("fill plan for job %s: ATS unreachable: %s", job.id, e)
        raise HTTPException(502, "Couldn't reach the job site to read its form. Try again.") from e
