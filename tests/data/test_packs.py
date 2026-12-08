"""The pack builder: scores from the store, everything else from the provider."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from finaethrex.analyst import Mode, check_pack
from finaethrex.data import (
    DataError,
    FileDataProvider,
    build_pack,
    build_subjects,
    held_currencies,
    held_currency_mismatches,
    holding_markets,
    mark_to_market,
    price_summary,
)
from finaethrex.data.provider import UnknownSymbol
from finaethrex.risk import Position
from finaethrex.screener import Bar, TradingCalendar
from finaethrex.store import Store, connect, migrate
from tests.data.helpers import HEADER, write_dir
from tests.markets.helpers import add_third_market

CALENDAR = TradingCalendar(())
CALENDARS = {"LSE": CALENDAR, "US": CALENDAR}
MARKETS = {"AAA": "LSE", "BBB": "LSE", "ZZZ": "LSE"}  # the holdings' stamped markets

AS_OF = date(2026, 11, 27)
T0 = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def clock():
    clock.t += timedelta(seconds=1)
    return clock.t


@pytest.fixture
def store():
    clock.t = T0
    conn = connect()
    migrate(conn, T0)
    yield Store(conn)
    conn.close()


def bar(day: date, close: str, high: str | None = None, low: str | None = None) -> Bar:
    c = Decimal(close)
    return Bar(day, c, Decimal(high or close), Decimal(low or close), c, c, 1000)


def weekdays(end: date, n: int) -> list[date]:
    days, day = [], end
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


# price summary -------------------------------------------------------------------------


def test_price_summary_by_hand():
    days = weekdays(AS_OF, 300)
    bars = [bar(d, "10.00") for d in days]
    bars[-22] = bar(days[-22], "8.00")  # 21 bars before the last
    bars[-253] = bar(days[-253], "5.00")  # 252 bars before the last
    bars[-5] = bar(days[-5], "10.00", high="12.50")
    bars[0] = bar(days[0], "10.00", low="1.00")  # more than a year back: outside 52w
    s = price_summary(bars, AS_OF)
    assert (s.last_date, s.last_close) == (AS_OF, Decimal("10.00"))
    assert s.high_52w == Decimal("12.50")
    assert s.low_52w == Decimal("5.00")
    assert s.change_1m == 0.25  # 10 / 8 - 1
    assert s.change_12m == 1.0  # 10 / 5 - 1


def test_price_summary_with_short_history_has_no_changes():
    bars = [bar(d, "10.00") for d in weekdays(AS_OF, 15)]
    s = price_summary(bars, AS_OF)
    assert (s.change_1m, s.change_12m) == (None, None)


def test_price_summary_ignores_bars_after_as_of():
    bars = [bar(AS_OF, "10.00"), bar(AS_OF + timedelta(days=3), "99.00", high="99.00")]
    s = price_summary(bars, AS_OF)
    assert (s.last_close, s.high_52w) == (Decimal("10.00"), Decimal("10.00"))


def test_price_summary_needs_a_bar():
    with pytest.raises(DataError, match="no bars on or before"):
        price_summary([bar(AS_OF + timedelta(days=1), "10.00")], AS_OF)


def test_price_summary_needs_a_bar_in_the_last_year():
    old = AS_OF - timedelta(days=400)
    with pytest.raises(DataError, match=f"no bars in the year before {AS_OF}"):
        price_summary([bar(old, "10.00")], AS_OF)


# packs from the store ------------------------------------------------------------------


SCORES = {
    "as_of": "2026-11-27",
    "config_hash": "ab" * 32,
    "symbol": "AAA",
    "currency": "GBP",
    "rank": 1,
    "selected": True,
    "combined": 0.8125,
    "components": {"momentum": 0.9, "trend": 0.75, "quality": 0.5, "volatility": 1.0},
    "raw": {"last_close": Decimal("10.00"), "momentum_return": 0.21, "roe": None},
    "flags": [],
    "quality_missing_reason": None,
}


def screened(store: Store, symbols=("AAA",)):
    run = store.start_run(clock())
    store.add_screen_run(
        run.id,
        as_of=AS_OF,
        config_hash="ab" * 32,
        result={"markets": {"LSE": {"eligible": 97}}},
        created_at=clock(),
    )
    for i, symbol in enumerate(symbols, start=1):
        scores = SCORES | {"symbol": symbol, "rank": i, "market_rank": i}
        store.add_candidate(run.id, symbol, "GBP", scores, clock(), market="LSE")
    return run


@pytest.fixture
def provider(tmp_path):
    return FileDataProvider(write_dir(tmp_path / "data"))


def test_pack_takes_scores_from_the_stored_candidate(store, provider):
    run = screened(store)
    (candidate,) = store.get_candidates(run.id)
    pack = build_pack(candidate, provider, AS_OF, eligible=97)
    assert (pack.market_rank, pack.market_eligible) == (1, 97)
    assert pack.scores == {
        "momentum": 0.9,
        "trend": 0.75,
        "quality": 0.5,
        "volatility": 1.0,
        "combined": 0.8125,
    }
    assert pack.raw_values == {
        "last_close": Decimal("10.00"),
        "momentum_return": 0.21,
        "roe": None,
    }
    assert (pack.symbol, pack.currency, pack.as_of) == ("AAA", "GBP", AS_OF)
    assert pack.price.last_close == Decimal("10.00")
    assert [f.published_on for f in pack.fundamentals] == [date(2026, 3, 12)]  # later dropped
    assert [e.id for e in pack.evidence] == ["AAA-n1"]  # later dropped
    assert check_pack(pack) is pack  # the analyst accepts it


def test_subjects_new_for_screened_and_review_for_held(store, provider):
    run = screened(store, ("AAA",))
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    subjects = build_subjects(
        store, run.id, provider, AS_OF, held, markets=MARKETS, market_dates={}, clock=clock
    )
    # held reviews first (decision 14)
    assert [(s.pack.symbol, s.mode) for s in subjects] == [("BBB", Mode.REVIEW), ("AAA", Mode.NEW)]
    bbb = store.get_candidate(subjects[0].candidate_id)
    assert (bbb.origin, bbb.scores) == ("held", {})
    assert subjects[0].pack.scores == {} and subjects[0].pack.raw_values == {}
    assert [s.pack.market for s in subjects] == ["LSE", "LSE"]


class MarketSpy:
    """A provider that records which symbols' markets were asked for, and lists every
    symbol under the other market."""

    def __init__(self, provider: FileDataProvider) -> None:
        self.provider = provider
        self.asked: list[str] = []

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def market(self, symbol: str) -> str:
        self.asked.append(symbol)
        return "US" if self.provider.market(symbol) == "LSE" else "LSE"


def test_a_held_candidate_takes_its_market_from_the_holding(store, provider):
    """Decision 8: from the holding (the snapshot's stamped market), never from the
    data source, which here lists BBB under the other market."""
    run = screened(store, ("AAA",))
    spy = MarketSpy(provider)
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    subjects = build_subjects(
        store, run.id, spy, AS_OF, held, markets={"BBB": "LSE"}, market_dates={}, clock=clock
    )
    assert spy.asked == []
    assert store.get_candidate(subjects[0].candidate_id).market == "LSE"


def test_a_held_position_without_a_market_is_not_reviewed(store, provider):
    """It cannot be dated on its market's calendar: no review, no candidate row. The run
    goes on; the snapshot lists it (AccountSnapshot.without_market) and it can be exited."""
    run = screened(store, ("AAA",))
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    subjects = build_subjects(
        store, run.id, provider, AS_OF, held, markets={"BBB": None}, market_dates={}, clock=clock
    )
    assert [s.pack.symbol for s in subjects] == ["AAA"]
    assert store.find_candidate(run.id, "BBB") is None


# a holding's market --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "expected"),
    [({}, "LSE"), ({"BBB": None}, "LSE"), ({"BBB": "LSE"}, "LSE")],
)
def test_holding_markets_keeps_the_stored_market_else_the_listing(provider, stored, expected):
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    assert holding_markets(held, provider, stored) == ({"BBB": expected}, (), {})


def test_holding_markets_keeps_the_stored_market_of_a_symbol_not_listed(provider):
    held = [Position("GONE", 1, Decimal("1"), "GBP"), Position("LOST", 1, Decimal("1"), "GBP")]
    markets, _, _ = holding_markets(held, provider, {"GONE": "LSE"})
    assert markets == {"GONE": "LSE", "LOST": None}


class Failing:
    """A data source whose market lookup fails for a reason other than an unknown symbol."""

    def __init__(self, provider) -> None:
        self.provider = provider

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def market(self, symbol: str) -> str:
        raise DataError("manifest.json could not be read")


def test_holding_markets_never_fails_on_a_data_failure(provider):
    """One bad holding never fails the run (owner). A holding with its own market keeps
    it; one with none is left without a market. Either way the error is noted."""
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    markets, notes, issues = holding_markets(held, Failing(provider), {"BBB": "LSE"})
    assert markets == {"BBB": "LSE"} and issues == {}
    assert any("BBB" in n and "could not be read" in n for n in notes)
    markets, notes, issues = holding_markets(held, Failing(provider), {})
    assert markets == {"BBB": None}
    assert any("BBB" in n and "could not be read" in n for n in notes)


def test_an_unknown_symbol_is_its_own_data_error(provider):
    with pytest.raises(UnknownSymbol, match="ZZZ is not in"):
        provider.market("ZZZ")
    assert issubclass(UnknownSymbol, DataError)  # callers that catch DataError still do


@pytest.mark.parametrize("source", ["stored", "bought"])
def test_holding_markets_keeps_its_own_market_over_a_listing_elsewhere(
    store, provider, monkeypatch, source
):
    """Stored, or bought through a proposal: the holding's own, checked market is kept;
    the disagreement is a note and an Action needed issue naming the correction command."""
    other = add_third_market(store.conn, monkeypatch)
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    stored = {"BBB": other} if source == "stored" else {}
    bought = {"BBB": other} if source == "bought" else {}
    markets, notes, issues = holding_markets(held, provider, stored, bought=bought)
    assert markets == {"BBB": other}
    (note,) = notes
    assert f"BBB is held in the {other} market but the data source lists it in LSE" in note
    assert "finaethrex-correct-market --db DB --symbol BBB --market" in note
    assert "if the data source is wrong" in note and "takes precedence" in note
    assert issues == {"BBB": note}


def test_a_correction_is_used_even_when_the_data_source_disagrees(provider):
    """Stored market right, data source wrong: the correction is authoritative, and the
    disagreement is kept visible as a run note."""
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    markets, notes, issues = holding_markets(
        held, MarketSpy(provider), {"BBB": "LSE"}, corrections={"BBB": "LSE"}
    )
    assert markets == {"BBB": "LSE"} and issues == {}  # put right by hand: a note only
    (note,) = notes
    assert "BBB" in note and "LSE" in note and "data source lists it in US" in note


def test_holding_markets_applies_the_latest_correction_before_comparing(provider):
    held = [Position("BBB", 100, Decimal("9.00"), "GBP")]
    result = holding_markets(held, provider, {"BBB": "US"}, corrections={"BBB": "LSE"})
    assert result == ({"BBB": "LSE"}, (), {})  # the source agrees: no note


def test_holding_markets_drops_a_kept_market_that_does_not_fit(provider):
    """Checked here, in the packs step, before any analyst call: the holding is left
    without a market (not reviewed, listed), and nothing fails."""
    held = [Position("GONE", 1, Decimal("1"), "GBP")]
    markets, notes, issues = holding_markets(held, provider, {"GONE": "US"})
    assert markets == {"GONE": None}
    assert re.search(r"GONE.*must end in \.US.*finaethrex-correct-market", issues["GONE"])
    assert notes == (issues["GONE"],)


def test_held_symbol_the_screener_selected_is_reviewed_once_under_its_row(store, provider):
    run = screened(store, ("AAA", "BBB"))
    held = [Position("AAA", 100, Decimal("9.00"), "GBP")]
    subjects = build_subjects(
        store, run.id, provider, AS_OF, held, markets=MARKETS, market_dates={}, clock=clock
    )
    assert [(s.pack.symbol, s.mode) for s in subjects] == [("AAA", Mode.REVIEW), ("BBB", Mode.NEW)]
    aaa = store.get_candidate(subjects[0].candidate_id)
    assert aaa.origin == "screener"  # the screener's row, with its scores
    assert subjects[0].pack.scores["combined"] == 0.8125
    assert len(store.get_candidates(run.id)) == 2  # no extra row


def test_held_position_missing_from_the_data_fails(store, provider):
    run = screened(store)
    held = [Position("ZZZ", 10, Decimal("1.00"), "GBP")]
    with pytest.raises(DataError, match="ZZZ is not in"):
        build_subjects(
            store, run.id, provider, AS_OF, held, markets=MARKETS, market_dates={}, clock=clock
        )


def test_pack_names_the_symbol_with_no_bars_in_the_last_year(store, tmp_path):
    old = HEADER + "2025-09-01,9.00,9.00,9.00,9.00,9.00,1\n"
    p = FileDataProvider(write_dir(tmp_path / "d", bars={"AAA": old, "BBB": old}))
    run = screened(store)
    (candidate,) = store.get_candidates(run.id)
    with pytest.raises(DataError, match=f"AAA: no bars in the year before {AS_OF}"):
        build_pack(candidate, p, AS_OF, eligible=97)


def test_mark_to_market_uses_the_last_close_on_or_before_as_of(tmp_path):
    text = HEADER + "2026-11-26,9.00,9.00,9.00,9.00,9.00,1\n2026-11-27,9.50,9.50,9.50,9.50,9.50,1\n"
    text += "2026-11-30,20.00,20.00,20.00,20.00,20.00,1\n"
    p = FileDataProvider(write_dir(tmp_path / "d", bars={"AAA": text, "BBB": text}))
    (marked,) = mark_to_market(
        [Position("AAA", 10, Decimal("1.00"), "GBP")],
        p,
        AS_OF,
        CALENDARS,
        markets=MARKETS,
        market_dates={},
        max_stale=5,
    )
    assert marked == Position(
        "AAA", 10, Decimal("9.50"), "GBP", stale=False, price_date=AS_OF, price_age=0
    )


@pytest.mark.parametrize(
    ("last", "age", "stale"), [("2026-11-20", 5, False), ("2026-11-19", 6, True)]
)
def test_mark_to_market_flags_a_price_older_than_the_staleness_limit(tmp_path, last, age, stale):
    """Ages count trading days after the last close up to as_of, as the screener does."""
    text = HEADER + f"{last},9.00,9.00,9.00,9.00,9.00,1\n"
    p = FileDataProvider(write_dir(tmp_path / "d", bars={"AAA": text, "BBB": text}))
    (marked,) = mark_to_market(
        [Position("AAA", 10, Decimal("1.00"), "GBP")],
        p,
        AS_OF,
        CALENDARS,
        markets=MARKETS,
        market_dates={},
        max_stale=5,
    )
    assert (marked.stale, marked.price_age, str(marked.price_date)) == (stale, age, last)
    assert marked.last_price == Decimal("9.00")  # the last known price is kept


def test_mark_to_market_leaves_a_position_whose_currency_the_data_disagrees_with_unpriced(
    tmp_path,
):
    """The snapshot says GBP, the data source prices AAA in USD: a USD close stored as a
    GBP price would put a wrong figure into the equity every entry is sized against. So
    it is left unpriced (counts as zero), and the run is not failed (owner, as PR #13);
    held_currency_mismatches gives the reason."""
    manifest = {
        "symbols": {
            "AAA.US": {"name": "Alpha Example", "currency": "USD", "market": "US"},
            "BBB": {"name": "Beta Example", "currency": "GBP", "market": "LSE"},
        }
    }
    p = FileDataProvider(write_dir(tmp_path / "d", manifest=manifest, fundamentals={}))
    held = [
        Position("AAA.US", 10, Decimal("1.00"), "GBP"),
        Position("BBB", 10, Decimal("1.00"), "GBP"),
    ]
    aaa, bbb = mark_to_market(
        held,
        p,
        AS_OF,
        CALENDARS,
        markets=MARKETS,
        market_dates={},
        max_stale=5,
    )
    assert (aaa.currency, aaa.last_price, aaa.stale, aaa.price_date) == (
        "GBP",
        Decimal("1.00"),
        True,
        None,
    )
    assert bbb.currency == "GBP" and bbb.price_date is not None
    mismatches = held_currency_mismatches(held, held_currencies(held, p))
    assert set(mismatches) == {"AAA.US"}
    assert mismatches["AAA.US"].startswith(
        "AAA.US is held in GBP but the data source prices it in USD"
    )
    assert "exited by hand, in GBP" in mismatches["AAA.US"]


def test_the_price_summary_uses_the_traded_prices_not_the_adjusted_close():
    from dataclasses import replace

    days = weekdays(date(2026, 11, 27), 30)[::-1]
    bars = [bar(d, "10.00") for d in days[:-1]] + [bar(days[-1], "12.50", high="13.00")]
    adjusted = [replace(b, adj_close=b.close / 2) for b in bars]
    s = price_summary(adjusted, date(2026, 11, 27))
    assert s.last_close == Decimal("12.50") and s.high_52w == Decimal("13.00")
    assert s.change_1m == 0.25  # 12.50 / 10.00 - 1 on traded closes


def test_a_screener_row_in_another_market_than_the_holding_skips_only_that_review(store, provider):
    """The run moves held symbols to their own market before the screen, so this should
    not happen; if it does, only that holding's review is skipped and reported."""
    run = screened(store, ("AAA", "BBB"))
    held = [Position("AAA", 100, Decimal("9.00"), "GBP")]
    skipped = []
    subjects = build_subjects(
        store,
        run.id,
        provider,
        AS_OF,
        held,
        markets={"AAA": "EU"},
        market_dates={},
        clock=clock,
        on_skip=lambda symbol, why: skipped.append((symbol, why)),
    )
    assert [(s.pack.symbol, s.mode) for s in subjects] == [("BBB", Mode.NEW)]
    ((symbol, why),) = skipped
    assert symbol == "AAA" and "screened in LSE but is held in EU" in why


def test_apply_holding_markets_moves_a_held_symbol_and_never_fails(store, provider, monkeypatch):
    from finaethrex.data import apply_holding_markets

    other = add_third_market(store.conn, monkeypatch)
    universe = provider.universe(AS_OF)
    kept, notes = apply_holding_markets(universe, {"AAA": "US"})  # does not fit: not moved
    assert kept == universe
    assert any("AAA" in n and "must end in .US" in n for n in notes)
    moved, notes = apply_holding_markets(universe, {"AAA": "LSE"})
    assert moved == universe and notes == ()  # already there: nothing to note
    moved, notes = apply_holding_markets(universe, {"AAA": other})
    assert {i.symbol: i.market for i in moved}["AAA"] == other
    assert len(notes) == 1


def test_a_holding_with_no_stored_market_takes_the_market_it_was_bought_in(provider):
    """Before the data source: GONE is unlisted, but its buy carried a checked market."""
    held = [Position("GONE", 1, Decimal("1"), "GBP")]
    assert holding_markets(held, provider, {}, bought={"GONE": "LSE"}) == (
        {"GONE": "LSE"},
        (),
        {},
    )
    assert holding_markets(held, provider, {})[0] == {"GONE": None}
