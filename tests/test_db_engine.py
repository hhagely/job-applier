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
    """Switching to WAL needs a lock, so it must run after the busy timeout is
    set. The driver's own timeout is zeroed here so busy_timeout is the only
    wait: in the old order the switch failed at once while another process
    (a second backend starting up) held the file."""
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
