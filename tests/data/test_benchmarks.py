"""The benchmark reference set: its own directory, its own reader, never screened.

Offline: every directory here is written by the test.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data.benchmarks import (
    BENCHMARKS_DIR,
    PUBLISHER_ENV,
    Gap,
    PublisherNotConfigured,
    cash_for,
    converted,
    in_base,
    index_for,
    load_benchmarks,
    notice_text,
    series,
)
from finaethrex.data.files import FileDataProvider
from finaethrex.data.fx import RateRow
from finaethrex.data.importer.__main__ import load_universe
from finaethrex.screener.calendar import TradingCalendar
from tests.data.helpers import HEADER, write_dir

ROOT = Path(__file__).resolve().parents[2]
UNIVERSES = ROOT / "config" / "universes"
MAX_AGE = 3
PUB = {"FINAETHREX_PUBLISHER": "Example Operator Ltd"}
CAL = TradingCalendar([])  # every weekday a session (no holidays in these weeks)
US_CAL = TradingCalendar(
    [date(2026, 4, 3), date(2026, 11, 26)]
)  # Good Friday, Thanksgiving  # NYSE: open on Columbus and Veterans Day

MANIFEST = {
    "benchmarks": {
        "VUKG": {"name": "FTSE 100 tracker", "currency": "GBP", "market": "LSE", "role": "index"},
        "IVV.US": {"name": "S&P 500 tracker", "currency": "USD", "market": "US", "role": "index"},
        "SONIA": {"name": "SONIA", "currency": "GBP", "market": "LSE", "role": "cash"},
        "SOFR.US": {
            "name": "SOFR",
            "currency": "USD",
            "market": "US",
            "role": "cash",
            "notice": "SOFR is subject to the Terms of Use posted at newyorkfed.org; "
            "published by {publisher}.",
        },
    }
}

# Mon 2 Nov .. Fri 6 Nov 2026, then Mon 9 Nov. Adjusted close above the traded close
# (a dividend paid later), so the adjusted open is scaled by adj_close / close.
IVV_BARS = HEADER + (
    "2026-11-02,500,505,495,500,550,1000\n"
    "2026-11-03,500,512,499,510,561,1000\n"
    "2026-11-04,510,520,505,515,566.5,1000\n"
    "2026-11-05,515,530,515,520,572,1000\n"
    "2026-11-06,520,530,515,525,577.5,1000\n"
)
VUKG_BARS = HEADER + (
    "2026-11-02,56,57,55,56,56,1000\n"
    "2026-11-03,56,58,56,57,57,1000\n"
    "2026-11-04,57,59,56,58,58,1000\n"
    "2026-11-05,58,59,57,58,58,1000\n"
    "2026-11-06,58,60,58,59,59,1000\n"
)
# percent a year, one per UK business day
SONIA = "date,rate\n2026-11-02,3.65\n2026-11-03,3.65\n2026-11-04,3.65\n2026-11-05,3.65\n"
SONIA += "2026-11-06,3.65\n"
SOFR = "date,rate\n2026-11-03,3.60\n2026-11-04,3.60\n2026-11-05,3.60\n2026-11-06,3.60\n"
SOFR += "2026-11-09,3.60\n"


def write_benchmarks(
    root: Path,
    *,
    manifest: dict | None = None,
    bars: dict[str, str] | None = None,
    cash: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest or MANIFEST))
    (root / "bars").mkdir(exist_ok=True)
    for symbol, text in (bars or {"VUKG": VUKG_BARS, "IVV.US": IVV_BARS}).items():
        (root / "bars" / f"{symbol}.csv").write_text(text)
    (root / "cash").mkdir(exist_ok=True)
    for symbol, text in (cash or {"SONIA": SONIA, "SOFR.US": SOFR}).items():
        (root / "cash" / f"{symbol}.csv").write_text(text)
    return root


@pytest.fixture
def bench(tmp_path):
    return load_benchmarks(write_benchmarks(tmp_path / BENCHMARKS_DIR))


# the reader ---------------------------------------------------------------------------


def test_the_reader_loads_trackers_and_the_cash_rate(bench):
    assert sorted(bench) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]
    assert index_for(bench, "LSE").symbol == "VUKG"
    assert index_for(bench, "US").symbol == "IVV.US"
    assert cash_for(bench, "GBP").symbol == "SONIA"
    assert cash_for(bench, "USD").symbol == "SOFR.US"
    assert bench["SOFR.US"].notice.startswith("SOFR is subject")
    assert bench["SONIA"].notice is None
    assert bench["IVV.US"].bars[0].adj_close == Decimal("550")
    assert bench["SONIA"].rates[0] == RateRow(date(2026, 11, 2), Decimal("3.65"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m["benchmarks"]["VUKG"].update(role="screened"), "role"),
        (lambda m: m["benchmarks"]["VUKG"].update(currency="GBX"), "pence"),
        (lambda m: m["benchmarks"]["VUKG"].pop("role"), "missing role"),
        (lambda m: m["benchmarks"]["VUKG"].update(extra="1"), "unknown keys"),
        (lambda m: m["benchmarks"]["IVV.US"].update(market="LSE"), "must be US"),
        (
            lambda m: m["benchmarks"].update(
                IVVX={"name": "x", "currency": "GBP", "market": "LSE", "role": "index"}
            ),
            "more than one index",
        ),
        (
            lambda m: m["benchmarks"].update(
                SONIB={"name": "x", "currency": "GBP", "market": "LSE", "role": "cash"}
            ),
            "more than one GBP cash",
        ),
        (
            lambda m: m["benchmarks"]["SONIA"].update(currency="EUR"),
            "day count",
        ),
        (lambda m: m["benchmarks"]["SOFR.US"].update(notice=""), "notice"),
    ],
)
def test_the_reader_is_strict_about_the_manifest(tmp_path, change, message):
    manifest = json.loads(json.dumps(MANIFEST))
    change(manifest)
    bars = {"VUKG": VUKG_BARS, "IVV.US": IVV_BARS, "IVVX": VUKG_BARS}
    bars = {s: t for s, t in bars.items() if s in manifest["benchmarks"]}
    cash = {"SONIA": SONIA, "SOFR.US": SOFR, "SONIB": SONIA}
    cash = {s: t for s, t in cash.items() if s in manifest["benchmarks"]}
    root = write_benchmarks(tmp_path / "b", manifest=manifest, bars=bars, cash=cash)
    with pytest.raises(Exception, match=message):
        load_benchmarks(root)


def test_a_file_for_a_benchmark_the_manifest_does_not_list_is_refused(tmp_path):
    root = write_benchmarks(tmp_path / "b")
    (root / "bars" / "SONIA.csv").write_text(VUKG_BARS)  # cash has no bars
    with pytest.raises(Exception, match="not an index benchmark in the manifest"):
        load_benchmarks(root)


def test_bad_bars_and_rates_are_refused_with_the_file_named(tmp_path):
    bad = VUKG_BARS.replace("2026-11-03,56,58", "2026-11-03,56,55")
    root = write_benchmarks(tmp_path / "a", bars={"VUKG": bad, "IVV.US": IVV_BARS})
    with pytest.raises(Exception, match="VUKG.csv line 3"):
        load_benchmarks(root)
    weekend = SONIA + "2026-11-07,3.65\n"
    root = write_benchmarks(tmp_path / "b", cash={"SONIA": weekend, "SOFR.US": SOFR})
    with pytest.raises(Exception, match="SONIA.csv line 7.*Saturday"):
        load_benchmarks(root)


def test_a_missing_directory_says_how_to_fetch_it(tmp_path):
    with pytest.raises(Exception, match="finaethrex.data.importer.benchmarks"):
        load_benchmarks(tmp_path / "nothing")


def test_a_market_with_no_tracker_is_a_clear_error(bench):
    only_cash = {"SONIA": bench["SONIA"]}
    with pytest.raises(Exception, match="no index benchmark for market US"):
        index_for(only_cash, "US")
    with pytest.raises(Exception, match="no USD cash benchmark"):
        cash_for({"SONIA": bench["SONIA"]}, "USD")


# never screened -----------------------------------------------------------------------


def test_benchmarks_are_never_in_the_screened_universe(tmp_path):
    data = write_dir(tmp_path / "market_data")
    write_benchmarks(data / BENCHMARKS_DIR)
    provider = FileDataProvider(data)
    screened = {i.symbol for i in provider.universe(date(2026, 11, 27))}
    assert screened == {"AAA", "BBB"}
    assert set(provider.symbols()) == {"AAA", "BBB"}
    assert load_benchmarks(data / BENCHMARKS_DIR).keys() == {"VUKG", "IVV.US", "SONIA", "SOFR.US"}


def test_the_screened_importer_refuses_the_benchmarks_universe():
    with pytest.raises(ValueError, match="never screened"):
        load_universe(UNIVERSES / "benchmarks.csv")


def test_no_benchmark_is_also_a_screened_symbol():
    from finaethrex.data.importer.benchmarks import load_benchmark_universe

    benchmarks = {r.entry.symbol for r in load_benchmark_universe(UNIVERSES / "benchmarks.csv")}
    screened = {
        e.symbol for name in ("ftse100", "us") for e in load_universe(UNIVERSES / f"{name}.csv")
    }
    assert benchmarks == {"VUKG", "IVV.US", "SONIA", "SOFR.US"}
    assert benchmarks.isdisjoint(screened)


# total-return series ------------------------------------------------------------------


def test_an_index_series_is_total_return_in_its_own_currency(bench):
    s = series(bench["IVV.US"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)
    assert s.currency == "USD"
    day = s.at(date(2026, 11, 3))
    assert day.close == Decimal("561")
    assert day.open == Decimal("500") * Decimal("561") / Decimal("510")  # adjusted open
    assert s.change(date(2026, 11, 3), date(2026, 11, 6)) == Decimal("577.5") / day.open - 1
    assert s.change(date(2026, 11, 3), date(2026, 11, 6), start_at="close") == (
        Decimal("577.5") / Decimal("561") - 1
    )


def test_a_series_is_cut_at_as_of(bench):
    s = series(bench["VUKG"], date(2026, 11, 4), CAL, max_age=MAX_AGE, environ=PUB)
    assert [lv.date for lv in s.levels] == [date(2026, 11, d) for d in (2, 3, 4)]
    gap = s.at(date(2026, 11, 5))
    assert isinstance(gap, Gap)
    assert "after" in gap.reason and "2026-11-04" in gap.reason


def test_appending_future_rows_changes_nothing(tmp_path):
    as_of = date(2026, 11, 4)
    a = load_benchmarks(write_benchmarks(tmp_path / "a"))
    more_bars = IVV_BARS + "2026-11-09,900,990,800,950,990,1\n"
    more_vukg = VUKG_BARS + "2026-11-09,1,99,1,99,99,1\n"
    more_cash = SONIA + "2026-11-09,99.0\n"
    b = load_benchmarks(
        write_benchmarks(
            tmp_path / "b",
            bars={"VUKG": more_vukg, "IVV.US": more_bars},
            cash={"SONIA": more_cash, "SOFR.US": SOFR + "2026-11-10,99.0\n"},
        )
    )
    for symbol in ("VUKG", "IVV.US", "SONIA", "SOFR.US"):
        assert series(a[symbol], as_of, CAL, max_age=MAX_AGE, environ=PUB) == series(
            b[symbol], as_of, CAL, max_age=MAX_AGE, environ=PUB
        )
    rates = [RateRow(date(2026, 11, d), Decimal("1.25")) for d in (2, 3, 4)]
    future = [*rates, RateRow(date(2026, 11, 5), Decimal("9"))]
    s = series(a["IVV.US"], as_of, CAL, max_age=MAX_AGE, environ=PUB)
    assert converted(s, "GBP", rates, max_age=MAX_AGE) == converted(
        s, "GBP", future, max_age=MAX_AGE
    )


def test_a_missing_bar_is_a_gap_with_its_reason(tmp_path):
    holey = IVV_BARS.replace("2026-11-04,510,520,505,515,566.5,1000\n", "")
    bench = load_benchmarks(
        write_benchmarks(tmp_path / "b", bars={"VUKG": VUKG_BARS, "IVV.US": holey})
    )
    s = series(bench["IVV.US"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)
    gap = s.change(date(2026, 11, 4), date(2026, 11, 6))
    assert isinstance(gap, Gap)
    assert gap.reason == "no IVV.US bar on 2026-11-04"
    assert isinstance(s.change(date(2026, 11, 6), date(2026, 11, 3)), Gap)


def test_stale_data_is_reported_not_hidden(bench):
    fresh = series(bench["VUKG"], date(2026, 11, 9), CAL, max_age=MAX_AGE, environ=PUB)
    assert fresh.stale is None
    old = series(bench["VUKG"], date(2026, 11, 13), CAL, max_age=MAX_AGE, environ=PUB)
    assert old.stale == ("VUKG data ends on 2026-11-06, 5 weekdays before 2026-11-13 (more than 3)")
    with pytest.raises(Exception, match="no VUKG data on or before 2026-10-30"):
        series(bench["VUKG"], date(2026, 10, 30), CAL, max_age=MAX_AGE, environ=PUB)


# cash ---------------------------------------------------------------------------------


def grow(rate: str, days: int, basis: int) -> Decimal:
    return 1 + Decimal(rate) * days / 100 / basis


def test_sonia_has_a_level_on_every_session_from_rates_dated_before_it(bench):
    s = series(bench["SONIA"], date(2026, 11, 9), CAL, max_age=MAX_AGE, environ=PUB)
    daily = grow("3.65", 1, 365)  # 1.0001
    # 2 Nov's own rate is published on 3 Nov: the first level is on 3 Nov
    assert [lv.date for lv in s.levels] == [date(2026, 11, d) for d in (3, 4, 5, 6, 9)]
    assert s.at(date(2026, 11, 3)).close == 1
    assert s.at(date(2026, 11, 4)).close == daily
    assert s.at(date(2026, 11, 6)).close == daily**3
    assert s.at(date(2026, 11, 6)).open == s.at(date(2026, 11, 6)).close
    # as_of is the latest session: its own rate is not published yet; Friday's is used
    # for the three calendar days
    assert s.at(date(2026, 11, 9)).close == daily**3 * grow("3.65", 3, 365)
    assert s.data_ends == date(2026, 11, 9) and s.stale is None
    # a weekend is not a session: no level is made up for it
    assert isinstance(s.at(date(2026, 11, 7)), Gap)
    assert s.change(date(2026, 11, 4), date(2026, 11, 6)) == daily**3 / daily - 1


SOFR_HOLIDAYS = (
    "date,rate\n"
    "2026-04-01,3.50\n2026-04-02,3.70\n2026-04-03,3.90\n2026-04-06,3.50\n"  # Good Friday 3 Apr
    "2026-10-08,3.60\n2026-10-09,3.60\n2026-10-13,3.96\n"  # no SOFR on Columbus Day, 12 Oct
    "2026-11-09,3.60\n2026-11-10,3.96\n2026-11-12,3.60\n"  # none on Veterans Day, 11 Nov
)


def sofr_holidays(tmp_path, as_of):
    root = write_benchmarks(tmp_path / "b", cash={"SONIA": SONIA, "SOFR.US": SOFR_HOLIDAYS})
    return series(load_benchmarks(root)["SOFR.US"], as_of, US_CAL, max_age=MAX_AGE, environ=PUB)


def test_sofr_has_a_level_on_nyse_sessions_when_no_sofr_is_published(tmp_path):
    s = sofr_holidays(tmp_path, date(2026, 11, 12))
    assert s.currency == "USD"
    # Columbus Day: NYSE open, no SOFR. Friday's rate carries the three days to it.
    oct9 = s.at(date(2026, 10, 9)).close
    assert s.at(date(2026, 10, 12)).close == oct9 * grow("3.60", 3, 360)
    assert s.at(date(2026, 10, 13)).close == oct9 * grow("3.60", 3, 360) * grow("3.60", 1, 360)
    # Veterans Day the same, with Tuesday's rate
    nov10 = s.at(date(2026, 11, 10)).close
    assert s.at(date(2026, 11, 11)).close == nov10 * grow("3.96", 1, 360)
    assert s.at(date(2026, 11, 12)).close == nov10 * grow("3.96", 1, 360) ** 2
    # Thanksgiving is not a session
    assert isinstance(s.at(date(2026, 11, 26)), Gap)


def test_each_rate_earns_its_own_days_between_sessions(tmp_path):
    # NYSE is shut on Good Friday, but SOFR is published for it: Thursday's rate earns
    # one day, Good Friday's its own three days to Monday
    s = sofr_holidays(tmp_path, date(2026, 4, 6))
    assert isinstance(s.at(date(2026, 4, 3)), Gap)
    assert s.at(date(2026, 4, 2)).close == 1
    assert s.at(date(2026, 4, 6)).close == grow("3.70", 1, 360) * grow("3.90", 3, 360)


def test_a_rate_dated_on_the_day_changes_nothing_about_the_day(tmp_path):
    as_of = date(2026, 11, 6)
    a = load_benchmarks(write_benchmarks(tmp_path / "a"))
    changed = SONIA.replace("2026-11-06,3.65", "2026-11-06,99")
    gone = SONIA.replace("2026-11-06,3.65\n", "")
    for i, text in enumerate((changed, gone)):
        root = write_benchmarks(tmp_path / f"b{i}", cash={"SONIA": text, "SOFR.US": SOFR})
        b = load_benchmarks(root)
        assert series(a["SONIA"], as_of, CAL, max_age=MAX_AGE, environ=PUB) == series(
            b["SONIA"], as_of, CAL, max_age=MAX_AGE, environ=PUB
        )


def test_a_rate_dated_on_the_day_never_starts_a_chain_that_day(tmp_path):
    # after a hole, 10 Nov's rate exists only from 11 Nov: 10 Nov stays a gap
    holey = "date,rate\n2026-11-02,3.65\n2026-11-03,3.65\n2026-11-10,3.65\n"
    without = "date,rate\n2026-11-02,3.65\n2026-11-03,3.65\n"
    for text in (holey, without):
        root = write_benchmarks(tmp_path / str(len(text)), cash={"SONIA": text, "SOFR.US": SOFR})
        s = series(load_benchmarks(root)["SONIA"], date(2026, 11, 10), CAL, max_age=9,
                   max_gap=3, environ=PUB)  # fmt: skip
        assert [lv.date for lv in s.levels][-1] == date(2026, 11, 6)
        assert isinstance(s.at(date(2026, 11, 10)), Gap)
    # the very first rate's day has no level either: nothing is dated before it
    assert s.levels[0].date == date(2026, 11, 3)
    assert s.at(date(2026, 11, 2)) == Gap(
        date(2026, 11, 2), "no SONIA rate dated before 2026-11-02"
    )


def test_a_hole_in_the_rates_ends_a_chain_and_returns_across_it_are_gaps(tmp_path):
    holey = "date,rate\n2026-11-02,3.65\n2026-11-03,3.65\n2026-11-10,3.65\n2026-11-11,3.65\n"
    root = write_benchmarks(tmp_path / "b", cash={"SONIA": holey, "SOFR.US": SOFR})
    s = series(load_benchmarks(root)["SONIA"], date(2026, 11, 13), CAL, max_age=9, max_gap=3,
               environ=PUB)  # fmt: skip
    # 3 Nov's rate serves up to 3 weekdays (to 6 Nov); 9 and 10 Nov have no fresh rate
    for day in (9, 10):
        gap = s.at(date(2026, 11, day))
        assert isinstance(gap, Gap)
        assert gap.reason == (
            f"no SONIA rate in the 3 weekdays before 2026-11-{day:02d}: the last is of 2026-11-03"
        )
    # a new chain starts at 1 on 11 Nov, the first session after a fresh rate
    assert s.at(date(2026, 11, 11)).close == 1
    assert s.at(date(2026, 11, 13)).close == grow("3.65", 1, 365) ** 2
    across = s.change(date(2026, 11, 4), date(2026, 11, 12))
    assert isinstance(across, Gap) and "break" in across.reason
    assert isinstance(s.change(date(2026, 11, 11), date(2026, 11, 13)), Decimal)
    # the points of one chain, for the engine: that of the first level on or after the day
    new = [date(2026, 11, 11), date(2026, 11, 12), date(2026, 11, 13)]
    assert [d for d, _ in s.points(around=date(2026, 11, 11))] == new
    assert [d for d, _ in s.points(around=date(2026, 11, 4))] == [
        date(2026, 11, d) for d in (3, 4, 5, 6)
    ]
    # the ledger needs a level on the day a window starts: none on a gap, a weekend, the
    # first rate's own day, or after as_of
    for day in (9, 10, 7, 2, 14):
        assert s.points(around=date(2026, 11, day)) == ()


def test_stale_cash_is_judged_from_its_last_level(bench):
    s = series(bench["SONIA"], date(2026, 11, 16), CAL, max_age=1, max_gap=4, environ=PUB)
    # Friday's rate serves sessions up to Thursday 12 Nov (4 weekdays); none after
    assert s.data_ends == date(2026, 11, 12)
    assert s.stale == "SONIA data ends on 2026-11-12, 2 weekdays before 2026-11-16 (more than 1)"
    gap = s.at(date(2026, 11, 13))
    assert isinstance(gap, Gap)
    assert "SONIA" in gap.reason and "2026-11-06" in gap.reason


def test_signed_and_zero_cash_rates_are_read(tmp_path):
    signed = "date,rate\n2026-11-02,0.05\n2026-11-03,-0.10\n2026-11-04,0\n"
    root = write_benchmarks(tmp_path / "b", cash={"SONIA": signed, "SOFR.US": SOFR})
    s = series(load_benchmarks(root)["SONIA"], date(2026, 11, 5), CAL, max_age=MAX_AGE,
               environ=PUB)  # fmt: skip
    assert s.at(date(2026, 11, 4)).close == grow("-0.10", 1, 365)
    assert s.at(date(2026, 11, 5)).close == s.at(date(2026, 11, 4)).close  # a zero rate


def test_a_cash_series_needs_its_calendar(bench):
    with pytest.raises(Exception, match="calendar"):
        series(bench["SONIA"], date(2026, 11, 6), None, max_age=MAX_AGE, environ=PUB)


def test_tracker_levels_are_only_compared_within_one_fetch():
    import finaethrex.data.benchmarks as module

    assert "one fetch" in module.__doc__ and "never store" in module.__doc__


# in pounds ----------------------------------------------------------------------------


def test_a_dollar_tracker_is_converted_at_the_platforms_rate_for_each_day(bench):
    s = series(bench["IVV.US"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)
    rates = [
        RateRow(date(2026, 11, 2), Decimal("1.25")),
        RateRow(date(2026, 11, 3), Decimal("1.30")),
        # none on 4 Nov: the 3 Nov rate is used, one weekday old
        RateRow(date(2026, 11, 5), Decimal("1.20")),
        RateRow(date(2026, 11, 6), Decimal("1.10")),
    ]
    gbp = converted(s, "GBP", rates, max_age=MAX_AGE)
    assert gbp.currency == "GBP"
    nov4 = gbp.at(date(2026, 11, 4))
    assert nov4.close == Decimal("566.5") / Decimal("1.30")
    assert nov4.rate.date == date(2026, 11, 3) and nov4.rate.pair == "GBPUSD"
    start, end = gbp.at(date(2026, 11, 2)), gbp.at(date(2026, 11, 6))
    assert gbp.change(date(2026, 11, 2), date(2026, 11, 6)) == end.close / start.open - 1
    assert end.close == Decimal("577.5") / Decimal("1.10")
    # the currency's move is in the pound return
    assert gbp.change(date(2026, 11, 2), date(2026, 11, 6)) != s.change(
        date(2026, 11, 2), date(2026, 11, 6)
    )


def test_a_missing_or_stale_rate_is_a_gap_never_a_guess(bench):
    s = series(bench["IVV.US"], date(2026, 11, 6), CAL, max_age=1, environ=PUB)
    gbp = converted(s, "GBP", [RateRow(date(2026, 11, 3), Decimal("1.3"))], max_age=1)
    assert gbp.at(date(2026, 11, 2)).reason == "no GBPUSD rate on or before 2026-11-02"
    assert gbp.at(date(2026, 11, 4)).close == Decimal("566.5") / Decimal("1.3")
    assert gbp.at(date(2026, 11, 5)).reason == (
        "the GBPUSD rate of 2026-11-03 is 2 weekdays old on 2026-11-05 (more than 1)"
    )


def test_a_pound_benchmark_is_unchanged_by_conversion(bench):
    s = series(bench["VUKG"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)
    assert converted(s, "GBP", [], max_age=MAX_AGE) is s


def test_in_base_reads_the_platforms_own_stored_rates_cut_at_as_of(tmp_path, bench):
    rates = "date,rate\n2026-11-02,1.25\n2026-11-03,1.30\n2026-11-04,1.20\n2026-11-05,9.99\n"
    data = write_dir(tmp_path / "market_data", rates={"GBPUSD": rates})
    provider = FileDataProvider(data)
    s = series(bench["IVV.US"], date(2026, 11, 4), CAL, max_age=MAX_AGE, environ=PUB)
    gbp = in_base(s, provider, "GBP", max_age=MAX_AGE)
    assert gbp.at(date(2026, 11, 4)).close == Decimal("566.5") / Decimal("1.20")
    assert gbp == converted(s, "GBP", provider.fx_rates("GBPUSD", date(2026, 11, 4)), max_age=3)


def test_an_unreadable_rate_file_makes_every_day_a_gap_with_its_reason(tmp_path, bench):
    data = write_dir(tmp_path / "market_data", rates={"GBPUSD": "date,rate\n2026-11-07,1.2\n"})
    s = series(bench["IVV.US"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)
    gbp = in_base(s, FileDataProvider(data), "GBP", max_age=MAX_AGE)
    assert gbp.levels == ()
    assert len(gbp.gaps) == 5
    assert all("Saturday" in g.reason for g in gbp.gaps)


def test_a_series_needs_a_date_not_a_datetime(bench):
    from datetime import datetime

    with pytest.raises(Exception, match="as_of must be a date"):
        series(bench["VUKG"], datetime(2026, 11, 6), CAL, max_age=MAX_AGE, environ=PUB)  # type: ignore[arg-type]


def test_points_are_the_plain_cut_series_the_ledger_engine_takes(bench):
    @dataclass(frozen=True)
    class BenchmarkPoint:  # the shape of L1's finaethrex.ledger.models.BenchmarkPoint
        date: date
        level: Decimal

    s = series(bench["IVV.US"], date(2026, 11, 4), CAL, max_age=MAX_AGE, environ=PUB)
    assert s.points(BenchmarkPoint) == (
        BenchmarkPoint(date(2026, 11, 2), Decimal("550")),
        BenchmarkPoint(date(2026, 11, 3), Decimal("561")),
        BenchmarkPoint(date(2026, 11, 4), Decimal("566.5")),
    )
    assert s.points() == tuple((p.date, p.level) for p in s.points(BenchmarkPoint))
    gbp = converted(s, "GBP", [RateRow(date(2026, 11, 3), Decimal("1.1"))], max_age=MAX_AGE)
    # a day without a rate is left out, never filled
    assert [d for d, _ in gbp.points()] == [date(2026, 11, 3), date(2026, 11, 4)]


# notices --------------------------------------------------------------------------------


def test_a_notice_naming_the_publisher_is_refused_until_one_is_configured(bench):
    for environ in ({}, {PUBLISHER_ENV: "  "}):
        with pytest.raises(PublisherNotConfigured, match="publisher not configured"):
            notice_text(bench["SOFR.US"], environ)
    assert notice_text(bench["SOFR.US"], {PUBLISHER_ENV: "Example Operator Ltd"}) == (
        "SOFR is subject to the Terms of Use posted at newyorkfed.org; "
        "published by Example Operator Ltd."
    )


def test_a_notice_without_a_publisher_or_no_notice_needs_no_configuration(bench):
    assert notice_text(bench["SOFR.US"], {PUBLISHER_ENV: "X Ltd"}).endswith("by X Ltd.")
    assert notice_text(bench["VUKG"], {}) is None
    sonia = bench["SONIA"]
    from dataclasses import replace

    assert notice_text(replace(sonia, notice="Licensed under the OGL."), {}) == (
        "Licensed under the OGL."
    )


def test_no_sofr_level_is_given_out_without_a_publisher(bench, monkeypatch):
    monkeypatch.delenv(PUBLISHER_ENV, raising=False)
    sofr = bench["SOFR.US"]
    with pytest.raises(PublisherNotConfigured, match="publisher not configured"):
        series(sofr, date(2026, 11, 6), US_CAL, max_age=MAX_AGE)  # the process environment
    for environ in ({}, {PUBLISHER_ENV: " "}):
        with pytest.raises(PublisherNotConfigured, match="publisher not configured"):
            series(sofr, date(2026, 11, 6), US_CAL, max_age=MAX_AGE, environ=environ)
    monkeypatch.setenv(PUBLISHER_ENV, "Example Operator Ltd")
    assert series(sofr, date(2026, 11, 6), US_CAL, max_age=MAX_AGE).levels
    s = series(sofr, date(2026, 11, 6), US_CAL, max_age=MAX_AGE, environ=PUB)
    # the series' notice is shown only through notice_text, which asks again
    assert notice_text(s, PUB).endswith("published by Example Operator Ltd.")
    with pytest.raises(PublisherNotConfigured):
        notice_text(s, {})
    rates = [RateRow(date(2026, 11, d), Decimal("1.25")) for d in (3, 4, 5, 6)]
    with pytest.raises(PublisherNotConfigured):  # in pounds too
        notice_text(converted(s, "GBP", rates, max_age=MAX_AGE), {})
    # SONIA and the trackers need none
    assert series(bench["SONIA"], date(2026, 11, 6), CAL, max_age=MAX_AGE, environ={}).levels
    assert series(bench["IVV.US"], date(2026, 11, 6), None, max_age=MAX_AGE, environ={}).levels


def test_no_level_says_why(bench):
    with pytest.raises(Exception, match=r"no SONIA data on or before 2026-10-30$"):
        series(bench["SONIA"], date(2026, 10, 30), CAL, max_age=MAX_AGE)
    with pytest.raises(Exception, match="no SONIA data on or before 2026-11-02: no session after"):
        series(bench["SONIA"], date(2026, 11, 2), CAL, max_age=MAX_AGE)


def test_a_malformed_sofr_currency_is_a_data_error(tmp_path):
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["benchmarks"]["SOFR.US"]["currency"] = ["USD"]
    with pytest.raises(Exception, match="must be a string"):
        load_benchmarks(write_benchmarks(tmp_path / "b", manifest=manifest))


def test_a_set_with_a_hard_coded_sofr_publisher_must_be_fetched_again(tmp_path):
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["benchmarks"]["SOFR.US"]["notice"] = (
        "The SOFR data is subject to the Terms of Use posted at newyorkfed.org. The New "
        "York Fed is not responsible for publication of the SOFR data by Example Operator Ltd."
    )
    root = write_benchmarks(tmp_path / "b", manifest=manifest)
    with pytest.raises(Exception, match="fetch it again"):
        load_benchmarks(root)
    del manifest["benchmarks"]["SOFR.US"]["notice"]
    root = write_benchmarks(tmp_path / "c", manifest=manifest)
    with pytest.raises(Exception, match="fetch it again"):
        load_benchmarks(root)
