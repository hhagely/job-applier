"""Which model each AI flow runs on.

Generation (drafting, suggest-roles, tailored re-scoring, the Test round-trip)
uses the per-provider configured model; baseline bulk scoring uses a cheaper tier
(see ``resolve_scoring_model``). Both read ``AppSetting`` only, so the API router
and the task workers resolve a model the same way.
"""

from __future__ import annotations

from sqlmodel import Session

from job_applier.ai import providers
from job_applier.contracts import (
    AI_MODEL_KEY_LEGACY,
    AI_SCORING_MODEL_KEY,
    LEGACY_AI_MODEL_PROVIDER,
    ai_model_key,
)
from job_applier.models.db import get_setting


def generation_model(session: Session, provider: str) -> str | None:
    """``provider``'s configured generation model — used by drafting, suggest-roles,
    tailored re-scoring and the Test round-trip — or ``None`` for the CLI's default.

    Reads the per-provider key, never a global one: a model name only means
    something to the CLI it was typed for, so a single shared setting let a value
    chosen for one provider survive a switch and reach the next one (``claude -p
    ... --model llama3.1`` exits non-zero, breaking every generation flow at once,
    with nothing in the UI able to clear it). Keying on the provider makes that
    unreachable *and* keeps each provider's choice across a round trip.
    """
    value = get_setting(session, ai_model_key(provider))
    if value is None and provider == LEGACY_AI_MODEL_PROVIDER:
        # Installs predating the namespacing kept one un-suffixed ``ai_model`` row.
        # Settings only ever rendered that input for Ollama, so the value is
        # Ollama's and is honored for Ollama alone — which is precisely what stops
        # it leaking to a newly-selected CLI. Superseded the next time an Ollama
        # model is saved.
        value = get_setting(session, AI_MODEL_KEY_LEGACY)
    return value or None


def resolve_scoring_model(session: Session, provider: str) -> str | None:
    """The model to use for baseline (bulk) scoring: the user's persisted override,
    else the provider's lighter built-in default (Sonnet on Claude), else the
    configured generation model (finally the account default when all are unset).

    Baseline scoring is high-volume triage, so it defaults to a cheaper tier than
    drafting/tailored re-scoring, which keep the configured generation model."""
    override = get_setting(session, AI_SCORING_MODEL_KEY)
    if override:
        return override
    default = providers.default_scoring_model(provider)
    if default:
        return default
    return generation_model(session, provider)

