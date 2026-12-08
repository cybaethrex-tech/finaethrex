"""The log is append-only: UPDATE, DELETE, INSERT OR REPLACE and UPSERT all abort."""

import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.risk import Position
from finaethrex.store import Store, StoreError
from tests.markets.helpers import markets_for
from tests.store.helpers import T0, at, build_full, build_proposal

APPEND_ONLY = [
    "candidates",
    "analyses",
    "proposals",
    "risk_verdicts",
    "approvals",
    "orders",
    "order_events",
    "fills",
    "account_snapshots",
    "screen_runs",
    "pipeline_runs",
    "run_failures",
]

# A realistic tampering attempt on each of the tables the log must never lose.
TAMPERING = [
    ("analyses", "UPDATE analyses SET verdict = 'sell', confidence = '0.99'"),
    ("risk_verdicts", "UPDATE risk_verdicts SET decision = 'BLOCK', reasons_json = '[1]'"),
    ("approvals", "UPDATE approvals SET decision = 'reject'"),
    ("orders", "UPDATE orders SET mode = 'live'"),
    ("fills", "UPDATE fills SET price = '1.00'"),
    ("order_events", "UPDATE order_events SET status = 'cancelled'"),
    ("proposals", "UPDATE proposals SET qty = 5000"),
    ("screen_runs", "UPDATE screen_runs SET result_json = '{}'"),
    ("pipeline_runs", "UPDATE pipeline_runs SET analyst = 'live'"),
    ("run_failures", "UPDATE run_failures SET step = 'none'"),
]


@pytest.fixture
def full(store: Store, conn: sqlite3.Connection) -> sqlite3.Connection:
    chain = build_proposal(store)
    store.add_screen_run(
        chain.run.id,
        as_of=date(2026, 11, 20),
        config_hash="0" * 64,
        result={"excluded": [], "scored": []},
        created_at=at(0),
    )
    store.add_pipeline_run(
        chain.run.id,
        as_of=date(2026, 11, 20),
        analyst="stub",
        data_dir="sample_data",
        rerun=False,
        created_at=at(0),
    )
    build_full(store, chain=chain)
    failed = store.start_run(at(600))
    store.fail_run(failed.id, step="screen", error="boom", at=at(601))
    store.start_run(at(700))  # run 3 stays open
    store.add_snapshot(
        taken_at=at(500),
        currency="GBP",
        cash=Decimal("94998.75"),
        equity=Decimal("100001.25"),
        positions=[Position("XYZ", 50, Decimal("100.05"), "GBP")],
        markets=markets_for([Position("XYZ", 50, Decimal("100.05"), "GBP")]),
    )
    return conn


def isolate_append_only(conn: sqlite3.Connection, table: str) -> None:
    """Re-inserting an existing fill also trips the overfill guard, and re-inserting a
    row tied to a finished run trips the closed-run guard; either would abort first.
    Drop them so these tests prove the append-only trigger itself fires."""
    if table == "fills":
        conn.execute("DROP TRIGGER fills_no_overfill")
    guard = f"{table}_run_open"
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = ?", (guard,)
    ).fetchone():
        conn.execute(f"DROP TRIGGER {guard}")


def dump(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()


def test_every_append_only_table_has_rows(full):
    for table in APPEND_ONLY:
        assert dump(full, table), table


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_update_is_blocked(full, table):
    before = dump(full, table)
    with pytest.raises(sqlite3.IntegrityError, match=f"{table}: append-only, UPDATE"):
        full.execute(f"UPDATE {table} SET id = id")
    assert dump(full, table) == before


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_delete_is_blocked(full, table):
    before = dump(full, table)
    with pytest.raises(sqlite3.IntegrityError, match=f"{table}: append-only, DELETE"):
        full.execute(f"DELETE FROM {table}")
    assert dump(full, table) == before


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_insert_or_replace_is_blocked(full, table):
    """REPLACE deletes the old row; recursive_triggers makes that fire the DELETE trigger."""
    isolate_append_only(full, table)
    before = dump(full, table)
    with pytest.raises(sqlite3.IntegrityError, match=f"{table}: append-only, DELETE"):
        full.execute(f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} WHERE id = 1")
    assert dump(full, table) == before


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_upsert_is_blocked(full, table):
    isolate_append_only(full, table)
    before = dump(full, table)
    with pytest.raises(sqlite3.IntegrityError, match=f"{table}: append-only, UPDATE"):
        full.execute(
            f"INSERT INTO {table} SELECT * FROM {table} WHERE id = 1"
            " ON CONFLICT (id) DO UPDATE SET id = excluded.id"
        )
    assert dump(full, table) == before


@pytest.mark.parametrize(("table", "sql"), TAMPERING, ids=[t for t, _ in TAMPERING])
def test_realistic_tampering_is_blocked(full, table, sql):
    before = dump(full, table)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        full.execute(sql)
    assert dump(full, table) == before


def test_blocked_statement_rolls_back_inside_a_transaction(full):
    """A tampering statement inside a larger transaction does not leave partial changes."""
    full.execute("BEGIN")
    full.execute(
        "UPDATE runs SET status = 'succeeded', finished_at = ? WHERE id = 3",
        ("2026-11-23T10:00:00.000000+00:00",),
    )
    with pytest.raises(sqlite3.IntegrityError):
        full.execute("DELETE FROM fills")
    full.execute("ROLLBACK")
    assert full.execute("SELECT status FROM runs WHERE id = 3").fetchone() == ("running",)
    assert len(dump(full, "fills")) == 2


def test_replace_bypasses_delete_triggers_without_recursive_triggers(full):
    """Why connect() turns recursive_triggers on, and why Store refuses connections
    without it."""
    full.execute("PRAGMA recursive_triggers = OFF")
    full.execute(  # not blocked
        "INSERT OR REPLACE INTO order_events SELECT * FROM order_events WHERE id = 1"
    )
    with pytest.raises(StoreError, match="recursive_triggers"):
        Store(full)


def test_store_refuses_a_connection_without_foreign_keys():
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.execute("PRAGMA recursive_triggers = ON")
    with pytest.raises(StoreError, match="foreign_keys"):
        Store(raw)


# runs: the one table with an allowed update ----------------------------------------


def test_run_can_be_finished_once(store):
    run = store.start_run(T0)
    finished = store.finish_run(run.id, "succeeded", at(3600))
    assert finished.status == "succeeded"
    assert finished.finished_at == at(3600)
    with pytest.raises(StoreError, match="only allowed update"):
        store.finish_run(run.id, "failed", at(7200))
    assert store.get_run(run.id) == finished


def test_run_cannot_finish_before_it_started(store):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match="CHECK"):
        store.finish_run(run.id, "failed", at(-1))


def test_run_cannot_be_finished_as_running(store):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match="final status"):
        store.finish_run(run.id, "running", at(1))


def test_run_other_changes_are_blocked(store, conn):
    run = store.start_run(T0)
    with pytest.raises(sqlite3.IntegrityError, match="only allowed update"):
        conn.execute("UPDATE runs SET started_at = ?", ("2026-01-01T00:00:00.000000+00:00",))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM runs")
    with pytest.raises(sqlite3.IntegrityError, match="must start as running"):
        conn.execute(
            "INSERT INTO runs (started_at, finished_at, status) VALUES (?, ?, 'succeeded')",
            ("2026-01-01T00:00:00.000000+00:00", "2026-01-01T01:00:00.000000+00:00"),
        )
    assert store.get_run(run.id).status == "running"


def test_finish_unknown_run(store):
    with pytest.raises(StoreError, match="no run"):
        store.finish_run(99, "failed", at(1))
