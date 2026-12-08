"""Store.transaction() when SQLite itself fails at COMMIT or rolls back on its own.

Both failures are reproduced through SQLite's own mechanisms, not mocks:
- a deferred foreign key violation makes COMMIT fail and leaves the transaction open;
- a trigger that raises ROLLBACK makes SQLite end the transaction before our handler runs.
"""

import sqlite3

import pytest

from finaethrex.store import Store, StoreError
from tests.store.helpers import T0, at


def _defer_fk_violation(store: Store) -> None:
    """Write a candidate for a run that does not exist; checked only at COMMIT."""
    store.conn.execute("PRAGMA defer_foreign_keys = ON")
    store.add_candidate(999_999, "XYZ", "GBP", {}, at(1), market="LSE")


def test_failed_commit_rolls_back_and_leaves_no_transaction_open(store):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with store.transaction():
            _defer_fk_violation(store)
    assert not store.conn.in_transaction
    count = store.conn.execute("SELECT count(*) FROM candidates").fetchone()[0]
    assert count == 0


def test_store_is_usable_after_a_failed_commit(store):
    with pytest.raises(sqlite3.IntegrityError):
        with store.transaction():
            _defer_fk_violation(store)
    run = store.start_run(T0)
    with store.transaction():
        store.add_candidate(run.id, "ABC", "GBP", {}, at(1), market="LSE")
    assert [c.symbol for c in store.get_candidates(run.id)] == ["ABC"]


def test_original_error_survives_when_sqlite_already_rolled_back(store):
    store.conn.execute(
        "CREATE TEMP TRIGGER boom BEFORE INSERT ON candidates"
        " BEGIN SELECT RAISE(ROLLBACK, 'boom'); END"
    )
    run = store.start_run(T0)
    with pytest.raises(StoreError, match="boom"):
        with store.transaction():
            store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")
    assert not store.conn.in_transaction
    store.conn.execute("DROP TRIGGER boom")
    with store.transaction():
        store.add_candidate(run.id, "ABC", "GBP", {}, at(1), market="LSE")
    assert [c.symbol for c in store.get_candidates(run.id)] == ["ABC"]
