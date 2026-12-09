"""The ledger's build layer (L3): a proposal's stored terms simulated on the data source,
with costs, the tracker and cash over the same days, and pound figures. Offline: every
directory is written by the test; the store is the dashboard tests' seeded run."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.api.data_source import DashboardDataSource
from finaethrex.data.fx import RateRow
from finaethrex.ledger import Ended, EntryAt, TradeResult
from finaethrex.ledger.build import (
    LedgerSetup,
    benchmark_lines,
    earliest_fill,
    pound_figures,
    proposal_outcome,
    symbol_outcomes,
)
from finaethrex.ledger.costs import CostSettings
from finaethrex.ledger.models import Costs, Rules
from finaethrex.screener.calendar import TradingCalendar
from tests.api.helpers import CALENDAR, seeded_store
from tests.data.helpers import HEADER, bar_rows, write_dir

TODAY = date(2026, 12, 2)
US_CAL = TradingCalendar([date(2026, 11, 26)])  # Thanksgiving
RULES = Rules(entry_window_sessions=5, max_holding_sessions=63, price_revision_pct=Decimal(1))
STAMP_ONLY = CostSettings(uk_stamp_duty_pct=Decimal("0.5"), spread_pct={})

# ACME (proposal #2: limit 10.05, stop 9.05, target 12.05, set from 10.00 on Fri 27 Nov):
# flat to the 27th, fills at Monday's open (10.00), goes through the target on Tuesday.
ACME = (
    HEADER
    + "\n".join(
        bar_rows(date(2026, 11, 2), 20)
        + [
            "2026-11-30,10.00,10.10,9.90,10.05,10.05,100000",
            "2026-12-01,10.50,12.10,10.40,11.90,11.90,100000",
        ]
    )
    + "\n"
)
BOLT = HEADER + "\n".join(bar_rows(date(2026, 11, 2), 21, close="8.00")) + "\n"  # ends 30 Nov

VUKG = HEADER + (
    "2026-11-26,56,57,55,56,56,1000\n"
    "2026-11-27,56,58,56,57,57,1000\n"
    "2026-11-30,57,59,56,58,58,1000\n"
    "2026-12-01,58,60,58,59.85,59.85,1000\n"
)
SONIA = (
    "date,rate\n"
    + "".join(f"2026-11-{d},3.65\n" for d in ("23", "24", "25", "26", "27", "30"))
    + "2026-12-01,3.65\n"
)
SOFR_DAYS = ("11-23", "11-24", "11-25", "11-27", "11-30", "12-01")  # not Thanksgiving
SOFR = "date,rate\n" + "".join(f"2026-{d},3.60\n" for d in SOFR_DAYS)
BENCH = {
    "benchmarks": {
        "VUKG": {
            "name": "Example index tracker",
            "currency": "GBP",
            "market": "LSE",
            "role": "index",
        },
        "SONIA": {
            "name": "Example pound cash rate",
            "currency": "GBP",
            "market": "LSE",
            "role": "cash",
        },
        "SOFR.US": {
            "name": "Example dollar cash rate",
            "currency": "USD",
            "market": "US",
            "role": "cash",
            "notice": "SOFR is subject to the Terms of Use posted at newyorkfed.org; "
            "shown by {publisher}.",
        },
    }
}


def write_benchmarks(root: Path) -> Path:
    (root / "bars").mkdir(parents=True)
    (root / "cash").mkdir()
    (root / "manifest.json").write_text(json.dumps(BENCH))
    (root / "bars" / "VUKG.csv").write_text(VUKG)
    (root / "cash" / "SONIA.csv").write_text(SONIA)
    (root / "cash" / "SOFR.US.csv").write_text(SOFR)
    return root


@pytest.fixture
def store():
    s = seeded_store()
    yield s
    s.conn.close()


@pytest.fixture
def data(tmp_path):
    manifest = {
        "symbols": {
            "ACME": {"name": "Acme Example", "currency": "GBP", "market": "LSE"},
            "BOLT": {"name": "Bolt Example", "currency": "GBP", "market": "LSE"},
        }
    }
    root = write_dir(
        tmp_path / "data", manifest=manifest, bars={"ACME": ACME, "BOLT": BOLT}, fundamentals={}
    )
    write_benchmarks(root / "benchmarks")
    return DashboardDataSource(root)


def setup(data, environ=None, costs=STAMP_ONLY, private_benchmarks=True) -> LedgerSetup:
    return LedgerSetup(
        rules=RULES,
        costs=costs,
        calendars={"LSE": CALENDAR, "US": US_CAL},
        base_currency="GBP",
        fx_conversion_cost_pct=Decimal("0.25"),
        max_rate_age_weekdays=3,
        benchmarks_dir=data.root / "benchmarks",
        publisher=((environ or {}).get("FINAETHREX_PUBLISHER") or "").strip() or None,
        private_benchmarks=private_benchmarks,
    )


def acme(store):
    return next(p for p in store.get_proposals(1) if p.order.symbol == "ACME")


# --- the first fill day -------------------------------------------------------------------


def london(y, m, d, hh, mm):
    from zoneinfo import ZoneInfo

    return datetime(y, m, d, hh, mm, tzinfo=ZoneInfo("Europe/London")).astimezone(UTC)


def test_a_run_on_friday_evening_first_fills_on_monday():
    finished = datetime(2026, 11, 27, 17, 0, tzinfo=UTC)
    assert earliest_fill(CALENDAR, "LSE", date(2026, 11, 27), finished) == date(2026, 11, 30)


def test_a_session_must_open_strictly_after_the_run_finished():
    before = london(2026, 11, 30, 7, 59)
    assert earliest_fill(CALENDAR, "LSE", date(2026, 11, 27), before) == date(2026, 11, 30)
    at_open = london(2026, 11, 30, 8, 0)
    assert earliest_fill(CALENDAR, "LSE", date(2026, 11, 27), at_open) == date(2026, 12, 1)


def test_a_us_run_in_the_london_evening_skips_the_session_already_open():
    """A = Monday (the last finished New York session); the run ends at 18:00 London on
    Tuesday, 13:00 in New York, after Tuesday's open: the first fill is Wednesday."""
    finished = london(2026, 12, 1, 18, 0)
    assert earliest_fill(US_CAL, "US", date(2026, 11, 30), finished) == date(2026, 12, 2)


# --- a proposal's outcome -----------------------------------------------------------------


def test_a_proposal_is_simulated_on_its_stored_terms(store, data):
    out = proposal_outcome(setup(data), store, data, acme(store), TODAY)
    assert out.reason is None
    r = out.result
    assert (r.ended, r.entry_at, r.fill_day) == (Ended.TARGET, EntryAt.OPEN, 1)
    assert (r.entry_date, r.entry_price) == (date(2026, 11, 30), Decimal("10.00"))
    assert (r.exit_date, r.exit_price) == (date(2026, 12, 1), Decimal("12.05"))
    assert out.evaluate_to == date(2026, 12, 1)
    assert out.terms.earliest_fill == date(2026, 11, 30)
    assert out.costs == Costs(buy_pct=Decimal("0.5"), sell_pct=Decimal(0))
    assert out.profit_before == Decimal(995) * Decimal("2.05")
    assert out.profit_after == Decimal(995) * (Decimal("12.05") - Decimal("10.05"))
    assert out.pounds is None  # already in pounds


def test_the_tracker_and_cash_cover_the_same_days(store, data):
    out = proposal_outcome(setup(data), store, data, acme(store), TODAY)
    tracker, cash = out.benchmarks
    assert tracker.role == "index" and tracker.name == "Example index tracker"
    assert (tracker.window.start_date, tracker.window.end_date) == (
        date(2026, 11, 27),
        date(2026, 12, 1),
    )
    assert tracker.window.change == Decimal("59.85") / Decimal("57") - 1
    assert cash.role == "cash" and cash.window is not None and cash.window.change > 0
    assert out.excess_after == out.result.return_after_costs - tracker.window.change


def test_bars_that_stop_before_the_market_s_data_end_are_missing_data(store, data):
    bolt = next(p for p in store.get_proposals(1) if p.order.symbol == "BOLT")
    out = proposal_outcome(setup(data), store, data, bolt, TODAY)
    assert out.result.ended is Ended.NOT_SIMULATED
    assert "no bar on 2026-12-01" in out.result.reason


def test_an_exit_is_not_simulated(store, data):
    exit_ = next(p for p in store.get_proposals(1) if p.order.symbol == "HLDA")
    assert proposal_outcome(setup(data), store, data, exit_, TODAY) is None


def test_an_unfinished_run_is_not_simulated(store, data):
    class Running:
        def __getattr__(self, name):
            return getattr(store, name)

        def get_run(self, run_id):
            return replace(store.get_run(run_id), finished_at=None)

    out = proposal_outcome(setup(data), Running(), data, acme(store), TODAY)
    assert out.result is None and "has not finished" in out.reason


def test_costs_the_engine_refuses_skip_the_trade_without_an_error(store, data):
    """A display-only card must never take down the proposal page, where orders are
    approved: costs that add up past the engine's limit give a reason, not an error."""
    too_much = CostSettings(Decimal(9), {"LSE": Decimal(4)})  # 11% on the buy
    out = proposal_outcome(setup(data, costs=too_much), store, data, acme(store), TODAY)
    assert out.result is None and "buy_pct" in out.reason


def test_a_market_without_a_calendar_is_not_simulated(store, data):
    no_calendars = replace(setup(data), calendars={})
    out = proposal_outcome(no_calendars, store, data, acme(store), TODAY)
    assert out.result is None and "calendar" in out.reason


def test_no_benchmarks_directory_says_how_to_fetch_it(store, data, tmp_path):
    out = proposal_outcome(
        replace(setup(data), benchmarks_dir=tmp_path / "none"), store, data, acme(store), TODAY
    )
    assert out.result.ended is Ended.TARGET  # the trade itself is still shown
    assert all(b.window is None and b.reason for b in out.benchmarks)


def test_the_symbol_list_has_one_outcome_per_entry_proposal(store, data):
    proposals = store.get_proposals(1)
    outcomes = symbol_outcomes(setup(data), store, data, proposals, TODAY)
    assert sorted(outcomes) == sorted(p.id for p in proposals if p.order.intent == "entry")
    assert outcomes[acme(store).id].result.ended is Ended.TARGET


# --- benchmark lines ----------------------------------------------------------------------

FILLED = TradeResult(
    Ended.TARGET,
    fill_day=1,
    entry_date=date(2026, 11, 30),
    entry_price=Decimal(100),
    entry_at=EntryAt.OPEN,
    exit_date=date(2026, 12, 1),
    exit_price=Decimal(110),
)


def test_sofr_without_a_configured_publisher_shows_no_figure(data):
    (cash,) = [
        b
        for b in benchmark_lines(setup(data), "US", "USD", FILLED, date(2026, 12, 1))
        if b.role == "cash"
    ]
    assert cash.window is None
    assert "publisher not configured" in cash.reason


def test_sofr_with_its_publisher_carries_the_complete_notice(data):
    env = {"FINAETHREX_PUBLISHER": "Example Operator Ltd"}
    lines = benchmark_lines(setup(data, env), "US", "USD", FILLED, date(2026, 12, 1))
    (cash,) = [b for b in lines if b.role == "cash"]
    assert cash.window is not None
    assert "Example Operator Ltd" in cash.notice and "{publisher}" not in cash.notice
    (tracker,) = [b for b in lines if b.role == "index"]
    assert tracker.window is None and "no index benchmark for market US" in tracker.reason


# --- pound figures ------------------------------------------------------------------------

RATES = (RateRow(date(2026, 11, 30), Decimal("1.25")), RateRow(date(2026, 12, 1), Decimal("1.30")))


def test_a_dollar_trade_in_pounds_at_the_rate_of_each_day():
    costs = Costs(buy_pct=Decimal("0.25"), sell_pct=Decimal("0.25"))
    p = pound_figures(10, FILLED, costs, RATES, "GBPUSD", max_age=3)
    assert p.reason is None
    assert (p.entry_rate.rate, p.exit_rate.rate) == (Decimal("1.25"), Decimal("1.30"))
    assert p.before == Decimal(1100) / Decimal("1.30") - Decimal(1000) / Decimal("1.25")
    paid = Decimal(1000) * Decimal("1.0025") / Decimal("1.25")
    got = Decimal(1100) * Decimal("0.9975") / Decimal("1.30")
    assert p.after == got - paid


def test_a_stale_or_missing_rate_gives_no_pound_figure():
    old = (RateRow(date(2026, 11, 20), Decimal("1.25")),)
    p = pound_figures(10, FILLED, Costs(Decimal(0), Decimal(0)), old, "GBPUSD", max_age=3)
    assert p.before is None and "weekdays old" in p.reason
    p = pound_figures(10, FILLED, Costs(Decimal(0), Decimal(0)), (), "GBPUSD", max_age=3)
    assert p.before is None and "no GBPUSD rate" in p.reason


def test_an_entry_without_its_stored_prices_says_so_rather_than_nothing(store, data):
    """An entry written before reference prices were stored is not the ledger being off:
    it gets its own reason, so the page never says the ledger is not set up."""
    old = replace(acme(store), reference_price=None, reference_date=None)
    out = proposal_outcome(setup(data), store, data, old, TODAY)
    assert out.result is None and "no stored reference price" in out.reason


def test_any_error_in_one_simulation_becomes_its_reason_not_a_failed_page(store, data):
    """The card sits on the page where orders are approved: an error from the store or
    anywhere else in one proposal's simulation must give that proposal a reason, never
    take the page down (a run that cannot be read raises StoreError, not ValueError)."""
    lost = replace(acme(store), run_id=None)
    outcomes = symbol_outcomes(setup(data), store, data, [lost], TODAY)
    assert outcomes[lost.id].result is None
    assert "could not be simulated" in outcomes[lost.id].reason


# --- what the public demo may show --------------------------------------------------------


def test_the_demo_shows_only_benchmarks_whose_terms_allow_a_public_site(store, data):
    """Off by default (the server): the trackers (Yahoo) and SONIA (Bank of England) are
    not shown, each with its reason; nothing about them is even read."""
    out = proposal_outcome(setup(data, private_benchmarks=False), store, data, acme(store), TODAY)
    tracker, cash = out.benchmarks
    for line in (tracker, cash):
        assert line.window is None and line.notice is None
        assert "not shown on the demo" in line.reason
    assert out.excess_after is None and out.result is not None  # the trade itself still shows


def test_the_demo_still_shows_sofr_with_its_notice(data):
    env = {"FINAETHREX_PUBLISHER": "Example Operator Ltd"}
    lines = benchmark_lines(
        setup(data, env, private_benchmarks=False), "US", "USD", FILLED, date(2026, 12, 1)
    )
    tracker, cash = lines
    assert "not shown on the demo" in tracker.reason
    assert cash.window is not None and "Example Operator Ltd" in cash.notice


def test_on_the_demo_a_missing_benchmarks_folder_does_not_hide_the_reason(data, tmp_path):
    """The server holds only what it may show: the hidden lines say so, not 'fetch it'."""
    demo = replace(setup(data, private_benchmarks=False), benchmarks_dir=tmp_path / "none")
    tracker, cash = benchmark_lines(demo, "LSE", "GBP", FILLED, date(2026, 12, 1))
    assert "not shown on the demo" in tracker.reason and "not shown on the demo" in cash.reason


def test_on_the_demo_a_broken_hidden_benchmark_cannot_hide_sofr_or_leak_its_path(data):
    """Hidden entries are skipped before anything of theirs is read: a damaged tracker
    file or a missing SONIA file changes nothing for SOFR, and no path reaches the page."""
    root = data.root / "benchmarks"
    (root / "bars" / "VUKG.csv").write_text("not,a,bars,file\n")
    (root / "cash" / "SONIA.csv").unlink()
    env = {"FINAETHREX_PUBLISHER": "Example Operator Ltd"}
    demo = setup(data, env, private_benchmarks=False)
    tracker, cash = benchmark_lines(demo, "US", "USD", FILLED, date(2026, 12, 1))
    assert cash.window is not None and cash.reason is None
    assert "not shown on the demo" in tracker.reason
    assert "VUKG" not in tracker.reason and str(root) not in tracker.reason


def test_a_proposal_written_before_markets_were_stored_takes_its_symbol_s_market(store, data):
    """Rows from before migration 0011 have market None. The card asks the data source
    for the symbol's market at read time; the stored row is never changed."""
    old = replace(acme(store), market=None)
    out = proposal_outcome(setup(data), store, data, old, TODAY)
    assert out.reason is None and out.result.ended is Ended.TARGET
    assert out == proposal_outcome(setup(data), store, data, acme(store), TODAY)
    assert acme(store).market == "LSE"  # the store still holds what it held


def test_a_symbol_the_data_does_not_know_says_its_market_is_unknown(store, data):
    old = replace(acme(store), market=None)
    old = replace(old, order=replace(old.order, symbol="GONE"))
    out = proposal_outcome(setup(data), store, data, old, TODAY)
    assert out.result is None and "market" in out.reason and "None" not in out.reason


def test_a_market_correction_comes_before_the_data_source_and_must_fit(store, data):
    """As everywhere else (data/packs.py own_markets): the owner's correction first,
    then the data source's listing; and the market must fit the symbol and currency
    (check_listing), or the card gives the reason instead of a confident wrong result."""

    class Corrected:
        def __getattr__(self, name):
            return getattr(store, name)

        def market_corrections(self):
            return {"ACME": "US"}  # data lists ACME in LSE; ACME cannot be a US line

    old = replace(acme(store), market=None)
    out = proposal_outcome(setup(data), Corrected(), data, old, TODAY)
    assert out.result is None and "US" in out.reason and "must end in .US" in out.reason
