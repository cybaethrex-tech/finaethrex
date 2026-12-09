"""Migration 0015 (owner, 9 Dec 2026): the sign-in record also keeps invites and the
self-setup steps. SQLite cannot change a CHECK in place, so the append-only table is
copied into a new one: every row must survive as it was, the append-only triggers must
be back, and the copy happens in one transaction or not at all.
"""

import sqlite3
from datetime import timedelta

import pytest

from finaethrex.store import SignInResult, Store, StoreError
from finaethrex.store.db import Migration, MigrationError, connect, load_migrations, migrate
from tests.api.helpers import NOW

UP_TO_14 = tuple(m for m in load_migrations() if m.version <= 14)
NEW = ("invited", "setup_started", "setup_completed", "setup_refused")
OLD_ROWS = [
    (1, "2026-12-09T18:12:50.777341+00:00", None, "refused"),
    (2, "2026-12-09T18:20:01.000001+00:00", "alice", "signed_in"),
    (3, "2026-12-09T18:21:02.000002+00:00", "bob", "account_locked"),
    (7, "2026-12-09T18:22:03.000003+00:00", "carol.x-1", "refused"),  # ids need not be dense
]


@pytest.fixture
def at_14(tmp_path):
    conn = connect(tmp_path / "f.db")
    migrate(conn, NOW - timedelta(days=1), UP_TO_14)
    conn.executemany("INSERT INTO sign_ins (id, at, username, result) VALUES (?,?,?,?)", OLD_ROWS)
    yield conn
    conn.close()


def everything(conn):
    return conn.execute("SELECT id, at, username, result FROM sign_ins ORDER BY id").fetchall()


def objects(conn):
    return {
        (r[0], r[1])
        for r in conn.execute("SELECT type, name FROM sqlite_master WHERE tbl_name = 'sign_ins'")
    }


def test_every_row_survives_as_it_was(at_14):
    assert migrate(at_14, NOW) == (15,)
    assert everything(at_14) == OLD_ROWS


def test_the_table_index_and_append_only_triggers_are_back(at_14):
    before = objects(at_14)
    migrate(at_14, NOW)
    assert objects(at_14) == before
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        at_14.execute("UPDATE sign_ins SET result = 'signed_in' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        at_14.execute("DELETE FROM sign_ins WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        at_14.execute(
            "INSERT OR REPLACE INTO sign_ins (id, at, username, result) VALUES (1, ?, NULL, ?)",
            (OLD_ROWS[0][1], "signed_in"),
        )
    assert everything(at_14) == OLD_ROWS
    assert not [n for t, n in objects(at_14) if "old" in n or "new" in n]


def test_the_new_results_are_accepted_and_the_old_checks_kept(at_14):
    migrate(at_14, NOW)
    at = OLD_ROWS[0][1]
    for result in NEW:
        at_14.execute(
            "INSERT INTO sign_ins (at, username, result) VALUES (?, 'dora', ?)", (at, result)
        )
    for bad in [(at, "dora", "approved"), (at, "Dora", "invited"), ("yesterday", None, "invited")]:
        with pytest.raises(sqlite3.IntegrityError):
            at_14.execute("INSERT INTO sign_ins (at, username, result) VALUES (?,?,?)", bad)


def test_a_failure_halfway_leaves_the_table_as_it_was(at_14):
    """The copy runs in the migration's one transaction: make its last statement fail
    after the old table is gone, and everything must be rolled back."""
    fifteen = next(m for m in load_migrations() if m.version == 15)
    broken = Migration(15, fifteen.name, fifteen.sql + "\nINSERT INTO no_such_table VALUES (1);\n")
    before = objects(at_14)
    with pytest.raises(MigrationError):
        migrate(at_14, NOW, (*UP_TO_14, broken))
    assert everything(at_14) == OLD_ROWS
    assert objects(at_14) == before
    assert max(r[0] for r in at_14.execute("SELECT version FROM schema_migrations")) == 14
    with pytest.raises(sqlite3.IntegrityError):  # still the old rule
        at_14.execute(
            "INSERT INTO sign_ins (at, username, result) VALUES (?, 'dora', 'invited')",
            (OLD_ROWS[0][1],),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        at_14.execute("DELETE FROM sign_ins")


def test_the_store_records_and_reads_the_new_results(at_14):
    migrate(at_14, NOW)
    store = Store(at_14)
    later = NOW + timedelta(days=30)  # after the rows above, so these are the newest
    for i, result in enumerate(NEW):
        store.add_sign_in(later + timedelta(seconds=i), "dora", result)
    got = [(s.username, s.result) for s in store.sign_ins(limit=4)]
    assert got == [("dora", SignInResult(r)) for r in reversed(NEW)]
    with pytest.raises(StoreError, match="unknown result"):
        store.add_sign_in(NOW, "dora", "approved")
