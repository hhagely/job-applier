"""Bringing the data dir up to this version: ``prepare_data`` is the one sequence
app launch, a backup restore, and the CLI's ``init`` / ``ingest`` all run, so a
fix-up added for one can't be skipped by the others. ``ensure_schema`` is its
schema step alone, for the CLI commands that only need the tables.

Both run under ``data_dir_lock``, an OS file lock on ``<data_dir>/.startup.lock``,
so two processes starting on one data dir take turns instead of racing."""

from __future__ import annotations

import errno
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from job_applier.config import settings

LOCK_NAME = ".startup.lock"
# Below the desktop shell's 30 s health wait (its waitForHealth), so
# a launch stuck on the lock fails with StartupLockTimeout, which names the lock
# file, before the shell gives up with its generic "did not become healthy" dialog.
LOCK_TIMEOUT_SECONDS = 25.0
_POLL_SECONDS = 0.1
# What msvcrt.locking raises when another process holds the byte range. Any other
# OSError is a real failure (bad descriptor, I/O error on a network or synced data
# dir) and must surface as itself, not as a wait that ends blaming another process.
_WIN_CONTENTION_ERRNOS = frozenset(
    {errno.EACCES, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
)


class StartupLockTimeout(RuntimeError):
    """Another process held the data dir's startup lock past the timeout."""


class Prepared(NamedTuple):
    """What ``prepare_data`` changed, for a caller that reports it (``init``)."""

    moved_drafts: int
    seeded_slugs: int


def _try_lock(fd: int) -> bool:
    """Take an exclusive, non-blocking lock on ``fd``; False if it's held.

    Raises:
        OSError: locking failed for a reason other than another holder.
    """
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in _WIN_CONTENTION_ERRNOS:
                return False
            raise
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def data_dir_lock(timeout: float | None = None) -> Iterator[None]:
    """Hold an OS file lock on ``<data_dir>/.startup.lock``, across processes.

    Polls instead of blocking so a waiter can give up. The OS drops the lock if
    its holder dies, so a crashed process never leaves it stuck; the file itself
    is left in place (deleting it would let two processes lock different files).

    Args:
        timeout: seconds to wait; None means ``LOCK_TIMEOUT_SECONDS``.

    Raises:
        StartupLockTimeout: the lock was still held after ``timeout`` seconds.
        OSError: the lock file couldn't be opened or locked for a reason other
            than another holder.
    """
    if timeout is None:
        timeout = LOCK_TIMEOUT_SECONDS
    data_dir = Path(settings.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / LOCK_NAME
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise StartupLockTimeout(
                    f"Another job-applier process has been preparing the data in "
                    f"{data_dir} for over {timeout:.0f}s (lock file {path}). If no "
                    f"other copy is running, quit and start again."
                )
            time.sleep(_POLL_SECONDS)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def prepare_data() -> Prepared:
    """Create/migrate the schema, then run the filesystem and seed fix-ups.

    Runs under ``data_dir_lock``: each step checks and then writes (a missing
    table, a missing column, an unapplied seed batch, a legacy drafts dir), so
    two processes starting on one data dir would otherwise both act on the same
    check and one would fail. A process that waits finds the work done.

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

    Returns:
        How many legacy drafts moved and how many slugs were seeded.

    Raises:
        StartupLockTimeout: another process held the lock past the timeout.
    """
    from job_applier import profiles
    from job_applier.models.db import create_db_and_tables
    from job_applier.sources.seeding import seed_if_empty

    with data_dir_lock():
        create_db_and_tables()
        moved = profiles.adopt_legacy_drafts()
        seeded = seed_if_empty()
    return Prepared(moved_drafts=moved, seeded_slugs=seeded)


def ensure_schema() -> None:
    """Create/migrate the schema under ``data_dir_lock``, without the fix-ups.

    For CLI commands that only need the tables to exist: the same check-then-write
    race as ``prepare_data``, so the same lock.

    Raises:
        StartupLockTimeout: another process held the lock past the timeout.
    """
    from job_applier.models.db import create_db_and_tables

    with data_dir_lock():
        create_db_and_tables()
