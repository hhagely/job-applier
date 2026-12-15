"""Shared prompt-template loading + single-job prompt rendering.

One module-level cache backs every prompt file (``score.md``, ``score_batch.md``,
``draft.md``, ``suggest.md``, ``answer.md``); ``render_job_prompt`` is the shared render for the
single-job score, draft and answer prompts; score and draft differ only in the
template file, and the answer prompt also fills ``untrusted`` / ``extra``
placeholders (``QUESTION``, ``LENGTH_RULE``). The
scoring, drafting, and suggest flows previously each carried their own template
loader (in two cache flavors) and near-identical placeholder substitution.
"""

from __future__ import annotations

import re
from importlib import resources
from typing import Optional

from job_applier.ai import prompt_safety
from job_applier.contracts import html_to_text
from job_applier.models.db import JobPosting

_TEMPLATE_CACHE: dict[str, str] = {}
_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z_]+)\}\}")


def load_template(name: str) -> str:
    """Read and cache ``prompts/<name>`` (utf-8). Shared cache across all flows."""
    cached = _TEMPLATE_CACHE.get(name)
    if cached is None:
        cached = (
            resources.files("job_applier.ai")
            .joinpath(f"prompts/{name}")
            .read_text(encoding="utf-8")
        )
        _TEMPLATE_CACHE[name] = cached
    return cached


def fill(template: str, values: dict[str, str]) -> str:
    """Substitute ``{{NAME}}`` placeholders in ``template`` in a single pass.

    One pass matters for safety: with chained ``str.replace`` calls, a value
    substituted early (a scraped title, the resume) that itself contained
    ``{{NONCE}}`` would be expanded by a later call, handing untrusted text the
    live fence nonce. Here substituted text is never rescanned. Unknown
    placeholders are left as-is.
    """
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def render_job_prompt(
    template_name: str,
    resume_text: str,
    job: JobPosting,
    *,
    state_rule: str = "",
    where_rule: str = "",
    untrusted: Optional[dict[str, str]] = None,
    extra: Optional[dict[str, str]] = None,
) -> str:
    """Render a single-job prompt (score, draft or answer) from ``template_name``.

    Title, company, and location are scraped too, so they pass through
    :func:`prompt_safety.clean_field`; placeholders are filled in one pass
    (:func:`fill`). The JD HTML is flattened to text, then fenced as untrusted data with a per-call
    nonce so an injected instruction in the posting can't escape its block (see
    :mod:`prompt_safety`). ``state_rule`` fills the ``{{STATE_RULE}}`` placeholder in
    the score templates (the home-state allow-list hard rule) and is empty for
    templates that don't carry the placeholder (e.g. ``draft.md``); ``where_rule``
    likewise fills ``{{WHERE_RULE}}`` (the remote and country hard rules).
    ``untrusted`` fills more placeholders with untrusted text (an application
    question), cleaned against this prompt's nonce like the description, for the
    template to fence; ``extra`` fills placeholders with trusted text as given.
    """
    nonce = prompt_safety.new_nonce()
    description = prompt_safety.clean_untrusted(html_to_text(job.description or ""), nonce)
    company = job.company.name if job.company else ""
    return fill(
        load_template(template_name),
        {
            "RESUME_TEXT": resume_text.strip(),
            "TITLE": prompt_safety.clean_field(job.title or "", nonce),
            "COMPANY": prompt_safety.clean_field(company, nonce) or "Unknown",
            "LOCATION": prompt_safety.clean_field(job.location or "", nonce) or "Not specified",
            "NONCE": nonce,
            "STATE_RULE": state_rule,
            "WHERE_RULE": where_rule,
            "DESCRIPTION": description,
            **(extra or {}),
            **{k: prompt_safety.clean_untrusted(v, nonce) for k, v in (untrusted or {}).items()},
        },
    )
