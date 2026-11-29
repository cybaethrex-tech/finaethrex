"""connect(): WAL and busy_timeout on file databases, checked after being set."""

import sqlite3
import time

import pytest

from finaethrex.store import ConnectionSetupError, Store, connect, migrate
from finaethrex.store.db import BUSY_TIMEOUT_MS, is_memory, require_pragma
from tests.store.helpers import T0


def pragma(conn, name):
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


@pytest.mark.parametrize("as_str", [True, False])
def test_file_database_uses_wal_and_busy_timeout(tmp_path, as_str):
    path = tmp_path / "store.db"
    conn = connect(str(path) if as_str else path)
    assert pragma(conn, "journal_mode") == "wal"
    assert pragma(conn, "busy_timeout") == BUSY_TIMEOUT_MS == 5000
    assert pragma(conn, "foreign_keys") == 1
    assert pragma(conn, "recursive_triggers") == 1
    migrate(conn, T0)
    Store(conn).start_run(T0)
    conn.close()


def test_wal_persists_and_a_second_connection_reads(tmp_path):
    path = tmp_path / "store.db"
    writer = connect(path)
    migrate(writer, T0)
    Store(writer).start_run(T0)
    reader = connect(path)
    assert pragma(reader, "journal_mode") == "wal"
    assert reader.execute("SELECT count(*) FROM runs").fetchone() == (1,)
    writer.close()
    reader.close()


def test_in_memory_database_skips_wal():
    conn = connect(":memory:")
    assert pragma(conn, "journal_mode") == "memory"
    assert pragma(conn, "busy_timeout") == 5000


@pytest.mark.parametrize(
    ("path", "expected"),
    [(":memory:", True), ("", True), ("store.db", False), ("memory.db", False)],
)
def test_is_memory(path, expected):
    assert is_memory(path) is expected


def test_a_pragma_that_did_not_take_effect_is_reported():
    """An in-memory database cannot use WAL: the check must notice, not trust the SET."""
    conn = sqlite3.connect(":memory:", timeout=0)
    conn.execute("PRAGMA journal_mode = WAL")
    with pytest.raises(ConnectionSetupError, match="journal_mode is 'memory', expected 'wal'"):
        require_pragma(conn, "journal_mode", "wal")
    with pytest.raises(ConnectionSetupError, match="busy_timeout is 0, expected 5000"):
        require_pragma(conn, "busy_timeout", 5000)


def test_busy_timeout_waits_for_a_lock_before_failing(tmp_path):
    path = tmp_path / "store.db"
    a = connect(path)
    migrate(a, T0)
    b = connect(path)
    b.execute("PRAGMA busy_timeout = 200")  # shortened from 5000 to keep the test fast
    a.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        b.execute("BEGIN IMMEDIATE")
    assert time.monotonic() - started >= 0.15
    a.execute("ROLLBACK")
    b.execute("BEGIN IMMEDIATE")  # free again
    b.execute("ROLLBACK")


def test_a_connection_can_be_shared_across_threads_when_asked():
    import threading

    from finaethrex.store import connect as open_db

    shared = open_db(":memory:", check_same_thread=False)
    default = open_db(":memory:")
    errors = []

    def use(conn):
        try:
            conn.execute("SELECT 1").fetchone()
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)

    for conn in (shared, default):
        t = threading.Thread(target=use, args=(conn,))
        t.start()
        t.join()
    assert errors == ["ProgrammingError"]  # only the default connection refuses
    shared.close()
    default.close()
