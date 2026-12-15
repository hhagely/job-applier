"""Answers to a job's written application questions (``JobAnswer``).

One row per (profile, job, question), keyed on the question's normalized wording
so "Why us?" and "why us" are one answer. The AI drafts an answer into a row
(``ai/answering``) and the person edits or types one; a saved answer is typed into
its field when the job's form is filled (``autofill.build_fill_plan``).

"Save for later forms" copies the answer into the profile's recurring
question-and-answer list (``api.application_info.set_saved_for_later``), which
fills the same question, worded the same way, on any later form.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, select

from job_applier.autofill.answers import normalize
from job_applier.models.db import JobAnswer

# Long enough for any essay box; a form that takes more is rare and the person
# can paste the rest.
ANSWER_MAX_CHARS = 5000
QUESTION_MAX_CHARS = 1000


class AnswerError(ValueError):
    """The question or answer can't be stored as given; ``str(e)`` says why."""


def question_key(question: str) -> str:
    """The key two wordings of one question share."""
    return normalize(question)


def clean_question(question: str) -> str:
    """The question as typed, trimmed. Raises ``AnswerError`` when it's blank or
    too long, or has no words."""
    text = " ".join(question.split())
    if not text or not question_key(text):
        raise AnswerError("Type the question first.")
    if len(text) > QUESTION_MAX_CHARS:
        raise AnswerError(f"That question is over {QUESTION_MAX_CHARS} characters.")
    return text


def for_job(session: Session, job_id: int) -> list[JobAnswer]:
    """The session's profile's answers for ``job_id``, oldest first."""
    return list(
        session.exec(
            select(JobAnswer).where(JobAnswer.job_id == job_id).order_by(JobAnswer.id)  # type: ignore[arg-type]
        ).all()
    )


def by_key(session: Session, job_id: int) -> dict[str, str]:
    """``question_key -> answer`` for the job's non-empty answers, as the fill
    plan takes them."""
    return {a.question_key: a.answer for a in for_job(session, job_id) if a.answer.strip()}


def get(session: Session, job_id: int, question: str) -> Optional[JobAnswer]:
    key = question_key(question)
    return session.exec(
        select(JobAnswer).where(JobAnswer.job_id == job_id, JobAnswer.question_key == key)
    ).first()


def upsert(
    session: Session, job_id: int, question: str, answer: str, *, note: Optional[str] = None
) -> JobAnswer:
    """Save ``answer`` as the job's answer to ``question`` (replacing an earlier
    one) and commit. ``note`` is the AI's "check this" remark, cleared when the
    person saves their own text. Raises ``AnswerError`` for a blank question, a
    question over ``QUESTION_MAX_CHARS``, or an answer over ``ANSWER_MAX_CHARS``."""
    question = clean_question(question)
    answer = answer.strip()
    if len(answer) > ANSWER_MAX_CHARS:
        raise AnswerError(f"That answer is over {ANSWER_MAX_CHARS} characters.")
    row = get(session, job_id, question)
    if row is None:
        row = JobAnswer(
            job_id=job_id, question=question, question_key=question_key(question), answer=answer
        )
    row.answer = answer
    row.note = note
    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def delete(session: Session, job_id: int, question: str) -> bool:
    """Delete the job's answer to ``question`` and commit; False when there was none."""
    row = get(session, job_id, question)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True
