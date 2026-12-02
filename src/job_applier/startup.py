"""Bringing the data dir up to this version: the one sequence both app launch and
a backup restore run, so a fix-up added for one can't be skipped by the other."""

from __future__ import annotations


def prepare_data() -> None:
    """Create/migrate the schema, then run the filesystem and seed fix-ups.

    - ``create_db_and_tables`` creates missing tables and runs the idempotent
      ``ALTER TABLE`` migrations, so an older DB (or an older backup) lands on
      the current schema.
    - Drafts became per-profile; existing ones belong to the profile that owned
      them (the migrated Default). Filesystem, so not in create_db_and_tables.
    - Seed the per-company source slugs. The desktop app and ``make api`` only
      ever run the server (never ``job-applier init``), so without this a fresh
      DB starts with an empty SourceSlug table and ingest silently runs only the
      config-free aggregators. Idempotent + per-source, so it's a no-op on an
      already-populated DB.
    """
    from job_applier import profiles
    from job_applier.models.db import create_db_and_tables
    from job_applier.sources.refresh import seed_if_empty

    create_db_and_tables()
    profiles.adopt_legacy_drafts()
    seed_if_empty()
