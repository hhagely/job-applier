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

from job_applier import applicant, job_answers, profiles
from job_applier.api.schemas import (
    SAVED_ANSWER_MAX_CHARS,
    SAVED_ANSWERS_MAX,
    SAVED_QUESTION_MAX_CHARS,
    ApplicationInfo,
    CustomAnswer,
)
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


def set_saved_for_later(session: Session, question: str, answer: str, saved: bool) -> None:
    """Add ``question``/``answer`` to the profile's saved question-and-answer list
    (replacing the answer of a question worded the same way), or take it out, and
    commit. Raises ``job_answers.AnswerError`` for a blank or too-long question,
    an answer that's blank or too long for the list, a full list, or no profile."""
    question = job_answers.clean_question(question)
    key = job_answers.question_key(question)
    info = active_application_info(session)
    rows = [row for row in info.custom_answers if job_answers.question_key(row.question) != key]
    if saved:
        answer = answer.strip()
        if len(question) > SAVED_QUESTION_MAX_CHARS:
            raise job_answers.AnswerError(
                f"Questions over {SAVED_QUESTION_MAX_CHARS} characters can't be saved for later forms."
            )
        if len(answer) > SAVED_ANSWER_MAX_CHARS:
            raise job_answers.AnswerError(
                f"Answers over {SAVED_ANSWER_MAX_CHARS} characters can't be saved for later forms."
            )
        if not answer:
            raise job_answers.AnswerError("Write an answer before saving it for later forms.")
        if len(rows) >= SAVED_ANSWERS_MAX:
            raise job_answers.AnswerError(
                "Your saved answers list is full. Remove one in Application details first."
            )
        rows.append(CustomAnswer(question=question, answer=answer))
    elif len(rows) == len(info.custom_answers):
        return  # wasn't saved; nothing to change
    p = profiles.active_profile(session)
    if p is None:
        raise job_answers.AnswerError("Create a profile first.")
    p.application_info = info.model_copy(update={"custom_answers": rows}).model_dump()
    session.add(p)
    session.commit()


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
