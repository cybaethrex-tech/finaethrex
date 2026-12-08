"""A held position whose price is stale: the run goes on, the position skips the
analyst, counts as zero in the equity used for risk, and is listed under Needs
attention with its price's age. VELK stopped trading on 2026-11-13, ten trading days
before the sample data's end."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import queries
from finaethrex.risk import Position
from finaethrex.store import RunStatus
from tests.markets.helpers import markets_for
from tests.pipeline.helpers import CASH, T0, new_store, run

VELK = Position("VELK", 100, Decimal("6.00"), "GBP")


def holding(position: Position = VELK):
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH + position.last_price * position.qty,
        positions=(position,),
        markets=markets_for((position,)),
    )
    return store


@pytest.fixture
def stale_store():
    store = holding()
    run(store, starting_cash=None)
    yield store
    store.conn.close()


def test_the_run_succeeds_with_a_stale_holding(stale_store):
    assert stale_store.get_run(1).status is RunStatus.SUCCEEDED


def test_a_stale_holding_is_not_sent_to_the_analyst(stale_store):
    assert [a for a in stale_store.get_analyses(1) if a.symbol == "VELK"] == []


def test_the_snapshot_keeps_the_last_price_flagged_stale_and_leaves_it_out_of_equity(
    stale_store,
):
    snap = stale_store.latest_snapshot()
    assert snap.run_id == 1
    (velk,) = snap.positions
    assert velk.stale is True
    assert (velk.price_date, velk.price_age) == (date(2026, 11, 13), 10)
    assert velk.last_price == Decimal("4.65")  # the last known close, for display
    assert snap.equity == CASH  # VELK counts as zero


def test_sizing_uses_equity_without_the_stale_holding(stale_store):
    assert Decimal(str(queries.run_equity(stale_store, 1))) == CASH


def test_needs_attention_lists_the_stale_holding_with_its_age(stale_store):
    items = {i.symbol: i for i in queries.needs_attention(stale_store, 1)}
    velk = items["VELK"]
    assert velk.outcome == "stale price"
    assert velk.held_qty == 100
    assert "2026-11-13" in velk.failure_reason
    assert "10 trading days old" in velk.failure_reason
    assert "not sent to the analyst" in velk.failure_reason
    assert "counted as zero" in velk.failure_reason


def test_a_fresh_holding_is_reviewed_and_counted():
    store = holding(Position("QVRN", 100, Decimal("6.00"), "GBP"))
    run(store, starting_cash=None)
    (qvrn,) = store.latest_snapshot().positions
    assert (qvrn.stale, qvrn.price_age) == (False, 0)
    assert store.latest_snapshot().equity == CASH + qvrn.last_price * 100
    assert [a.mode for a in store.get_analyses(1) if a.symbol == "QVRN"]
    assert "QVRN" not in {i.symbol for i in queries.needs_attention(store, 1)}


def test_needs_attention_for_a_run_without_a_snapshot_names_the_snapshot_it_used(
    stale_store, monkeypatch
):
    """Run 2 fails at the packs step, before it takes a snapshot. The stale flag on VELK
    is run 1's: run 2 never marked or analysed anything, so it must not say it did."""
    from finaethrex.pipeline import StepFailed, WeeklyRun

    def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(WeeklyRun, "packs", boom)
    with pytest.raises(StepFailed):
        run(stale_store, rerun=True, starting_cash=None)
    assert stale_store.snapshot_for_run(2) is None

    velk = {i.symbol: i for i in queries.needs_attention(stale_store, 2)}["VELK"]
    assert velk.outcome == "stale price"
    assert "run #1" in velk.failure_reason  # whose snapshot flagged it
    assert "It was not sent to the analyst" not in velk.failure_reason  # not run 2's claim
    assert "10 trading days old" in velk.failure_reason


def test_needs_attention_does_not_offer_a_stale_holding_that_has_since_been_sold(stale_store):
    """Run 1's snapshot flags VELK stale, but a later snapshot shows it sold: there is
    nothing left to exit, so it must not be listed with run 1's quantity."""
    stale_store.add_snapshot(
        taken_at=T0 + timedelta(days=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=(),
        markets={},
    )
    assert "VELK" not in {i.symbol for i in queries.needs_attention(stale_store, 1)}


def test_needs_attention_shows_the_quantity_held_now_for_a_stale_holding(stale_store):
    """Part sold since run 1: the quantity offered for exit is what is held now."""
    velk = stale_store.snapshot_for_run(1).positions[0]
    stale_store.add_snapshot(
        taken_at=T0 + timedelta(days=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=(Position("VELK", 40, velk.last_price, "GBP", stale=True),),
        markets={"VELK": "LSE"},
    )
    velk_item = {i.symbol: i for i in queries.needs_attention(stale_store, 1)}["VELK"]
    assert velk_item.held_qty == 40
