"""Held positions the run cannot value do not stop it.

* A symbol the data source does not list, or has no bars for on or before as_of, is
  handled like a stale holding: its price is unknown, it counts as zero in the equity
  used for risk, the analyst skips it, Needs attention lists it with the reason, and it
  can still be exited.
* A holding in another currency with a fresh rate counts in the equity used for risk
  at the least it would fetch (risk.fx). Without one it counts as zero and is listed
  under Needs attention; entries in pounds still pass. It can always be exited.
"""

import shutil
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import queries
from finaethrex.api.equity import uncounted
from finaethrex.risk import Code, Decision, Order, Position, evaluate
from finaethrex.risk.fx import Conversion
from finaethrex.store import RunStatus
from tests.markets.helpers import markets_for
from tests.pipeline.helpers import CASH, CONFIGS, SAMPLE, T0, new_store, run

GONE = Position("GONE", 100, Decimal("5.00"), "GBP")  # not in the sample manifest
NEWQ = Position("NEWQ", 50, Decimal("9.00"), "GBP")  # first bar 2026-04-30
QXDL = Position("QXDL.US", 10, Decimal("21.00"), "USD")  # listed and priced in USD


def holding(*positions: Position):
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=positions,
        markets=markets_for(positions, us=("QXDL.US",)),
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


def entries_not_held_back_by_currency(store) -> bool:
    """Entries were proposed, some passed, and none was blocked for a currency reason
    (other limits, such as the daily loss budget, still apply)."""
    verdicts = [
        store.trace(p.id).risk_verdicts[-1]
        for p in store.get_proposals(1)
        if p.order.intent == "entry"
    ]
    codes = {r.code for v in verdicts for r in v.reasons}
    currency_codes = {Code.CURRENCY_UNSUPPORTED, Code.FX_RATE_MISSING, Code.FOREIGN_EXPOSURE}
    return any(v.decision is Decision.PASS for v in verdicts) and not codes & currency_codes


@pytest.fixture
def foreign():
    """Held in USD, with the sample data's fresh GBPUSD rate."""
    store = holding(QXDL)
    run(store, starting_cash=None)
    yield store
    store.conn.close()


@pytest.fixture
def no_rate(tmp_path):
    """Held in USD, in a copy of the sample data with no rates."""
    data = tmp_path / "data"
    shutil.copytree(SAMPLE, data)
    shutil.rmtree(data / "fx")
    store = holding(QXDL)
    run(store, starting_cash=None, data=data)
    yield store
    store.conn.close()


def test_a_foreign_holding_does_not_stop_the_run(foreign, no_rate):
    assert foreign.get_run(1).status is RunStatus.SUCCEEDED
    assert no_rate.get_run(1).status is RunStatus.SUCCEEDED


def test_with_a_fresh_rate_it_counts_at_the_least_it_would_fetch(foreign):
    snap = foreign.snapshot_for_run(1)
    (p,) = snap.positions
    assert (p.symbol, p.qty, p.currency) == ("QXDL.US", 10, "USD")
    assert p.price_date == date(2026, 11, 27)  # marked in its own currency
    (rate,) = snap.fx_rates
    conv = Conversion.at(rate, CONFIGS.limits)
    assert snap.equity == CASH + conv.value_min(p.last_price) * p.qty
    assert uncounted(snap) == ()


def test_with_a_fresh_rate_it_needs_no_attention_and_entries_pass(foreign):
    assert "QXDL.US" not in {i.symbol for i in queries.needs_attention(foreign, 1)}
    assert entries_not_held_back_by_currency(foreign)
    assert exit_passes(foreign, QXDL)


def test_without_a_rate_it_counts_as_zero_and_needs_attention(no_rate):
    snap = no_rate.snapshot_for_run(1)
    assert snap.fx_rates == () and snap.equity == CASH
    assert [u.kind for u in uncounted(snap)] == ["foreign"]
    item = {i.symbol: i for i in queries.needs_attention(no_rate, 1)}["QXDL.US"]
    assert item.held_qty == 10
    assert "no fresh GBPUSD rate" in item.failure_reason
    assert "counted as zero" in item.failure_reason


def test_without_a_rate_entries_in_pounds_pass_and_the_exit_passes(no_rate):
    assert entries_not_held_back_by_currency(no_rate)
    assert exit_passes(no_rate, QXDL)
