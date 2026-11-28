"""Fill side and leg, and the overfill guard: per order and leg, never above the proposal qty."""

import sqlite3
from decimal import Decimal

import pytest

from finaethrex.store import FillLeg, FillSide, StoreError
from tests.store.helpers import at, build_approved, send

QTY = 50  # the fixture proposal's qty


@pytest.fixture
def order(store):
    return send(store, build_approved(store))


def fill(store, order, qty, *, leg="entry", side="buy", fill_id=None, seconds=415):
    return store.add_fill(
        order.id,
        broker_fill_id=fill_id or f"{leg}-{qty}-{seconds}",
        qty=qty,
        price=Decimal("100.05"),
        fee=Decimal("0.50"),
        currency="GBP",
        side=side,
        leg=leg,
        filled_at=at(seconds),
    )


def filled(conn, order_id, leg):
    return conn.execute(
        "SELECT coalesce(sum(qty), 0) FROM fills WHERE order_id = ? AND leg = ?", (order_id, leg)
    ).fetchone()[0]


def test_side_and_leg_round_trip(store, order):
    f = fill(store, order, 10, leg="stop", side="sell")
    assert (f.side, f.leg) == (FillSide.SELL, FillLeg.STOP)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"side": "short"}, "side must be one of"),
        ({"leg": "trailing"}, "leg must be one of"),
        ({"side": None}, "side must be one of"),
        ({"leg": None}, "leg must be one of"),
    ],
)
def test_store_refuses_bad_side_or_leg(store, order, changes, message):
    with pytest.raises(StoreError, match=message):
        fill(store, order, 1, **changes)


@pytest.mark.parametrize(
    ("side", "leg", "message"),
    [
        (None, "entry", "NOT NULL"),
        ("buy", None, "NOT NULL"),
        ("hold", "entry", "CHECK"),
        ("buy", "bonus", "CHECK"),
    ],
)
def test_database_requires_side_and_leg(store, conn, order, side, leg, message):
    with pytest.raises(sqlite3.IntegrityError, match=message):
        conn.execute(
            "INSERT INTO fills (order_id, broker_fill_id, qty, price, fee, currency, side, leg,"
            " filled_at) VALUES (?, 'raw', 1, '1', '0', 'GBP', ?, ?, ?)",
            (order.id, side, leg, "2026-11-23T10:00:00.000000+00:00"),
        )


# overfill guard -------------------------------------------------------------------------


def test_filling_exactly_the_proposal_qty_is_allowed(store, conn, order):
    fill(store, order, QTY)
    assert filled(conn, order.id, "entry") == QTY


def test_one_share_over_is_refused(store, conn, order):
    fill(store, order, QTY)
    with pytest.raises(StoreError, match="would exceed the proposal qty"):
        fill(store, order, 1, seconds=416)
    assert filled(conn, order.id, "entry") == QTY


def test_partial_fills_accumulate(store, conn, order):
    fill(store, order, 20)
    fill(store, order, 29, seconds=416)
    fill(store, order, 1, seconds=417)
    with pytest.raises(StoreError, match="would exceed the proposal qty"):
        fill(store, order, 1, seconds=418)
    assert filled(conn, order.id, "entry") == QTY


def test_a_single_fill_larger_than_the_proposal_is_refused(store, conn, order):
    with pytest.raises(StoreError, match="would exceed the proposal qty"):
        fill(store, order, QTY + 1)
    assert filled(conn, order.id, "entry") == 0


def test_each_leg_is_counted_separately(store, conn, order):
    """A full entry and a full stop-out of the same order are both legitimate."""
    fill(store, order, QTY, leg="entry", side="buy")
    fill(store, order, 30, leg="stop", side="sell", seconds=500)
    fill(store, order, 20, leg="stop", side="sell", seconds=501)
    with pytest.raises(StoreError, match="would exceed the proposal qty"):
        fill(store, order, 1, leg="stop", side="sell", seconds=502)
    fill(store, order, QTY, leg="target", side="sell", seconds=503)
    assert [filled(conn, order.id, leg) for leg in ("entry", "stop", "target", "exit")] == [
        QTY,
        QTY,
        QTY,
        0,
    ]


def test_fills_on_other_orders_do_not_count(store, conn):
    first = send(store, build_approved(store, "AAA"), client_order_id="a")
    second = send(store, build_approved(store, "BBB"), client_order_id="b")
    fill(store, first, QTY)
    fill(store, second, QTY)
    assert filled(conn, second.id, "entry") == QTY


def test_overfill_guard_holds_for_raw_sql(store, conn, order):
    fill(store, order, 40)
    with pytest.raises(sqlite3.IntegrityError, match="would exceed the proposal qty"):
        conn.execute(
            "INSERT INTO fills (order_id, broker_fill_id, qty, price, fee, currency, side, leg,"
            " filled_at) VALUES (?, 'raw', 11, '1', '0', 'GBP', 'buy', 'entry', ?)",
            (order.id, "2026-11-23T10:00:00.000000+00:00"),
        )


def test_replacing_an_existing_fill_is_refused(store, conn, order):
    """With every trigger in place, re-inserting a fill is refused (here by the overfill
    guard, since the row would be counted twice); the row is unchanged."""
    fill(store, order, QTY, fill_id="F1")
    before = conn.execute("SELECT * FROM fills").fetchall()
    with pytest.raises(sqlite3.IntegrityError, match="fills: "):
        conn.execute("INSERT OR REPLACE INTO fills SELECT * FROM fills WHERE id = 1")
    assert conn.execute("SELECT * FROM fills").fetchall() == before
