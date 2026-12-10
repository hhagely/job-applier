"""AI router: provider substrate (detect installed CLIs, persist the selection,
round-trip a trivial prompt) plus the background AI task endpoints — score-pending,
generate-draft, draft-batch, and suggest-roles — that run the flows in
``job_applier.ai`` and are polled via ``GET /api/ai/tasks/{id}``.

The non-AI app works fully with zero providers detected: the provider-gated
endpoints return 409 rather than erroring, and everything else degrades gracefully.
"""

from __future__ import annotations

import asyncio
import functools
import json
from typing import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session
from starlette.responses import StreamingResponse

from job_applier import services
from job_applier.ai import model_choice, providers, runs, tasks
from job_applier.api.deps import require_ai_ready
from job_applier.api.schemas import (
    AiTestIn,
    AiTestOut,
    DraftBatchIn,
    ModelOptionOut,
    ProviderOut,
    ProvidersOut,
    ScorePendingIn,
    SelectProviderIn,
    StartTaskOut,
    TaskOut,
)
from job_applier.contracts import (
    AI_PROVIDER_KEY,
    AI_SCORING_MODEL_KEY,
    ai_model_key,
)
from job_applier.models.db import JobPosting, get_session, get_setting, set_setting
from job_applier.models.scoping import session_profile_id

# The AppSetting key names live in ``job_applier.contracts`` (dependency-free) so
# api/deps.py and api/drafts.py read the same constants instead of re-typing the
# literals; importing them above keeps this module's call sites unchanged.

router = APIRouter(prefix="/api/ai", tags=["ai"])

# Fixed, side-effect-free prompt for the "Test" round-trip.
_TEST_PROMPT = "Respond with exactly the word: pong"

# The save-time scoring-model probe blocks a form submit, so it gets a tighter
# budget than the user-initiated Test round-trip (60s).
_SCORING_PROBE_TIMEOUT = 45.0


def _validate_scoring_model(provider: str, model: str) -> None:
    """Reject a scoring model the CLI can't use, as a 422 carrying the CLI's own
    reason.

    Without this the value saves cleanly and only fails at the next bulk score —
    on a different page, once per job, with nothing tying the CLI's "unknown
    model" back to this field. Probing here puts the error where the user typed it.

    Ollama is checked against its locally-pulled list rather than executed:
    ``ollama run <absent-model>`` starts a multi-gigabyte *pull* instead of
    failing, which is not something a form submit should kick off.
    """
    if provider == "ollama":
        installed = {o.value for o in providers.scoring_model_options(provider)}
        # An empty set means the listing itself failed (CLI gone/broken) — don't
        # block a save on a check we couldn't actually run.
        if installed and model not in installed:
            raise HTTPException(
                422,
                f"'{model}' isn't pulled locally. Run `ollama pull {model}`, or "
                f"pick one of: {', '.join(sorted(installed))}.",
            )
        return
    try:
        providers.run(
            provider, _TEST_PROMPT, timeout=_SCORING_PROBE_TIMEOUT, model=model
        )
    except providers.ProviderUsageLimit:
        # Rate-limited before the CLI ever got far enough to judge the model. Same
        # rule as the missing-binary branch below: a check we couldn't run isn't a
        # failed check. Rejecting here would strand the user behind a limit that
        # has nothing to do with the value they typed, with no way to save it until
        # their window resets. `score_pending`'s breaker remains the backstop.
        return
    except providers.ProviderNotFound:
        # The binary vanished between detect_all() above and here. That says
        # nothing about the model, so don't reject it on those grounds — same rule
        # as the Ollama branch: a check we couldn't run isn't a failed check.
        return
    except providers.ProviderError as exc:
        # Deliberately not "rejected the model": this probe is usually the first
        # real invocation of the CLI, so it's just as likely to be reporting a
        # not-logged-in CLI or a broken install as a bad model. Blaming the model
        # sent users hunting for a model problem that wasn't there. The CLI's own
        # sentence follows the colon and is the actionable part.
        raise HTTPException(
            422, f"Couldn't run {provider} with model '{model}': {exc}"
        ) from exc


def _providers_out(session: Session) -> ProvidersOut:
    infos = providers.detect_all()
    persisted = get_setting(session, AI_PROVIDER_KEY)
    selected = persisted
    # If the previously-selected provider is no longer available, don't report it
    # as selected (the UI should prompt for a new choice).
    available_names = {i.name for i in infos if i.available}
    if selected not in available_names:
        selected = None
    return ProvidersOut(
        providers=[
            ProviderOut(
                name=i.name,
                display_name=i.display_name,
                tier=i.tier,
                available=i.available,
                version=i.version,
                # Only probe the model list for CLIs that are actually installed —
                # for Ollama this shells out, and an absent binary has nothing to
                # list anyway.
                scoring_models=(
                    [
                        ModelOptionOut(value=o.value, label=o.label)
                        for o in providers.scoring_model_options(i.name)
                    ]
                    if i.available
                    else []
                ),
                scoring_model_default=providers.default_scoring_model(i.name),
            )
            for i in infos
        ],
        selected=selected,
        # Prefills Settings' Model input, which is rendered for Ollama only. Keyed on
        # the *persisted* provider rather than ``selected`` (blanked when the CLI has
        # gone missing) so a temporarily-undetected Ollama still shows its model, and
        # falling back to Ollama's own so switching away and back doesn't silently
        # reset a locally-pulled model to the placeholder default.
        model=(
            (model_choice.generation_model(session, persisted) if persisted else None)
            or model_choice.generation_model(session, "ollama")
            or providers.DEFAULT_OLLAMA_MODEL
        ),
        scoring_model=get_setting(session, AI_SCORING_MODEL_KEY),
        scoring_model_default=(
            providers.default_scoring_model(selected) if selected else None
        ),
    )


@router.get("/providers", response_model=ProvidersOut)
def list_providers(session: Session = Depends(get_session)) -> ProvidersOut:
    return _providers_out(session)


@router.get("/selected")
def selected_provider(session: Session = Depends(get_session)) -> dict:
    """Cheap read of the persisted selection (no CLI detection). Used by the
    layout header so navigation doesn't spawn a `--version` probe each time."""
    return {"selected": get_setting(session, AI_PROVIDER_KEY)}


@router.put("/provider", response_model=ProvidersOut)
def select_provider(
    body: SelectProviderIn, session: Session = Depends(get_session)
) -> ProvidersOut:
    available = {i.name for i in providers.detect_all() if i.available}
    if body.name not in available:
        raise HTTPException(422, f"provider '{body.name}' is not available")

    scoring = body.scoring_model.strip() if body.scoring_model is not None else None
    # Probe only when the pairing is new — the probe spawns a CLI, and an
    # unchanged (provider, model) pair was already validated on the save that set
    # it. Switching provider re-probes even if the string is untouched: "sonnet"
    # is valid on Claude and meaningless on Gemini.
    reprobe = scoring != get_setting(session, AI_SCORING_MODEL_KEY) or (
        body.name != get_setting(session, AI_PROVIDER_KEY)
    )
    if scoring and reprobe:
        # Validate before persisting anything, so a rejected model can't leave the
        # provider selection half-applied.
        _validate_scoring_model(body.name, scoring)

    set_setting(session, AI_PROVIDER_KEY, body.name)
    # Stored under the provider it was typed for. Settings only renders the Model
    # input for Ollama, so a global key kept feeding an Ollama model to whatever CLI
    # was selected next, with no field on the page able to clear it. ``""`` clears
    # this provider's model (back to the CLI's own default); absent leaves it alone.
    if body.model is not None:
        set_setting(session, ai_model_key(body.name), body.model.strip())
    # ``scoring_model`` present (even as "") means the user submitted the field: store
    # it, where "" clears the override so the resolver reverts to the provider default.
    if scoring is not None:
        set_setting(session, AI_SCORING_MODEL_KEY, scoring)
    return _providers_out(session)


@router.post("/test", response_model=AiTestOut)
def test_provider(
    body: AiTestIn, session: Session = Depends(get_session)
) -> AiTestOut:
    selected = get_setting(session, AI_PROVIDER_KEY)
    if not selected:
        raise HTTPException(400, "no AI provider selected")
    prompt = (body.prompt or _TEST_PROMPT).strip() or _TEST_PROMPT
    model = model_choice.generation_model(session, selected)
    try:
        output = providers.run(selected, prompt, timeout=60, model=model)
        return AiTestOut(ok=True, output=output, error=None)
    except providers.ProviderError as exc:
        return AiTestOut(ok=False, output=None, error=str(exc))


@router.post("/score-pending", response_model=StartTaskOut)
def start_score_pending(
    body: ScorePendingIn,
    session: Session = Depends(get_session),
    provider: str = Depends(require_ai_ready),
) -> StartTaskOut:
    # Dedupe: the single-worker executor would only queue a second run behind the
    # first, re-scanning the same pending queue and burning AI calls. If a
    # score-pending run is already in flight, hand the caller its id so the UI
    # re-attaches to that run instead of starting a duplicate.
    profile_id = session_profile_id(session)
    existing = tasks.active_task(tasks.SCORE_PENDING, profile_id)
    if existing is not None:
        return StartTaskOut(task_id=existing.id)

    if body.job_ids:
        # Explicit ids are a targeted re-score, so honor them as given — the same
        # contract `scoring.score_pending` documents. Intersecting them with the
        # pending queue instead silently dropped every id that already had a fresh
        # score (or fell outside the 200-row window): the request 200'd with a task
        # that settled `done 0/0`, reporting success for work that never happened.
        # Dedupe preserving order and keep only ids that resolve, as draft-batch does.
        ids = [
            jid
            for jid in dict.fromkeys(body.job_ids)
            if session.get(JobPosting, jid) is not None
        ]
        if not ids:
            raise HTTPException(400, "no valid jobs to score")
    else:
        pending = services.select_pending_jobs(
            session,
            limit=services.SCORE_RUN_LIMIT,
            include_stale=body.include_stale,
        )
        ids = [j.id for j in pending]

    # Baseline scoring uses the (cheaper) scoring model, not the generation model that
    # drafting/tailored re-scoring use.
    model = model_choice.resolve_scoring_model(session, provider)
    fn = functools.partial(
        runs.run_score_pending, provider=provider, model=model, job_ids=ids
    )
    task_id = tasks.start_task(tasks.SCORE_PENDING, len(ids), fn, profile_id=profile_id)
    return StartTaskOut(task_id=task_id)


@router.get("/tasks/{task_id}", response_model=TaskOut)
def get_task_status(task_id: str) -> TaskOut:
    state = tasks.get_task(task_id)
    if state is None:
        raise HTTPException(404, "task not found")
    return TaskOut(
        id=state.id,
        kind=state.kind,
        total=state.total,
        done=state.done,
        status=state.status,
        errors=state.errors,
        results=state.results,
        ref=state.ref,
    )


# Seconds between keepalive comments on an idle stream. Keeps proxies / the
# browser from reaping a connection that has had no task activity for a while.
_SSE_KEEPALIVE_SECS = 20.0


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@router.get("/events")
async def task_events(request: Request) -> StreamingResponse:
    """Server-Sent Events stream of *every* background task's progress.

    The client opens one long-lived ``EventSource`` at app load; the store on the
    far end reduces these snapshots into per-task state, so progress survives
    navigation and is visible from any page. On connect we replay the snapshots of
    any currently-running task so a fresh or reconnected client re-attaches
    without a poll. Workers publish from the task thread; we bridge each snapshot
    onto this request's event loop with ``call_soon_threadsafe``.
    """
    loop = asyncio.get_running_loop()
    queue: "asyncio.Queue[dict]" = asyncio.Queue()

    def _forward(event: dict) -> None:
        # Runs on the worker thread — hop back to the event loop thread-safely.
        loop.call_soon_threadsafe(queue.put_nowait, event)

    # Subscribe BEFORE replaying so any snapshot published during replay is
    # buffered on the queue rather than lost in the gap.
    tasks.subscribe(_forward)

    async def gen() -> AsyncIterator[str]:
        try:
            for snap in tasks.active_snapshots():
                yield _sse(snap)
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        queue.get(), timeout=_SSE_KEEPALIVE_SECS
                    )
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield _sse(event)
        finally:
            tasks.unsubscribe(_forward)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # Disable proxy buffering (nginx) so events flush immediately.
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/draft-batch", response_model=StartTaskOut)
def start_draft_batch(
    body: DraftBatchIn,
    request: Request,
    session: Session = Depends(get_session),
    provider: str = Depends(require_ai_ready),
) -> StartTaskOut:
    # Dedupe (preserving order) and keep only ids that resolve to a real job.
    ids = [
        jid
        for jid in dict.fromkeys(body.job_ids)
        if session.get(JobPosting, jid) is not None
    ]
    if not ids:
        raise HTTPException(400, "no valid jobs to draft")

    model = model_choice.generation_model(session, provider)
    fn = functools.partial(
        runs.run_draft_batch,
        provider=provider,
        model=model,
        job_ids=ids,
        print_base=str(request.base_url),
    )
    task_id = tasks.start_task(
        tasks.DRAFT_BATCH, len(ids), fn, profile_id=session_profile_id(session)
    )
    return StartTaskOut(task_id=task_id)


@router.post("/suggest-roles", response_model=StartTaskOut)
def suggest_roles_endpoint(
    session: Session = Depends(get_session),
    provider: str = Depends(require_ai_ready),
) -> StartTaskOut:
    """Start a suggest-roles run for the current profile, or return the one already
    running. The CLI call takes a minute or more, so it runs as a background task
    on the AI lane rather than holding the request (and the user's form) open; the
    result lands in ``recommendations_draft``."""
    profile_id = session_profile_id(session)
    existing = tasks.active_task(tasks.SUGGEST_ROLES, profile_id)
    if existing is not None:
        return StartTaskOut(task_id=existing.id)
    model = model_choice.generation_model(session, provider)
    fn = functools.partial(runs.run_suggest_roles, provider=provider, model=model)
    # ``ref`` is the profile id, as for ``match``, so a page only tracks its own
    # profile's run.
    task_id = tasks.start_task(
        tasks.SUGGEST_ROLES, 1, fn, ref=str(profile_id), profile_id=profile_id
    )
    return StartTaskOut(task_id=task_id)
