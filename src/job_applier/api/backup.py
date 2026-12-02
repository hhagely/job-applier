"""Backup and restore endpoints, edited on ``/settings``. See ``backup.py``.

Every endpoint takes or returns file *paths* rather than streaming the zip: the
API only listens on loopback, the desktop shell's native pickers hand over a
path, and a backup can be far larger than the web server's request-body limit.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, HTTPException

from job_applier import backup
from job_applier.ai import tasks as ai_tasks
from job_applier.api.schemas import (
    BackupOut,
    BackupPathIn,
    BackupSettingsOut,
    BackupSettingsUpdate,
    BackupStateOut,
    RestoreOut,
)

router = APIRouter(tags=["backup"])


def _out(info: backup.BackupInfo) -> BackupOut:
    return BackupOut(**asdict(info))


def _error(exc: backup.BackupError) -> HTTPException:
    status = 409 if isinstance(exc, backup.BackupBusy) else 422
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/api/backup", response_model=BackupStateOut)
def read_backup_state() -> BackupStateOut:
    cfg = backup.read_settings()
    return BackupStateOut(
        settings=BackupSettingsOut(**asdict(cfg)),
        backups=[_out(b) for b in backup.list_backups(Path(cfg.folder))],
    )


@router.patch("/api/backup/settings", response_model=BackupSettingsOut)
def update_backup_settings(body: BackupSettingsUpdate) -> BackupSettingsOut:
    try:
        cfg = backup.update_settings(folder=body.folder, frequency=body.frequency, keep=body.keep)
    except backup.BackupError as exc:
        raise _error(exc) from exc
    return BackupSettingsOut(**asdict(cfg))


@router.post("/api/backup", response_model=BackupOut)
def create_backup() -> BackupOut:
    try:
        return _out(backup.create_backup(backup.KIND_MANUAL))
    except backup.BackupError as exc:
        raise _error(exc) from exc


@router.post("/api/backup/inspect", response_model=BackupOut)
def inspect_backup(body: BackupPathIn) -> BackupOut:
    try:
        return _out(backup.inspect_backup(Path(body.path)))
    except backup.BackupError as exc:
        raise _error(exc) from exc


@router.post("/api/backup/restore", response_model=RestoreOut)
def restore_backup(body: BackupPathIn) -> RestoreOut:
    """Replace all data with the backup at ``path`` (a pre-restore backup of the
    current data is saved first). Refused while any background task runs, and no
    task can start until it's done: a scrape or scoring run would keep writing
    into the database being replaced."""
    try:
        with ai_tasks.exclusive("restore"):
            result = backup.restore_backup(Path(body.path))
    except ai_tasks.TasksBusy as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Wait for the running {exc.kind} task to finish, then restore.",
        ) from exc
    except backup.BackupError as exc:
        raise _error(exc) from exc
    return RestoreOut(
        restored=_out(result.restored),
        safety_backup=_out(result.safety_backup) if result.safety_backup else None,
    )
