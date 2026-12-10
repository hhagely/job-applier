"""Board verification: whether a slug names a real board on its ATS.

``board_exists`` is the single per-source "is this real" rule, and
``verify_slugs`` checks slugs against each ATS's live API. Shared by feed
discovery and re-verification (``refresh``) and the manual add flow
(``discover``), so the three can't drift. The verify URLs are built from each
adapter's own endpoint constants, so the scraper and the check agree on where a
board lives.
"""

from __future__ import annotations

import concurrent.futures as cf
import threading
from collections.abc import Callable

import httpx

from job_applier.sources.ashby import API as ASHBY_API
from job_applier.sources.greenhouse import API as GREENHOUSE_API
from job_applier.sources.jibe import LIST_URL as JIBE_LIST_URL
from job_applier.sources.lever import API as LEVER_API
from job_applier.sources.pinpoint import API as PINPOINT_API
from job_applier.sources.pinpoint import is_sample_board
from job_applier.sources.smartrecruiters import LIST_URL as SMARTRECRUITERS_LIST_URL
from job_applier.sources.teamtailor import FEED as TEAMTAILOR_FEED
from job_applier.sources.workable import LIST_URL as WORKABLE_LIST_URL
from job_applier.sources.workday import REQUEST_HEADERS as WORKDAY_HEADERS
from job_applier.sources.workday import parse_slug as parse_workday_slug

# Sources whose slug spelling must survive discovery verbatim. SmartRecruiters
# because its API is genuinely case-sensitive (``Visa`` != ``visa``); Ashby
# because its API accepts either casing but the adapter uses the slug as the
# employer name shown in the queue (see sources/ashby.py), so lowercasing it
# would rename "Notion" to "notion" everywhere.
CASE_PRESERVING_SOURCES = {"smartrecruiters", "ashby"}

# ...and the narrower set where two spellings are provably the SAME board, so
# discovery may dedupe across casing. Only Ashby: its API returns identical
# results for ``notion`` and ``Notion``. SmartRecruiters is deliberately absent
# — its API is case-sensitive, so treating ``Visa`` and ``visa`` as one board
# could silently skip a real one.
CASE_INSENSITIVE_DEDUPE = {"ashby"}

# Sources whose API 404s a slug it doesn't know, which makes a 200 proof that
# the board is real — even with zero open postings today. Everything else needs
# at least one posting as proof of life, for two different reasons:
# SmartRecruiters answers 200 with an empty list for ANY string (verified), so
# "it responded" means nothing there; Workable 404s properly but keeps abandoned
# accounts alive forever, so a long-squatted name still answers 200; Pinpoint
# 404s too, but trial accounts sit under many real company names, so its verifier
# counts a board of Pinpoint's sample jobs as empty.
BOARDS_404_WHEN_MISSING = {"greenhouse", "lever", "ashby", "jibe", "teamtailor"}


def board_exists(source: str, ok: bool, job_count: int | None) -> bool:
    """Whether a verify result proves a board worth storing.

    The single home for the per-source "is this real" rule, shared by feed
    discovery and the manual add flow so the two can't drift. Getting this wrong
    in either direction is costly: too lax floods the table with dead boards,
    too strict hides a real employer who simply isn't hiring this week.
    """
    if not ok:
        return False
    if source in BOARDS_404_WHEN_MISSING:
        return True
    return (job_count or 0) > 0


# Built from each adapter's own endpoint so the scraper and the "is this board
# real" check can't disagree about where a board lives.
GH_VERIFY = GREENHOUSE_API
LV_VERIFY = f"{LEVER_API}?mode=json"
ASHBY_VERIFY = ASHBY_API
SR_VERIFY = f"{SMARTRECRUITERS_LIST_URL}?limit=1"
JIBE_VERIFY = JIBE_LIST_URL.replace("{tenant}", "{slug}") + "?page=1"
PINPOINT_VERIFY = PINPOINT_API
TEAMTAILOR_VERIFY = TEAMTAILOR_FEED
# Workable's verify is a POST with a body — handled by a dedicated helper.
WORKABLE_VERIFY_URL = WORKABLE_LIST_URL
# Few at a time: once Workable's limit trips, requests already in flight are wasted
# against a block that can last a day.
WORKABLE_VERIFY_WORKERS = 4

# Sources whose "does this board exist" check is a plain GET returning either a
# job list or a ``{"jobs": [...]}`` envelope, so they can share ``verify_get``.
GET_VERIFY_URLS = {
    "greenhouse": GH_VERIFY,
    "lever": LV_VERIFY,
    "ashby": ASHBY_VERIFY,
    "smartrecruiters": SR_VERIFY,
    "jibe": JIBE_VERIFY,
}


# (slug, ok, job_count_or_None, error_str_or_None) — one verification outcome.
VerifyResult = tuple[str, bool, "int | None", "str | None"]


def run_verifier(
    slugs: list[str],
    check: Callable[[str], VerifyResult],
    max_workers: int,
) -> list[VerifyResult]:
    """Run ``check`` across ``slugs`` in a thread pool. Shared skeleton for the
    three per-source verifiers, which differ only in the per-slug ``check`` body.
    """
    if not slugs:
        return []
    results: list[VerifyResult] = []
    with cf.ThreadPoolExecutor(max_workers=max_workers) as ex:
        for r in ex.map(check, slugs):
            results.append(r)
    return results


def verify_slugs(
    source: str, slugs: list[str], max_workers: int = 8, timeout: float = 20
) -> list[VerifyResult]:
    """Check ``slugs`` against ``source``'s live API, one result per slug.

    The public entry point onto the per-source verifiers, used by the manual
    "add a company" flow (``sources.discover``) so a hand-added board is proven
    to exist before it's stored. Raises ``ValueError`` for a source with no
    verifier (Oracle — its packed slug can't be checked from a name or URL).
    """
    if not slugs:
        return []
    url_template = GET_VERIFY_URLS.get(source)
    if url_template is not None:
        return verify_get(slugs, url_template, max_workers, timeout=timeout)
    if source == "workable":
        return verify_workable(slugs, max_workers, timeout=timeout)
    if source == "pinpoint":
        return verify_pinpoint(slugs, max_workers, timeout=timeout)
    if source == "teamtailor":
        return verify_teamtailor(slugs, max_workers, timeout=timeout)
    if source == "workday":
        return verify_workday(slugs, max_workers, timeout=timeout)
    raise ValueError(f"no board verifier for source {source!r}")


def verify_get(
    slugs: list[str], url_template: str, max_workers: int, timeout: float = 20
) -> list[VerifyResult]:
    def check(slug: str) -> VerifyResult:
        try:
            r = httpx.get(
                url_template.format(slug=slug), timeout=timeout, follow_redirects=True
            )
            if r.status_code != 200:
                return (slug, False, None, f"HTTP {r.status_code}")
            payload = r.json()
            if isinstance(payload, dict):
                count = len(payload.get("jobs", []))
            elif isinstance(payload, list):
                count = len(payload)
            else:
                count = 0
            return (slug, True, count, None)
        except Exception as e:  # noqa: BLE001 — we want to capture the error string
            return (slug, False, None, str(e))

    return run_verifier(slugs, check, max_workers)


def verify_pinpoint(
    slugs: list[str], max_workers: int, timeout: float = 20
) -> list[VerifyResult]:
    """Pinpoint's envelope is ``{"data": [...]}``, and a trial account's sample jobs
    count as no jobs, so ``board_exists`` rejects it."""

    def check(slug: str) -> VerifyResult:
        try:
            r = httpx.get(
                PINPOINT_VERIFY.format(slug=slug), timeout=timeout, follow_redirects=True
            )
            if r.status_code != 200:
                return (slug, False, None, f"HTTP {r.status_code}")
            postings = r.json().get("data") or []
            return (slug, True, 0 if is_sample_board(postings) else len(postings), None)
        except Exception as e:  # noqa: BLE001 — we want to capture the error string
            return (slug, False, None, str(e))

    return run_verifier(slugs, check, max_workers)


def verify_teamtailor(
    slugs: list[str], max_workers: int, timeout: float = 20
) -> list[VerifyResult]:
    """Teamtailor's feed is RSS, so it can't share ``verify_get``'s JSON parse."""

    def check(slug: str) -> VerifyResult:
        try:
            r = httpx.get(
                TEAMTAILOR_VERIFY.format(slug=slug), timeout=timeout, follow_redirects=True
            )
            if r.status_code != 200:
                return (slug, False, None, f"HTTP {r.status_code}")
            return (slug, True, r.text.count("<item>"), None)
        except Exception as e:  # noqa: BLE001 — we want to capture the error string
            return (slug, False, None, str(e))

    return run_verifier(slugs, check, max_workers)


def verify_workable(
    slugs: list[str], max_workers: int, timeout: float = 20
) -> list[VerifyResult]:
    """Workable's list endpoint is POST-only with a JSON body, so it can't share
    ``verify_get``'s GET ``check``. Returns the response's ``total`` as the count
    so the caller can skip dead boards (total == 0).

    The first 429 ends the pass: Workable's block can last a day (``sources/workable``)
    and it covers the scrape too, so the rest report the same error unrequested."""
    limited = threading.Event()

    def check(slug: str) -> VerifyResult:
        if limited.is_set():
            return (slug, False, None, "HTTP 429")
        try:
            r = httpx.post(
                WORKABLE_VERIFY_URL.format(slug=slug),
                json={"query": ""},
                timeout=timeout,
                follow_redirects=True,
            )
            if r.status_code == 429:
                limited.set()
            if r.status_code != 200:
                return (slug, False, None, f"HTTP {r.status_code}")
            payload = r.json()
            count = payload.get("total") if isinstance(payload, dict) else 0
            return (slug, True, count, None)
        except Exception as e:  # noqa: BLE001 — capture the error string
            return (slug, False, None, str(e))

    return run_verifier(slugs, check, min(max_workers, WORKABLE_VERIFY_WORKERS))


def verify_workday(
    slugs: list[str], max_workers: int, timeout: float = 20
) -> list[VerifyResult]:
    """Workday's CXS jobs endpoint is POST-only and tenant-specific, so it can't
    share ``verify_get``'s GET ``check``. Slugs are ``tenant|region|site``.

    A 422 ("Unprocessable Entity") means the tenant rejects the public CXS
    body shape — that's a permanent rejection, not a transient error, so we
    treat it as failure and let the disable path mark the row.
    """

    def check(slug: str) -> VerifyResult:
        board = parse_workday_slug(slug)
        if board is None:
            return (slug, False, None, "malformed slug")
        try:
            r = httpx.post(
                board.jobs_url,
                json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                headers=WORKDAY_HEADERS,
                timeout=timeout,
                follow_redirects=True,
            )
            if r.status_code != 200:
                return (slug, False, None, f"HTTP {r.status_code}")
            payload = r.json()
            count = payload.get("total") if isinstance(payload, dict) else None
            return (slug, True, count, None)
        except Exception as e:  # noqa: BLE001 — capture the error string
            return (slug, False, None, str(e))

    return run_verifier(slugs, check, max_workers)
