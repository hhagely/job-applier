"""Drafted answers to a job's written application questions.

The person picks a question ("Why do you want to work here?", "Tell us about a
system you scaled") and the AI drafts an answer from their resume and the job
description, held to the same no-fabrication rule as the tailored draft. The
resume used is the job's tailored resume when one exists (it already leads with
what this job cares about), else the profile's active resume. The answer is saved
for the job (``job_answers``), shown to the person to review and edit, and typed
into the form when it's filled; the person reads the page and submits it.
"""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel

from job_applier import drafts, job_answers, profiles, services
from job_applier.ai import bans, providers, scoring
from job_applier.ai.templates import render_job_prompt
from job_applier.config import settings
from job_applier.models.db import JobAnswer, JobPosting, Session

_SHORT_RULE = "one line: a word, a number, or one short sentence."
_LONG_RULE = (
    "a short paragraph of about 80 to 150 words, unless the question asks for a "
    "different length (then follow it)."
)


class AnsweringError(Exception):
    """The provider output couldn't be turned into an answer."""


class AnswerEnvelope(BaseModel):
    answer: str = ""
    note: Optional[str] = None


def resume_for(session: Session, job_id: int) -> str:
    """The resume text to answer from: the job's tailored resume markdown when
    it has one, else the active resume's extracted text. Raises
    ``scoring.NoActiveResume`` when there's neither."""
    profile_id = profiles.ensure_profile_id(session)
    tailored = drafts.read_markdown(job_id, "resume", profile_id=profile_id)
    if tailored and tailored.strip():
        return tailored
    resume = services.active_resume(session)
    if resume is None or not (resume.extracted_text or "").strip():
        raise scoring.NoActiveResume("no resume to answer from: upload one first")
    return resume.extracted_text


def build_answer_prompt(resume_text: str, job: JobPosting, question: str, *, multiline: bool) -> str:
    return render_job_prompt(
        "answer.md",
        resume_text,
        job,
        untrusted={"QUESTION": question},
        extra={"LENGTH_RULE": _LONG_RULE if multiline else _SHORT_RULE},
    )


# A web address left as text after the link markup is flattened. The prompt asks
# for none; one that appears anyway came from somewhere (an injected job
# description) and has no place in an answer typed onto an employer's form.
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)


def _clean(text: Optional[str]) -> str:
    """Plain, ban-free text with no links or web addresses: the answer goes on a
    real employer's form."""
    cleaned = bans.strip_exfil_vectors(bans.sanitize((text or "").strip()))
    cleaned = _URL_RE.sub("", cleaned)
    leftover = bans.find_banned(cleaned)
    if leftover:
        raise AnsweringError(f"banned characters could not be sanitized: {leftover}")
    return cleaned.strip()


def draft_answer(
    session: Session,
    provider: str,
    job: JobPosting,
    question: str,
    *,
    multiline: bool = True,
    model: Optional[str] = None,
) -> JobAnswer:
    """Draft an answer to ``question`` for ``job`` and save it as the job's
    answer (replacing an earlier one). Raises ``job_answers.AnswerError`` for an
    unusable question, ``scoring.NoActiveResume`` with no resume, and
    ``AnsweringError`` / ``providers.ProviderError`` when the AI call fails."""
    question = job_answers.clean_question(question)
    resume_text = resume_for(session, job.id)
    envelope = providers.run_json_or(
        provider,
        build_answer_prompt(resume_text, job, question, multiline=multiline),
        AnswerEnvelope,
        error_cls=AnsweringError,
        label="answer",
        model=model,
        timeout=settings.ai_draft_timeout,
        nudge='IMPORTANT: return ONLY the JSON object with "answer" and "note".',
    )
    answer = _clean(envelope.answer)[: job_answers.ANSWER_MAX_CHARS]
    note = _clean(envelope.note) or None
    if not answer and not note:
        raise AnsweringError("the AI returned an empty answer")
    return job_answers.upsert(session, job.id, question, answer, note=note)
