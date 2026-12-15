"""Worker bodies for the background AI tasks (score-pending, generate-draft,
draft-batch, suggest-roles, answer).

Each runs on the task executor's thread with its own DB session from
``scoring.open_session()`` and reports progress through its ``TaskState``. The
API layer ([../api/ai.py], [../api/drafts.py]) validates the request, resolves the
model, and hands one of these to ``tasks.start_task``.
"""

from __future__ import annotations

from job_applier.ai import answering, drafting, scoring, suggest
from job_applier.ai.tasks import TaskState
from job_applier.models.db import JobPosting


def run_score_pending(
    state: TaskState, *, provider: str, model: str | None, job_ids: list[int]
) -> None:
    """Worker body: score the resolved job ids on the task's own DB session,
    updating the progress state after each job."""

    def _cb(outcome: scoring.JobScoreOutcome) -> None:
        state.done += 1
        label = f"{outcome.score}/100" if outcome.score is not None else "ERROR"
        state.results.append(f"{outcome.job_id}  {label}  {outcome.title}")
        if outcome.error:
            state.errors.append(f"{outcome.job_id}: {outcome.error}")
        state.publish()

    with scoring.open_session() as session:
        scoring.score_pending(
            session, provider=provider, model=model, job_ids=job_ids, progress_cb=_cb
        )


# Stage -> progress count for the draft task (drafting/rendering/scoring/done).
_DRAFT_STAGES = {"drafting": 1, "rendering": 2, "scoring": 3, "done": 3}
DRAFT_TASK_STEPS = 3


def run_generate_draft_task(
    state: TaskState,
    *,
    provider: str,
    model: str | None,
    job_id: int,
    print_base: str | None = None,
) -> None:
    """Worker body for a tailored-draft run on the task's own DB session.
    ``print_base`` is the backend's own base URL, so the PDFs print through the
    loopback print-HTML endpoint (see ``drafting.generate_draft``)."""

    def _cb(stage: str) -> None:
        state.done = _DRAFT_STAGES.get(stage, state.done)
        state.results.append(stage)
        state.publish()

    with scoring.open_session() as session:
        job = session.get(JobPosting, job_id)
        if job is None:
            raise ValueError(f"job {job_id} not found")
        drafting.generate_draft(
            session, provider, job, model=model, progress_cb=_cb, print_base=print_base
        )


def run_draft_batch(
    state: TaskState,
    *,
    provider: str,
    model: str | None,
    job_ids: list[int],
    print_base: str | None = None,
) -> None:
    """Worker body: draft each job in turn on the task's own DB session, advancing
    progress one step per job. One job's failure is recorded and the batch keeps
    going, matching how score-pending tolerates a bad job."""
    with scoring.open_session() as session:
        for job_id in job_ids:
            job = session.get(JobPosting, job_id)
            title = job.title if job is not None else f"job {job_id}"
            try:
                if job is None:
                    raise ValueError("job not found")
                drafting.generate_draft(
                    session, provider, job, model=model, print_base=print_base
                )
                state.results.append(f"{job_id}  drafted  {title}")
            except Exception as exc:  # noqa: BLE001 - one bad job shouldn't kill the batch
                # A failed commit leaves the shared Session inactive; roll back so
                # the next job doesn't fail with PendingRollbackError.
                session.rollback()
                state.errors.append(f"{job_id}: {exc}")
                state.results.append(f"{job_id}  ERROR  {title}")
            finally:
                state.done += 1
                state.publish()




def run_draft_answer(
    state: TaskState,
    *,
    provider: str,
    model: str | None,
    job_id: int,
    question: str,
    multiline: bool,
) -> None:
    """Worker body: draft an answer to one application question for one job and
    save it. The question is published in ``results`` as the run starts, so a
    page that reloads mid-run can tell which question is being drafted; the page
    reloads the job's answers when the task settles."""
    state.results.append(question)
    state.publish()
    with scoring.open_session() as session:
        job = session.get(JobPosting, job_id)
        if job is None:
            raise ValueError(f"job {job_id} not found")
        answering.draft_answer(
            session, provider, job, question, multiline=multiline, model=model
        )
    state.done = 1
    state.publish()


def run_suggest_roles(state: TaskState, *, provider: str, model: str | None) -> None:
    """Worker body: analyze the pinned profile's resume and save the result as its
    ``recommendations_draft``. Nothing comes back through the task but done or an
    error: the page reloads the profile when the task settles and finds the draft
    there."""
    with scoring.open_session() as session:
        suggest.suggest_roles(session, provider, model=model)
    state.done = 1
    state.publish()
