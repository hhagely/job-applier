"""``startup.prepare_data`` runs under a data-dir lock, so two backends starting
on one fresh data dir don't both create the same table or seed the same rows."""

from __future__ import annotations

import errno
import os
import sys
import threading

import pytest
from typer.testing import CliRunner
from sqlmodel import Session, func, select

from job_applier import cli, startup
from job_applier.models import db
from job_applier.models.db import SourceSlug
from job_applier.sources import seeding


@pytest.fixture(autouse=True)
def _fresh_data_dir(tmp_path, monkeypatch):
    """A data dir no other test has prepared, so both runs meet a missing schema
    and empty seed tables. The session-wide isolation dir is shared, and earlier
    tests have already run prepare_data on it."""
    from job_applier.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "db_path", tmp_path / "jobs.db")
    monkeypatch.setattr(settings, "resumes_dir", tmp_path / "resumes")
    monkeypatch.setattr(settings, "applications_dir", tmp_path / "applications")
    monkeypatch.setattr(db, "_engine", None)
    yield
    db.dispose_engine()


def _slug_count() -> int:
    with Session(db.engine()) as session:
        return session.exec(select(func.count()).select_from(SourceSlug)).one()


def _line_up_schema_creation(monkeypatch) -> None:
    """Line both runs up at the first check-then-write step so, without the lock,
    each would find the tables missing and try to create them.

    With the lock in place the second run can't reach the barrier until the
    first is done, so the first gives up waiting after a second and goes ahead.
    """
    barrier = threading.Barrier(2)
    real_create = db.create_db_and_tables

    def create_once_lined_up() -> None:
        try:
            barrier.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        real_create()

    monkeypatch.setattr(db, "create_db_and_tables", create_once_lined_up)


def _run_concurrently(*targets) -> list[BaseException]:
    errors: list[BaseException] = []

    def run(target) -> None:
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 - reported to the main thread below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(t,)) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return errors


def _assert_seeded_once() -> None:
    with Session(db.engine()) as session:
        seeded = {
            (row.source, row.slug.lower()) for row in session.exec(select(SourceSlug))
        }
    assert _slug_count() == len(seeded) > 0
    # A third run finds nothing left to do.
    assert seeding.seed_if_empty() == 0


def test_concurrent_prepare_data_both_succeed_with_one_seed(monkeypatch):
    _line_up_schema_creation(monkeypatch)
    assert _run_concurrently(startup.prepare_data, startup.prepare_data) == []
    _assert_seeded_once()


def test_cli_init_alongside_prepare_data_seeds_once(monkeypatch):
    _line_up_schema_creation(monkeypatch)
    assert _run_concurrently(cli.init, startup.prepare_data) == []
    _assert_seeded_once()


def test_cli_init_reports_what_prepare_data_did():
    result = CliRunner().invoke(cli.app, ["init"])
    assert result.exit_code == 0, result.output
    assert f"Seeded {_slug_count()} source slugs" in result.output
    # A fresh data dir has no legacy drafts to move.
    assert "Moved" not in result.output


@pytest.mark.parametrize("command", ["init", "ingest", "prune", "dedupe-jd"])
def test_cli_lock_timeout_exits_cleanly(monkeypatch, command):
    monkeypatch.setattr(startup, "LOCK_TIMEOUT_SECONDS", 0.3)
    with startup.data_dir_lock():
        result = CliRunner().invoke(cli.app, [command])
    assert result.exit_code == 1
    assert ".startup.lock" in result.output
    # Exited via typer.Exit, not an uncaught StartupLockTimeout.
    assert isinstance(result.exception, SystemExit)


def test_waiter_times_out_with_a_clear_message():
    with startup.data_dir_lock():
        with pytest.raises(startup.StartupLockTimeout, match=r"\.startup\.lock"):
            with startup.data_dir_lock(timeout=0.3):
                pass


def test_lock_is_released_after_a_failed_run(monkeypatch):
    def broken() -> None:
        raise RuntimeError("migration failed")

    monkeypatch.setattr(db, "create_db_and_tables", broken)
    with pytest.raises(RuntimeError, match="migration failed"):
        startup.prepare_data()
    with startup.data_dir_lock(timeout=0.3):
        pass


class _FakeMsvcrt:
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self, err: int | None) -> None:
        self.err = err

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        if self.err is not None:
            raise OSError(self.err, os.strerror(self.err))


@pytest.fixture
def _on_windows(monkeypatch, tmp_path):
    """Run ``_try_lock``'s Windows branch with a fake ``msvcrt``; yields an fd."""
    monkeypatch.setattr(startup.sys, "platform", "win32")
    fd = os.open(tmp_path / "lockfile", os.O_RDWR | os.O_CREAT, 0o600)
    yield fd
    os.close(fd)


def _use_msvcrt(monkeypatch, err: int | None) -> None:
    monkeypatch.setitem(sys.modules, "msvcrt", _FakeMsvcrt(err))


@pytest.mark.parametrize("err", [errno.EACCES, errno.EDEADLK])
def test_windows_contention_reads_as_held(monkeypatch, _on_windows, err):
    _use_msvcrt(monkeypatch, err)
    assert startup._try_lock(_on_windows) is False


def test_windows_lock_success(monkeypatch, _on_windows):
    _use_msvcrt(monkeypatch, None)
    assert startup._try_lock(_on_windows) is True


def test_windows_other_lock_error_propagates(monkeypatch, _on_windows):
    _use_msvcrt(monkeypatch, errno.EBADF)
    with pytest.raises(OSError) as info:
        startup._try_lock(_on_windows)
    assert info.value.errno == errno.EBADF
