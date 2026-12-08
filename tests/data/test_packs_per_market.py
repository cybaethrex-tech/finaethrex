"""Each market at its own date (design section 7, decision 10) and the interleaved
analysis order (section 9.3, decision 14)."""

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from finaethrex.analyst import Mode, Outcome, check_pack, run_analyst
from finaethrex.analyst.stub import StubClient, stub_config
from finaethrex.data import (
    DataError,
    FileDataProvider,
    analysis_order,
    build_pack,
    build_subjects,
    mark_to_market,
)
from finaethrex.data.packs import eligible_by_market, market_day, marking_notes, subject_pack
from finaethrex.risk import Position
from finaethrex.screener import TradingCalendar
from finaethrex.store import Candidate, Store, connect, migrate
from tests.analyst.helpers import config as analyst_config
from tests.data.helpers import HEADER, bar_rows, write_dir

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LONDON = date(2026, 11, 30)  # the run's date (Monday)
US_DAY = date(2026, 11, 27)  # the US date: the run started before New York's close
THANKSGIVING = date(2026, 11, 26)
LSE_CAL = TradingCalendar([date(2026, 8, 31)])  # the summer bank holiday
US_CAL = TradingCalendar([THANKSGIVING])
CALENDARS = {"LSE": LSE_CAL, "US": US_CAL}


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


def rows(*items: tuple[str, str]) -> str:
    return HEADER + "".join(f"{d},{c},{c},{c},{c},{c},1000\n" for d, c in items)


MANIFEST = {
    "symbols": {
        "AAA": {"name": "Alpha Example", "currency": "GBP", "market": "LSE"},
        "AAPL.US": {"name": "Apple Example", "currency": "USD", "market": "US"},
    }
}


def us_provider(tmp_path, us_bars: str | None = None) -> FileDataProvider:
    """AAPL.US has a bar, a filing and a story dated after the US date but on or before
    London's: none of them may reach its pack or its marking."""
    base = bar_rows(date(2026, 11, 2), 18)  # 2 to 25 Nov, weekdays
    lse = HEADER + "\n".join(bar_rows(date(2026, 11, 2), 21)) + "\n"  # to 30 Nov
    us = us_bars or (
        HEADER
        + "\n".join(base)
        + "\n2026-11-27,11.00,11.00,11.00,11.00,11.00,1"
        + "\n2026-11-30,99.00,99.00,99.00,99.00,99.00,1\n"  # a part-day bar in New York
    )
    story = {"kind": "news", "source": "Test Wire", "text": "AAPL.US news."}
    evidence = {
        "AAA": [story | {"id": "AAA-n1", "published_at": "2026-11-30T08:00:00+00:00"}],
        "AAPL.US": [
            story | {"id": "AAPL-n1", "published_at": "2026-11-27T12:00:00+00:00"},
            story | {"id": "AAPL-n2", "published_at": "2026-11-28T09:00:00+00:00"},  # after
        ],
    }
    filing = {"period_end": "2026-06-30", "roe": "0.2", "debt_to_equity": "0.1"}
    fundamentals = {
        "AAPL.US": [
            filing | {"published_on": "2026-11-20", "market_cap": "1"},
            filing | {"published_on": "2026-11-29", "market_cap": "2"},  # after the US date
        ]
    }
    return FileDataProvider(
        write_dir(
            tmp_path / "d",
            manifest=MANIFEST,
            bars={"AAA": lse, "AAPL.US": us},
            fundamentals=fundamentals,
            evidence=evidence,
        )
    )


SCORES = {"rank": 1, "market_rank": 1, "combined": 0.5, "components": {}, "raw": {}}


def screen_rows(store: Store, run_id: int, rows, eligible=None) -> None:
    """Record a screen run (its per-market eligible counts) and its candidates, each
    ``(symbol, market, rank)``, with market ranks in rank order within each market."""
    by_market: dict[str, list[str]] = {}
    for symbol, market, _ in sorted(rows, key=lambda r: r[2]):
        by_market.setdefault(market, []).append(symbol)
    counts = eligible or {m: len(v) for m, v in by_market.items()}
    store.add_screen_run(
        run_id,
        as_of=LONDON,
        config_hash="ab" * 32,
        result={"markets": {m: {"eligible": n} for m, n in counts.items()}},
        created_at=clock(),
    )
    for symbol, market, rank in rows:
        scores = SCORES | {"rank": rank, "market_rank": by_market[market].index(symbol) + 1}
        currency = "USD" if market == "US" else "GBP"
        store.add_candidate(run_id, symbol, currency, scores, clock(), market=market)


# packs at the market's date --------------------------------------------------------------


def test_a_us_pack_is_cut_at_the_us_date(store, tmp_path):
    provider = us_provider(tmp_path)
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAA", "LSE", 1), ("AAPL.US", "US", 2)], {"LSE": 90, "US": 7})
    subjects = build_subjects(
        store,
        run.id,
        provider,
        LONDON,
        [],
        markets={},
        market_dates={"US": US_DAY},
        clock=clock,
    )
    packs = {s.pack.symbol: s.pack for s in subjects}
    us = packs["AAPL.US"]
    assert (us.market, us.currency, us.as_of) == ("US", "USD", US_DAY)
    assert (us.price.last_date, us.price.last_close) == (US_DAY, Decimal("11.00"))
    assert us.price.high_52w == Decimal("11.00")  # the 52-week window ends at the US date
    assert [f.published_on for f in us.fundamentals] == [date(2026, 11, 20)]
    assert [e.id for e in us.evidence] == ["AAPL-n1"]  # decision 10
    assert (us.market_rank, us.market_eligible) == (1, 7)  # of the US shares only
    assert check_pack(us) is us
    lse = packs["AAA"]
    assert (lse.market, lse.as_of, lse.price.last_date) == ("LSE", LONDON, LONDON)
    assert (lse.market_rank, lse.market_eligible) == (1, 90)


def test_a_market_without_a_date_reads_the_runs_date_as_the_screen_did(store, tmp_path):
    """A rerun of a run recorded before markets had their own dates keeps none: its
    screen read every market at London's date, and so do its packs."""
    provider = us_provider(tmp_path)
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAPL.US", "US", 1)])
    (subject,) = build_subjects(
        store, run.id, provider, LONDON, [], markets={}, market_dates={}, clock=clock
    )
    assert subject.pack.as_of == LONDON


def held_us(qty: int = 10) -> Position:
    return Position("AAPL.US", qty, Decimal("1.00"), "USD")


def test_a_held_us_position_is_marked_at_the_us_date_on_the_us_calendar(tmp_path):
    """Last US close 25 Nov, US date 27 Nov: one session after it on the US calendar
    (Thanksgiving is not one), two on London's. The 30 Nov part-day bar is not read."""
    bars = rows(*[(r.split(",")[0], "10.00") for r in bar_rows(date(2026, 11, 2), 18)])
    bars += "2026-11-30,99.00,99.00,99.00,99.00,99.00,1\n"
    provider = us_provider(tmp_path, bars)
    (marked,) = mark_to_market(
        [held_us()],
        provider,
        LONDON,
        CALENDARS,
        markets={"AAPL.US": "US"},
        market_dates={"US": US_DAY},
        max_stale=1,
    )
    assert marked == Position(
        "AAPL.US",
        10,
        Decimal("10.00"),
        "USD",
        stale=False,
        price_date=date(2026, 11, 25),
        price_age=1,
    )


def test_a_london_bank_holiday_is_not_a_gap_for_a_us_holding(tmp_path):
    """31 Aug 2026: London is shut, New York is open. The run's date is 1 Sep and the
    US date 31 Aug: AAPL.US's close that day is today's for it, not a day old."""
    days = [r.split(",")[0] for r in bar_rows(date(2026, 8, 3), 21)]  # to 31 Aug
    assert days[-1] == "2026-08-31"
    provider = us_provider(tmp_path, rows(*[(d, "10.00") for d in days]))
    (marked,) = mark_to_market(
        [held_us()],
        provider,
        date(2026, 9, 1),
        CALENDARS,
        markets={"AAPL.US": "US"},
        market_dates={"US": date(2026, 8, 31)},
        max_stale=0,
    )
    assert (marked.price_date, marked.price_age, marked.stale) == (date(2026, 8, 31), 0, False)


def test_a_priced_holding_without_a_market_does_not_fail_the_run(tmp_path):
    """ "One bad holding must not fail the run" (the owner, PR #13). With no market to
    date it by, it is marked at the earliest market date of the run, so no market is
    read past its own date: AAPL.US's 30 Nov part-day bar (after the US date, 27 Nov)
    is not used. The packs step skips its review and notes it, and Home lists it under
    Action needed (#54)."""
    provider = us_provider(tmp_path)
    (marked,) = mark_to_market(
        [held_us()],
        provider,
        LONDON,
        CALENDARS,
        markets={"AAPL.US": None},
        market_dates={"US": US_DAY},
        max_stale=5,
    )
    assert (marked.price_date, marked.last_price) == (US_DAY, Decimal("11.00"))
    assert (marked.price_age, marked.stale) == (0, False)


def test_a_holding_the_source_does_not_list_stays_unpriced_and_stale(tmp_path):
    provider = us_provider(tmp_path)
    gone = Position("GONE.US", 3, Decimal("2.00"), "USD")
    (marked,) = mark_to_market(
        [gone],
        provider,
        LONDON,
        CALENDARS,
        markets={"GONE.US": None},
        market_dates={"US": US_DAY},
        max_stale=5,
    )
    assert marked == Position("GONE.US", 3, Decimal("2.00"), "USD", stale=True)


def test_a_holding_in_a_market_without_a_calendar_is_left_unpriced_with_a_note(tmp_path):
    """One bad holding must not fail the run: it is unpriced (counted as zero, not
    reviewed) and the reason is a run note."""
    provider = us_provider(tmp_path)
    lse_only = {"LSE": LSE_CAL}
    markets = {"AAPL.US": "US", "AAA": "LSE"}
    marked = mark_to_market(
        [held_us(), Position("AAA", 5, Decimal("1.00"), "GBP")],
        provider,
        LONDON,
        lse_only,
        markets=markets,
        market_dates={"US": US_DAY},
        max_stale=5,
    )
    assert marked[0] == Position("AAPL.US", 10, Decimal("1.00"), "USD", stale=True)
    assert (marked[1].price_date, marked[1].stale) == (LONDON, False)
    assert marking_notes(markets, lse_only) == (
        "AAPL.US: no calendar for market US, so it is not priced (counted as zero) or "
        "reviewed; it can still be exited by hand",
    )
    assert marking_notes(markets, CALENDARS) == ()


def test_market_day_refuses_a_missing_market():
    with pytest.raises(DataError, match="no market"):
        market_day(None, LONDON, {"US": US_DAY})
    assert market_day("US", LONDON, {"US": US_DAY}) == US_DAY
    assert market_day("LSE", LONDON, {"US": US_DAY}) == LONDON


def test_a_candidate_without_a_market_is_refused_before_it_is_dated(tmp_path):
    """A row from before migration 0011 has no market: its pack cannot be dated."""
    old = Candidate(0, 1, "AAA", "GBP", SCORES, T0)
    with pytest.raises(DataError, match="AAA has no market, so its pack cannot be dated"):
        subject_pack(old, us_provider(tmp_path), LONDON, {"US": US_DAY}, {"LSE": 1})


def test_a_london_holding_is_still_marked_at_the_runs_date(tmp_path):
    provider = us_provider(tmp_path)
    (marked,) = mark_to_market(
        [Position("AAA", 5, Decimal("1.00"), "GBP")],
        provider,
        LONDON,
        CALENDARS,
        markets={"AAA": "LSE"},
        market_dates={"US": US_DAY},
        max_stale=0,
    )
    assert (marked.price_date, marked.price_age, marked.stale) == (LONDON, 0, False)


# the interleaved order -------------------------------------------------------------------


def candidate(symbol: str, market: str, rank: int, market_rank: int) -> Candidate:
    currency = "USD" if market == "US" else "GBP"
    scores = {"rank": rank, "market_rank": market_rank}
    return Candidate(0, 1, symbol, currency, scores, T0, market=market)


def selection(rng: random.Random, sizes: dict[str, int]) -> list[Candidate]:
    """``sizes[m]`` candidates per market, with overall ranks shuffled across markets."""
    total = sum(sizes.values())
    ranks = rng.sample(range(1, 3 * total + 2), total)
    out, k = [], 0
    for market, n in sizes.items():
        mine = sorted(ranks[k : k + n])
        for rank in ranks[k : k + n]:
            suffix = ".US" if market == "US" else ""
            out.append(candidate(f"S{k:03d}{suffix}", market, rank, mine.index(rank) + 1))
            k += 1
    rng.shuffle(out)
    return out


def test_the_order_is_the_specified_key():
    """(Fraction(2i - 1, 2 s_m), rank, symbol), i by market rank."""
    lse = [
        candidate(s, "LSE", r, j) for j, (s, r) in enumerate((("L1", 1), ("L2", 4), ("L3", 6)), 1)
    ]
    us = [candidate(f"U{j}.US", "US", r, j) for j, r in enumerate((2, 3, 5, 7, 8), 1)]
    order = [c.symbol for c in analysis_order(lse + us)]
    # LSE keys 1/6, 3/6, 5/6; US keys 1/10, 3/10, 5/10, 7/10, 9/10
    assert order == ["U1.US", "L1", "U2.US", "L2", "U3.US", "U4.US", "L3", "U5.US"]


def test_i_is_the_market_rank_as_the_screener_stored_it():
    """The place within the market is read from market_rank, not worked out again."""
    cs = [candidate("L1", "LSE", 1, 2), candidate("L2", "LSE", 2, 1)]
    assert [c.symbol for c in analysis_order(cs)] == ["L2", "L1"]


def test_equal_keys_are_ordered_by_rank_then_symbol():
    cs = [candidate("B", "LSE", 3, 1), candidate("A.US", "US", 2, 1)]
    cs += [candidate("C.US", "US", 9, 2), candidate("D", "LSE", 4, 2)]
    # both markets have 2: keys 1/4 (B rank 3, A.US rank 2) then 3/4 (D rank 4, C.US 9)
    assert [c.symbol for c in analysis_order(cs)] == ["A.US", "B", "D", "C.US"]
    same_rank = [candidate("Y", "LSE", 1, 1), candidate("X.US", "US", 1, 1)]
    assert [c.symbol for c in analysis_order(same_rank)] == ["X.US", "Y"]


def test_the_order_does_not_depend_on_input_order():
    rng = random.Random(7)
    cs = selection(rng, {"LSE": 9, "US": 14})
    first = analysis_order(cs)
    for _ in range(20):
        rng.shuffle(cs)
        assert analysis_order(cs) == first


@pytest.mark.parametrize("seed", range(60))
def test_every_cut_falls_on_each_markets_lowest_ranked_in_proportion(seed):
    rng = random.Random(seed)
    sizes = {"LSE": rng.randint(0, 30), "US": rng.randint(0, 30)}
    cs = selection(rng, sizes)
    order = analysis_order(cs)
    total = len(order)
    assert sorted(c.symbol for c in order) == sorted(c.symbol for c in cs)
    by_rank = {
        m: [c.symbol for c in sorted(cs, key=lambda c: c.scores["market_rank"]) if c.market == m]
        for m in sizes
    }
    for c in range(total + 1):
        cut = order[total - c :]
        for m, n in sizes.items():
            lost = {x.symbol for x in cut if x.market == m}
            assert lost == set(by_rank[m][n - len(lost) :])  # its own lowest-ranked
            assert abs(len(lost) - Fraction(c * n, total)) <= 1


def test_held_reviews_come_first_by_symbol_then_the_interleaved_candidates(store, tmp_path):
    manifest = {
        "symbols": {
            s: {"name": s, "currency": "GBP", "market": "LSE"} for s in ("AAA", "BBB", "CCC")
        }
    }
    provider = FileDataProvider(write_dir(tmp_path / "d", manifest=manifest))
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAA", "LSE", 1), ("BBB", "LSE", 2)])
    held = [Position(s, 1, Decimal("10"), "GBP") for s in ("CCC", "BBB")]
    subjects = build_subjects(
        store,
        run.id,
        provider,
        date(2026, 11, 27),
        held,
        markets={"BBB": "LSE", "CCC": "LSE"},
        market_dates={"US": date(2026, 11, 27)},
        clock=clock,
    )
    assert [(s.pack.symbol, s.mode) for s in subjects] == [
        ("BBB", Mode.REVIEW),
        ("CCC", Mode.REVIEW),
        ("AAA", Mode.NEW),
    ]


def test_a_candidate_without_a_rank_or_market_is_refused():
    with pytest.raises(DataError, match="X has no market rank"):
        analysis_order([Candidate(0, 1, "X", "GBP", {"rank": 1}, T0, market="LSE")])
    with pytest.raises(DataError, match="W has no screener rank"):
        analysis_order([Candidate(0, 1, "W", "GBP", {"market_rank": 1}, T0, market="LSE")])
    with pytest.raises(DataError, match="Y has no market"):
        analysis_order([Candidate(0, 1, "Y", "GBP", {"rank": 1, "market_rank": 1}, T0)])


def test_a_ranked_candidate_needs_its_markets_eligible_count(store, tmp_path):
    provider = us_provider(tmp_path)
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAPL.US", "US", 1)], {"LSE": 3})
    dropped = []
    subjects = build_subjects(
        store,
        run.id,
        provider,
        LONDON,
        [],
        markets={},
        market_dates={},
        clock=clock,
        on_drop=lambda symbol, why: dropped.append(why),
    )
    assert subjects == ()
    assert ["eligible in the US market is unknown" in why for why in dropped] == [True]
    with pytest.raises(DataError, match="eligible in the US market is unknown"):
        build_pack(store.get_candidates(run.id)[0], provider, LONDON)


def test_a_budget_stop_falls_on_both_markets_in_proportion(store, tmp_path):
    """Six London and three US candidates, a cap of six symbols: the three cut are the
    two lowest-ranked London shares and the lowest-ranked US one."""
    lse = [f"L{j}" for j in range(1, 7)]
    us = [f"U{j}.US" for j in range(1, 4)]
    manifest = {
        "symbols": {s: {"name": s, "currency": "GBP", "market": "LSE"} for s in lse}
        | {s: {"name": s, "currency": "USD", "market": "US"} for s in us}
    }
    day = date(2026, 11, 27)
    provider = FileDataProvider(write_dir(tmp_path / "d", manifest=manifest, fundamentals={}))
    run = store.start_run(clock())
    # every US share ranks below every London one
    rows = [(s, "US" if s.endswith(".US") else "LSE", r) for r, s in enumerate(lse + us, 1)]
    screen_rows(store, run.id, rows)
    subjects = build_subjects(
        store, run.id, provider, day, [], markets={}, market_dates={"US": day}, clock=clock
    )
    answer = {"confidence": 0.6, "thesis": "t.", "invalidation": "i.", "key_risks": ["r"]}
    stub = StubClient(
        {s: {"new": answer | {"verdict": "avoid", "evidence_ids": [f"{s}-n1"]}} for s in lse + us}
    )
    cfg = stub_config(analyst_config(budget={"max_symbols_per_run": 6}))
    summary = run_analyst(store, run.id, subjects, stub, cfg, clock=clock)
    cut = [r.symbol for r in summary.results if r.outcome is Outcome.BUDGET_EXHAUSTED]
    assert sorted(cut) == ["L5", "L6", "U3.US"]


class BrokenCurrency:
    """The data source fails for a reason other than an unknown symbol."""

    def __init__(self, provider):
        self.provider = provider

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def currency(self, symbol):
        raise DataError("manifest.json could not be read")


def test_a_data_failure_while_marking_leaves_that_holding_unpriced(tmp_path):
    """One bad holding must not fail the run (PR #13): the run notes the error (#54)."""
    (marked,) = mark_to_market(
        [held_us()],
        BrokenCurrency(us_provider(tmp_path)),
        LONDON,
        CALENDARS,
        markets={"AAPL.US": "US"},
        market_dates={"US": US_DAY},
        max_stale=5,
    )
    assert marked == Position("AAPL.US", 10, Decimal("1.00"), "USD", stale=True)


# one bad candidate never fails the run -----------------------------------------------------


def test_a_candidate_that_cannot_be_packed_is_skipped_and_reviews_go_on(store, tmp_path):
    """BBB's market has no eligible count, so its pack cannot be built: it is skipped
    with a note, and the held review (AAA) and the other candidate still go ahead."""
    symbols = {"AAA": ("GBP", "LSE"), "AAPL.US": ("USD", "US"), "BBB": ("GBP", "LSE")}
    manifest = {
        "symbols": {s: {"name": s, "currency": c, "market": m} for s, (c, m) in symbols.items()}
    }
    provider = FileDataProvider(write_dir(tmp_path / "e", manifest=manifest, fundamentals={}))
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAPL.US", "US", 1)], {"US": 5})
    store.add_candidate(run.id, "AAA", "GBP", {"rank": 2}, clock(), market="LSE")
    store.add_candidate(run.id, "BBB", "GBP", {"rank": 3, "market_rank": 2}, clock(), market="LSE")
    skipped = []
    day = date(2026, 11, 27)
    subjects = build_subjects(
        store,
        run.id,
        provider,
        day,
        [Position("AAA", 5, Decimal("1.00"), "GBP")],
        markets={"AAA": "LSE"},
        market_dates={"US": day},
        clock=clock,
        on_drop=lambda symbol, why: skipped.append((symbol, why)),
    )
    assert [(s.pack.symbol, s.mode) for s in subjects] == [
        ("AAA", Mode.REVIEW),
        ("AAPL.US", Mode.NEW),
    ]
    assert [symbol for symbol, _ in skipped] == ["BBB"]
    assert "eligible in the LSE market is unknown" in skipped[0][1]


def test_a_candidate_without_a_market_rank_is_skipped_not_fatal(store, tmp_path):
    provider = us_provider(tmp_path)
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAPL.US", "US", 1)], {"US": 5, "LSE": 9})
    store.add_candidate(run.id, "AAA", "GBP", {"rank": 2}, clock(), market="LSE")
    skipped = []
    subjects = build_subjects(
        store,
        run.id,
        provider,
        LONDON,
        [],
        markets={},
        market_dates={"US": US_DAY},
        clock=clock,
        on_drop=lambda symbol, why: skipped.append((symbol, why)),
    )
    assert [s.pack.symbol for s in subjects] == ["AAPL.US"]
    assert skipped and skipped[0][0] == "AAA" and "no market rank" in skipped[0][1]


def test_a_held_review_does_not_need_the_eligible_count(store, tmp_path):
    """A held share the screener also picked: its review is built even when the count
    of eligible shares in its market is unknown, without the rank text."""
    provider = us_provider(tmp_path)
    run = store.start_run(clock())
    screen_rows(store, run.id, [("AAA", "LSE", 1)], {"US": 3})
    (subject,) = build_subjects(
        store,
        run.id,
        provider,
        LONDON,
        [Position("AAA", 5, Decimal("1.00"), "GBP")],
        markets={"AAA": "LSE"},
        market_dates={"US": US_DAY},
        clock=clock,
    )
    assert subject.mode is Mode.REVIEW
    assert (subject.pack.market_rank, subject.pack.market_eligible) == (None, None)


@pytest.mark.parametrize(
    "markets",
    [
        {"LSE": {"eligible": 9}, "US": "bad", "XX": {"eligible": "7"}, "YY": {}},
        {"LSE": {"eligible": 9}, "US": {"eligible": True}, "ZZ": None},
    ],
)
def test_eligible_counts_skip_malformed_markets(store, markets):
    run = store.start_run(clock())
    store.add_screen_run(
        run.id,
        as_of=LONDON,
        config_hash="ab" * 32,
        result={"markets": markets},
        created_at=clock(),
    )
    assert eligible_by_market(store, run.id) == {"LSE": 9}
    run2 = store.start_run(clock())
    store.add_screen_run(
        run2.id,
        as_of=LONDON,
        config_hash="ab" * 32,
        result={"markets": ["LSE"]},
        created_at=clock(),
    )
    assert eligible_by_market(store, run2.id) == {}
