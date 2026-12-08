"""Holdings carry their market through a run (decision 8, migration 0012).

The packs step stamps each holding with the market the previous snapshot stored for it,
else the data source's listing; the snapshot step stores it. A data source that lists a
holding in another market than the stored one fails the run, as a currency mismatch
does. A holding the data source does not list keeps its stored market, or none.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.data import FileDataProvider
from finaethrex.pipeline import StepFailed
from finaethrex.risk import Position
from finaethrex.store import RunStatus
from tests.pipeline.helpers import CASH, SAMPLE, T0, new_store, run

QXDL = Position("QXDL.US", 10, Decimal("21.00"), "USD")  # listed as US, priced in USD
GONE = Position("GONE", 100, Decimal("5.00"), "GBP")  # not in the sample manifest
WNDL = Position("WNDL", 100, Decimal("5.00"), "GBP")  # listed as LSE


class Relisted:
    """The sample data, with some symbols listed under another market."""

    def __init__(self, markets: dict[str, str]) -> None:
        self.provider = FileDataProvider(SAMPLE)
        self.markets = markets

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def market(self, symbol: str) -> str:
        return self.markets.get(symbol) or self.provider.market(symbol)


def holding(positions, markets):
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=positions,
        markets=markets,
    )
    return store


def test_a_run_stamps_each_holding_with_its_market():
    """No market stored yet: the data source's listing. Unlisted: the stored one is
    kept, or none."""
    store = holding((QXDL, WNDL, GONE), {"QXDL.US": None, "WNDL": None, "GONE": "LSE"})
    result = run(store, starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    assert store.latest_snapshot().markets == {"QXDL.US": "US", "WNDL": "LSE", "GONE": "LSE"}
    assert result.snapshot.markets == store.latest_snapshot().markets


def test_an_unlisted_holding_with_no_market_stays_without_one():
    store = holding((GONE,), {"GONE": None})
    run(store, starting_cash=None)
    snap = store.latest_snapshot()
    assert snap.markets == {"GONE": None}
    assert snap.without_market() == ("GONE",)


def test_a_stored_market_is_kept_and_the_data_source_must_agree():
    store = holding((QXDL,), {"QXDL.US": "US"})
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None, provider=Relisted({"QXDL.US": "LSE"}))
    assert info.value.step == "packs"
    assert "QXDL.US is held in the US market but the data source lists it in LSE" in (
        info.value.error
    )
    assert store.get_run(1).status is RunStatus.FAILED
    assert store.snapshot_for_run(1) is None  # nothing stamped with a disputed market


def test_a_held_review_is_written_in_the_holdings_market():
    store = holding((QXDL,), {"QXDL.US": "US"})
    run(store, starting_cash=None)
    held = [c for c in store.get_candidates(1) if c.symbol == "QXDL.US"]
    assert [c.market for c in held] == ["US"]
