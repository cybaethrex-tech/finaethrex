"""Fill side and leg, and the overfill guard: per order and leg, never above the proposal qty."""

import sqlite3
from decimal import Decimal

import pytest

from finaethrex.store import FillLeg, FillSide, StoreError
from tests.store.helpers import at, build_approved, send, send_manual_exit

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
    fill(store, order, 10)
    f = fill(store, order, 10, leg="stop", side="sell", seconds=416)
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


def test_a_full_entry_and_a_full_stop_out_are_both_allowed(store, conn, order):
    fill(store, order, QTY)
    fill(store, order, 30, leg="stop", side="sell", seconds=500)
    fill(store, order, 20, leg="stop", side="sell", seconds=501)
    assert [filled(conn, order.id, leg) for leg in ("entry", "stop")] == [QTY, QTY]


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


# side and leg must fit the proposal --------------------------------------------------

FIT_ERROR = "side and leg do not fit the proposal"


@pytest.mark.parametrize(
    ("leg", "side"),
    [("entry", "sell"), ("stop", "buy"), ("target", "buy"), ("exit", "buy")],
)
def test_buy_entry_refuses_legs_on_the_wrong_side(store, conn, order, leg, side):
    fill(store, order, 10)  # an entry fill, so a closing leg is not refused for that
    with pytest.raises(StoreError, match=FIT_ERROR):
        fill(store, order, 1, leg=leg, side=side, seconds=420)
    assert conn.execute("SELECT count(*) FROM fills").fetchone() == (1,)


@pytest.mark.parametrize(
    ("leg", "side"),
    [("entry", "buy"), ("stop", "sell"), ("target", "sell"), ("exit", "sell")],
)
def test_buy_entry_accepts_each_leg_on_the_right_side(store, order, leg, side):
    fill(store, order, 10)
    assert fill(store, order, 1, leg=leg, side=side, seconds=420).leg == leg


def test_exit_proposal_accepts_an_exit_leg_on_its_own_side(store, conn):
    sent = send_manual_exit(store)
    f = fill(store, sent, 60, leg="exit", side="sell", seconds=10)
    assert (f.side, f.leg) == ("sell", "exit")
    fill(store, sent, 40, leg="exit", side="sell", seconds=11)
    assert filled(conn, sent.id, "exit") == 100


@pytest.mark.parametrize(
    ("leg", "side"),
    [
        ("exit", "buy"),  # wrong side
        ("entry", "sell"),  # only the exit leg is allowed on an exit
        ("entry", "buy"),
        ("stop", "sell"),
        ("target", "sell"),
    ],
)
def test_exit_proposal_refuses_other_legs_and_the_wrong_side(store, conn, leg, side):
    sent = send_manual_exit(store)
    with pytest.raises(StoreError, match=FIT_ERROR):
        fill(store, sent, 1, leg=leg, side=side, seconds=10)
    assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)


def test_exit_proposal_overfill_is_still_refused(store):
    sent = send_manual_exit(store, qty=100)
    fill(store, sent, 100, leg="exit", side="sell", seconds=10)
    with pytest.raises(StoreError, match="would exceed the proposal qty"):
        fill(store, sent, 1, leg="exit", side="sell", seconds=11)


def test_fit_is_enforced_for_raw_sql(store, conn, order):
    with pytest.raises(sqlite3.IntegrityError, match=FIT_ERROR):
        conn.execute(
            "INSERT INTO fills (order_id, broker_fill_id, qty, price, fee, currency, side, leg,"
            " filled_at) VALUES (?, 'raw', 1, '1', '0', 'GBP', 'sell', 'entry', ?)",
            (order.id, "2026-11-23T10:00:00.000000+00:00"),
        )


def test_fill_for_an_unknown_order_reports_the_foreign_key(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.add_fill(
            999,
            broker_fill_id="f",
            qty=1,
            price=Decimal("1"),
            fee=Decimal("0"),
            currency="GBP",
            side="buy",
            leg="entry",
            filled_at=at(415),
        )


# closing legs can't exceed what the entry filled ---------------------------------------

CLOSE_ERROR = "closing legs would exceed the filled entry quantity"


@pytest.mark.parametrize("leg", ["stop", "target", "exit"])
def test_closing_leg_before_any_entry_fill_is_refused(store, order, leg):
    with pytest.raises(StoreError, match=CLOSE_ERROR):
        fill(store, order, 1, leg=leg, side="sell")


def test_stop_and_target_both_filling_is_refused(store, conn, order):
    """The case that would leave the account short."""
    fill(store, order, QTY)
    fill(store, order, QTY, leg="stop", side="sell", seconds=500)
    with pytest.raises(StoreError, match=CLOSE_ERROR):
        fill(store, order, QTY, leg="target", side="sell", seconds=501)
    with pytest.raises(StoreError, match=CLOSE_ERROR):
        fill(store, order, 1, leg="target", side="sell", seconds=502)
    assert filled(conn, order.id, "target") == 0


def test_closing_legs_are_limited_by_the_filled_entry_not_the_proposal(store, conn, order):
    fill(store, order, 20)  # partial entry of 50
    fill(store, order, 15, leg="target", side="sell", seconds=500)
    fill(store, order, 5, leg="stop", side="sell", seconds=501)
    with pytest.raises(StoreError, match=CLOSE_ERROR):
        fill(store, order, 1, leg="exit", side="sell", seconds=502)
    fill(store, order, 30, seconds=503)  # rest of the entry fills
    fill(store, order, 30, leg="exit", side="sell", seconds=504)
    closed = sum(filled(conn, order.id, leg) for leg in ("stop", "target", "exit"))
    assert closed == filled(conn, order.id, "entry") == QTY


def test_closing_limit_counts_only_this_order(store, conn):
    first = send(store, build_approved(store, "AAA"), client_order_id="a")
    second = send(store, build_approved(store, "BBB"), client_order_id="b")
    fill(store, first, QTY)
    with pytest.raises(StoreError, match=CLOSE_ERROR):
        fill(store, second, 1, leg="stop", side="sell")


def test_closing_limit_is_enforced_for_raw_sql(store, conn, order):
    fill(store, order, 10)
    with pytest.raises(sqlite3.IntegrityError, match=CLOSE_ERROR):
        conn.execute(
            "INSERT INTO fills (order_id, broker_fill_id, qty, price, fee, currency, side, leg,"
            " filled_at) VALUES (?, 'raw', 11, '1', '0', 'GBP', 'sell', 'stop', ?)",
            (order.id, "2026-11-23T10:00:00.000000+00:00"),
        )
