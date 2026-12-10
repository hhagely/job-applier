"""Framework-free shared contracts.

``RawJob`` is the vocabulary that *sources* produce, *filters* evaluate, and
*ingest* persists — it belongs to none of them in particular, so it lives here.
The date parsers are shared source-adapter helpers with the same property. The
``AppSetting`` key names for the AI configuration live here for the same reason:
three routers read them and none owns them. This module deliberately has no
intra-package dependencies beyond the stdlib-only ``countries`` and ``salary``,
so both ``job_applier.sources`` and ``job_applier.filters`` can import it
without forming the
``sources -> filters -> sources`` import cycle that used to require a
``TYPE_CHECKING`` guard in the filter and a lazy import in the source registry —
and so the API routers can import the setting keys without dragging anything in.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

from job_applier.countries import posting_countries
from job_applier.salary import Salary, posting_salary

# ---- AppSetting keys for the AI configuration ------------------------------
#
# The AI selection is persisted in the ``AppSetting`` key/value table and read
# from three routers (``api/ai.py``, ``api/deps.py``, ``api/drafts.py``). Defined
# once here because a hardcoded copy is invisible to a rename: ``get_setting``
# answers a missing key with its default, so a stale literal doesn't raise — it
# quietly reports "nothing configured" forever.

#: Selected AI CLI (``"claude"``, ``"gemini"``, ``"codex"``, ``"ollama"``).
#: Failed board checks that mean the board is gone, as ``SourceSlug.last_error``
#: spells them. Anything else (a rate limit, a timeout, a 5xx) says nothing about
#: the board, so it stays enabled. 422 is Workday rejecting the public API's body
#: shape for that tenant, which doesn't change between runs.
BOARD_GONE_ERRORS = frozenset({"HTTP 404", "HTTP 410", "HTTP 422", "malformed slug"})

AI_PROVIDER_KEY = "ai_provider"

#: Override for the baseline (bulk) scoring model. When unset, the resolver falls
#: back to the provider's built-in lighter default, then the generation model.
AI_SCORING_MODEL_KEY = "ai_scoring_model"

#: Prefix for the per-provider generation model — see ``ai_model_key``.
AI_MODEL_KEY_PREFIX = "ai_model:"

#: Pre-namespacing key: one global generation model shared by every provider.
#: Read-only now, and only for ``LEGACY_AI_MODEL_PROVIDER`` (see ``ai_model_key``).
AI_MODEL_KEY_LEGACY = "ai_model"

#: The provider a legacy ``ai_model`` value belongs to. Settings only ever
#: rendered that input for Ollama, so that is who typed it.
LEGACY_AI_MODEL_PROVIDER = "ollama"


# ---- AppSetting keys the app writes itself ----------------------------------

#: When the company-board discovery pass last ran. Stored as a setting rather than
#: derived from SourceSlug.updated_at because a run that finds nothing new still
#: counts as "we checked", and that distinction is the whole point of showing it.
COMPANY_CHECKED_KEY = "companies_last_checked_at"

#: Prefix recording that a ``SEED_BATCHES`` entry was applied (``seed_batch:<name>``).
SEED_BATCH_KEY_PREFIX = "seed_batch:"

#: Marker recording that the one-time stated-workplace remote fix-up has run.
STATED_WORKPLACE_FIXUP_KEY = "fixup:stated_workplace_remote"

# ---- AppSetting keys for user preferences ----------------------------------

#: Days of silence after which an application is offered up as ghosted on
#: /followups. Stored as a decimal string like every other ``AppSetting`` value.
GHOSTED_AFTER_DAYS_KEY = "ghosted_after_days"

#: Fallback when the key was never set (or holds something unparseable).
DEFAULT_GHOSTED_AFTER_DAYS = 45

#: Floor is the default follow-up interval: calling an application ghosted before
#: its first nudge is even due would be nonsense. Ceiling is a year, which is well
#: past the point any employer is still deciding.
MIN_GHOSTED_AFTER_DAYS = 7
MAX_GHOSTED_AFTER_DAYS = 365


# ---- Queue search --------------------------------------------------------

#: Longest ``q`` that ``GET /api/jobs`` accepts (longer is a 422). The queue page
#: caps its search box at the same length (``QUEUE_QUERY_MAX`` in
#: web/src/lib/queueFilters.ts), so keep the two equal.
QUEUE_QUERY_MAX = 200


# ---- AppSetting key for exchange rates (see ``job_applier.fx``) ------------

#: The ECB daily reference rates as JSON ``{"date": ..., "usd_per": {code: rate}}``,
#: refreshed by each scrape. Install-wide: every profile's minimum is in USD.
FX_RATES_KEY = "fx_rates"


# ---- AppSetting keys for backups (see ``job_applier.backup``) ---------------
#
# Install-wide, not per profile: they describe this machine (a folder path from
# another computer means nothing here), which is also why a restore carries the
# current values over instead of taking the backup's.

BACKUP_DIR_KEY = "backup_dir"
BACKUP_FREQUENCY_KEY = "backup_frequency"
BACKUP_KEEP_KEY = "backup_keep"
LAST_AUTO_BACKUP_KEY = "backup_last_auto_at"
BACKUP_MACHINE_LOCAL_KEYS = (
    BACKUP_DIR_KEY,
    BACKUP_FREQUENCY_KEY,
    BACKUP_KEEP_KEY,
    LAST_AUTO_BACKUP_KEY,
)

#: How often to back up automatically (checked at app launch). Mirrored by
#: ``BACKUP_FREQUENCIES`` in web/src/lib/api.ts.
BACKUP_FREQUENCIES = ("off", "daily", "weekly")
DEFAULT_BACKUP_FREQUENCY = "off"

#: How many automatic backups to keep. Manual and pre-restore ones are never pruned.
DEFAULT_BACKUP_KEEP = 5
MIN_BACKUP_KEEP = 1
MAX_BACKUP_KEEP = 50


def profile_pref_prefix(profile_id: int) -> str:
    """Key prefix shared by every one of ``profile_id``'s preferences."""
    return f"pref:{profile_id}:"


def profile_pref_key(profile_id: int, key: str) -> str:
    """Setting key for a per-profile preference. Preferences are personal (two
    people sharing the app keep their own ghosted-after cut-off), so each profile
    stores its own value under ``pref:<profile_id>:<key>``; the un-prefixed
    legacy key is the fallback, which is how the migrated Default keeps its value.
    """
    return f"{profile_pref_prefix(profile_id)}{key}"


def ai_model_key(provider: str) -> str:
    """Setting key holding ``provider``'s generation model (drafting, suggest-roles,
    tailored re-scoring, the Test round-trip).

    Namespaced per provider on purpose: a model name is only meaningful to the CLI
    it was typed for, so one shared key let a value chosen for one CLI be handed to
    the next one selected — ``claude -p ... --model llama3.1`` exits non-zero and
    every generation flow breaks at once.
    """
    return f"{AI_MODEL_KEY_PREFIX}{provider}"


_HTML_BLOCK_TAG = re.compile(r"<\s*/?(p|div|li|h[1-6])\s*>", re.IGNORECASE)
_HTML_BR_TAG = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_HTML_ANY_TAG = re.compile(r"<[^>]+>")
_HTML_BLANK_RUN = re.compile(r"\n{3,}")


def html_to_text(s: Optional[str]) -> str:
    """Flatten scraped HTML to readable plain text.

    Block tags (``p``/``div``/``li``/``h1``-``h6``) and ``<br>`` become newlines,
    any remaining tags are dropped, HTML entities are unescaped, and runs of blank
    lines are collapsed. Shared by the scoring/drafting prompt builders (which feed
    the JD to the LLM) and the HackerNews adapter. This is the *readable* flattener;
    ingest's SimHash tokenizer keeps its own tag-to-space cleaner on purpose.
    """
    if not s:
        return ""
    s = _HTML_BLOCK_TAG.sub("\n", s)
    s = _HTML_BR_TAG.sub("\n", s)
    s = _HTML_ANY_TAG.sub("", s)
    s = html.unescape(s)
    return _HTML_BLANK_RUN.sub("\n\n", s).strip()


def _as_utc(dt: datetime) -> datetime:
    """``dt`` as an aware UTC datetime: a naive value is taken to be UTC, an
    offset-bearing one is converted. The DB stores datetimes naive, dropping any
    offset without converting, so everything must be UTC before it gets there or
    a ``-05:00`` posting date would be stored five hours early."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_iso_date(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp (a trailing ``Z``, an offset, or none) into an
    aware UTC datetime. Returns ``None`` for empty, non-string, or unparseable
    input. Shared by the source adapters."""
    if not value or not isinstance(value, str):
        return None
    try:
        return _as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def parse_rfc822_date(value: Optional[str]) -> Optional[datetime]:
    """Parse an RSS ``pubDate`` (RFC 822) into aware UTC, or ``None``."""
    if not value or not isinstance(value, str):
        return None
    try:
        return _as_utc(parsedate_to_datetime(value))
    except (TypeError, ValueError):
        return None


def parse_epoch(value: Any, *, millis: bool = False) -> Optional[datetime]:
    """Parse a Unix timestamp (seconds, or milliseconds with ``millis``) into
    aware UTC. ``None``/``0``/unparseable values give ``None``."""
    if not value or isinstance(value, bool):
        return None
    try:
        seconds = float(value) / (1000 if millis else 1)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (ValueError, OSError, OverflowError, TypeError):
        return None


def parse_date_multi(value: Optional[str]) -> Optional[datetime]:
    """``parse_iso_date``, then a couple of non-ISO date-only / naive formats,
    all returned as aware UTC.

    For sources (Workday, Oracle) whose feeds sometimes emit non-ISO date
    strings. Returns ``None`` when nothing parses.
    """
    parsed = parse_iso_date(value)
    if parsed is not None or not isinstance(value, str):
        return parsed
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


@dataclass
class RawJob:
    source: str
    source_id: str
    url: str
    title: str
    company_name: str
    description: str
    location: Optional[str] = None
    remote: bool = True
    employment_type: Optional[str] = None
    posted_at: Optional[datetime] = None
    tags: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    # Countries the source's structured fields list for the posting ("US" for
    # the United States). Filled from ``raw`` here, so no adapter has to know
    # about it; matching rebuilds a RawJob without raw and passes the stored
    # ``JobPosting.countries`` instead.
    countries: list[str] = field(default_factory=list)
    # The stated pay range. Unlike ``countries`` it isn't filled here: parsing
    # the description costs more than reading ``raw``, and only ingest (from
    # the full posting) and matching (from the stored columns) need it.
    salary: Optional[Salary] = None

    def __post_init__(self) -> None:
        if not self.countries and self.raw:
            self.countries = posting_countries(self.source, self.raw)

    def parse_salary(self) -> Optional[Salary]:
        """The posting's pay range, from the source's pay data or its text."""
        return posting_salary(self.source, self.raw, self.description)
