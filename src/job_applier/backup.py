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

Restoring replaces the current data wholesale, after saving a ``pre-restore``
backup of it. The backup settings themselves are machine-local (a folder path
from another machine means nothing here), so restore carries this machine's
values over into the restored DB.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Optional

from job_applier import __version__
from job_applier.config import settings

log = logging.getLogger(__name__)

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

# ---- machine-local settings (AppSetting keys) ------------------------------

BACKUP_DIR_KEY = "backup_dir"
BACKUP_FREQUENCY_KEY = "backup_frequency"
BACKUP_KEEP_KEY = "backup_keep"
LAST_AUTO_BACKUP_KEY = "backup_last_auto_at"
#: Never copied out of a restored DB: they describe this machine, not the data.
MACHINE_LOCAL_KEYS = (BACKUP_DIR_KEY, BACKUP_FREQUENCY_KEY, BACKUP_KEEP_KEY, LAST_AUTO_BACKUP_KEY)

FREQUENCIES = {"off": None, "daily": timedelta(days=1), "weekly": timedelta(days=7)}
DEFAULT_FREQUENCY = "off"
DEFAULT_KEEP = 5
MIN_KEEP = 1
MAX_KEEP = 50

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


@dataclass
class BackupSettings:
    folder: str
    default_folder: str
    frequency: str
    keep: int
    last_auto_at: Optional[str]


# ---- settings ---------------------------------------------------------------


def default_folder() -> Path:
    return settings.data_dir / "backups"


def read_settings() -> BackupSettings:
    """The backup settings, parsed defensively (they're strings in the DB)."""
    values = _read_app_settings(settings.db_path, MACHINE_LOCAL_KEYS)
    frequency = values.get(BACKUP_FREQUENCY_KEY) or DEFAULT_FREQUENCY
    if frequency not in FREQUENCIES:
        frequency = DEFAULT_FREQUENCY
    try:
        keep = int(values.get(BACKUP_KEEP_KEY) or DEFAULT_KEEP)
    except ValueError:
        keep = DEFAULT_KEEP
    keep = min(max(keep, MIN_KEEP), MAX_KEEP)
    return BackupSettings(
        folder=values.get(BACKUP_DIR_KEY) or str(default_folder()),
        default_folder=str(default_folder()),
        frequency=frequency,
        keep=keep,
        last_auto_at=values.get(LAST_AUTO_BACKUP_KEY),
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
            _check_writable(path)
            updates[BACKUP_DIR_KEY] = str(path)
        else:
            updates[BACKUP_DIR_KEY] = None
    if frequency is not None:
        if frequency not in FREQUENCIES:
            raise BackupError(f"Unknown backup frequency: {frequency!r}.")
        updates[BACKUP_FREQUENCY_KEY] = frequency
    if keep is not None:
        if not MIN_KEEP <= keep <= MAX_KEEP:
            raise BackupError(f"Keep between {MIN_KEEP} and {MAX_KEEP} automatic backups.")
        updates[BACKUP_KEEP_KEY] = str(keep)
    _write_app_settings(settings.db_path, updates)
    return read_settings()


def _check_writable(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".job-applier-write-test-{uuid.uuid4().hex}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise BackupError(f"Can't write to {folder}: {exc.strerror or exc}") from exc


def _read_app_settings(db_path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    # Raw sqlite rather than the ORM: restore needs the same read/write against a
    # DB that isn't the engine's, and AppSetting isn't profile-scoped anyway.
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(db_path)
    try:
        if not _has_table(conn, "appsetting"):
            return {}
        marks = ",".join("?" * len(keys))
        rows = conn.execute(
            f"SELECT key, value FROM appsetting WHERE key IN ({marks})", keys
        ).fetchall()
        return {k: v for k, v in rows}
    finally:
        conn.close()


def _write_app_settings(db_path: Path, values: dict[str, Optional[str]]) -> None:
    """Upsert ``values`` into ``appsetting``; a ``None`` value deletes the key."""
    if not values:
        return
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS appsetting "
                "(key VARCHAR NOT NULL PRIMARY KEY, value VARCHAR NOT NULL)"
            )
            for key, value in values.items():
                if value is None:
                    conn.execute("DELETE FROM appsetting WHERE key = ?", (key,))
                else:
                    conn.execute(
                        "INSERT INTO appsetting (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, value),
                    )
    finally:
        conn.close()


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


# ---- create -----------------------------------------------------------------


def create_backup(kind: str = KIND_MANUAL, folder: Optional[Path] = None) -> BackupInfo:
    """Write a backup zip to ``folder`` (the configured folder by default).

    Raises:
        BackupBusy: another backup or restore is running.
        BackupError: there's no database yet or the folder can't be written.
    """
    if not _lock.acquire(blocking=False):
        raise BackupBusy("A backup or restore is already in progress.")
    try:
        return _create_backup_locked(kind, folder)
    finally:
        _lock.release()


def _create_backup_locked(kind: str, folder: Optional[Path]) -> BackupInfo:
    if kind not in KINDS:
        raise ValueError(f"unknown backup kind {kind!r}")
    if not settings.db_path.exists():
        raise BackupError("There's no database to back up yet.")
    folder = folder or Path(read_settings().folder)
    _check_writable(folder)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    name = f"{FILE_PREFIX}{kind}-{stamp}.zip"
    dest = folder / name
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
    finally:
        snapshot.unlink(missing_ok=True)
    return _info_from_manifest(dest, manifest)


def _snapshot_db(src_path: Path, dest_path: Path) -> None:
    src = sqlite3.connect(src_path, timeout=30)
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)
        # The copy keeps the source's WAL mode; flip it so the snapshot is one
        # self-contained file inside the zip.
        dest.execute("PRAGMA journal_mode=DELETE")
    finally:
        dest.close()
        src.close()


def _db_counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        counts: dict[str, int] = {}
        for label, table in (
            ("jobs", "jobposting"),
            ("profiles", "searchprofile"),
            ("applications", "application"),
        ):
            if _has_table(conn, table):
                counts[label] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return counts
    finally:
        conn.close()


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
                    kind=_kind_from_name(path.name),
                    created_at=None,
                    app_version=None,
                    size_bytes=_size(path),
                    error=str(exc),
                )
            )
    out.sort(key=lambda b: (b.created_at or "", b.filename), reverse=True)
    return out


def inspect_backup(path: Path) -> BackupInfo:
    """Validate ``path`` as a restorable backup and describe it.

    Raises:
        BackupError: it isn't a zip, has no valid manifest, holds an unsafe or
            unexpected entry, or was made by a newer version of the app.
    """
    path = Path(path).expanduser()
    if not path.is_file():
        raise BackupError(f"No backup file at {path}.")
    try:
        with zipfile.ZipFile(path) as zf:
            manifest = _validate_zip(zf)
    except zipfile.BadZipFile as exc:
        raise BackupError("That file isn't a job-applier backup (not a zip file).") from exc
    except OSError as exc:
        raise BackupError(f"Couldn't read {path.name}: {exc.strerror or exc}") from exc
    return _info_from_manifest(path, manifest)


def _validate_zip(zf: zipfile.ZipFile) -> dict:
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
    return BackupInfo(
        path=str(path),
        filename=path.name,
        kind=kind if kind in KINDS else _kind_from_name(path.name),
        created_at=manifest.get("created_at") if isinstance(manifest.get("created_at"), str) else None,
        app_version=manifest.get("app_version"),
        size_bytes=_size(path),
        counts={k: v for k, v in counts.items() if isinstance(v, int)} if isinstance(counts, dict) else {},
    )


def _kind_from_name(name: str) -> str:
    for kind in KINDS:
        if name.startswith(f"{FILE_PREFIX}{kind}-"):
            return kind
    return KIND_MANUAL


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# ---- prune / automatic --------------------------------------------------------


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


def auto_backup_due(cfg: BackupSettings, now: Optional[datetime] = None) -> bool:
    interval = FREQUENCIES.get(cfg.frequency)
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
        _write_app_settings(
            settings.db_path, {LAST_AUTO_BACKUP_KEY: datetime.now(timezone.utc).isoformat()}
        )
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


# ---- restore ------------------------------------------------------------------


@dataclass
class RestoreResult:
    restored: BackupInfo
    safety_backup: Optional[BackupInfo]


def restore_backup(path: Path) -> RestoreResult:
    """Replace the current data with the backup at ``path``.

    Order: validate and extract into a staging dir next to the data, save a
    ``pre-restore`` backup of the current data, then close the DB engine and swap
    the DB, resumes and drafts in. A failure during the swap puts the old files
    back. Afterwards the schema is migrated forward and the startup fix-ups run,
    exactly as on a normal launch. The caller makes sure no background task is
    running.

    Raises:
        BackupBusy: another backup or restore is running.
        BackupError: the file isn't a valid backup, or the swap failed (the old
            data is back in place).
    """
    info = inspect_backup(path)
    if not _lock.acquire(blocking=False):
        raise BackupBusy("A backup or restore is already in progress.")
    try:
        staging = settings.data_dir / f".restore-{uuid.uuid4().hex}"
        try:
            _extract(Path(path), staging)
            staged_db = staging / DB_NAME
            _check_db(staged_db)
            _rewrite_resume_paths(staged_db)
            local = _read_app_settings(settings.db_path, MACHINE_LOCAL_KEYS)
            _write_app_settings(
                staged_db, {k: local.get(k) for k in MACHINE_LOCAL_KEYS}
            )
            safety = (
                _create_backup_locked(KIND_PRE_RESTORE, None)
                if settings.db_path.exists()
                else None
            )
            _swap_in(staging)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    finally:
        _lock.release()
    _after_restore()
    return RestoreResult(restored=info, safety_backup=safety)


def _extract(path: Path, staging: Path) -> None:
    staging.mkdir(parents=True)
    root = staging.resolve()
    try:
        with zipfile.ZipFile(path) as zf:
            _validate_zip(zf)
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
    except zipfile.BadZipFile as exc:
        raise BackupError("That backup is damaged and can't be read.") from exc
    except OSError as exc:
        raise BackupError(f"Couldn't unpack the backup: {exc.strerror or exc}") from exc


def _check_db(db_path: Path) -> None:
    try:
        conn = sqlite3.connect(db_path)
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
            ok = result is not None and result[0] == "ok"
            ok = ok and _has_table(conn, "jobposting")
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise BackupError("The database in that backup is damaged.") from exc
    if not ok:
        raise BackupError("The database in that backup is damaged.")


def _rewrite_resume_paths(db_path: Path) -> None:
    """``Resume.pdf_path`` is absolute, so a backup from another machine (or
    another data dir) points at a folder that doesn't exist here. Resumes are
    stored flat under ``resumes_dir`` by a generated name, so the file name is
    what identifies one."""
    conn = sqlite3.connect(db_path)
    try:
        if not _has_table(conn, "resume"):
            return
        with conn:
            rows = conn.execute("SELECT id, pdf_path FROM resume").fetchall()
            for rid, pdf_path in rows:
                name = PurePosixPath(str(pdf_path).replace("\\", "/")).name
                conn.execute(
                    "UPDATE resume SET pdf_path = ? WHERE id = ?",
                    (str(settings.resumes_dir / name), rid),
                )
    finally:
        conn.close()


def _db_files(db_path: Path) -> list[Path]:
    return [db_path, db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-shm")]


def _swap_in(staging: Path) -> None:
    """Move the staged DB, resumes and drafts into place. The current ones are
    moved aside first and put back if any step fails."""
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
        for sub, dest in (("resumes", settings.resumes_dir), ("applications", settings.applications_dir)):
            src = staging / sub
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.move(str(src), str(dest))
            else:
                dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        for f in _db_files(settings.db_path):
            f.unlink(missing_ok=True)
        for target in (settings.resumes_dir, settings.applications_dir):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
        for original, dest in moved:
            shutil.move(str(dest), str(original))
        shutil.rmtree(aside, ignore_errors=True)
        raise BackupError(f"Restore failed and your data was left as it was: {exc.strerror or exc}") from exc
    shutil.rmtree(aside, ignore_errors=True)


def _after_restore() -> None:
    """Bring the restored DB up to this version's schema and run the same
    fix-ups a normal launch does."""
    from job_applier import profiles
    from job_applier.models.db import create_db_and_tables
    from job_applier.sources.refresh import seed_if_empty

    create_db_and_tables()
    profiles.adopt_legacy_drafts()
    seed_if_empty()
