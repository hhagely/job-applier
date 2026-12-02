"""The automatic backup, checked once at app launch."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from job_applier.backup._core import KIND_AUTO, BackupInfo
from job_applier.backup.archive import create_backup, prune_auto_backups
from job_applier.backup.settings import BackupSettings, read_settings, write_values
from job_applier.contracts import LAST_AUTO_BACKUP_KEY

log = logging.getLogger(__name__)

_INTERVALS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}


def auto_backup_due(cfg: BackupSettings, now: Optional[datetime] = None) -> bool:
    """Whether an automatic backup is due: never when off, always when none has
    run (or the last time is unreadable), else once the interval has passed."""
    interval = _INTERVALS.get(cfg.frequency)
    if interval is None:
        return False
    if not cfg.last_auto_at:
        return True
    try:
        last = datetime.fromisoformat(cfg.last_auto_at)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - last >= interval


def maybe_auto_backup() -> Optional[BackupInfo]:
    """Run the automatic backup if one is due. Called once at app launch, on a
    background thread; logs rather than raises, since nobody is waiting on it."""
    try:
        cfg = read_settings()
        if not auto_backup_due(cfg):
            return None
        info = create_backup(KIND_AUTO)
        write_values({LAST_AUTO_BACKUP_KEY: datetime.now(timezone.utc).isoformat()})
        prune_auto_backups(Path(info.path).parent, cfg.keep)
        log.info("automatic backup written to %s", info.path)
        return info
    except Exception:  # noqa: BLE001 - a failed background backup must not take the app down
        log.exception("automatic backup failed")
        return None


def start_auto_backup_thread() -> threading.Thread:
    thread = threading.Thread(target=maybe_auto_backup, name="auto-backup", daemon=True)
    thread.start()
    return thread
