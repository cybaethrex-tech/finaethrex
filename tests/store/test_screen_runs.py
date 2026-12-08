"""screen_runs (migration 0002) and Store.transaction()."""

import sqlite3
from datetime import date, datetime
from decimal import Decimal

import pytest

from finaethrex.store import ScreenRun, Store, StoreError
from tests.store.helpers import T0, at

HASH = "ab" * 32
RESULT = {"excluded": [{"symbol": "X", "code": "stale"}], "price": Decimal("1.50")}


def add(store: Store, run_id: int, **changes) -> ScreenRun:
    values = {
        "as_of": date(2026, 11, 20),
        "config_hash": HASH,
        "result": RESULT,
        "created_at": at(1),
    }
    values.update(changes)
    return store.add_screen_run(run_id, **values)


def test_round_trip(store):
    run = store.start_run(T0)
    record = add(store, run.id)
    assert record.run_id == run.id
    assert record.as_of == date(2026, 11, 20)
    assert record.config_hash == HASH
    assert record.result == RESULT  # Decimals come back as Decimals
    assert record.created_at == at(1)
    assert store.get_screen_run(run.id) == record


def test_one_screen_per_run(store):
    run = store.start_run(T0)
    add(store, run.id)
    with pytest.raises(StoreError, match="UNIQUE.*screen_runs.run_id"):
        add(store, run.id)


def test_needs_an_existing_run(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        add(store, 99)


def test_missing_screen_run(store):
    with pytest.raises(StoreError, match="no screen run for run 7"):
        store.get_screen_run(7)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"as_of": datetime(2026, 11, 20, tzinfo=T0.tzinfo)}, "as_of must be a date"),
        ({"as_of": "2026-11-20"}, "as_of must be a date"),
        ({"config_hash": "AB" * 32}, "CHECK"),
        ({"config_hash": "ab" * 31}, "CHECK"),
        ({"result": [1, 2]}, "result must be a mapping"),
        ({"result": {"x": 1.5e400}}, "non-finite"),
    ],
)
def test_bad_values_are_refused(store, changes, message):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match=message):
        add(store, run.id, **changes)


def test_database_checks_as_of_is_a_real_date(store, conn):
    run = store.start_run(T0)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(
            "INSERT INTO screen_runs (run_id, as_of, config_hash, result_json, created_at)"
            " VALUES (?, '2026-02-30', ?, '{}', '2026-11-23T09:00:00.000000+00:00')",
            (run.id, HASH),
        )


def test_database_requires_a_json_object(store, conn):
    run = store.start_run(T0)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(
            "INSERT INTO screen_runs (run_id, as_of, config_hash, result_json, created_at)"
            " VALUES (?, '2026-11-20', ?, '[]', '2026-11-23T09:00:00.000000+00:00')",
            (run.id, HASH),
        )


# transaction -------------------------------------------------------------------------


def test_transaction_commits(store):
    run = store.start_run(T0)
    with store.transaction():
        add(store, run.id)
        store.add_candidate(run.id, "XYZ", "GBP", {"rank": 1}, at(1), market="LSE")
    assert not store.conn.in_transaction
    assert store.get_screen_run(run.id).config_hash == HASH
    assert [c.symbol for c in store.get_candidates(run.id)] == ["XYZ"]


def test_transaction_rolls_back_every_write_on_error(store):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match="UNIQUE"):
        with store.transaction():
            add(store, run.id)
            store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")
            store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")  # duplicate
    assert not store.conn.in_transaction
    assert store.get_candidates(run.id) == ()
    with pytest.raises(StoreError, match="no screen run"):
        store.get_screen_run(run.id)


def test_transactions_do_not_nest(store):
    with store.transaction():
        with pytest.raises(StoreError, match="already open"):
            with store.transaction():
                pass


def test_get_candidates_in_write_order(store):
    run = store.start_run(T0)
    other = store.start_run(T0)
    for symbol in ("ZZZ", "AAA", "MMM"):
        store.add_candidate(run.id, symbol, "GBP", {}, at(1), market="LSE")
    store.add_candidate(other.id, "QQQ", "GBP", {}, at(1), market="LSE")
    assert [c.symbol for c in store.get_candidates(run.id)] == ["ZZZ", "AAA", "MMM"]
