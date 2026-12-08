"""The proposer per market (design: docs/design/screening-per-market.md, section 8.1).

Each entry is priced on its own market's calendar and as of its own market's date, with
one cut per market; ``entry_markets`` switches entries off for a market without touching
its exits, which take their market and currency from the holding (decision 8).
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.proposer import ProposerInputError, SkipReason, price_entry
from finaethrex.risk import Decision, ExchangeRate, Position
from finaethrex.risk.hashing import canonical
from finaethrex.screener import Bar
from finaethrex.store import Store, connect, migrate
from tests.proposer.helpers import (
    AS_OF,
    CALENDAR,
    CALENDARS,
    CONFIG,
    NOW,
    US_CALENDAR,
    Scenario,
    account,
    flat,
    outline,
    placed_entry,
)

D = Decimal
RATE = ExchangeRate("GBPUSD", D("1.25"), NOW.date())
AAPL = Position("AAPL.US", 10, D("190.00"), "USD")


def us_bars(end: date, count: int = 30) -> tuple[Bar, ...]:
    return flat("100.00", count, end, spread="1.00", calendar=US_CALENDAR)


def us_buy(scenario: Scenario, symbol: str = "MSFT.US", confidence: str = "0.8", bars=None):
    return scenario.buy(symbol, confidence, currency="USD", market="US", bars=bars)


def skips(summary):
    return [(s.symbol, s.reason) for s in summary.skipped]


# each market on its own calendar -----------------------------------------------------


@pytest.mark.parametrize(
    ("holiday", "us_day", "london_day"),
    [
        (date(2026, 5, 4), date(2026, 5, 6), date(2026, 5, 7)),  # Early May bank holiday
        (date(2026, 8, 31), date(2026, 9, 1), date(2026, 9, 2)),  # Summer bank holiday
    ],
)
def test_a_us_entry_across_a_london_bank_holiday_is_priced_on_the_us_calendar(
    scenario, holiday, us_day, london_day
):
    bars = us_bars(us_day)
    window = bars[-(CONFIG.atr_period + 1) :]
    assert holiday in {b.date for b in window}  # New York traded; London did not
    with pytest.raises(Exception, match="non-trading day"):
        price_entry(bars, CONFIG, CALENDAR, us_day)  # what London's calendar would say

    scenario.account = replace(account(), fx_rates=(RATE,))
    scenario.as_of = london_day
    scenario.market_dates = {"US": us_day}
    us_buy(scenario, bars=bars)
    summary = scenario.propose()
    assert summary.skipped == ()
    (p,) = summary.proposals
    assert p.prices.reference_date == us_day
    assert (p.order.currency, p.order.entry_price) == ("USD", D("100.50"))
    assert p.verdict.decision is Decision.PASS, p.verdict.reasons
    assert p.verdict.fx_rate == RATE


def test_a_us_reference_age_is_counted_on_the_us_calendar(scenario):
    """Last US close Wed 25 Nov, US date Fri 27 Nov: one US trading day (Thanksgiving is
    closed), but two London ones. With a limit of one, only the US count passes."""
    scenario.account = replace(account(), fx_rates=(RATE,))
    scenario.market_dates = {"US": date(2026, 11, 27)}
    us_buy(scenario, bars=us_bars(date(2026, 11, 25)))
    summary = scenario.propose(config=replace(CONFIG, max_reference_age_trading_days=1))
    assert skips(summary) == []
    (p,) = summary.proposals
    assert p.prices.reference_date == date(2026, 11, 25)


# one cut per market --------------------------------------------------------------------


def test_each_market_is_cut_at_its_own_date(scenario):
    """London's date is Fri 27 Nov and the US date Wed 25 Nov. A US bar on Fri 27 Nov
    (an open US session, on or before London's date) is never read: it is garbage, and
    reading it would make the bars bad. The London share is still read to 27 Nov."""
    garbage = Bar(date(2026, 11, 27), D("500"), D("1"), D("900"), D("500"), D("500"), 1)
    scenario.account = replace(account(), fx_rates=(RATE,))
    scenario.market_dates = {"US": date(2026, 11, 25)}
    us_buy(scenario, bars=us_bars(date(2026, 11, 25)) + (garbage,))
    scenario.buy("AAA", "0.7")
    summary = scenario.propose()
    assert skips(summary) == []
    by_symbol = {p.symbol: p for p in summary.proposals}
    assert by_symbol["MSFT.US"].prices.reference_date == date(2026, 11, 25)
    assert by_symbol["MSFT.US"].prices.reference_price == D("100.00")
    assert by_symbol["AAA"].prices.reference_date == AS_OF
    logged = scenario.store.get_proposer_run(scenario.run.id).result
    assert logged["market_dates"] == {"LSE": "2026-11-27", "US": "2026-11-25"}


def test_a_us_bar_after_the_us_date_changes_nothing(store):
    def run(extra: tuple[Bar, ...], now):
        s = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
        s.account = replace(account(), fx_rates=(RATE,))
        s.market_dates = {"US": date(2026, 11, 25)}
        us_buy(s, bars=us_bars(date(2026, 11, 25)) + extra)
        summary = s.propose(now=now)
        store.finish_run(s.run.id, "succeeded", now + timedelta(minutes=1))
        return outline(summary)

    later = Bar(date(2026, 11, 27), D("140"), D("150"), D("130"), D("140"), D("140"), 1)
    assert run((later,), NOW + timedelta(days=1)) == run((), NOW)


def test_a_london_only_run_is_unchanged_by_a_us_date(store):
    def run(market_dates, now):
        s = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
        s.market_dates = market_dates
        s.buy("AAA", "0.9")
        s.buy("BBB", "0.7", bars=flat(count=10))
        summary = s.propose(now=now)
        store.finish_run(s.run.id, "succeeded", now + timedelta(minutes=1))
        return outline(summary)

    assert run({"US": date(2026, 11, 25)}, NOW + timedelta(days=1)) == run({}, NOW)


# entry_markets ---------------------------------------------------------------------------


def _one_slot_left(scenario: Scenario, snapshot_holding: bool = True) -> None:
    """AAPL.US held (a US snapshot holding) and four entries placed this week: the weekly
    cap of five leaves room for exactly one entry."""
    if snapshot_holding:
        scenario.store.add_snapshot(
            taken_at=NOW - timedelta(hours=1),
            currency="GBP",
            cash=D("100000"),
            equity=D("100000"),
            positions=(AAPL,),
            markets={"AAPL.US": "US"},
        )
    scenario.account = replace(
        account(
            positions=(AAPL,),
            placed_this_week=tuple(placed_entry(s) for s in ("P1", "P2", "P3", "P4")),
        ),
        fx_rates=(RATE,),
    )
    scenario.market_dates = {"US": date(2026, 11, 25)}
    scenario.review("AAPL.US", currency="USD", market="US")
    us_buy(scenario, "MSFT.US", "0.9", bars=us_bars(date(2026, 11, 25)))
    scenario.buy("AAA", "0.8")


def test_with_both_markets_on_the_us_buy_takes_the_one_slot(scenario):
    _one_slot_left(scenario)
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAPL.US", "MSFT.US"]
    assert skips(summary) == [("AAA", SkipReason.NO_SLOTS)]


def test_with_us_entries_off_a_us_buy_is_skipped_without_a_slot_and_its_sell_still_exits(
    scenario,
):
    """Decision 8: the exit takes its market and currency from the holding, whatever
    entry_markets says; the switched-off buy uses no slot, so the London buy gets it."""
    _one_slot_left(scenario)
    summary = scenario.propose(config=replace(CONFIG, entry_markets=("LSE",)))
    assert skips(summary) == [("MSFT.US", SkipReason.MARKET_NOT_TRADED)]
    assert summary.skipped[0].detail == "entries in US shares are switched off (entry_markets)"
    assert summary.skipped[0].market == "US"
    exit_, entry = summary.proposals
    assert (exit_.symbol, exit_.order.intent, exit_.order.qty) == ("AAPL.US", "exit", 10)
    assert entry.symbol == "AAA" and entry.order.intent == "entry"

    stored = {p.order.symbol: p for p in scenario.store.get_proposals(scenario.run.id)}
    assert (stored["AAPL.US"].market, stored["AAPL.US"].order.currency) == ("US", "USD")
    assert (stored["AAA"].market, stored["AAA"].order.currency) == ("LSE", "GBP")


def test_the_market_is_in_the_logged_result(scenario):
    _one_slot_left(scenario)
    scenario.propose(config=replace(CONFIG, entry_markets=("LSE",)))
    record = scenario.store.get_proposer_run(scenario.run.id)
    assert [(p["symbol"], p["market"]) for p in record.result["proposals"]] == [
        ("AAPL.US", "US"),
        ("AAA", "LSE"),
    ]
    assert [(s["symbol"], s["market"], s["reason"]) for s in record.result["skipped"]] == [
        ("MSFT.US", "US", "market_not_traded")
    ]


def test_entry_markets_is_logged_with_the_run(scenario):
    config = replace(CONFIG, entry_markets=("LSE",))
    scenario.buy("AAA")
    scenario.propose(config=config)
    record = scenario.store.get_proposer_run(scenario.run.id)
    assert record.config["fields"]["entry_markets"] == canonical(("LSE",))
    assert record.config_hash == config.config_hash() != CONFIG.config_hash()


def test_a_sell_with_us_entries_off_exits_even_without_a_snapshot(scenario):
    """No snapshot holds AAPL.US (the gate decides on the account it is given): the exit
    is still built from the holding's quantity and currency."""
    scenario.account = account(positions=(AAPL,))
    scenario.review("AAPL.US", currency="USD", market="US")
    (p,) = scenario.propose(config=replace(CONFIG, entry_markets=("LSE",))).proposals
    assert (p.order.intent, p.order.currency, p.order.qty) == ("exit", "USD", 10)


# inputs ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"calendars": {"US": US_CALENDAR}}, "calendars must have a TradingCalendar for LSE"),
        ({"calendars": {**CALENDARS, "LSE": "lse"}}, "for LSE"),
        ({"market_dates": {"US": date(2026, 11, 30)}}, "after the run's as_of"),
        ({"market_dates": {"XETRA": date(2026, 11, 25)}}, "unknown market XETRA"),
        ({"market_dates": {"US": "2026-11-25"}}, "the US date must be a date"),
        ({"market_dates": {"LSE": date(2026, 11, 26)}}, "London's date is the run's as_of"),
        ({"market_dates": None}, "market_dates must be a mapping"),
    ],
)
def test_bad_calendars_or_market_dates_are_refused(scenario, changes, match):
    scenario.buy("AAA")
    with pytest.raises(ProposerInputError, match=match):
        scenario.propose(**changes)


def test_same_inputs_same_proposals_across_markets():
    def fresh():
        conn = connect(":memory:")
        migrate(conn, NOW)
        store = Store(conn)
        s = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
        _one_slot_left(s)
        return outline(s.propose(config=replace(CONFIG, entry_markets=("LSE",))))

    assert fresh() == fresh()


# a market's holiday list that does not cover the window ---------------------------------


def test_a_us_calendar_without_the_year_skips_only_the_us_entry(scenario):
    """US holidays listed only to 2025, a run in 2026: the US buy is skipped with its
    reason and a run warning; the US holding's sell and the London buy still go ahead."""
    from finaethrex.screener import TradingCalendar

    _one_slot_left(scenario)
    stale_us = {**CALENDARS, "US": TradingCalendar([date(2025, 12, 25)])}
    summary = scenario.propose(calendars=stale_us)
    assert [p.symbol for p in summary.proposals] == ["AAPL.US", "AAA"]
    (skip,) = summary.skipped
    assert (skip.symbol, skip.reason, skip.market) == (
        "MSFT.US",
        SkipReason.CALENDAR_NOT_COVERED,
        "US",
    )
    assert "no US holidays are listed for 2026" in skip.detail
    assert summary.warnings == (skip.detail,)
    logged = scenario.store.get_proposer_run(scenario.run.id).result
    assert logged["warnings"] == [skip.detail]
    assert logged["skipped"][0]["reason"] == "calendar_not_covered"


def test_a_candidate_without_a_market_gets_its_own_skip_detail(scenario, monkeypatch):
    """A candidate written before migration 0011 has no market. The proposer reads only
    this run's candidates, which now always have one; the old shape is forced here."""
    from dataclasses import replace as dc_replace

    us_buy(scenario)
    store = scenario.store
    original = store.get_candidate
    monkeypatch.setattr(store, "get_candidate", lambda cid: dc_replace(original(cid), market=None))
    (skip,) = scenario.propose().skipped
    assert skip.reason is SkipReason.MARKET_NOT_TRADED
    assert skip.detail == "candidate predates markets (migration 0011); no market recorded"
    assert skip.market is None


def test_a_london_gap_inside_the_window_skips_the_entry_not_the_exits(scenario):
    """London lists 2026 (as_of's year) but not 2025, where AAA's window starts: AAA is
    skipped with the reason and the held share's sell still exits."""
    from finaethrex.screener import TradingCalendar

    scenario.as_of = date(2026, 1, 6)
    scenario.account = account(positions=(Position("ZZZ", 100, D("10"), "GBP"),))
    scenario.review("ZZZ")
    scenario.buy("AAA", bars=flat(count=30, end=date(2026, 1, 6)))
    london_2026 = TradingCalendar([date(2026, 1, 1)])
    summary = scenario.propose(calendars={**CALENDARS, "LSE": london_2026})
    assert [(p.symbol, p.order.intent) for p in summary.proposals] == [("ZZZ", "exit")]
    assert skips(summary) == [("AAA", SkipReason.CALENDAR_NOT_COVERED)]
    assert "no holidays are listed for 2025" in summary.warnings[0]


@pytest.mark.parametrize("us", [None, "nyse", "missing"])
def test_a_market_without_a_calendar_skips_only_its_entries(scenario, us):
    """One missing piece never blocks exits: with no US calendar the US buy is skipped
    with a warning, while the US holding's agreed sell and the London buy go ahead."""
    _one_slot_left(scenario)
    calendars = {"LSE": CALENDAR} if us == "missing" else {"LSE": CALENDAR, "US": us}
    summary = scenario.propose(calendars=calendars)
    assert [(p.symbol, p.order.intent) for p in summary.proposals] == [
        ("AAPL.US", "exit"),
        ("AAA", "entry"),
    ]
    (skip,) = summary.skipped
    assert (skip.symbol, skip.reason, skip.market) == (
        "MSFT.US",
        SkipReason.CALENDAR_NOT_COVERED,
        "US",
    )
    assert skip.detail == "no calendar for market US: its entries cannot be priced"
    assert summary.warnings == (skip.detail,)
    stored = {p.order.symbol: p for p in scenario.store.get_proposals(scenario.run.id)}
    assert (stored["AAPL.US"].market, stored["AAPL.US"].order.currency) == ("US", "USD")
