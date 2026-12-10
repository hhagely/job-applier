"""Seeding the ``SourceSlug`` table: the built-in per-source seed for a fresh
install (``seed_if_empty``) and the named ``SEED_BATCHES`` that reach every
existing install once.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlmodel import Session, select

from job_applier.contracts import SEED_BATCH_KEY_PREFIX
from job_applier.models import SourceSlug, engine
from job_applier.models.db import AppSetting
from job_applier.sources.companies import (
    ASHBY_COMPANIES,
    GREENHOUSE_COMPANIES,
    JIBE_TENANTS,
    LEVER_COMPANIES,
    ORACLE_SITES,
    SEED_BATCHES,
    SMARTRECRUITERS_COMPANIES,
    WORKABLE_COMPANIES,
    WORKDAY_BOARDS,
)
from job_applier.sources.oracle import parse_slug as parse_oracle_slug
from job_applier.sources.workday import parse_slug as parse_workday_slug

log = logging.getLogger(__name__)

# Sources whose slug packs several structured fields into one delimited string
# (Workday ``tenant|region|site``, Oracle ``apiHost|siteNumber|publicBase[|company]``).
# A malformed pack makes ``parse_slug`` return None, which the adapter silently
# filters out at ingest — no board, no error. Validate on write so a bad seed
# entry surfaces as a warning instead of a slug that never ingests anything.
_PACKED_SLUG_VALIDATORS = {
    "workday": parse_workday_slug,
    "oracle": parse_oracle_slug,
}


def valid_slugs(source: str, slugs: list[str]) -> list[str]:
    """Return the slugs that parse for ``source``, warning about any that don't.

    A no-op for sources without a packed slug format."""
    validate = _PACKED_SLUG_VALIDATORS.get(source)
    if validate is None:
        return list(slugs)
    kept: list[str] = []
    for slug in slugs:
        if validate(slug) is None:
            log.warning("skipping malformed %s slug (does not parse): %r", source, slug)
        else:
            kept.append(slug)
    return kept


_SEEDS: dict[str, list[str]] = {
    "greenhouse": GREENHOUSE_COMPANIES,
    "lever": LEVER_COMPANIES,
    "ashby": ASHBY_COMPANIES,
    "workday": WORKDAY_BOARDS,
    "workable": WORKABLE_COMPANIES,
    "smartrecruiters": SMARTRECRUITERS_COMPANIES,
    "jibe": JIBE_TENANTS,
    "oracle": ORACLE_SITES,
}


def seed_if_empty() -> int:
    """Seed each source's slugs from companies.py if that source has no rows,
    then apply any ``SEED_BATCHES`` this install hasn't had yet.

    Per-source so adding a new source (e.g. Ashby) on an existing install picks
    up its seed on the next ``init`` without disturbing the populated sources.
    Returns total rows inserted across all sources.
    """
    inserted = 0
    with Session(engine()) as session:
        for source, slugs in _SEEDS.items():
            existing = session.exec(
                select(SourceSlug).where(SourceSlug.source == source).limit(1)
            ).first()
            if existing is not None:
                continue
            valid = valid_slugs(source, slugs)
            session.add_all(SourceSlug(source=source, slug=s) for s in valid)
            inserted += len(valid)
        inserted += _apply_seed_batches(session)
        session.commit()
    return inserted


def _apply_seed_batches(session: Session) -> int:
    """Insert the slugs of every ``SEED_BATCHES`` entry this install hasn't had.

    The base seed above only fills an empty source, so a company added to it
    later never reaches an existing install. A batch reaches every install once:
    its name is recorded in ``AppSetting`` when applied, so a row the user later
    removes isn't put back on the next start. A slug already stored (by the
    feed, the base seed, or the user) gets no second row, matched
    case-insensitively like feed discovery, but does take the batch's countries,
    since they describe the board. One the user added by hand stays theirs: they
    asked for it, so it's always scraped. The caller commits.
    """
    inserted = 0
    for name, batch in SEED_BATCHES.items():
        key = f"{SEED_BATCH_KEY_PREFIX}{name}"
        if session.get(AppSetting, key) is not None:
            continue
        for source, slugs in batch.boards.items():
            stored = {
                row.slug.lower(): row
                for row in session.exec(select(SourceSlug).where(SourceSlug.source == source))
            }
            for slug in valid_slugs(source, slugs):
                row = stored.get(slug.lower())
                if row is None:
                    session.add(
                        SourceSlug(source=source, slug=slug, countries=list(batch.countries))
                    )
                    inserted += 1
                elif batch.countries and not row.added_by_user:
                    row.countries = list(batch.countries)
        session.add(AppSetting(key=key, value=datetime.now(timezone.utc).isoformat()))
    return inserted
