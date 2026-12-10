"""Match-score endpoints: the pending-match queue the scorers read, stale-score
counts and adoption, and writing/reading a job's score and its history."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from job_applier import services
from job_applier.api.deps import require_job
from job_applier.api.schemas import (
    PendingMatchJob,
    ScoreIn,
    ScoreOut,
)
from job_applier.api.serializers import active_resume_id as _active_resume_id
from job_applier.api.serializers import resume_filename_map as _resume_filename_map
from job_applier.api.serializers import score_out as _score_out
from job_applier.models.db import (
    JobPosting,
    MatchScoreHistory,
    get_session,
)

router = APIRouter(tags=["scores"])


@router.get("/api/pending-match", response_model=list[PendingMatchJob])
def pending_match(
    limit: int = 25,
    include_stale: bool = False,
    session: Session = Depends(get_session),
) -> list[PendingMatchJob]:
    """Jobs that passed the hard filter and need scoring.

    Always includes unscored jobs. With ``include_stale=true``, also includes
    jobs whose only score is against a non-active resume — the queue the
    background scorer reads when refreshing scores after a resume change.
    Jobs the user has acted on (archived, drafted, applied, ...) and duplicates
    are never included; see ``services.SCORABLE_FACETS``.
    """
    pending = services.select_pending_jobs(
        session, limit=limit, include_stale=include_stale
    )
    return [
        PendingMatchJob(
            id=j.id,
            title=j.title,
            company_name=j.company.name if j.company else "Unknown",
            url=j.url,
            location=j.location,
            description=j.description,
        )
        for j in pending
    ]


@router.get("/api/pending-match/count")
def pending_match_count(
    include_stale: bool = False,
    session: Session = Depends(get_session),
) -> dict:
    """What a scoring run would cover, from the same selection the run uses.

    ``count`` is every job that needs a score; ``run_size`` is how many one run
    takes (``services.SCORE_RUN_LIMIT`` at most), i.e. the total its progress
    starts from. The UI labels the "Score pending" button from this rather than
    counting jobs itself, which is how the two came to disagree.
    """
    count = services.count_pending_jobs(session, include_stale=include_stale)
    return {"count": count, "run_size": min(count, services.SCORE_RUN_LIMIT)}


@router.get("/api/scores/stale-count")
def stale_score_count(session: Session = Depends(get_session)) -> dict:
    """Count of baseline scores not against the active resume, on the active
    profile's postings (the set "Keep existing scores" adopts; "Re-score" runs
    only the ones ``/api/pending-match/count`` reports).

    Returns 0 when there's no active resume — there's nothing to be stale
    against in that case.
    """
    active_id = _active_resume_id(session)
    if active_id is None:
        return {"count": 0}
    count = len(session.exec(services.stale_scores_stmt(session, active_id)).all())
    return {"count": count}


@router.post("/api/scores/adopt")
def adopt_stale_scores(session: Session = Depends(get_session)) -> dict:
    """Keep existing baseline scores after a *minor* resume edit.

    Re-stamps stale scores onto the active resume rather than re-running them, so
    a typo fix doesn't cost an AI call per job. The "is this edit small enough?"
    judgment is the user's — the resume page asks right after an upload.
    """
    resume = services.active_resume(session)
    if resume is None:
        raise HTTPException(409, "no active resume to adopt scores onto")
    return {"count": services.adopt_scores(session, resume_id=resume.id)}


@router.post("/api/jobs/{job_id}/score", response_model=ScoreOut)
def upsert_score(job_id: int, body: ScoreIn, session: Session = Depends(get_session)) -> ScoreOut:
    try:
        score = services.upsert_score(
            session,
            job_id,
            score=body.score,
            rubric=body.rubric,
            reasoning=body.reasoning,
            scored_by=body.scored_by,
            score_kind=body.score_kind,
        )
    except services.JobNotFound:
        raise HTTPException(404, "job not found")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    active_resume = services.active_resume(session)
    resume_filename = (
        active_resume.original_filename
        if active_resume and score.resume_id is not None
        else None
    )
    return _score_out(
        score,
        resume_filename=resume_filename,
        active_resume_id=active_resume.id if active_resume else None,
    )


@router.get("/api/jobs/{job_id}/score-history", response_model=list[ScoreOut])
def list_score_history(
    job: JobPosting = Depends(require_job), session: Session = Depends(get_session)
) -> list[ScoreOut]:
    rows = session.exec(
        select(MatchScoreHistory)
        .where(MatchScoreHistory.job_id == job.id)
        .order_by(MatchScoreHistory.scored_at.desc())
    ).all()
    resume_names = _resume_filename_map(session)
    return [
        _score_out(
            r,
            resume_filename=(
                resume_names.get(r.resume_id) if r.resume_id is not None else None
            ),
        )
        for r in rows
    ]
