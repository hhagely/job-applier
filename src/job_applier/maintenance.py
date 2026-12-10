"""Offline maintenance jobs: prune heavy fields, backfill dedupe columns.

Batch operations run from the CLI (``prune`` / ``dedupe-jd`` / ``init``), not on
the hot ingest path. Split out of ``ingest`` so the live pipeline stays focused;
the fingerprint/normalization primitives they lean on live in ``dedupe``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from job_applier import profiles, services
from job_applier.contracts import RawJob
from job_applier.dedupe import (
    JD_HAMMING_THRESHOLD,
    cross_source_hash,
    jd_hamming_distance,
    jd_simhash,
    normalize_title,
)
from job_applier.models import Application, ApplicationStatus, JobPosting, JobProfileLink, engine

# Postings that match prune criteria have their description + raw blob cleared
# to keep the DB small. The dedupe columns (source/source_id/dedupe_hash/
# cross_source_hash/jd_fingerprint) and the normalized-title inputs
# (title/location/company) stay intact so future ingests still see these as
# duplicates. The description is the *input* to the JD SimHash, so prune
# fingerprints the row on its way out (see _preserve_jd_fingerprint).
PRUNE_POSTED_AFTER_DAYS = 30
PRUNE_INGESTED_AFTER_DAYS = 14


@dataclass
class PruneStats:
    scanned: int = 0
    lightened: int = 0
    bytes_freed: int = 0


def _preserve_jd_fingerprint(posting: JobPosting) -> None:
    """Compute the JD SimHash before the description that produces it is cleared.

    ``dedupe_jd_backfill`` derives ``jd_fingerprint`` from ``description``, and
    ``ingest_one`` is INSERT-only — nothing ever re-populates a description that
    prune blanked. So a user who runs ``prune`` before ``dedupe-jd`` would drop
    every pruned posting out of the JD near-duplicate layer permanently. One
    cheap hash per lightened row keeps them in it. Rows already fingerprinted
    are left alone (the value is stable), and a description too thin to
    fingerprint stays NULL exactly as the backfill would have left it.
    """
    if posting.jd_fingerprint is None:
        posting.jd_fingerprint = jd_simhash(posting.description or "")


def prune_old_postings(session: Session, now: datetime | None = None) -> PruneStats:
    """Null out heavy fields (description, raw) on postings we no longer need
    in full. Targets:

    - archived or rejected applications
    - postings whose posted_at is over PRUNE_POSTED_AFTER_DAYS old
    - postings ingested over PRUNE_INGESTED_AFTER_DAYS ago that haven't been
      applied to

    Dedupe still works against these rows because the hash columns and the
    normalized-title inputs are untouched, and because each row is
    fingerprinted (if it wasn't already) *before* its description is cleared.

    Statuses are per profile, and a posting is shared: it counts as
    archived/rejected only when every profile that tracked it says so (a posting
    still in a profile's queue, untouched, counts as open), and as applied when
    *any* profile applied. Rows are never deleted (the hashes are
    what keep a re-scrape from re-adding them); this is also what keeps the
    scrape-once store small, since postings no profile matched are lightened
    like any other untouched posting.
    """
    now = now or datetime.now(timezone.utc)
    posted_cutoff = now - timedelta(days=PRUNE_POSTED_AFTER_DAYS)
    ingested_cutoff = now - timedelta(days=PRUNE_INGESTED_AFTER_DAYS)

    statuses_by_job: dict[int, set[ApplicationStatus]] = {}
    tracked: set[tuple[int, int]] = set()
    for a in session.exec(select(Application).execution_options(all_profiles=True)).all():
        statuses_by_job.setdefault(a.job_id, set()).add(ApplicationStatus(a.status))
        tracked.add((a.job_id, a.profile_id))
    # A posting sitting in a profile's queue with no Application yet is still
    # open for that profile: count it as "new", so another profile closing it
    # can't blank the JD this one hasn't read.
    for job_id, pid in session.exec(
        select(JobProfileLink.job_id, JobProfileLink.profile_id)
        .where(profiles.IN_QUEUE)
        .execution_options(all_profiles=True)
    ).all():
        if (job_id, pid) not in tracked:
            statuses_by_job.setdefault(job_id, set()).add(ApplicationStatus.new)
    closed = {ApplicationStatus.archived, ApplicationStatus.rejected}

    stats = PruneStats()
    postings = session.exec(select(JobPosting)).all()
    for p in postings:
        stats.scanned += 1
        if not p.description and not p.raw:
            continue

        statuses = statuses_by_job.get(p.id, set()) if p.id is not None else set()
        prune = False
        if statuses and statuses <= closed:
            prune = True
        else:
            posted = p.posted_at
            if posted is not None and posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            if posted is not None and posted < posted_cutoff:
                prune = True
            else:
                ingested = p.ingested_at
                if ingested is not None and ingested.tzinfo is None:
                    ingested = ingested.replace(tzinfo=timezone.utc)
                if (
                    ingested is not None
                    and ingested < ingested_cutoff
                    and ApplicationStatus.applied not in statuses
                ):
                    prune = True

        if not prune:
            continue

        stats.bytes_freed += len(p.description or "")
        if p.raw:
            try:
                stats.bytes_freed += len(json.dumps(p.raw))
            except (TypeError, ValueError):
                pass
        _preserve_jd_fingerprint(p)
        p.description = ""
        p.raw = {}
        session.add(p)
        stats.lightened += 1

    if stats.lightened:
        session.commit()
    return stats


@dataclass
class JdDedupeStats:
    fingerprinted: int = 0
    flagged: int = 0


# Clustering window for the backfill CLI. Wider than the per-ingest lookback
# because we're sweeping historical data, not making latency-sensitive
# decisions.
JD_CLUSTER_WINDOW_DAYS = 30


def dedupe_jd_backfill(session: Session | None = None) -> JdDedupeStats:
    """Populate jd_fingerprint on legacy rows and soft-link near-duplicates.

    Clustering rule: for each row missing duplicate_of, find earlier rows
    within JD_CLUSTER_WINDOW_DAYS whose fingerprint is within
    JD_HAMMING_THRESHOLD bits. First match wins; the later row gets the link.

    Passing an explicit ``session`` makes the helper unit-testable; otherwise
    it opens its own session against the global engine.
    """
    if session is None:
        with Session(engine()) as s:
            return _dedupe_jd_backfill(s)
    return _dedupe_jd_backfill(session)


def _dedupe_jd_backfill(session: Session) -> JdDedupeStats:
    stats = JdDedupeStats()
    rows = session.exec(select(JobPosting).order_by(JobPosting.ingested_at)).all()

    for row in rows:
        if row.jd_fingerprint is not None:
            continue
        fp = jd_simhash(row.description or "")
        if fp is None:
            continue
        row.jd_fingerprint = fp
        session.add(row)
        stats.fingerprinted += 1
    if stats.fingerprinted:
        session.commit()

    rows = session.exec(
        select(JobPosting)
        .where(JobPosting.jd_fingerprint.is_not(None))  # type: ignore[union-attr]
        .order_by(JobPosting.ingested_at)
    ).all()

    window = timedelta(days=JD_CLUSTER_WINDOW_DAYS)
    for i, later in enumerate(rows):
        if later.duplicate_of is not None:
            continue
        later_ingested = later.ingested_at
        if later_ingested is not None and later_ingested.tzinfo is None:
            later_ingested = later_ingested.replace(tzinfo=timezone.utc)
        for earlier in rows[:i]:
            if earlier.id == later.id:
                continue
            earlier_ingested = earlier.ingested_at
            if earlier_ingested is not None and earlier_ingested.tzinfo is None:
                earlier_ingested = earlier_ingested.replace(tzinfo=timezone.utc)
            if (
                later_ingested is not None
                and earlier_ingested is not None
                and (later_ingested - earlier_ingested) > window
            ):
                continue
            if (
                jd_hamming_distance(
                    later.jd_fingerprint,  # type: ignore[arg-type]
                    earlier.jd_fingerprint,  # type: ignore[arg-type]
                )
                <= JD_HAMMING_THRESHOLD
            ):
                later.duplicate_of = earlier.duplicate_of or earlier.id
                session.add(later)
                stats.flagged += 1
                break
    if stats.flagged:
        session.commit()
    return stats


def backfill_cross_source_hash() -> int:
    """Populate cross_source_hash on existing rows that pre-date the column.

    Rows with the same fingerprint as an earlier row are left with NULL hash
    (so we don't punish the original ingest by retroactively flagging it as a
    dup). Returns the number of rows updated.
    """
    updated = 0
    seen: set[str] = set()
    with Session(engine()) as session:
        rows = session.exec(
            select(JobPosting).where(JobPosting.cross_source_hash.is_(None))  # type: ignore[union-attr]
        ).all()
        for row in rows:
            company = row.company.name if row.company else ""
            fake = RawJob(
                source=row.source,
                source_id=row.source_id,
                url=row.url,
                title=row.title,
                company_name=company,
                description="",
                location=row.location,
            )
            h = cross_source_hash(fake)
            if h is None or h in seen:
                continue
            seen.add(h)
            row.cross_source_hash = h
            session.add(row)
            updated += 1
        if updated:
            session.commit()
    return updated


def archive_existing_duplicates(session: Session) -> int:
    """Archive postings that share (source, company, normalized-title) with
    another posting in the same group. Returns the number of postings archived.

    Only *untriaged* duplicates (no Application, or status ``new``) are archived:
    a duplicate the user has acted on (interested, applied, rejected, ...) keeps
    its status, so this never rewrites an application's history. The keeper is
    the earliest posting the user has acted on, else the earliest non-archived
    one (so a previously-archived city variant doesn't swallow every sibling).
    """
    postings = session.exec(select(JobPosting).order_by(JobPosting.id)).all()
    apps = {a.job_id: a for a in session.exec(select(Application)).all()}

    def _untriaged(p: JobPosting) -> bool:
        return services.is_untriaged(apps.get(p.id))  # type: ignore[arg-type]

    def _archived(p: JobPosting) -> bool:
        app = apps.get(p.id)  # type: ignore[arg-type]
        return app is not None and app.status == ApplicationStatus.archived

    groups: dict[tuple[str, int | None, str], list[JobPosting]] = {}
    for p in postings:
        key = (p.source, p.company_id, normalize_title(p.title, p.location))
        groups.setdefault(key, []).append(p)

    now = datetime.now(timezone.utc)
    archived = 0
    for ps in groups.values():
        if len(ps) < 2:
            continue
        keeper = next(
            (p for p in ps if not _untriaged(p) and not _archived(p)),
            next((p for p in ps if not _archived(p)), ps[0]),
        )
        for p in ps:
            if p.id == keeper.id or not _untriaged(p):
                continue
            app = apps.get(p.id) or Application(job_id=p.id)  # type: ignore[arg-type]
            services.apply_status_transition(app, new_status=ApplicationStatus.archived, now=now)
            session.add(app)
            archived += 1
    session.commit()
    return archived
