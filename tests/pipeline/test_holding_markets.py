"""Holdings carry their market through a run (decision 8, migration 0012).

The packs step stamps each holding with the market the previous snapshot stored for it,
else the data source's listing; the snapshot step stores it. A data source that lists a
holding in another market than the stored one fails the run, as a currency mismatch
does. A holding the data source does not list keeps its stored market, or none.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.data import DataError, FileDataProvider
from finaethrex.data.provider import UnknownSymbol
from finaethrex.pipeline import StepFailed
from finaethrex.risk import Position
from finaethrex.store import RunStatus
from finaethrex.store.codec import encode_json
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


# a stored market that disagrees, and its correction ------------------------------------


def stored_as(symbol: str, currency: str, market: str):
    """A snapshot whose stored market is wrong (a bad row written past the store's checks):
    without a correction no later run could get past it."""
    store = new_store()
    item = {"symbol": symbol, "qty": 100, "last_price": Decimal("5.00"), "currency": currency}
    store.conn.execute(
        "INSERT INTO account_snapshots (taken_at, currency, cash, equity, positions_json)"
        " VALUES (?, 'GBP', ?, ?, ?)",
        (
            (T0 - timedelta(hours=1)).isoformat(timespec="microseconds"),
            str(CASH),
            str(CASH),
            encode_json([item | {"market": market}], "positions"),
        ),
    )
    return store


def test_a_wrong_stored_market_is_put_right_by_a_correction_not_by_editing_the_database():
    store = stored_as("WNDL", "GBP", "US")
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None)
    assert info.value.step == "packs"
    assert "finaethrex-correct-market" in info.value.error  # the way out is named
    assert "--symbol WNDL" in info.value.error and "--market LSE" in info.value.error

    store.add_market_correction(
        "WNDL", "LSE", reason="London line", who="owner", corrected_at=T0 - timedelta(minutes=1)
    )
    result = run(store, starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    assert result.snapshot.markets == {"WNDL": "LSE"}
    assert store.latest_snapshot().markets == {"WNDL": "LSE"}


def test_a_stored_market_that_does_not_fit_fails_before_the_analyst():
    """GONE is not listed, so its stored market is kept; it does not fit the symbol, so
    the run stops at packs, before any (paid) analyst call."""
    store = stored_as("GONE", "GBP", "US")
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None)
    assert info.value.step == "packs"
    assert "must end in .US" in info.value.error
    assert "finaethrex-correct-market" in info.value.error
    assert store.conn.execute("SELECT count(*) FROM analyses").fetchone() == (0,)


class Unlisted(Relisted):
    """Prices a symbol but cannot say its market."""

    def market(self, symbol: str) -> str:
        if symbol in self.markets:
            raise UnknownSymbol(f"{symbol} is not in the market listing")
        return self.provider.market(symbol)


def test_a_priced_holding_with_no_market_is_not_reviewed_but_the_run_goes_on():
    store = holding((WNDL,), {"WNDL": None})
    result = run(store, starting_cash=None, provider=Unlisted({"WNDL": "?"}))
    assert result.run.status is RunStatus.SUCCEEDED
    assert "WNDL" not in {s.pack.symbol for s in result.subjects}
    assert (
        store.find_candidate(1, "WNDL") is None
        or store.find_candidate(1, "WNDL").origin == "screener"
    )
    assert any("WNDL" in n and "no recorded market" in n for n in result.notes)
    assert store.latest_snapshot().without_market() == ("WNDL",)


class Broken(Relisted):
    """The market lookup fails for a reason other than an unknown symbol."""

    def market(self, symbol: str) -> str:
        if symbol in self.markets:
            raise DataError("manifest.json could not be read")
        return self.provider.market(symbol)


def test_a_data_failure_on_a_holdings_market_fails_the_run():
    store = holding((WNDL,), {"WNDL": "LSE"})
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None, provider=Broken({"WNDL": "?"}))
    assert info.value.step == "packs"
    assert "could not be read" in info.value.error


def test_a_correction_overrides_a_data_source_that_is_wrong():
    """Stored LSE is right; the data source wrongly lists WNDL in US. Without a
    correction the run fails; with one, the correction is used and the disagreement is
    noted on the run."""
    store = holding((WNDL,), {"WNDL": "LSE"})
    wrong = Relisted({"WNDL": "US"})
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None, provider=wrong)
    assert info.value.step == "packs"
    assert "if the data source is wrong" in info.value.error

    store.add_market_correction(
        "WNDL", "LSE", reason="Yahoo lists it as US", who="owner", corrected_at=T0
    )
    result = run(store, starting_cash=None, provider=wrong)
    assert result.run.status is RunStatus.SUCCEEDED
    assert store.latest_snapshot().markets == {"WNDL": "LSE"}
    assert any(
        "WNDL" in n and "LSE" in n and "data source lists it in US" in n for n in result.notes
    )


def test_every_holding_left_without_a_market_is_noted_stale_ones_too():
    """GONE is unlisted, so unpriced and stale; it has no market. The run notes it, as
    Home will list it from the snapshot."""
    store = holding((GONE,), {"GONE": None})
    result = run(store, starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    assert any("GONE" in n and "no recorded market" in n for n in result.notes)


def test_a_holding_bought_through_a_proposal_takes_that_proposals_market():
    """GONE is not in the data source, and the snapshot has no market for it; it was
    bought through an LSE proposal, so it is stamped LSE, not left without one."""
    from tests.store.helpers import build_full, build_proposal

    store = holding((GONE,), {"GONE": None})
    build_full(store, chain=build_proposal(store, "GONE"))
    run(store, starting_cash=None)
    assert store.latest_snapshot().markets == {"GONE": "LSE"}


class BadCurrency(Relisted):
    """The data source fails on one holding's currency (not just "not listed")."""

    def market(self, symbol: str) -> str:
        return self.provider.market(symbol)

    def currency(self, symbol: str) -> str:
        if symbol in self.markets:
            raise DataError("prices.csv for WNDL is unreadable")
        return self.provider.currency(symbol)


def test_a_data_error_on_a_holdings_currency_marks_it_unpriced_and_the_run_goes_on():
    """Decided in PR #13 and kept: one bad holding never fails the run. It is unpriced,
    counted as zero, listed under Needs attention, and the error is kept in a run note."""
    from finaethrex.api import queries

    store = holding((WNDL,), {"WNDL": "LSE"})
    result = run(store, starting_cash=None, provider=BadCurrency({"WNDL": "?"}))
    assert result.run.status is RunStatus.SUCCEEDED
    (p,) = store.latest_snapshot().positions
    assert (p.symbol, p.stale, p.price_date) == ("WNDL", True, None)
    item = {i.symbol: i for i in queries.needs_attention(store, 1)}["WNDL"]
    assert item.outcome == "no price"
    assert any("WNDL" in n and "prices.csv for WNDL is unreadable" in n for n in result.notes)


# a held share the screener would pick is reviewed and sold in its own market ---------------


def third_market(store, monkeypatch) -> str:
    """A third market whose symbols have no suffix (as London's), on London's calendar,
    so a share can fit both: the case where the data source and a holding's corrected
    market genuinely disagree."""
    from finaethrex.screener import TradingCalendar
    from finaethrex.screener.config import ScreenerConfig
    from tests.markets.helpers import add_third_market

    other = add_third_market(store.conn, monkeypatch)
    real = ScreenerConfig.calendar_for

    def calendar_for(self, market):
        return TradingCalendar(self.lse_holidays) if market == other else real(self, market)

    monkeypatch.setattr(ScreenerConfig, "calendar_for", calendar_for)
    return other


BLMX = Position("BLMX", 100, Decimal("5.00"), "GBP")  # the screener picks it; stub: sell


def test_a_held_share_is_reviewed_and_sold_in_its_corrected_market(monkeypatch):
    """Owner, 2026-12-08: a held share the screener also picked is reviewed in the
    holding's own market, including a correction; the analyst's sell is proposed, never
    skipped because the data source (LSE here) and the holding (corrected) disagree."""
    store = holding((BLMX,), {"BLMX": "LSE"})
    other = third_market(store, monkeypatch)
    store.add_market_correction(
        "BLMX", other, reason="listed on the test exchange", who="owner", corrected_at=T0
    )
    result = run(store, starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    reviews = [c for c in store.get_candidates(1) if c.symbol == "BLMX"]
    assert [c.market for c in reviews] == [other]
    (sell,) = [p for p in store.get_proposals(1) if p.order.symbol == "BLMX"]
    assert (sell.order.intent, sell.market) == ("exit", other)
    assert "BLMX" not in {s.symbol for s in result.proposer.skipped}
    assert store.latest_snapshot().markets == {"BLMX": other}
