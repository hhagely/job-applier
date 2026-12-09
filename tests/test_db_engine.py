"""SQLite engine hardening: WAL journal mode + a busy timeout on every connection.

Regression guard for the "database is locked" 500s. SQLite defaults to
busy_timeout=0 and a rollback journal, so any write-lock contention (the
background scorer/ingest writing while a request commits, or the synchronous
suggest-roles endpoint holding its transaction open across the ~45s LLM call)
raised an uncaught OperationalError that surfaced as an opaque HTTP 500. The
engine now sets WAL + a 30s busy timeout via a connect-time PRAGMA hook.
"""

from __future__ import annotations


def _fresh_engine(tmp_path, monkeypatch):
    from job_applier import models
    from job_applier.config import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "engine.db")
    monkeypatch.setattr(models.db, "_engine", None)
    return models.db.engine()


def test_engine_uses_wal_and_busy_timeout(tmp_path, monkeypatch):
    eng = _fresh_engine(tmp_path, monkeypatch)
    with eng.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() >= 30000


def test_busy_timeout_applies_to_a_second_connection(tmp_path, monkeypatch):
    """The PRAGMA runs on every new pooled connection, not just the first — so a
    contending writer waits for the lock instead of erroring immediately."""
    eng = _fresh_engine(tmp_path, monkeypatch)
    with eng.connect() as first, eng.connect() as second:
        assert first.exec_driver_sql("PRAGMA busy_timeout").scalar() >= 30000
        assert second.exec_driver_sql("PRAGMA busy_timeout").scalar() >= 30000


def test_wal_switch_waits_for_a_held_lock(tmp_path, monkeypatch):
    """The first connection to a file another process holds (a second backend
    starting up) waits for it rather than failing. The driver's own timeout is
    zeroed so its default wait can't be what saves it."""
    import sqlite3
    import threading

    from job_applier import models
    from job_applier.config import settings

    db_path = tmp_path / "held.db"
    holder = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN EXCLUSIVE")
    holder.execute("CREATE TABLE t (x)")
    release = threading.Timer(1.0, lambda: holder.execute("COMMIT"))
    release.start()

    real_create_engine = models.db.create_engine

    def no_driver_timeout(url, **kwargs):  # noqa: ANN001, ANN202
        return real_create_engine(url, connect_args={"timeout": 0}, **kwargs)

    monkeypatch.setattr(models.db, "create_engine", no_driver_timeout)
    monkeypatch.setattr(settings, "db_path", db_path)
    monkeypatch.setattr(models.db, "_engine", None)
    try:
        with models.db.engine().connect() as conn:
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000
    finally:
        release.join()
        holder.close()
        models.db.dispose_engine()


def test_busy_timeout_is_set_before_the_wal_switch(tmp_path, monkeypatch):
    """Switching to WAL needs a lock too, so the timeout must already be in
    force when it runs; before it's set the switch gets only the driver's
    default wait."""
    from job_applier import models

    seen = []
    real_switch = models.db._switch_to_wal

    def spy(cur):  # noqa: ANN001, ANN202
        seen.append(cur.execute("PRAGMA busy_timeout").fetchone()[0])
        real_switch(cur)

    monkeypatch.setattr(models.db, "_switch_to_wal", spy)
    eng = _fresh_engine(tmp_path, monkeypatch)
    with eng.connect():
        pass

    assert seen == [30000]


class _ScriptedCursor:
    """Raises the scripted errors in turn from execute(), then succeeds."""

    def __init__(self, errors):  # noqa: ANN001
        self.errors = list(errors)
        self.calls = 0

    def execute(self, _sql):  # noqa: ANN001, ANN202
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)


def test_wal_switch_retries_a_lock_until_it_clears(monkeypatch):
    import sqlite3

    from job_applier import models

    monkeypatch.setattr(models.db.time, "sleep", lambda _s: None)
    cur = _ScriptedCursor([sqlite3.OperationalError("database is locked")] * 2)

    models.db._switch_to_wal(cur)

    assert cur.calls == 3


def test_wal_switch_raises_other_errors_at_once(monkeypatch):
    import sqlite3

    import pytest

    from job_applier import models

    monkeypatch.setattr(models.db.time, "sleep", lambda _s: None)
    cur = _ScriptedCursor([sqlite3.OperationalError("disk I/O error")])

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        models.db._switch_to_wal(cur)
    assert cur.calls == 1


def test_wal_switch_gives_up_at_the_deadline(monkeypatch):
    import sqlite3

    import pytest

    from job_applier import models

    monkeypatch.setattr(models.db.time, "sleep", lambda _s: None)
    monkeypatch.setattr(models.db, "_BUSY_TIMEOUT_MS", 0)
    cur = _ScriptedCursor([sqlite3.OperationalError("database is locked")] * 100)

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        models.db._switch_to_wal(cur)
    assert cur.calls == 1
