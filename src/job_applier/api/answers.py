"""Answers to a job's written application questions (``job_answers``).

``GET /api/jobs/{id}/questions`` lists the questions worth answering: the
typed-answer questions on the job's form (Greenhouse and Ashby today) that the application
details leave open, plus any question the person asked about by hand, each with
the answer saved for the job. ``POST .../ai/answer`` drafts one in the
background; ``PUT``/``DELETE .../answers`` save or drop the person's own text and
"Save for later forms".
"""

from __future__ import annotations

import functools
import logging
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from job_applier import autofill, job_answers
from job_applier.ai import model_choice, runs
from job_applier.ai import tasks as ai_tasks
from job_applier.api.application_info import active_application_info, set_saved_for_later
from job_applier.api.deps import require_ai_ready, require_job
from job_applier.api.schemas import (
    AnswerDraftIn,
    AnswerIn,
    ApplicationInfo,
    JobQuestionOut,
    JobQuestionsOut,
    StartTaskOut,
)
from job_applier.autofill.answers import normalize
from job_applier.models.db import JobAnswer, JobPosting, SearchProfile, get_session
from job_applier.models.scoping import session_profile_id

log = logging.getLogger(__name__)

router = APIRouter(tags=["answers"])


def _pin_profile(session: Session, profile_id: Optional[int]) -> None:
    """Read and write ``profile_id``'s rows (the Applications window's batch
    profile) instead of the active profile's. 404 for an unknown one."""
    if profile_id is None:
        return
    if session.get(SearchProfile, profile_id) is None:
        raise HTTPException(404, "That profile no longer exists.")
    session.info["profile_id"] = profile_id


def _saved_keys(info: ApplicationInfo) -> dict[str, str]:
    """``question_key -> answer`` from the profile's saved question-and-answer list."""
    return {normalize(row.question): row.answer for row in info.custom_answers}


def _question_out(
    question: str,
    saved: dict[str, str],
    row: Optional[JobAnswer],
    *,
    required: bool = False,
    on_form: bool = False,
    multiline: bool = True,
) -> JobQuestionOut:
    key = normalize(question)
    from_saved = row is None and key in saved
    return JobQuestionOut(
        question=row.question if row is not None else question,
        required=required,
        on_form=on_form,
        multiline=multiline,
        answer=row.answer if row is not None else saved.get(key),
        note=row.note if row is not None else None,
        from_saved=from_saved,
        saved_for_later=key in saved,
        updated_at=row.updated_at if row is not None else None,
    )


@router.get("/api/jobs/{job_id}/questions", response_model=JobQuestionsOut)
def get_job_questions(
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
    profile_id: Optional[int] = Query(None, gt=0),
) -> JobQuestionsOut:
    """The job's written questions with their answers. When the form can't be
    read (an unsupported site, a closed posting, the ATS unreachable) ``reason``
    says why and only the hand-asked questions are listed."""
    _pin_profile(session, profile_id)
    info = active_application_info(session)
    rows = {row.question_key: row for row in job_answers.for_job(session, job.id)}
    saved = _saved_keys(info)
    # Reads only from here on; the network call holds no write lock.
    session.close()
    try:
        form = autofill.written_questions(job, info)
    except httpx.HTTPError as e:
        log.warning("questions for job %s: ATS unreachable: %s", job.id, e)
        form = autofill.WrittenQuestions(
            supported=False, reason="Couldn't reach the job site to read its form."
        )

    out: list[JobQuestionOut] = []
    seen: set[str] = set()
    for q in form.questions:
        key = normalize(q.label)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            _question_out(
                q.label,
                saved,
                rows.get(key),
                required=q.required,
                on_form=True,
                multiline=q.multiline,
            )
        )
    for key, row in rows.items():
        if key not in seen:
            out.append(_question_out(row.question, saved, row))
    return JobQuestionsOut(form_read=form.supported, reason=form.reason, questions=out)


@router.post("/api/jobs/{job_id}/ai/answer", response_model=StartTaskOut)
def start_ai_answer(
    body: AnswerDraftIn,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> StartTaskOut:
    """Start drafting an answer to ``body.question`` in the background. 409 with
    no provider or no resume (judged for ``body.profile_id`` when given, the
    profile the answer is for), or while an answer for this job is already being
    drafted or waiting its turn."""
    _pin_profile(session, body.profile_id)
    # After pinning: the resume that counts is the answer's profile's.
    provider = require_ai_ready(session)
    try:
        question = job_answers.clean_question(body.question)
    except job_answers.AnswerError as e:
        raise HTTPException(422, str(e)) from e
    profile_id = session_profile_id(session)
    if ai_tasks.active_task(ai_tasks.ANSWER, profile_id, ref=str(job.id)) is not None:
        raise HTTPException(409, "An answer for this job is already being drafted.")
    fn = functools.partial(
        runs.run_draft_answer,
        provider=provider,
        model=model_choice.generation_model(session, provider),
        job_id=job.id,
        question=question,
        multiline=body.multiline,
    )
    task_id = ai_tasks.start_task(
        ai_tasks.ANSWER, 1, fn, ref=str(job.id), profile_id=profile_id
    )
    return StartTaskOut(task_id=task_id)


@router.put("/api/jobs/{job_id}/answers", response_model=JobQuestionOut)
def put_answer(
    body: AnswerIn,
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
) -> JobQuestionOut:
    """Save the person's answer for the job, and add it to (or take it out of)
    the saved question-and-answer list per ``save_for_later`` (None leaves the
    list alone). 422 when it's too long, or too long for that list."""
    _pin_profile(session, body.profile_id)
    try:
        # The list first: when it refuses, nothing has been written.
        if body.save_for_later is not None:
            set_saved_for_later(session, body.question, body.answer, body.save_for_later)
        row = job_answers.upsert(session, job.id, body.question, body.answer)
    except job_answers.AnswerError as e:
        raise HTTPException(422, str(e)) from e
    return _question_out(row.question, _saved_keys(active_application_info(session)), row)


@router.delete("/api/jobs/{job_id}/answers", status_code=204)
def delete_answer(
    job: JobPosting = Depends(require_job),
    session: Session = Depends(get_session),
    question: str = Query(..., min_length=1, max_length=job_answers.QUESTION_MAX_CHARS),
    profile_id: Optional[int] = Query(None, gt=0),
) -> None:
    """Drop the job's answer to ``question`` (the saved list is left alone).
    404 when there's none."""
    _pin_profile(session, profile_id)
    if not job_answers.delete(session, job.id, question):
        raise HTTPException(404, "No answer saved for that question.")
