"""The machine-local backup settings: folder, automatic schedule, how many to keep.

Stored in ``AppSetting`` through the ORM like every other setting, so a lost
write-lock race gets the API's usual 503 + Retry-After.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlmodel import Session

from job_applier.backup._core import BackupError
from job_applier.config import settings
from job_applier.contracts import (
    BACKUP_DIR_KEY,
    BACKUP_FREQUENCIES,
    BACKUP_FREQUENCY_KEY,
    BACKUP_KEEP_KEY,
    BACKUP_MACHINE_LOCAL_KEYS,
    DEFAULT_BACKUP_FREQUENCY,
    DEFAULT_BACKUP_KEEP,
    LAST_AUTO_BACKUP_KEY,
    MAX_BACKUP_KEEP,
    MIN_BACKUP_KEEP,
)
from job_applier.models.db import AppSetting, engine, get_setting


@dataclass
class BackupSettings:
    folder: str
    default_folder: str
    frequency: str
    keep: int
    last_auto_at: Optional[str]


def default_folder() -> Path:
    return settings.data_dir / "backups"


def read_settings() -> BackupSettings:
    """The backup settings, parsed defensively (they're strings in the DB)."""
    with Session(engine()) as session:
        values = {k: get_setting(session, k) for k in BACKUP_MACHINE_LOCAL_KEYS}
    frequency = values[BACKUP_FREQUENCY_KEY] or DEFAULT_BACKUP_FREQUENCY
    if frequency not in BACKUP_FREQUENCIES:
        frequency = DEFAULT_BACKUP_FREQUENCY
    try:
        keep = int(values[BACKUP_KEEP_KEY] or DEFAULT_BACKUP_KEEP)
    except ValueError:
        keep = DEFAULT_BACKUP_KEEP
    keep = min(max(keep, MIN_BACKUP_KEEP), MAX_BACKUP_KEEP)
    return BackupSettings(
        folder=values[BACKUP_DIR_KEY] or str(default_folder()),
        default_folder=str(default_folder()),
        frequency=frequency,
        keep=keep,
        last_auto_at=values[LAST_AUTO_BACKUP_KEY],
    )


def update_settings(
    *, folder: Optional[str] = None, frequency: Optional[str] = None, keep: Optional[int] = None
) -> BackupSettings:
    """Save the given settings; ``None`` leaves one unchanged, and a blank
    ``folder`` resets it to the default. The folder is created and checked for
    writability here so a bad path fails when it's typed, not at 3am.

    Raises:
        BackupError: the folder isn't an absolute path or can't be written to,
            or ``frequency`` / ``keep`` is out of range.
    """
    updates: dict[str, Optional[str]] = {}
    if folder is not None:
        folder = folder.strip()
        if folder:
            path = Path(folder).expanduser()
            if not path.is_absolute():
                raise BackupError("Enter a full folder path (starting from the drive or /).")
            check_writable(path)
            updates[BACKUP_DIR_KEY] = str(path)
        else:
            updates[BACKUP_DIR_KEY] = None
    if frequency is not None:
        if frequency not in BACKUP_FREQUENCIES:
            raise BackupError(f"Unknown backup frequency: {frequency!r}.")
        updates[BACKUP_FREQUENCY_KEY] = frequency
    if keep is not None:
        if not MIN_BACKUP_KEEP <= keep <= MAX_BACKUP_KEEP:
            raise BackupError(
                f"Keep between {MIN_BACKUP_KEEP} and {MAX_BACKUP_KEEP} automatic backups."
            )
        updates[BACKUP_KEEP_KEY] = str(keep)
    write_values(updates)
    return read_settings()


def read_machine_local() -> dict[str, Optional[str]]:
    """This machine's backup settings as stored, for carrying across a restore."""
    if not settings.db_path.exists():
        return {k: None for k in BACKUP_MACHINE_LOCAL_KEYS}
    with Session(engine()) as session:
        return {k: get_setting(session, k) for k in BACKUP_MACHINE_LOCAL_KEYS}


def write_values(values: dict[str, Optional[str]]) -> None:
    """Upsert ``values`` into ``AppSetting``; a ``None`` value deletes the key."""
    if not values:
        return
    with Session(engine()) as session:
        for key, value in values.items():
            row = session.get(AppSetting, key)
            if value is None:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(AppSetting(key=key, value=value))
            else:
                row.value = value
        session.commit()


def check_writable(folder: Path) -> None:
    """Create ``folder`` if needed and prove a file can be written in it.

    Raises:
        BackupError: it can't be created or written to.
    """
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".job-applier-write-test-{uuid.uuid4().hex}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise BackupError(f"Can't write to {folder}: {exc.strerror or exc}") from exc
