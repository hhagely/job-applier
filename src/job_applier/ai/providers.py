"""AI CLI provider registry + sandboxed invocation.

The security contract: job descriptions are third-party scraped text and are fed
to a CLI that *can* run tools. Two backstops apply to EVERY provider regardless of
its flags — a throwaway cwd with no repo files reachable, and a scrubbed env (keys
stripped) — plus argv only (never ``shell=True``) and a timeout. On top of those,
the Claude and Codex adapters pass explicit tool/approval-sandbox flags in
``build_argv``; Gemini pins ``--approval-mode default`` + ``-e none`` (the safe
non-interactive posture, which drops confirmation-requiring tools, plus zero
extensions); Ollama has no tools to sandbox and leans on the two shared backstops
alone. Model output is always treated as data.

All provider-specific CLI flags live in ``build_argv`` / ``version_argv`` so flag
drift across CLI versions is a one-line edit here (the single point of drift).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, TypeVar

from pydantic import BaseModel, ValidationError

# On Windows, a console-subsystem child (an AI CLI, a `--version` probe) spawned by
# the windowless packaged backend gets allocated its OWN console window — a command
# prompt that flashes open and shut in the desktop app. CREATE_NO_WINDOW suppresses
# it. Evaluated lazily so the Windows-only flag is never touched off-Windows (0 is a
# no-op creationflags value everywhere else).
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# ---- errors ---------------------------------------------------------------


class ProviderError(RuntimeError):
    """Base for provider invocation failures (carries stderr / a message)."""


class ProviderNotFound(ProviderError):
    """Selected provider isn't registered or its binary isn't on PATH."""


class ProviderTimeout(ProviderError):
    """The CLI didn't finish within the timeout."""


class ProviderUsageLimit(ProviderError):
    """The CLI reported a plan/usage/quota limit rather than a broken setup.

    Split out from ``ProviderError`` because the repair is *waiting*, not changing
    a setting — and because a caller working through a queue has to stop rather
    than spend the remainder of it re-hitting a wall that is already up.

    ``resets_at`` is a display-ready phrase ("3:00 PM on Nov 05"), or ``None`` when
    the CLI didn't say. A string rather than a datetime because only one of the two
    shapes we can read is an actual instant — the other is a bare local clock time
    whose date we'd have to guess. Callers only print it. (If a countdown is ever
    wanted, the epoch branch in ``_parse_reset`` is where a real instant exists.)
    """

    def __init__(self, message: str, *, resets_at: Optional[str] = None):
        super().__init__(message)
        self.resets_at = resets_at


class ProviderJSONError(ProviderError):
    """Provider output couldn't be parsed/validated into the expected JSON model."""


_ModelT = TypeVar("_ModelT", bound=BaseModel)


# ---- provider registry ----------------------------------------------------

Tier = str  # "recommended" | "best-effort"

DEFAULT_OLLAMA_MODEL = "llama3.1"


@dataclass(frozen=True)
class ModelOption:
    """One entry in the Settings scoring-model dropdown. ``value`` is passed to the
    CLI verbatim (an alias the CLI resolves, or a full model id)."""

    value: str
    label: str


class Provider:
    """A detectable AI CLI. Subclasses own the exact (sandboxed) argv."""

    name: str
    display_name: str
    bin: str
    tier: Tier
    # A lighter/cheaper model tier for high-volume *baseline* scoring (the flow
    # that scores a whole ingest at once). Baseline scoring is triage, not the
    # final gate, so it shouldn't burn the user's subscription window on the top
    # tier. ``None`` means "no cheaper default known for this CLI" -> callers fall
    # back to the configured generation model / account default. Overridable per
    # provider in Settings (persisted as ``ai_scoring_model``).
    scoring_model: Optional[str] = None
    # Curated choices offered in the Settings scoring-model dropdown, cheapest
    # first. Empty means "we can't name this CLI's models" -> the UI falls back to
    # a free-text field. The dropdown always keeps a custom-value escape hatch, so
    # this list is a convenience, never a whitelist (a stale entry here can't lock
    # the user out of a model their CLI supports).
    scoring_models: tuple[ModelOption, ...] = ()

    def list_scoring_models(self) -> tuple[ModelOption, ...]:
        """The dropdown choices. Static by default; overridden where the set is
        only knowable by asking the CLI (Ollama's locally-pulled models)."""
        return self.scoring_models

    def version_argv(self) -> list[str]:
        return [self.bin, "--version"]

    def build_argv(self, prompt: str, *, model: Optional[str] = None) -> list[str]:
        raise NotImplementedError


class ClaudeProvider(Provider):
    name = "claude"
    display_name = "Claude Code"
    bin = "claude"
    tier = "recommended"
    # Sonnet handles the scoring rubric (5 weighted buckets + hard rules) reliably
    # at a fraction of Opus's usage-window cost. Claude Code accepts the bare alias.
    scoring_model = "sonnet"
    # Bare aliases, not pinned ids: Claude Code resolves each to the current model
    # of that family, so this list doesn't rot when a new Sonnet/Opus ships.
    scoring_models = (
        ModelOption("haiku", "Haiku - fastest, cheapest"),
        ModelOption("sonnet", "Sonnet - balanced (default)"),
        ModelOption("opus", "Opus - most capable, burns the usage window"),
    )

    def build_argv(self, prompt: str, *, model: Optional[str] = None) -> list[str]:
        # Sandbox: empty tool allowlist + `dontAsk` permission mode => the CLI
        # auto-denies every tool call, so it cannot edit files or run commands even
        # if the (untrusted) prompt asks it to. NOT `plan` mode: plan tells the model
        # to *propose a plan* instead of answering, so Opus burns minutes "planning"
        # and emits a plan stub ("plan recorded...") rather than the draft JSON —
        # which then fails to parse and retries, blowing the timeout.
        #
        # `--strict-mcp-config` + an empty `--mcp-config` load zero MCP servers.
        # Without it every cold subprocess connects to *all* configured MCP servers
        # (the empty --allowed-tools blocks tool use, not server startup), so an
        # auth-required remote connector stalls the call for minutes. (`--bare` also
        # skips MCP but strips the OAuth login too — "Not logged in" — so we don't.)
        #
        # `--output-format text` returns the model's raw text (not a JSON envelope).
        argv = [
            self.bin,
            "-p",
            prompt,
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--allowed-tools",
            "",
            "--permission-mode",
            "dontAsk",
            "--output-format",
            "text",
        ]
        # Honor the Settings-selected model (e.g. a faster tier for drafting); the
        # CLI's account default is used when unset.
        if model:
            argv += ["--model", model]
        return argv


class GeminiProvider(Provider):
    name = "gemini"
    display_name = "Gemini CLI"
    bin = "gemini"
    tier = "recommended"
    # Flash is Gemini's fast/cheap tier — the Sonnet-equivalent for triage scoring.
    scoring_model = "gemini-2.5-flash"
    scoring_models = (
        ModelOption("gemini-2.5-flash-lite", "2.5 Flash-Lite - fastest, cheapest"),
        ModelOption("gemini-2.5-flash", "2.5 Flash - balanced (default)"),
        ModelOption("gemini-2.5-pro", "2.5 Pro - most capable"),
    )

    def build_argv(self, prompt: str, *, model: Optional[str] = None) -> list[str]:
        # Non-interactive prompt mode, hardened against a prompt-injected job
        # description coaxing the CLI into running a tool:
        #   --approval-mode default : pins the safe posture. In non-interactive (-p)
        #     mode the Gemini CLI excludes confirmation-requiring tools (shell, edit)
        #     from the tool registry unless they're explicitly allow-listed, which we
        #     never do. Passing it explicitly means a later change to the CLI's default
        #     can't silently arm those tools.
        #   -e none : load ZERO extensions, so an extension (or extension-provided MCP
        #     tool) can't be invoked - the Gemini analogue of Claude's empty
        #     --mcp-config.
        # Still backed by the shared throwaway-cwd + scrubbed-env backstops (read-only
        # built-in tools may remain registered; the cwd/env bound their blast radius.
        # A user wanting zero tools can add a .gemini/settings.json with tools.core: []).
        argv = [self.bin, "-p", prompt, "--approval-mode", "default", "-e", "none"]
        if model:
            argv += ["-m", model]
        return argv


class CodexProvider(Provider):
    name = "codex"
    display_name = "Codex CLI"
    bin = "codex"
    tier = "best-effort"
    # No cheaper *default*: unlike Claude/Gemini we don't presume a tier for an
    # account we can't inspect, so an unset scoring model keeps Codex's own
    # configured model. The dropdown still names the tiers for anyone who wants
    # to pick one.
    scoring_models = (
        ModelOption("gpt-5.6-luna", "5.6 Luna - fastest, cheapest"),
        ModelOption("gpt-5.6-terra", "5.6 Terra - balanced"),
        ModelOption("gpt-5.6-sol", "5.6 Sol - most capable"),
    )

    def build_argv(self, prompt: str, *, model: Optional[str] = None) -> list[str]:
        # Non-interactive exec with a read-only sandbox and no approval prompts.
        argv = [
            self.bin,
            "exec",
            "--sandbox",
            "read-only",
            "--ask-for-approval",
            "never",
        ]
        # `codex exec` takes -m/--model like the other CLIs. This was missing until
        # 2026-07: a Settings-chosen model was persisted, resolved, and passed in
        # here, then silently dropped — the user saw no error and no effect.
        if model:
            argv += ["-m", model]
        argv.append(prompt)
        return argv


class OllamaProvider(Provider):
    name = "ollama"
    display_name = "Ollama (local)"
    bin = "ollama"
    tier = "best-effort"

    def list_scoring_models(self) -> tuple[ModelOption, ...]:
        # Ollama's usable models are whatever the user has pulled locally, so a
        # static list would be fiction — ask the CLI. Failures degrade to an empty
        # list (the UI then offers free text), never to an error: this runs inside
        # the Settings page load.
        if shutil.which(self.bin) is None:
            return ()
        try:
            proc = subprocess.run(
                [self.bin, "list"],
                capture_output=True,
                text=True,
                timeout=5.0,
                env=_scrubbed_env(),
                check=False,
                creationflags=_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            return ()
        if proc.returncode != 0:
            return ()
        options: list[ModelOption] = []
        # Tabular output: a "NAME  ID  SIZE  MODIFIED" header, then one row per
        # model. The first whitespace-delimited column is the tag to run.
        for line in (proc.stdout or "").splitlines()[1:]:
            tag = line.split()[0] if line.split() else ""
            if tag:
                options.append(ModelOption(tag, tag))
        return tuple(options)

    def build_argv(self, prompt: str, *, model: Optional[str] = None) -> list[str]:
        # Fully local; ollama has no tool/file access to sandbox. Needs a model.
        return [self.bin, "run", model or DEFAULT_OLLAMA_MODEL, prompt]


# Registration order is the display order in the UI.
_PROVIDER_LIST: list[Provider] = [
    ClaudeProvider(),
    GeminiProvider(),
    CodexProvider(),
    OllamaProvider(),
]
PROVIDERS: dict[str, Provider] = {p.name: p for p in _PROVIDER_LIST}


def default_scoring_model(name: str) -> Optional[str]:
    """The provider's built-in lighter tier for baseline (bulk) scoring, or ``None``
    when the CLI has no cheaper default we can name (e.g. Codex, local Ollama)."""
    provider = PROVIDERS.get(name)
    return provider.scoring_model if provider is not None else None


def scoring_model_options(name: str) -> tuple[ModelOption, ...]:
    """Dropdown choices for provider ``name``'s baseline-scoring model. Empty when
    the provider is unknown or its model set can't be named."""
    provider = PROVIDERS.get(name)
    return provider.list_scoring_models() if provider is not None else ()


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    display_name: str
    tier: Tier
    available: bool
    version: Optional[str] = None


# ---- detection ------------------------------------------------------------


def _probe_version(provider: Provider, *, timeout: float = 5.0) -> Optional[str]:
    """Run the CLI's ``--version`` to confirm it actually executes. Returns the
    reported version string, or ``None`` if it can't be run."""
    try:
        proc = subprocess.run(
            provider.version_argv(),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_scrubbed_env(),
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = (proc.stdout or proc.stderr or "").strip().splitlines()
    return out[0].strip() if out else ""


def detect_one(provider: Provider) -> ProviderInfo:
    available = shutil.which(provider.bin) is not None
    version = _probe_version(provider) if available else None
    # A binary on PATH that fails to run --version isn't usable.
    if available and version is None:
        available = False
    return ProviderInfo(
        name=provider.name,
        display_name=provider.display_name,
        tier=provider.tier,
        available=available,
        version=version,
    )


def detect_all() -> list[ProviderInfo]:
    return [detect_one(p) for p in _PROVIDER_LIST]


# ---- sandboxed invocation -------------------------------------------------

# Env vars an AI CLI has no business receiving. Removed from the child env so a
# compromised/injected prompt can't exfiltrate them. The CLI still authenticates
# via its own on-disk config (e.g. ~/.claude), which env scrubbing doesn't touch.
_SENSITIVE_EXACT = {
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "JOB_APPLIER_API_BASE",
}
_SENSITIVE_SUFFIXES = ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")
_SENSITIVE_SUBSTR = ("SECRET", "PASSWORD", "PRIVATE_KEY")


def _scrubbed_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        up = k.upper()
        if up in _SENSITIVE_EXACT:
            continue
        if up.endswith(_SENSITIVE_SUFFIXES):
            continue
        if any(sub in up for sub in _SENSITIVE_SUBSTR):
            continue
        env[k] = v
    return env


def run(
    name: str,
    prompt: str,
    *,
    timeout: float = 120,
    model: Optional[str] = None,
    cwd: Optional[str] = None,
) -> str:
    """Invoke provider ``name`` on ``prompt`` and return its stdout text.

    Sandboxed: argv only (no shell), scrubbed env, throwaway cwd. Raises
    ``ProviderNotFound`` / ``ProviderTimeout`` / ``ProviderError``.
    """
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ProviderNotFound(f"unknown provider: {name}")
    if shutil.which(provider.bin) is None:
        raise ProviderNotFound(f"'{provider.bin}' is not installed / not on PATH")

    # The prompt is passed as an argv string; NUL bytes are illegal in a process
    # argument (Windows raises ValueError "embedded null character") and carry no
    # meaning for the model. Prompts are assembled from PDF-extracted resume text
    # and scraped job descriptions, both of which routinely contain stray NULs, so
    # strip them here — the single choke point for every provider flow.
    prompt = prompt.replace("\x00", "")

    argv = provider.build_argv(prompt, model=model)
    env = _scrubbed_env()

    # A temp cwd means no repo files are reachable even if a tool sneaks through.
    # ignore_cleanup_errors: on Windows a CLI (or an AV scanner) can still hold a
    # handle in the dir when cleanup() runs in the finally below, and an
    # uncaught PermissionError there would escape as an opaque 500. A leaked temp
    # dir is harmless (the OS reclaims it); a failed AI call is not.
    tmp: Optional[tempfile.TemporaryDirectory] = None
    if cwd is None:
        tmp = tempfile.TemporaryDirectory(
            prefix="job-applier-ai-", ignore_cleanup_errors=True
        )
        cwd = tmp.name
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            # The prompt goes in via argv, so the CLI needs no stdin. Without this
            # the child inherits the backend's (non-TTY) stdin and blocks a few
            # seconds waiting for piped input before proceeding ("no stdin data
            # received in 3s"). DEVNULL gives an immediate EOF.
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
            cwd=cwd,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderTimeout(f"{provider.bin} timed out after {timeout}s") from exc
    except OSError as exc:
        raise ProviderError(f"failed to run {provider.bin}: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.cleanup()

    if proc.returncode != 0:
        # These CLIs split their failures across both streams: argv/usage errors go
        # to stderr, but *operational* ones go to STDOUT with stderr left empty —
        # `claude -p` prints "Not logged in - Please run /login", or "There's an
        # issue with the selected model (x)", and exits 1 saying nothing on stderr.
        # Reading stderr alone collapsed every one of those into a bare "exit code
        # 1", throwing away the one sentence that told the user what to fix (a
        # not-logged-in CLI still passes `--version` detection, so this is the
        # first place the user ever learns about it). Prefer stderr, fall back to
        # stdout.
        detail = (
            (proc.stderr or "").strip()
            or _clip(proc.stdout)
            or f"exit code {proc.returncode}"
        )
        if _USAGE_LIMIT_RE.search(detail):
            raise ProviderUsageLimit(detail, resets_at=_parse_reset(detail))
        raise ProviderError(detail)
    return (proc.stdout or "").strip()


# Usage/quota exhaustion as each CLI phrases it: Claude ("Claude usage limit
# reached"), Gemini (quota exceeded / RESOURCE_EXHAUSTED), Codex (rate limit),
# plus the bare HTTP shapes. This matches the CLI's own prose, which is
# version-specific and WILL drift, so the failure mode is chosen deliberately: a
# missed match degrades to exactly today's behavior (a generic ``ProviderError``
# carrying the same text), never to a swallowed or mislabeled error. Kept narrow
# for the same reason — a bare "limit reached" would also catch context/token
# limits, which are a different problem with a different fix.
_USAGE_LIMIT_RE = re.compile(
    r"usage limit|rate limit|quota|resource[ _]exhausted|too many requests|\b429\b",
    re.IGNORECASE,
)

# "When can I run this again?" is the only question the user has the instant they
# read a limit error, so it's worth digging out of the CLI's prose. Two shapes are
# known: a trailing unix timestamp ("...usage limit reached|1762345678") and a
# local clock time in words ("Your limit will reset at 3pm (America/Chicago)").
# Both are best-effort and version-specific. A miss is harmless by construction —
# every caller treats a ``None`` reset as "the CLI didn't say" and prints its
# message unchanged, which is exactly the behavior before this existed.
_RESET_EPOCH_RE = re.compile(r"\|\s*(\d{10})\b")
_RESET_PHRASE_RE = re.compile(
    r"reset(?:s|ting)?\s+(?:at|on)\s+([^\n]{1,48}?)\s*(?:[.;]|$)", re.IGNORECASE
)


def _parse_reset(text: str) -> Optional[str]:
    """A display-ready reset time from a usage-limit message, or ``None``."""
    epoch = _RESET_EPOCH_RE.search(text)
    if epoch:
        try:
            # Local time: the user reads this to decide when to come back, and the
            # raw epoch is useless to them.
            when = datetime.fromtimestamp(int(epoch.group(1))).astimezone()
        except (OSError, OverflowError, ValueError):
            return None
        # %-I isn't portable (Windows), so strip the leading zero by hand.
        return when.strftime("%I:%M %p on %b %d").lstrip("0")
    phrase = _RESET_PHRASE_RE.search(text)
    return phrase.group(1).strip() if phrase else None


def _clip(text: Optional[str], *, limit: int = 400) -> str:
    """Head of CLI output, for use in an error message. Capped because stdout on
    this path can be a full model response rather than a one-line complaint."""
    stripped = (text or "").strip()
    return stripped if len(stripped) <= limit else stripped[:limit].rstrip() + "..."


# ---- tolerant JSON extraction (used by later scoring/drafting phases) ------

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of possibly-chatty model output.

    Strips ``` fences, then scans for the first balanced ``{...}`` and parses it.
    Raises ``ValueError`` when no valid JSON object is found.
    """
    import json

    if not text or not text.strip():
        raise ValueError("empty model output")

    candidates: list[str] = []
    fence = _FENCE_RE.search(text)
    if fence:
        candidates.append(fence.group(1))
    candidates.append(text)

    for chunk in candidates:
        obj = _first_balanced_object(chunk)
        if obj is not None:
            try:
                parsed = json.loads(obj)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("no JSON object found in model output")


def _first_balanced_object(text: str) -> Optional[str]:
    """Return the first brace-balanced ``{...}`` substring, honoring strings."""
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


# ---- run + validate JSON --------------------------------------------------


#: Appended to the prompt on ``run_json``'s retry after unparseable output.
DEFAULT_JSON_NUDGE = "IMPORTANT: return ONLY the JSON object, no prose or fences."


def run_json(
    name: str,
    prompt: str,
    schema: type[_ModelT],
    *,
    model: Optional[str] = None,
    timeout: float = 120,
    nudge: str = DEFAULT_JSON_NUDGE,
    attempts: int = 2,
) -> _ModelT:
    """Run provider ``name`` and validate its output into ``schema``.

    Retries once (up to ``attempts``) with ``nudge`` appended when the first
    response doesn't parse. This "run -> extract_json -> model_validate, retry
    with a nudge" loop was copy-pasted into the scoring, drafting, and suggest
    flows; it lives here once. Provider invocation errors (timeout, not found,
    non-zero exit) propagate as ``ProviderError`` subclasses; a parse/validation
    failure after the last attempt is raised as ``ProviderJSONError`` for the
    caller to map to its flow-specific error.
    """
    last_err: Optional[Exception] = None
    for attempt in range(attempts):
        text = prompt if attempt == 0 else f"{prompt}\n\n{nudge}"
        raw = run(name, text, model=model, timeout=timeout)
        try:
            return schema.model_validate(extract_json(raw))
        except (ValueError, ValidationError) as exc:
            last_err = exc
    raise ProviderJSONError(str(last_err))


def run_json_or(
    name: str,
    prompt: str,
    schema: type[_ModelT],
    *,
    error_cls: type[Exception],
    label: str,
    model: Optional[str] = None,
    timeout: float = 120,
    nudge: str = DEFAULT_JSON_NUDGE,
) -> _ModelT:
    """``run_json`` but map a ``ProviderJSONError`` to ``error_cls`` (the flow's own
    exception) with a labeled message. The scoring, drafting, and suggest flows each
    wrapped ``run_json`` in the identical ``try/except`` to re-raise their own error;
    this centralizes that last per-flow copy.
    """
    try:
        return run_json(name, prompt, schema, model=model, timeout=timeout, nudge=nudge)
    except ProviderJSONError as exc:
        raise error_cls(f"invalid {label} JSON after retry: {exc}") from exc
