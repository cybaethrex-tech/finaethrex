"""Held positions the run cannot value do not stop it.

* A symbol the data source does not list, or has no bars for on or before as_of, is
  handled like a stale holding: its price is unknown, it counts as zero in the equity
  used for risk, the analyst skips it, Needs attention lists it with the reason, and it
  can still be exited.
* A holding in another currency is recorded in the snapshot, left out of the equity
  used for risk and listed under Needs attention. The gate keeps blocking entries while
  it is held; exits still pass.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import queries
from finaethrex.risk import Code, Decision, Order, Position, evaluate
from finaethrex.store import RunStatus
from tests.pipeline.helpers import CASH, CONFIGS, T0, new_store, run

GONE = Position("GONE", 100, Decimal("5.00"), "GBP")  # not in the sample manifest
NEWQ = Position("NEWQ", 50, Decimal("9.00"), "GBP")  # first bar 2026-04-30
QXDL = Position("QXDL", 10, Decimal("21.00"), "USD")  # listed and priced in USD


def holding(*positions: Position):
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=positions,
    )
    return store


def exit_passes(store, p: Position) -> bool:
    snap = store.latest_snapshot()
    from finaethrex.risk import AccountState

    account = AccountState(snap.cash, snap.positions, snap.equity, Decimal(0))
    order = Order(p.symbol, "sell", "exit", p.qty, "equity", p.currency)
    (verdict,) = evaluate([order], account, CONFIGS.limits, now=T0)
    return verdict.decision is Decision.PASS


# a symbol the data source does not know ------------------------------------------------


@pytest.fixture
def gone():
    store = holding(GONE)
    run(store, starting_cash=None)
    yield store
    store.conn.close()


def test_a_held_symbol_missing_from_the_data_does_not_stop_the_run(gone):
    assert gone.get_run(1).status is RunStatus.SUCCEEDED


def test_its_price_is_unknown_and_it_counts_as_zero(gone):
    snap = gone.snapshot_for_run(1)
    (p,) = snap.positions
    assert (p.symbol, p.qty, p.stale, p.price_date, p.price_age) == ("GONE", 100, True, None, None)
    assert snap.equity == CASH


def test_the_analyst_skips_it(gone):
    assert [a for a in gone.get_analyses(1) if a.symbol == "GONE"] == []


def test_needs_attention_lists_it_with_the_reason(gone):
    item = {i.symbol: i for i in queries.needs_attention(gone, 1)}["GONE"]
    assert item.held_qty == 100
    assert "has no price for it" in item.failure_reason
    assert "counted as zero" in item.failure_reason


def test_it_can_still_be_exited(gone):
    assert exit_passes(gone, GONE)


def test_a_held_symbol_with_no_bars_yet_is_handled_the_same():
    store = holding(NEWQ)
    result = run(store, as_of=date(2026, 4, 1), starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    (p,) = store.snapshot_for_run(1).positions
    assert (p.stale, p.price_date) == (True, None)
    assert store.snapshot_for_run(1).equity == CASH
    item = {i.symbol: i for i in queries.needs_attention(store, 1)}["NEWQ"]
    assert "has no price for it" in item.failure_reason


# a holding in another currency ---------------------------------------------------------


@pytest.fixture
def foreign():
    store = holding(QXDL)
    run(store, starting_cash=None)
    yield store
    store.conn.close()


def test_a_foreign_holding_does_not_stop_the_run(foreign):
    assert foreign.get_run(1).status is RunStatus.SUCCEEDED


def test_it_is_recorded_and_left_out_of_equity(foreign):
    snap = foreign.snapshot_for_run(1)
    (p,) = snap.positions
    assert (p.symbol, p.qty, p.currency) == ("QXDL", 10, "USD")
    assert p.price_date == date(2026, 11, 27)  # still marked, in its own currency
    assert snap.equity == CASH


def test_needs_attention_lists_the_foreign_holding_with_the_reason(foreign):
    item = {i.symbol: i for i in queries.needs_attention(foreign, 1)}["QXDL"]
    assert item.held_qty == 10
    assert "USD" in item.failure_reason and "left out of the equity" in item.failure_reason


def test_entries_are_blocked_while_it_is_held_and_exits_pass(foreign):
    entries = [p for p in foreign.get_proposals(1) if p.order.intent == "entry"]
    assert entries, "the run should still propose entries"
    for p in entries:
        latest = foreign.trace(p.id).risk_verdicts[-1]
        assert latest.decision is Decision.BLOCK
        assert Code.CURRENCY_UNSUPPORTED in {r.code for r in latest.reasons}
    assert exit_passes(foreign, QXDL)
