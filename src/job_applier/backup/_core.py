"""What the backup modules share: the zip layout, the errors, the one lock."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: Bumped only when the zip layout changes incompatibly.
BACKUP_FORMAT = 1

MANIFEST_NAME = "manifest.json"
DB_NAME = "jobs.db"
RESUMES_PREFIX = "resumes/"
APPLICATIONS_PREFIX = "applications/"

FILE_PREFIX = "job-applier-"
KIND_MANUAL = "manual"
KIND_AUTO = "auto"
KIND_PRE_RESTORE = "pre-restore"
KINDS = (KIND_MANUAL, KIND_AUTO, KIND_PRE_RESTORE)

#: One backup or restore at a time: a restore swaps the files a backup reads.
_lock = threading.Lock()


class BackupError(Exception):
    """A backup can't be made or a file isn't a restorable backup. The message is
    meant for the user."""


class BackupBusy(BackupError):
    """Another backup or restore is in progress."""


@dataclass
class BackupInfo:
    path: str
    filename: str
    kind: str
    created_at: Optional[str]
    app_version: Optional[str]
    size_bytes: int
    counts: dict[str, int] = field(default_factory=dict)
    error: Optional[str] = None


@contextmanager
def exclusive() -> Iterator[None]:
    """Hold the backup lock without waiting for it.

    Raises:
        BackupBusy: another backup or restore holds it.
    """
    if not _lock.acquire(blocking=False):
        raise BackupBusy("A backup or restore is already in progress.")
    try:
        yield
    finally:
        _lock.release()


def connect(db_path: Path, timeout: float = 5.0) -> "closing[sqlite3.Connection]":
    """A raw connection to a DB file that isn't the engine's (a snapshot or a
    staged restore), closed on exit. ``with conn:`` inside it still commits."""
    return closing(sqlite3.connect(db_path, timeout=timeout))


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def kind_from_name(name: str) -> str:
    for kind in KINDS:
        if name.startswith(f"{FILE_PREFIX}{kind}-"):
            return kind
    return KIND_MANUAL


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0
