"""Making, listing, validating and pruning backup zips."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Optional

from job_applier import __version__
from job_applier.backup._core import (
    APPLICATIONS_PREFIX,
    BACKUP_FORMAT,
    DB_NAME,
    FILE_PREFIX,
    KIND_AUTO,
    KIND_MANUAL,
    KINDS,
    MANIFEST_NAME,
    RESUMES_PREFIX,
    BackupError,
    BackupInfo,
    connect,
    exclusive,
    file_size,
    has_table,
    kind_from_name,
)
from job_applier.backup.settings import check_writable, read_settings
from job_applier.config import settings
from job_applier.models.db import Application, JobPosting, SearchProfile

log = logging.getLogger(__name__)

#: What reading a damaged or unusual zip raises besides BadZipFile: an encrypted
#: member (RuntimeError), an unsupported compression method (NotImplementedError),
#: corrupt deflate data (zlib.error / EOFError).
ZIP_READ_ERRORS = (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError)

# ---- create -----------------------------------------------------------------


def create_backup(kind: str = KIND_MANUAL, folder: Optional[Path] = None) -> BackupInfo:
    """Write a backup zip to ``folder`` (the configured folder by default).

    Raises:
        BackupBusy: another backup or restore is running.
        BackupError: there's no database yet, the folder can't be written, or
            the database couldn't be snapshotted.
        ValueError: ``kind`` isn't one of ``KINDS``.
    """
    with exclusive():
        return create_backup_locked(kind, folder)


def create_backup_locked(kind: str, folder: Optional[Path]) -> BackupInfo:
    """``create_backup`` for a caller already holding the backup lock (restore,
    for its safety backup)."""
    if kind not in KINDS:
        raise ValueError(f"unknown backup kind {kind!r}")
    if not settings.db_path.exists():
        raise BackupError("There's no database to back up yet.")
    folder = folder or Path(read_settings().folder)
    check_writable(folder)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    dest = folder / f"{FILE_PREFIX}{kind}-{stamp}.zip"
    n = 1
    while dest.exists():
        n += 1
        dest = folder / f"{FILE_PREFIX}{kind}-{stamp}-{n}.zip"

    part = dest.with_name(dest.name + ".part")
    snapshot = folder / f".{FILE_PREFIX}snapshot-{uuid.uuid4().hex}.db"
    try:
        _snapshot_db(settings.db_path, snapshot)
        counts = _db_counts(snapshot)
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot, DB_NAME)
            counts["resumes"] = _zip_dir(zf, settings.resumes_dir, RESUMES_PREFIX)
            counts["draft_files"] = _zip_dir(zf, settings.applications_dir, APPLICATIONS_PREFIX)
            manifest = {
                "format": BACKUP_FORMAT,
                "app_version": __version__,
                "created_at": now.isoformat(),
                "kind": kind,
                "counts": counts,
            }
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
        part.replace(dest)
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise BackupError(f"Couldn't write the backup: {exc.strerror or exc}") from exc
    except sqlite3.Error as exc:
        # Not an OSError: a full disk while writing the snapshot, the lock still
        # held after the timeout, or a damaged live database.
        part.unlink(missing_ok=True)
        raise BackupError(f"Couldn't snapshot the database: {exc}") from exc
    finally:
        snapshot.unlink(missing_ok=True)
    return _info_from_manifest(dest, manifest)


def _snapshot_db(src_path: Path, dest_path: Path) -> None:
    with connect(src_path, timeout=30) as src, connect(dest_path) as dest:
        src.backup(dest)
        # The copy keeps the source's WAL mode; flip it so the snapshot is one
        # self-contained file inside the zip.
        dest.execute("PRAGMA journal_mode=DELETE")


def _db_counts(db_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    with connect(db_path) as conn:
        for label, model in (
            ("jobs", JobPosting),
            ("profiles", SearchProfile),
            ("applications", Application),
        ):
            table = model.__tablename__
            if has_table(conn, table):
                counts[label] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return counts


def _zip_dir(zf: zipfile.ZipFile, root: Path, prefix: str) -> int:
    """Add every regular file under ``root`` as ``prefix/<relative path>``.
    Symlinks are skipped: a backup holds the app's own files, nothing they point at."""
    if not root.is_dir():
        return 0
    n = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        zf.write(path, prefix + path.relative_to(root).as_posix())
        n += 1
    return n


# ---- list / inspect ---------------------------------------------------------


def list_backups(folder: Optional[Path] = None) -> list[BackupInfo]:
    """The backups in ``folder`` (the configured one by default), newest first.
    A zip that can't be read is still listed, with ``error`` set."""
    folder = folder or Path(read_settings().folder)
    if not folder.is_dir():
        return []
    out: list[BackupInfo] = []
    for path in folder.glob(f"{FILE_PREFIX}*.zip"):
        try:
            out.append(inspect_backup(path))
        except BackupError as exc:
            out.append(
                BackupInfo(
                    path=str(path),
                    filename=path.name,
                    kind=kind_from_name(path.name),
                    created_at=None,
                    app_version=None,
                    size_bytes=file_size(path),
                    error=str(exc),
                )
            )
    out.sort(key=lambda b: (b.created_at or "", b.filename), reverse=True)
    return out


def inspect_backup(path: Path) -> BackupInfo:
    """Validate ``path`` as a restorable backup and describe it.

    Raises:
        BackupError: it isn't a readable zip, has no valid manifest, holds an
            unsafe or unexpected entry, or was made by a newer version of the app.
    """
    path = Path(path).expanduser()
    if not path.is_file():
        raise BackupError(f"No backup file at {path}.")
    try:
        with zipfile.ZipFile(path) as zf:
            manifest = validate_zip(zf)
    except zipfile.BadZipFile as exc:
        raise BackupError("That file isn't a job-applier backup (not a zip file).") from exc
    except ZIP_READ_ERRORS as exc:
        raise BackupError("That file isn't a readable job-applier backup.") from exc
    except OSError as exc:
        raise BackupError(f"Couldn't read {path.name}: {exc.strerror or exc}") from exc
    return _info_from_manifest(path, manifest)


def validate_zip(zf: zipfile.ZipFile) -> dict:
    """Check the zip's entries and manifest; return the manifest.

    Raises:
        BackupError: see ``inspect_backup``.
    """
    names = zf.namelist()
    if MANIFEST_NAME not in names:
        raise BackupError("That file isn't a job-applier backup (no manifest).")
    if DB_NAME not in names:
        raise BackupError("That backup has no database in it.")
    for info in zf.infolist():
        _check_entry(info)
    try:
        manifest = json.loads(zf.read(MANIFEST_NAME))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupError("That backup's manifest is unreadable.") from exc
    if not isinstance(manifest, dict):
        raise BackupError("That backup's manifest is unreadable.")
    fmt = manifest.get("format")
    if not isinstance(fmt, int) or fmt < 1:
        raise BackupError("That backup's manifest is unreadable.")
    version = manifest.get("app_version")
    parsed = _parse_version(version)
    if parsed is None:
        raise BackupError("That backup's manifest has no valid app version.")
    if fmt > BACKUP_FORMAT or parsed > _parse_version(__version__):  # type: ignore[operator]
        raise BackupError(
            f"That backup was made by job-applier {version}, which is newer than this "
            f"one ({__version__}). Update the app, then restore it."
        )
    return manifest


def _check_entry(info: zipfile.ZipInfo) -> None:
    """Refuse any entry that could land outside the data dir (zip-slip) or that
    the app didn't write: absolute paths, ``..``, backslashes, symlinks."""
    name = info.filename
    bad = BackupError(f"That backup contains an unexpected file ({name!r}); not restoring it.")
    if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise bad
    parts = PurePosixPath(name).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise bad
    # Unix mode bits live in the high 16 bits; 0o120000 is a symlink.
    if (info.external_attr >> 16) & 0o170000 == 0o120000:
        raise bad
    if name in (MANIFEST_NAME, DB_NAME):
        return
    if info.is_dir() and name in (RESUMES_PREFIX, APPLICATIONS_PREFIX):
        return
    if not (name.startswith(RESUMES_PREFIX) or name.startswith(APPLICATIONS_PREFIX)):
        raise bad
    if len(parts) < 2:
        raise bad


def _parse_version(version: object) -> Optional[tuple[int, ...]]:
    if not isinstance(version, str):
        return None
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", version.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def _info_from_manifest(path: Path, manifest: dict) -> BackupInfo:
    counts = manifest.get("counts")
    kind = manifest.get("kind")
    created = manifest.get("created_at")
    return BackupInfo(
        path=str(path),
        filename=path.name,
        kind=kind if kind in KINDS else kind_from_name(path.name),
        created_at=created if isinstance(created, str) else None,
        app_version=manifest.get("app_version"),
        size_bytes=file_size(path),
        counts=(
            {k: v for k, v in counts.items() if isinstance(v, int)}
            if isinstance(counts, dict)
            else {}
        ),
    )


# ---- prune --------------------------------------------------------------------


def prune_auto_backups(folder: Path, keep: int) -> list[Path]:
    """Delete all but the newest ``keep`` automatic backups in ``folder``. Manual
    and pre-restore backups are the user's and are never deleted."""
    autos = sorted(
        folder.glob(f"{FILE_PREFIX}{KIND_AUTO}-*.zip"), key=lambda p: p.name, reverse=True
    )
    removed: list[Path] = []
    for path in autos[keep:]:
        try:
            path.unlink()
            removed.append(path)
        except OSError as exc:
            log.warning("couldn't remove old backup %s: %s", path, exc)
    return removed
