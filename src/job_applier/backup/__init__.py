"""Backup and restore of everything the app stores: the jobs DB, resumes, drafts.

A backup is one zip:

- ``jobs.db`` — a consistent snapshot taken with SQLite's online backup API. A
  raw copy of a live WAL database can miss committed pages that are still in the
  ``-wal`` file; the backup API reads through a normal read transaction, so it
  sees exactly one committed state and never takes the write lock (a scrape or
  scoring run keeps writing while it runs).
- ``resumes/`` and ``applications/`` — the uploaded resume PDFs and the tailored
  drafts, every profile's.
- ``manifest.json`` — format version, app version, creation time, counts.

Backups are written to a folder the user picks (``<data_dir>/backups`` by
default). Pointing it at a Google Drive / iCloud / Dropbox synced folder gives
off-machine copies with no cloud API: the sync client uploads the finished zip.
Zips are written to a ``.part`` file and renamed, so a sync client never picks up
half a backup. The live ``jobs.db`` must never sit in a synced folder: sync tools
copy SQLite's ``-wal``/``-shm`` side files out of step and corrupt it.

Modules: ``settings`` (the machine-local folder / schedule), ``archive`` (make,
list, validate and prune zips), ``schedule`` (the launch-time automatic backup),
``restore`` (swap a backup in). ``_core`` holds what they share.
"""

from job_applier.backup._core import (
    DB_NAME,
    KIND_AUTO,
    KIND_MANUAL,
    KIND_PRE_RESTORE,
    KINDS,
    MANIFEST_NAME,
    BackupBusy,
    BackupError,
    BackupInfo,
)
from job_applier.backup.archive import create_backup, inspect_backup, list_backups, prune_auto_backups
from job_applier.backup.restore import RestoreResult, restore_backup
from job_applier.backup.schedule import auto_backup_due, maybe_auto_backup, start_auto_backup_thread
from job_applier.backup.settings import BackupSettings, default_folder, read_settings, update_settings

__all__ = [
    "DB_NAME",
    "KINDS",
    "KIND_AUTO",
    "KIND_MANUAL",
    "KIND_PRE_RESTORE",
    "MANIFEST_NAME",
    "BackupBusy",
    "BackupError",
    "BackupInfo",
    "BackupSettings",
    "RestoreResult",
    "auto_backup_due",
    "create_backup",
    "default_folder",
    "inspect_backup",
    "list_backups",
    "maybe_auto_backup",
    "prune_auto_backups",
    "read_settings",
    "restore_backup",
    "start_auto_backup_thread",
    "update_settings",
]
