"""Application-details endpoints: the active profile's routine form answers
(``applicant``), edited on the Application details tab of ``/search``.

Separate from ``api/profile.py`` on purpose: saving these never re-matches the
profile, and no AI flow reads or proposes them.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from sqlmodel import Session

from job_applier import applicant, profiles
from job_applier.api.schemas import ApplicationInfo
from job_applier.models.db import get_session

log = logging.getLogger(__name__)

router = APIRouter(tags=["application-info"])


def read_stored(stored: object) -> ApplicationInfo:
    """The stored details as the API shape, dropping any field that no longer
    validates (a hand-edited DB or a backup from an older rule) rather than
    failing the whole read: the person sees the rest and can re-enter it."""
    data = dict(stored) if isinstance(stored, dict) else {}
    for _ in range(len(data) + 1):
        try:
            return ApplicationInfo.model_validate(data)
        except ValidationError as e:
            bad = {err["loc"][0] for err in e.errors() if err["loc"]}
            log.warning("dropping invalid stored application details: %s", sorted(map(str, bad)))
            if not bad & data.keys():
                break
            for key in bad:
                data.pop(key, None)
    return ApplicationInfo()


def active_application_info(session: Session) -> ApplicationInfo:
    """The session's profile's details (``profiles.active_profile``, so a session
    pinned to a profile reads that one); empty when no profile exists yet."""
    p = profiles.active_profile(session)
    return read_stored(p.application_info if p is not None else {})


@router.get("/api/application-info", response_model=ApplicationInfo)
def get_application_info(session: Session = Depends(get_session)) -> ApplicationInfo:
    return active_application_info(session)


@router.put("/api/application-info", response_model=ApplicationInfo)
def put_application_info(
    body: ApplicationInfo, session: Session = Depends(get_session)
) -> ApplicationInfo:
    """Replace the active profile's details with ``body`` (422 on an invalid
    email, phone or URL)."""
    p = profiles.load_or_create_profile(session)
    p.application_info = body.model_dump()
    session.add(p)
    session.commit()
    return body


@router.get("/api/application-info/from-resume", response_model=ApplicationInfo)
def application_info_from_resume(session: Session = Depends(get_session)) -> ApplicationInfo:
    """Details found in the active resume's text, as suggestions: nothing is
    saved. 404 when the profile has no resume."""
    r = profiles.active_resume(session)
    if r is None:
        raise HTTPException(404, "no resume to read: upload one first")
    return read_stored(applicant.from_resume_text(r.extracted_text or ""))
