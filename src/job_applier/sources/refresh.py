"""Slug discovery + re-verification for per-company ingest sources.

The runtime source of truth for which slugs to fetch is the ``SourceSlug``
table. This module fills it from the SimplifyJobs community feed and
re-verifies what's stored; the built-in seed lives in ``seeding``, the
"is this board real" checks in ``verify``, and country scoping in ``scope``. The feed pass is reachable two ways: the ``refresh-slugs`` CLI command
and ``POST /api/company-coverage/refresh`` (the "Update company list" button on
``/search``), which runs it as a background task via ``progress_cb``.

Discovery pulls slugs the SimplifyJobs feed carries: Greenhouse, Lever,
Workable, SmartRecruiters, and Ashby. Re-verification covers those five plus
Workday, Pinpoint, and Teamtailor so dead boards get auto-disabled regardless of
how they got into the table. Jibe and Oracle are seed-only (neither discovered nor
re-verified) — their slugs pack fields no public URL exposes.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from job_applier.contracts import BOARD_GONE_ERRORS
from job_applier.models import SourceSlug, engine
from job_applier.sources.verify import (
    ASHBY_VERIFY,
    CASE_INSENSITIVE_DEDUPE,
    CASE_PRESERVING_SOURCES,
    GH_VERIFY,
    LV_VERIFY,
    SR_VERIFY,
    verify_get,
    verify_pinpoint,
    verify_teamtailor,
    verify_workable,
    verify_workday,
    VerifyResult,
    board_exists,
)

log = logging.getLogger(__name__)

# SimplifyJobs maintains community-sourced listings.json files updated via
# GitHub Actions on every PR. We pull both repos and union the slugs.
SIMPLIFY_LISTINGS = [
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json",
]
GH_URL_RE = re.compile(r"(?:boards|job-boards|boards-api)\.greenhouse\.io/([\w-]+)")
LV_URL_RE = re.compile(r"jobs\.lever\.co/([\w.-]+)")
WK_URL_RE = re.compile(r"apply\.workable\.com/([\w-]+)", re.IGNORECASE)
SR_URL_RE = re.compile(
    r"(?:jobs|careers)\.smartrecruiters\.com/([\w.-]+?)(?=/|\?|#|$)",
    re.IGNORECASE,
)
ASHBY_URL_RE = re.compile(r"jobs\.ashbyhq\.com/([\w.-]+)", re.IGNORECASE)
HEX_RE = re.compile(r"^[a-f0-9]{16,}$")
NUMERIC_RE = re.compile(r"^\d+$")

@dataclass
class RefreshStats:
    gh_candidates: int = 0
    lv_candidates: int = 0
    wk_candidates: int = 0
    sr_candidates: int = 0
    ashby_candidates: int = 0
    gh_added: int = 0
    lv_added: int = 0
    wk_added: int = 0
    sr_added: int = 0
    ashby_added: int = 0
    gh_reverified: int = 0
    lv_reverified: int = 0
    gh_disabled: int = 0
    lv_disabled: int = 0
    ashby_reverified: int = 0
    ashby_disabled: int = 0
    workday_reverified: int = 0
    workday_disabled: int = 0
    wk_reverified: int = 0
    wk_disabled: int = 0
    sr_reverified: int = 0
    sr_disabled: int = 0
    pp_reverified: int = 0
    pp_disabled: int = 0
    tt_reverified: int = 0
    tt_disabled: int = 0


# Progress steps reported through ``progress_cb``: one for the feed fetch, one per
# per-source verify pass. Reverification adds a second pass over eight sources.
REFRESH_STEPS = 6
REFRESH_STEPS_REVERIFY = REFRESH_STEPS + 8


def refresh_slugs(
    reverify_existing: bool = False,
    max_workers: int = 30,
    progress_cb: "Callable[[int, int, str], None] | None" = None,
) -> RefreshStats:
    """Pull candidate slugs from SimplifyJobs and verify against the live APIs.

    - New verified slugs are inserted with ``enabled=True``.
    - When ``reverify_existing`` is set, every existing row is re-checked;
      rows that fail get marked disabled with ``last_error`` populated.
    - Slugs already in the DB are left alone (their enabled flag is preserved)
      unless ``reverify_existing`` is set.

    ``progress_cb(done, total, label)`` is called after each verify pass so a
    caller (the API's background task) can report progress; the whole run is a
    handful of long network passes, so per-pass granularity is the useful unit.

    **No DB session is open during any network call.** The run is one read phase
    (snapshot the slugs we already store), a series of network verify passes with
    nothing open, and a short write transaction per pass. Holding a session across
    the passes is what made this a bug worth a fix: the first insert took SQLite's
    single write lock, and the lock then stayed held for the minutes of HTTP that
    followed, so every other write in the app — a status change, a note — blocked
    on ``busy_timeout`` and failed with "database is locked" (surfaced as a 503).
    Reads were never affected under WAL, which is why the app stayed navigable
    while mutations did not. Same shape as ``ingest.run_ingest``'s per-batch
    writes, and the same reason.
    """
    stats = RefreshStats()
    total = REFRESH_STEPS_REVERIFY if reverify_existing else REFRESH_STEPS
    done = 0

    def _step(label: str) -> None:
        nonlocal done
        done += 1
        if progress_cb is not None:
            progress_cb(done, total, label)

    candidates = _fetch_candidates_from_simplify()
    _step("fetched candidate list")
    stats.gh_candidates = len(candidates["greenhouse"])
    stats.lv_candidates = len(candidates["lever"])
    stats.wk_candidates = len(candidates["workable"])
    stats.sr_candidates = len(candidates["smartrecruiters"])
    stats.ashby_candidates = len(candidates["ashby"])

    # Read phase. Plain strings, not ORM rows: the working set has to outlive the
    # session it came from, and re-verification re-reads its rows inside the
    # transaction that writes them.
    discovered_sources = ["greenhouse", "lever", "workable", "smartrecruiters", "ashby"]
    existing = _existing_slugs(
        discovered_sources + (["workday", "pinpoint", "teamtailor"] if reverify_existing else [])
    )

    new_gh = _new_slugs("greenhouse", candidates["greenhouse"], existing["greenhouse"])
    new_lv = _new_slugs("lever", candidates["lever"], existing["lever"])
    new_wk = _new_slugs("workable", candidates["workable"], existing["workable"])
    new_sr = _new_slugs(
        "smartrecruiters", candidates["smartrecruiters"], existing["smartrecruiters"]
    )
    new_ashby = _new_slugs("ashby", candidates["ashby"], existing["ashby"])

    # Each pass: verify with no session open, then persist in its own short
    # transaction. Failure isolation is therefore per pass — a pass that dies
    # keeps what the passes before it committed.
    gh_results = verify_get(new_gh, GH_VERIFY, max_workers)
    _insert_verified("greenhouse", gh_results, stats, "gh_added")
    _step(f"checked {len(new_gh)} new Greenhouse boards")

    lv_results = verify_get(new_lv, LV_VERIFY, max_workers)
    _insert_verified("lever", lv_results, stats, "lv_added")
    _step(f"checked {len(new_lv)} new Lever boards")

    wk_results = verify_workable(new_wk, max_workers)
    _insert_verified("workable", wk_results, stats, "wk_added")
    _step(f"checked {len(new_wk)} new Workable boards")

    sr_results = verify_get(new_sr, SR_VERIFY, max_workers)
    _insert_verified("smartrecruiters", sr_results, stats, "sr_added")
    _step(f"checked {len(new_sr)} new SmartRecruiters boards")

    ashby_results = verify_get(new_ashby, ASHBY_VERIFY, max_workers)
    _insert_verified("ashby", ashby_results, stats, "ashby_added")
    _step(f"checked {len(new_ashby)} new Ashby boards")

    if reverify_existing:
        _apply_reverify(
            source="greenhouse",
            results=verify_get(sorted(existing["greenhouse"]), GH_VERIFY, max_workers),
            stats=stats,
            reverified_field="gh_reverified",
            disabled_field="gh_disabled",
        )
        _step(f"re-checked {len(existing['greenhouse'])} Greenhouse boards")
        _apply_reverify(
            source="lever",
            results=verify_get(sorted(existing["lever"]), LV_VERIFY, max_workers),
            stats=stats,
            reverified_field="lv_reverified",
            disabled_field="lv_disabled",
        )
        _step(f"re-checked {len(existing['lever'])} Lever boards")
        _apply_reverify(
            source="ashby",
            results=verify_get(sorted(existing["ashby"]), ASHBY_VERIFY, max_workers),
            stats=stats,
            reverified_field="ashby_reverified",
            disabled_field="ashby_disabled",
        )
        _step(f"re-checked {len(existing['ashby'])} Ashby boards")
        _apply_reverify(
            source="workday",
            results=verify_workday(sorted(existing["workday"]), max_workers),
            stats=stats,
            reverified_field="workday_reverified",
            disabled_field="workday_disabled",
        )
        _step(f"re-checked {len(existing['workday'])} Workday boards")
        _apply_reverify(
            source="workable",
            results=verify_workable(sorted(existing["workable"]), max_workers),
            stats=stats,
            reverified_field="wk_reverified",
            disabled_field="wk_disabled",
        )
        _step(f"re-checked {len(existing['workable'])} Workable boards")
        _apply_reverify(
            source="smartrecruiters",
            results=verify_get(sorted(existing["smartrecruiters"]), SR_VERIFY, max_workers),
            stats=stats,
            reverified_field="sr_reverified",
            disabled_field="sr_disabled",
        )
        _step(f"re-checked {len(existing['smartrecruiters'])} SmartRecruiters boards")
        _apply_reverify(
            source="pinpoint",
            results=verify_pinpoint(sorted(existing["pinpoint"]), max_workers),
            stats=stats,
            reverified_field="pp_reverified",
            disabled_field="pp_disabled",
        )
        _step(f"re-checked {len(existing['pinpoint'])} Pinpoint boards")
        _apply_reverify(
            source="teamtailor",
            results=verify_teamtailor(sorted(existing["teamtailor"]), max_workers),
            stats=stats,
            reverified_field="tt_reverified",
            disabled_field="tt_disabled",
        )
        _step(f"re-checked {len(existing['teamtailor'])} Teamtailor boards")

    return stats


def _insert_verified(
    source: str,
    results: list["VerifyResult"],
    stats: RefreshStats,
    stats_field: str,
) -> None:
    """Store every result that ``board_exists`` accepts for ``source``.

    One short transaction, opened only once the network pass has finished. Rows
    the user added by hand are never candidates here — they are already in the
    table, so ``_new_slugs`` filtered them out before verification.
    """
    keep = [
        (slug, count)
        for slug, ok, count, _err in results
        if board_exists(source, ok, count)
    ]
    if not keep:
        return
    now = datetime.now(timezone.utc)
    with Session(engine()) as session:
        session.add_all(
            SourceSlug(
                source=source,
                slug=slug,
                last_fetched_at=now,
                last_job_count=count,
                updated_at=now,
            )
            for slug, count in keep
        )
        session.commit()
    setattr(stats, stats_field, getattr(stats, stats_field) + len(keep))


def _apply_reverify(
    *,
    source: str,
    results: list["VerifyResult"],
    stats: RefreshStats,
    reverified_field: str,
    disabled_field: str,
) -> None:
    """Fold one re-verification pass's outcomes into ``source``'s rows.

    Rows are re-read here rather than carried over from the read phase so the
    write transaction opens *after* the network pass, and so a row the user
    touched meanwhile (added, removed) is picked up as it stands now. Only the
    verification columns are written — ``added_by_user`` and ``label`` are left
    exactly as they were.

    Only an answer meaning the board is gone (``BOARD_GONE_ERRORS``) disables a row.
    A rate limit or a timeout says nothing about the board, and treating one as
    death is how one Workable 429 burst disabled 186 live boards. A disabled row
    that passes again comes back; one that merely fails differently keeps the error
    that disabled it.
    """
    if not results:
        return
    outcomes = {slug: (ok, count, err) for slug, ok, count, err in results}
    now = datetime.now(timezone.utc)
    with Session(engine()) as session:
        rows = session.exec(select(SourceSlug).where(SourceSlug.source == source)).all()
        for row in rows:
            outcome = outcomes.get(row.slug)
            if outcome is None:  # added after the read phase — not checked this run
                continue
            ok, count, err = outcome
            row.last_fetched_at = now
            row.last_job_count = count if ok else row.last_job_count
            gone = not ok and err in BOARD_GONE_ERRORS
            if ok:
                row.last_error = None
            elif gone or row.enabled:
                row.last_error = err
            if gone and row.enabled:
                row.enabled = False
                setattr(stats, disabled_field, getattr(stats, disabled_field) + 1)
            elif not row.enabled and board_exists(source, ok, count):
                row.enabled = True
            row.updated_at = now
            setattr(stats, reverified_field, getattr(stats, reverified_field) + 1)
        session.commit()


def _fetch_candidates_from_simplify() -> dict[str, set[str]]:
    """Return candidate slug sets keyed by source name.

    Case handling differs by source (see ``CASE_PRESERVING_SOURCES``): SmartRecruiters
    and Ashby keep the spelling the feed carries, the rest are lowercased to
    match how their live APIs treat slugs. For the case-preserving pair the feed
    can name one company two ways (``Notion`` and ``notion``), so those collapse
    to a single candidate — otherwise we'd add the same board twice.
    """
    found: dict[str, set[str]] = {
        source: set()
        for source in ("greenhouse", "lever", "workable", "smartrecruiters", "ashby")
    }
    # For case-preserving sources: lowercase key -> chosen spelling.
    cased: dict[str, dict[str, str]] = {source: {} for source in CASE_PRESERVING_SOURCES}

    def _add_cased(source: str, slug: str) -> None:
        chosen = cased[source]
        key = slug.lower()
        # Prefer a branded spelling over an all-lowercase one, since the slug is
        # what the user ends up reading as the employer name.
        if key not in chosen or (slug != key and chosen[key] == key):
            chosen[key] = slug

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        for url in SIMPLIFY_LISTINGS:
            try:
                resp = client.get(url)
                resp.raise_for_status()
                data = resp.json()
            except (httpx.HTTPError, ValueError) as e:
                log.warning("simplify listings fetch failed for %s: %s", url, e)
                continue

            # The feed is community-maintained and fetched raw off a branch: an
            # error document or a reshaped envelope still parses as JSON, and
            # iterating one of those yields keys, not entries. Unguarded, the
            # AttributeError escapes the whole refresh run before a single source
            # is checked, so validate the shape rather than trust it.
            if not isinstance(data, list):
                log.warning(
                    "simplify listings for %s is %s, expected a list; skipping",
                    url,
                    type(data).__name__,
                )
                continue

            for item in data:
                if not isinstance(item, dict):
                    continue
                u = item.get("url")
                if not isinstance(u, str):
                    continue
                for m in GH_URL_RE.finditer(u):
                    s = m.group(1).lower()
                    if not HEX_RE.match(s) and s != "embed":
                        found["greenhouse"].add(s)
                for m in LV_URL_RE.finditer(u):
                    s = m.group(1).lower()
                    if not HEX_RE.match(s):
                        found["lever"].add(s)
                for m in WK_URL_RE.finditer(u):
                    s = m.group(1).lower()
                    if not NUMERIC_RE.match(s):
                        found["workable"].add(s)
                for m in SR_URL_RE.finditer(u):
                    # SmartRecruiters URLs occasionally embed a posting ID
                    # where the company slug should be — those are numeric
                    # and useless for the company-postings endpoint.
                    s = m.group(1)
                    if not NUMERIC_RE.match(s):
                        _add_cased("smartrecruiters", s)
                for m in ASHBY_URL_RE.finditer(u):
                    s = m.group(1)
                    if not NUMERIC_RE.match(s) and not HEX_RE.match(s.lower()):
                        _add_cased("ashby", s)

    for source, chosen in cased.items():
        found[source] = set(chosen.values())
    return found


def _new_slugs(
    source: str, candidates: set[str], existing: Collection[str]
) -> list[str]:
    """Candidates not already in the table, sorted for stable progress labels.

    For ``CASE_INSENSITIVE_DEDUPE`` sources the comparison ignores casing: the
    seed spells Ashby boards ``Notion`` while a feed URL might say ``notion``,
    and those are the same board — inserting both would double-ingest the
    company. Every other source compares exactly.
    """
    if source in CASE_INSENSITIVE_DEDUPE:
        seen = {slug.lower() for slug in existing}
        return sorted(s for s in candidates if s.lower() not in seen)
    return sorted(candidates - set(existing))


def _existing_slugs(sources: list[str]) -> dict[str, set[str]]:
    """``source -> set of slugs we already store`` — the working set for discovery
    diffs and re-verification, read in one short transaction.

    Deliberately strings rather than ORM rows: the caller uses this across the
    network passes, with no session open, where a detached row would be unusable.
    """
    with Session(engine()) as session:
        rows = session.exec(
            select(SourceSlug.source, SourceSlug.slug).where(
                SourceSlug.source.in_(sources)  # type: ignore[attr-defined]
            )
        ).all()
    found: dict[str, set[str]] = {source: set() for source in sources}
    for source, slug in rows:
        found[source].add(slug)
    return found


