"""Scoring orchestration: render the shared rubric prompt, run it through the
selected provider, validate/parse the JSON, and persist via the shared score
service. Same rubric text as the ``/match-pending`` slash command (single source
of truth in ``prompts/score.md``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, NoReturn, Optional

from pydantic import BaseModel, Field

from job_applier import profiles, services
from job_applier.ai import prompt_safety, providers
from job_applier.ai.templates import fill, load_template, render_job_prompt
from job_applier.config import settings
from job_applier.contracts import html_to_text
from job_applier.countries import COUNTRY_BY_CODE, US_MARKET, Market
from job_applier.models.db import ApplicationStatus, JobPosting, Session, engine

# Below this score a job is auto-archived after scoring (60 itself survives).
ARCHIVE_BELOW = 60

# Batch scoring: pack several jobs into one CLI call so the resume + rubric prefix
# (the bulk of each call, and identical across jobs) is sent once instead of once
# per job. Sizing is adaptive — short JDs pack many per call, long JDs pack fewer,
# so full descriptions are never truncated and one call's output can't balloon.
BATCH_MAX_JOBS = 8
# Total JD characters allowed in one batch. A single JD larger than this lands in a
# batch of one (i.e. the single-job path), losing no content.
BATCH_JD_CHAR_BUDGET = 24_000

class NoActiveResume(Exception):
    """No active resume to score against."""


class ScoringAborted(Exception):
    """The provider failed identically on every attempt, so the run stopped early
    rather than reproducing one error per job. Carries a message naming the likely
    cause and where to fix it — this is what the user reads in the task UI."""


class ScoringError(Exception):
    """The provider output couldn't be parsed/validated into a score."""


def _state_rule_clause(home_state: Optional[str]) -> str:
    """The home-state allow-list hard rule for the score prompts, filled into the
    ``{{STATE_RULE}}`` placeholder. Empty when no home state is configured, so the
    rule simply doesn't appear (matching the ingest filter, which skips it too)."""
    if not home_state:
        return ""
    return (
        f"- The posting names a US-state allow-list that omits {home_state}: "
        f'score `0`, reasoning\n  `"state allow-list excludes {home_state}"`.'
    )


def _or_join(items: Iterable[str]) -> str:
    items = list(items)
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


# Countries whose name reads with "the" mid-sentence ("roles in the United Kingdom").
_NAMED_WITH_THE = frozenset({"US", "GB", "NL", "PH", "CZ", "AE"})


def _where_rule_clause(markets: tuple[Market, ...] = (US_MARKET,)) -> str:
    """The remote and country hard rules for the score prompts, filled into the
    ``{{WHERE_RULE}}`` placeholder, from the profile's searched countries
    (``FilterConfig.markets``), so scoring and the filter agree on where a role
    can be. A US-only profile gets the plain remote-only, US-only rules."""
    lines = [
        "- The job is not fully remote: it requires in-office presence on any schedule\n"
        '  (on-site, hybrid, "N days a week in the office"). Score `0`, reasoning explains.\n'
        "  Optional office access, or occasional travel (an offsite, a week a quarter), is\n"
        "  still remote."
    ]
    hybrid = [m for m in markets if m.hybrid_cities]
    if hybrid:
        places = "; ".join(
            f"{_or_join(m.hybrid_cities)} ({COUNTRY_BY_CODE[m.country].name})" for m in hybrid
        )
        lines.append(
            f"  Exception: hybrid or on-site work based in {places} is acceptable;\n"
            "  don't lower the score for that office presence."
        )
    if len(markets) == 1:
        lines.append(
            "- The job must be done from outside the United States (e.g. based in or hiring\n"
            "  only in another country): score `0`, reasoning explains."
        )
    else:
        names = ", ".join(COUNTRY_BY_CODE[m.country].name for m in markets)
        lines.append(
            f"- The job can't be done from any country the candidate is searching ({names}),\n"
            "  e.g. it's based in or hiring only elsewhere: score `0`, reasoning explains.\n"
            "  The candidate will relocate to any of those countries, so where the resume\n"
            "  says they live today never counts against a role in one of them. A role that's\n"
            '  remote within a time zone or region covering one of them (e.g. "European time\n'
            '  zones" for the United Kingdom) can be done from there.'
        )
    for m in markets:
        if m.needs_sponsorship:
            name = COUNTRY_BY_CODE[m.country].name
            if m.country in _NAMED_WITH_THE:
                name = f"the {name}"
            lines.append(
                f"- The candidate needs visa sponsorship for roles in {name}. Score `0` only\n"
                "  when a role there explicitly says it can't sponsor or requires an existing\n"
                "  right to work; reasoning quotes it. A posting that doesn't mention\n"
                "  sponsorship is not a refusal: don't lower the score for that silence. One\n"
                "  that offers sponsorship or relocation counts in `hard_requirements`' favor."
            )
    return "\n".join(lines)


def build_score_prompt(
    resume_text: str,
    job: JobPosting,
    *,
    home_state: Optional[str] = None,
    markets: tuple[Market, ...] = (US_MARKET,),
) -> str:
    """Render the score prompt for one job (shared single-job render)."""
    return render_job_prompt(
        "score.md",
        resume_text,
        job,
        state_rule=_state_rule_clause(home_state),
        where_rule=_where_rule_clause(markets),
    )


def _job_block(job: JobPosting, nonce: str) -> str:
    """One delimited, id-tagged job block for the batch prompt. The full JD is fenced
    (with the shared per-call nonce and its markers scrubbed from the JD text) so a
    long/messy or hostile description can't bleed into the next job or be read as
    instructions."""
    company = prompt_safety.clean_field(job.company.name if job.company else "", nonce)
    title = prompt_safety.clean_field(job.title or "", nonce)
    location = prompt_safety.clean_field(job.location or "", nonce)
    description = prompt_safety.clean_untrusted(html_to_text(job.description or ""), nonce)
    return (
        f"=== JOB id={job.id} nonce={nonce} ===\n"
        f"Title: {title}\n"
        f"Company: {company or 'Unknown'}\n"
        f"Location: {location or 'Not specified'}\n"
        "Description:\n"
        "<<<\n"
        f"{description}\n"
        ">>>\n"
        f"=== END JOB id={job.id} nonce={nonce} ==="
    )


def build_batch_score_prompt(
    resume_text: str,
    jobs: list[JobPosting],
    *,
    home_state: Optional[str] = None,
    markets: tuple[Market, ...] = (US_MARKET,),
) -> str:
    """Render the batch score prompt for several jobs (resume + rubric sent once).

    All job blocks share one per-call nonce; the guard text tells the model the block
    ends only at the END line carrying it, so no job's description can forge a close."""
    nonce = prompt_safety.new_nonce()
    jobs_block = "\n\n".join(_job_block(j, nonce) for j in jobs)
    return fill(
        load_template("score_batch.md"),
        {
            "RESUME_TEXT": resume_text.strip(),
            "NONCE": nonce,
            "STATE_RULE": _state_rule_clause(home_state),
            "WHERE_RULE": _where_rule_clause(markets),
            "JOBS_BLOCK": jobs_block,
        },
    )


def chunk_jobs(jobs: list[JobPosting]) -> list[list[JobPosting]]:
    """Greedily pack jobs into batches bounded by BATCH_MAX_JOBS and a JD-character
    budget. Short descriptions pack up to the count cap; long ones split earlier so
    each call stays bounded. A single over-budget JD gets its own batch of one."""
    batches: list[list[JobPosting]] = []
    current: list[JobPosting] = []
    current_chars = 0
    for job in jobs:
        jd_chars = len(job.description or "")
        would_overflow = current and (
            len(current) >= BATCH_MAX_JOBS
            or current_chars + jd_chars > BATCH_JD_CHAR_BUDGET
        )
        if would_overflow:
            batches.append(current)
            current, current_chars = [], 0
        current.append(job)
        current_chars += jd_chars
    if current:
        batches.append(current)
    return batches


# ---- payload validation ---------------------------------------------------


class ScoredPayload(BaseModel):
    score: int = Field(ge=0, le=100)
    rubric: dict = {}
    reasoning: str = ""


class BatchJobScore(BaseModel):
    """One job's result inside a batch. ``score`` is optional/loosely typed so a
    single malformed entry doesn't fail validation of the whole batch — the caller
    accepts only entries with an in-range score and re-queues the rest single-job."""

    id: int
    score: Optional[int] = None
    rubric: dict = {}
    reasoning: str = ""
    error: Optional[str] = None


class BatchScoredPayload(BaseModel):
    results: list[BatchJobScore] = []


_BUCKETS = (
    "skills_overlap",
    "experience_match",
    "role_fit",
    "domain_fit",
    "hard_requirements",
)


def _reconcile_score(payload: ScoredPayload) -> int:
    """If the rubric buckets are all present with numeric points, trust their sum
    over a mismatched top-level score (models sometimes fumble the addition)."""
    try:
        points = [int(payload.rubric[b]["points"]) for b in _BUCKETS]
    except (KeyError, TypeError, ValueError):
        return payload.score
    bucket_sum = sum(points)
    if abs(bucket_sum - payload.score) > 5:
        return max(0, min(100, bucket_sum))
    return payload.score


# ---- scoring --------------------------------------------------------------


@dataclass
class ScoreResult:
    job_id: int
    score: int
    reasoning: str


@dataclass
class JobScoreOutcome:
    job_id: int
    title: str
    score: Optional[int]
    error: Optional[str]


def _is_untriaged(job: JobPosting) -> bool:
    """True when the user hasn't explicitly triaged this job, so auto-archiving a
    low score won't clobber a manually-set status (``applied``, ``interviewing``,
    ...). A missing application row or the default ``new`` status both count as
    untriaged; anything else means the user has acted on the job and we leave it be.
    """
    app = job.application
    return app is None or app.status == ApplicationStatus.new


def _archive_low_scorers(session: Session, job_ids: list[int]) -> None:
    """Archive the run's low scorers that are *still* untriaged.

    A run can last many minutes, and the user can triage a job (interested,
    applied, ...) while it's going. Each job was untriaged when it was scored,
    but that's stale by now, so re-read every status from the DB right before
    writing: a status the user set by hand is never overwritten.
    """
    if not job_ids:
        return
    # Drop cached Application rows so the check below sees the user's writes.
    session.expire_all()
    still_untriaged = [
        job_id
        for job_id in job_ids
        if (job := session.get(JobPosting, job_id)) is not None and _is_untriaged(job)
    ]
    if still_untriaged:
        services.bulk_set_status(session, still_untriaged, ApplicationStatus.archived)


def _run_and_parse(provider: str, prompt: str, model: Optional[str]) -> ScoredPayload:
    """Run the provider and parse strict JSON into a ScoredPayload."""
    return providers.run_json_or(
        provider, prompt, ScoredPayload, error_cls=ScoringError, label="score", model=model
    )


def _persist_score(
    session: Session,
    provider: str,
    job_id: int,
    payload: ScoredPayload,
    *,
    score_kind: str = "baseline",
) -> int:
    """Reconcile + upsert one scored payload. Shared by the single-job and batch paths."""
    final_score = _reconcile_score(payload)
    services.upsert_score(
        session,
        job_id,
        score=final_score,
        rubric=payload.rubric,
        reasoning=payload.reasoning,
        scored_by=f"{provider}-cli",
        score_kind=score_kind,
    )
    return final_score


def score_one(
    session: Session,
    provider: str,
    resume_text: str,
    job: JobPosting,
    *,
    model: Optional[str] = None,
    score_kind: str = "baseline",
) -> ScoreResult:
    """Score ``resume_text`` against a job and persist via the shared upsert service.

    ``score_kind="tailored"`` scores a per-job tailored resume markdown (the drafting
    flow); the same rubric template powers both so baseline/tailored can't drift.
    """
    cfg = profiles.active_config(session)
    prompt = build_score_prompt(
        resume_text, job, home_state=cfg.home_state, markets=cfg.markets
    )
    payload = _run_and_parse(provider, prompt, model)
    final_score = _persist_score(session, provider, job.id, payload, score_kind=score_kind)
    return ScoreResult(job.id, final_score, payload.reasoning)


def _score_batch_call(
    provider: str,
    resume_text: str,
    jobs: list[JobPosting],
    model: Optional[str],
    home_state: Optional[str] = None,
    markets: tuple[Market, ...] = (US_MARKET,),
) -> dict[int, ScoredPayload]:
    """One batch invocation. Returns ``{job_id: payload}`` for the jobs the model
    scored cleanly (id echoed, no ``error``, score in range). Jobs the model dropped
    or botched are simply absent, so the caller re-queues them single-job. Raises the
    underlying ``ProviderError`` / ``ScoringError`` on a total failure (provider error
    or unparseable JSON after retry) so the caller can fall the *whole* batch back."""
    prompt = build_batch_score_prompt(
        resume_text, jobs, home_state=home_state, markets=markets
    )
    payload = providers.run_json_or(
        provider,
        prompt,
        BatchScoredPayload,
        error_cls=ScoringError,
        label="batch",
        model=model,
        timeout=settings.ai_score_batch_timeout,
        nudge=(
            "IMPORTANT: return ONLY the JSON object with a `results` array, one "
            "entry per job id, each with its `id` and `score`."
        ),
    )

    wanted = {j.id for j in jobs}
    out: dict[int, ScoredPayload] = {}
    for r in payload.results:
        if r.id not in wanted or r.error is not None or r.score is None:
            continue
        if not 0 <= r.score <= 100:
            continue
        out[r.id] = ScoredPayload(score=r.score, rubric=r.rubric, reasoning=r.reasoning)
    return out


# Consecutive provider-level failures (with nothing yet scored) that trip the
# circuit breaker. Above one so a single flaky invocation doesn't abort a run.
ABORT_AFTER_PROVIDER_ERRORS = 3


def _abort_on_usage_limit(
    session: Session,
    low_scorers: list[int],
    provider: str,
    model: Optional[str],
    exc: providers.ProviderUsageLimit,
) -> NoReturn:
    """Stop a run that has hit the provider's usage limit, banking its work first.

    The auto-archive of low scorers normally runs after the loop, so aborting
    without it would score a job below the threshold and then leave it sitting in
    the queue. Individual scores need no such care — ``upsert_score`` commits per
    job, so everything already scored is durable.
    """
    _archive_low_scorers(session, low_scorers)
    raise ScoringAborted(_provider_failure_hint(provider, model, exc)) from exc


def _provider_failure_hint(
    provider: str, model: Optional[str], exc: Exception
) -> str:
    """The message the user actually reads when a run dies. It has to name the
    setting that caused it and where to change it: the failure surfaces on the
    dashboard while the control lives on /settings, and the CLI's own stderr says
    nothing about either."""
    if isinstance(exc, providers.ProviderUsageLimit):
        # Nothing here is misconfigured, so the model/Settings advice below would
        # send the user to change a setting that was never the problem. The repair
        # is waiting, and the reassurance matters as much as the cause: this run
        # stopped partway through a queue, and the user needs to know the scores it
        # did finish are banked.
        #
        # The reset time leads, in our own words, rather than being left inside the
        # CLI's parenthetical: it's the one thing the user acts on, and in the epoch
        # form the raw text is a bare unix timestamp they can't read. The raw
        # message still trails for diagnostics.
        when = (
            f" Resets at {exc.resets_at}."
            if exc.resets_at
            else " The CLI didn't say when it resets."
        )
        return (
            f"Scoring stopped: {provider} has hit its usage limit.{when} Scores "
            f"already saved are kept — run Score pending again after that and it "
            f"will pick up where this left off. ({exc})"
        )
    if model:
        return (
            f"Scoring stopped: {provider} rejected the configured scoring model "
            f"'{model}' on every attempt ({exc}). Change it in Settings > AI "
            f"provider, or set it to Default."
        )
    return (
        f"Scoring stopped: {provider} failed on every attempt ({exc}). Check that "
        f"the CLI still runs and is logged in, in Settings > AI provider."
    )


def score_pending(
    session: Session,
    *,
    provider: str,
    model: Optional[str] = None,
    job_ids: Optional[list[int]] = None,
    include_stale: bool = True,
    limit: int = services.SCORE_RUN_LIMIT,
    progress_cb: Optional[Callable[[JobScoreOutcome], None]] = None,
) -> list[JobScoreOutcome]:
    """Score a batch of jobs, then auto-archive any *untriaged* job that scored `< 60`.

    Only jobs the user hasn't acted on (no application row, or still ``new``) are
    auto-archived — a job manually marked ``applied``/``interviewing``/etc. keeps its
    status even if a re-score drops it below the threshold (see ``_is_untriaged``).

    Jobs are scored in adaptive batches — one CLI call per batch, resume + rubric
    sent once — with a per-job single-job fallback: any job the model drops or botches
    (and any whole batch whose call fails) is re-scored one at a time so batching never
    loses a job. A single job's failure is recorded as a per-job error and does not abort
    the run. When ``job_ids`` is given those exact jobs are scored; otherwise the live
    pending-match queue is used.

    Raises ``ScoringAborted`` immediately on a provider usage limit (waiting is the
    only fix, so the rest of the queue would just re-hit it), or if the provider
    fails ``ABORT_AFTER_PROVIDER_ERRORS``
    times in a row before anything scores — a misconfiguration (bad model, expired
    login) is identical for every job, so the run stops with one actionable message
    instead of burning the queue to say the same thing N times.
    """
    resume = services.active_resume(session)
    if resume is None:
        raise NoActiveResume("no active resume — upload one first")

    cfg = profiles.active_config(session)

    if job_ids is not None:
        jobs = [j for j in (session.get(JobPosting, jid) for jid in job_ids) if j]
    else:
        jobs = services.select_pending_jobs(
            session, limit=limit, include_stale=include_stale
        )

    outcomes: list[JobScoreOutcome] = []
    low_scorers: list[int] = []
    # Circuit breaker: a bad model, an expired CLI login, or a dead binary fails
    # the same way for every job, so the per-job fallback below just multiplies one
    # error by the size of the queue. Track consecutive provider-level failures
    # before anything has scored; past that, stop and raise once.
    consecutive_provider_errors = 0
    scored_any = False

    def _record(job: JobPosting, score: Optional[int], error: Optional[str]) -> None:
        if score is not None and score < ARCHIVE_BELOW and _is_untriaged(job):
            low_scorers.append(job.id)
        outcome = JobScoreOutcome(job.id, job.title, score, error)
        outcomes.append(outcome)
        if progress_cb is not None:
            progress_cb(outcome)

    for batch in chunk_jobs(jobs):
        # A batch of one has nothing to amortize; skip the array contract and score it
        # directly. For 2+ jobs, one call scores them all; gaps fall back below.
        batch_scores: dict[int, ScoredPayload] = {}
        if len(batch) > 1:
            try:
                batch_scores = _score_batch_call(
                    provider, resume.extracted_text, batch, model, cfg.home_state, cfg.markets
                )
            except providers.ProviderUsageLimit as exc:
                # The single-job fallback exists to rescue a batch the *model*
                # fumbled. A usage limit isn't that: falling back would re-hit the
                # same wall once per job in the batch.
                _abort_on_usage_limit(session, low_scorers, provider, model, exc)
            except Exception:  # noqa: BLE001 - a failed batch degrades to single-job, never lost
                batch_scores = {}

        for job in batch:
            try:
                payload = batch_scores.get(job.id)
                if payload is not None:
                    final = _persist_score(session, provider, job.id, payload)
                    _record(job, final, None)
                else:
                    result = score_one(
                        session, provider, resume.extracted_text, job, model=model
                    )
                    _record(job, result.score, None)
                scored_any = True
                consecutive_provider_errors = 0
            except providers.ProviderUsageLimit as exc:
                # The one provider failure that is *expected* to arrive mid-run:
                # you spend the window on successful work and then hit the wall.
                # The breaker below is exactly backwards for it — it disarms as
                # soon as anything succeeds, so a limit reached at job 40 of 200
                # would let all 160 remaining jobs each spend their own doomed CLI
                # spawn re-confirming it, turning a wait into a long grind that
                # ends with 160 identical errors. Stop at the first one.
                _record(job, None, str(exc))
                _abort_on_usage_limit(session, low_scorers, provider, model, exc)
            except Exception as exc:  # noqa: BLE001 - one job's failure can't kill the run
                # A failed commit (e.g. "database is locked") leaves the shared
                # Session inactive; without a rollback every later job would fail
                # with PendingRollbackError and the final archive would too.
                session.rollback()
                _record(job, None, str(exc))
                # Only provider-level errors trip the breaker, and only while the
                # run has scored nothing: one malformed JD late in a healthy run
                # is a per-job error, not a broken configuration.
                if scored_any or not isinstance(exc, providers.ProviderError):
                    consecutive_provider_errors = 0
                    continue
                consecutive_provider_errors += 1
                if consecutive_provider_errors >= ABORT_AFTER_PROVIDER_ERRORS:
                    raise ScoringAborted(
                        _provider_failure_hint(provider, model, exc)
                    ) from exc

    _archive_low_scorers(session, low_scorers)
    return outcomes


def open_session() -> Session:
    """A fresh Session on the app engine. Isolated here so the background task can
    open its own handle (no cross-thread SQLite sharing) and tests can override it."""
    return Session(engine())
