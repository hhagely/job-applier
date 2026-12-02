"""Replacing the current data with a backup.

Restoring replaces the data wholesale, after saving a ``pre-restore`` backup of
it. The backup settings are machine-local (a folder path from another machine
means nothing here), so restore carries this machine's values over instead of
taking the backup's. The caller keeps background tasks out for the duration
(``tasks.exclusive``); this module keeps other backups out (the backup lock).
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NoReturn, Optional

from job_applier.backup._core import (
    DB_NAME,
    KIND_PRE_RESTORE,
    MANIFEST_NAME,
    BackupError,
    BackupInfo,
    connect,
    exclusive,
    has_table,
)
from job_applier.backup.archive import ZIP_READ_ERRORS, create_backup_locked, inspect_backup, validate_zip
from job_applier.backup.settings import read_machine_local, write_values
from job_applier import drafts
from job_applier.config import settings
from job_applier.models.db import JobPosting, Resume

log = logging.getLogger(__name__)


@dataclass
class RestoreResult:
    restored: BackupInfo
    safety_backup: Optional[BackupInfo]


def restore_backup(path: Path) -> RestoreResult:
    """Replace the current data with the backup at ``path``.

    Order: validate and extract into a staging dir next to the data, clean the
    staged drafts as ``drafts.save_markdown`` would (see
    ``drafts.clean_draft_tree``), save a
    ``pre-restore`` backup of the current data, then close the DB engine and swap
    the DB, resumes and drafts in. A failure during the swap puts the old files
    back. Afterwards the schema is migrated forward and the startup fix-ups run,
    exactly as on a normal launch.

    Raises:
        BackupBusy: another backup or restore is running.
        BackupError: the file isn't a valid backup, the swap failed (the old data
            is back in place), or the restored data couldn't be upgraded (the
            message names the safety backup to go back to).
    """
    from job_applier import startup
    from job_applier.models import db

    info = inspect_backup(path)
    with exclusive():
        staging = settings.data_dir / f".restore-{uuid.uuid4().hex}"
        try:
            _extract(Path(path), staging)
            staged_db = staging / DB_NAME
            _check_db(staged_db)
            _rewrite_resume_paths(staged_db)
            # Drafts get sent to employers; one from a backup skipped the
            # save_markdown choke point, so it goes through the same cleaning.
            drafts.clean_draft_tree(staging / "applications")
            local = read_machine_local()
            safety = (
                create_backup_locked(KIND_PRE_RESTORE, None) if settings.db_path.exists() else None
            )
            _swap_in(staging)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        # A request that ran while the files moved may have opened a fresh engine
        # on the old file; drop it so nothing keeps writing to the replaced DB.
        db.dispose_engine()
        try:
            startup.prepare_data()
            write_values(local)
        except Exception as exc:  # noqa: BLE001 - the swap is done; say so instead of a bare 500
            where = (
                f" Your previous data is saved in {safety.path}; restore it to go back."
                if safety
                else ""
            )
            raise BackupError(
                f"The backup was restored, but upgrading it for this version failed: {exc}.{where}"
            ) from exc
    return RestoreResult(restored=info, safety_backup=safety)


def _extract(path: Path, staging: Path) -> None:
    staging.mkdir(parents=True)
    root = staging.resolve()
    try:
        with zipfile.ZipFile(path) as zf:
            validate_zip(zf)
            for member in zf.infolist():
                if member.filename == MANIFEST_NAME:
                    continue
                target = (staging / member.filename).resolve()
                if not target.is_relative_to(root):
                    raise BackupError("That backup contains an unexpected file; not restoring it.")
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except ZIP_READ_ERRORS as exc:
        raise BackupError("That backup is damaged and can't be read.") from exc
    except OSError as exc:
        raise BackupError(f"Couldn't unpack the backup: {exc.strerror or exc}") from exc


def _check_db(db_path: Path) -> None:
    try:
        with connect(db_path) as conn:
            result = conn.execute("PRAGMA quick_check").fetchone()
            ok = result is not None and result[0] == "ok"
            ok = ok and has_table(conn, JobPosting.__tablename__)
    except sqlite3.DatabaseError as exc:
        raise BackupError("The database in that backup is damaged.") from exc
    if not ok:
        raise BackupError("The database in that backup is damaged.")


def _rewrite_resume_paths(db_path: Path) -> None:
    """``Resume.pdf_path`` is absolute, so a backup from another machine (or
    another data dir) points at a folder that doesn't exist here. Resumes are
    stored flat under ``resumes_dir`` by a generated name, so the file name is
    what identifies one."""
    table = Resume.__tablename__
    with connect(db_path) as conn:
        if not has_table(conn, table):
            return
        with conn:
            rows = conn.execute(f"SELECT id, pdf_path FROM {table}").fetchall()
            for rid, pdf_path in rows:
                name = PurePosixPath(str(pdf_path).replace("\\", "/")).name
                conn.execute(
                    f"UPDATE {table} SET pdf_path = ? WHERE id = ?",
                    (str(settings.resumes_dir / name), rid),
                )


def _db_files(db_path: Path) -> list[Path]:
    return [
        db_path,
        db_path.with_name(db_path.name + "-wal"),
        db_path.with_name(db_path.name + "-shm"),
    ]


def _swap_in(staging: Path) -> None:
    """Move the staged DB, resumes and drafts into place. The current ones are
    moved aside first and put back if any step fails.

    Raises:
        BackupError: the swap failed; the original files are back in place.
    """
    from job_applier.models import db

    db.dispose_engine()
    aside = settings.data_dir / f".pre-restore-{uuid.uuid4().hex}"
    aside.mkdir(parents=True)
    moved: list[tuple[Path, Path]] = []  # (original location, aside location)

    def move_aside(path: Path) -> None:
        if path.exists():
            dest = aside / f"{len(moved)}-{path.name}"
            shutil.move(str(path), str(dest))
            moved.append((path, dest))

    try:
        for f in _db_files(settings.db_path):
            move_aside(f)
        move_aside(settings.resumes_dir)
        move_aside(settings.applications_dir)

        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staging / DB_NAME), str(settings.db_path))
        for sub, dest in (
            ("resumes", settings.resumes_dir),
            ("applications", settings.applications_dir),
        ):
            src = staging / sub
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.move(str(src), str(dest))
            else:
                dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _roll_back(moved, aside, exc)
    shutil.rmtree(aside, ignore_errors=True)


def _roll_back(moved: list[tuple[Path, Path]], aside: Path, cause: OSError) -> NoReturn:
    """Put the moved-aside originals back after a failed swap, then raise.

    Each move back is attempted on its own, so one that fails (a file still held
    open on Windows, say) doesn't stop the rest. If any fail, ``aside`` is kept
    and the error names it: that folder is then the only copy of those files.

    Raises:
        BackupError: always; says whether the original data is back in place.
    """
    for f in _db_files(settings.db_path):
        f.unlink(missing_ok=True)
    for target in (settings.resumes_dir, settings.applications_dir):
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    stuck: list[str] = []
    for original, dest in moved:
        try:
            shutil.move(str(dest), str(original))
        except OSError as exc:
            log.error("couldn't put %s back at %s: %s", dest, original, exc)
            stuck.append(original.name)
    reason = cause.strerror or cause
    if stuck:
        raise BackupError(
            f"Restore failed ({reason}), and some of your current data couldn't be put "
            f"back ({', '.join(stuck)}). It's safe in {aside}; move it back to "
            f"{settings.data_dir} before using the app."
        ) from cause
    shutil.rmtree(aside, ignore_errors=True)
    raise BackupError(f"Restore failed and your data was left as it was: {reason}") from cause
