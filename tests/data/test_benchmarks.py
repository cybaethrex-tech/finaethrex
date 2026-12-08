"""The benchmark reference set: its own directory, its own reader, never screened.

Offline: every directory here is written by the test.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data.benchmarks import (
    BENCHMARKS_DIR,
    Gap,
    cash_for,
    converted,
    in_base,
    index_for,
    load_benchmarks,
    series,
)
from finaethrex.data.files import FileDataProvider
from finaethrex.data.fx import RateRow
from finaethrex.data.importer.__main__ import load_universe
from tests.data.helpers import HEADER, write_dir

ROOT = Path(__file__).resolve().parents[2]
UNIVERSES = ROOT / "config" / "universes"
MAX_AGE = 3

MANIFEST = {
    "benchmarks": {
        "VUKG": {"name": "FTSE 100 tracker", "currency": "GBP", "market": "LSE", "role": "index"},
        "IVV.US": {"name": "S&P 500 tracker", "currency": "USD", "market": "US", "role": "index"},
        "SONIA": {"name": "SONIA", "currency": "GBP", "market": "LSE", "role": "cash"},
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
    for symbol, text in (cash or {"SONIA": SONIA}).items():
        (root / "cash" / f"{symbol}.csv").write_text(text)
    return root


@pytest.fixture
def bench(tmp_path):
    return load_benchmarks(write_benchmarks(tmp_path / BENCHMARKS_DIR))


# the reader ---------------------------------------------------------------------------


def test_the_reader_loads_trackers_and_the_cash_rate(bench):
    assert sorted(bench) == ["IVV.US", "SONIA", "VUKG"]
    assert index_for(bench, "LSE").symbol == "VUKG"
    assert index_for(bench, "US").symbol == "IVV.US"
    assert cash_for(bench).symbol == "SONIA"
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
    ],
)
def test_the_reader_is_strict_about_the_manifest(tmp_path, change, message):
    manifest = json.loads(json.dumps(MANIFEST))
    change(manifest)
    bars = {"VUKG": VUKG_BARS, "IVV.US": IVV_BARS, "IVVX": VUKG_BARS}
    bars = {s: t for s, t in bars.items() if s in manifest["benchmarks"]}
    root = write_benchmarks(tmp_path / "b", manifest=manifest, bars=bars)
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
    root = write_benchmarks(tmp_path / "b", cash={"SONIA": weekend})
    with pytest.raises(Exception, match="SONIA.csv line 7.*Saturday"):
        load_benchmarks(root)


def test_a_missing_directory_says_how_to_fetch_it(tmp_path):
    with pytest.raises(Exception, match="finaethrex.data.importer.benchmarks"):
        load_benchmarks(tmp_path / "nothing")


def test_a_market_with_no_tracker_is_a_clear_error(bench):
    only_cash = {"SONIA": bench["SONIA"]}
    with pytest.raises(Exception, match="no index benchmark for market US"):
        index_for(only_cash, "US")
    with pytest.raises(Exception, match="no cash benchmark"):
        cash_for({"VUKG": bench["VUKG"]})


# never screened -----------------------------------------------------------------------


def test_benchmarks_are_never_in_the_screened_universe(tmp_path):
    data = write_dir(tmp_path / "market_data")
    write_benchmarks(data / BENCHMARKS_DIR)
    provider = FileDataProvider(data)
    screened = {i.symbol for i in provider.universe(date(2026, 11, 27))}
    assert screened == {"AAA", "BBB"}
    assert set(provider.symbols()) == {"AAA", "BBB"}
    assert load_benchmarks(data / BENCHMARKS_DIR).keys() == {"VUKG", "IVV.US", "SONIA"}


def test_the_screened_importer_refuses_the_benchmarks_universe():
    with pytest.raises(ValueError, match="never screened"):
        load_universe(UNIVERSES / "benchmarks.csv")


def test_no_benchmark_is_also_a_screened_symbol():
    from finaethrex.data.importer.benchmarks import load_benchmark_universe

    benchmarks = {e.symbol for e, _ in load_benchmark_universe(UNIVERSES / "benchmarks.csv")}
    screened = {
        e.symbol for name in ("ftse100", "us") for e in load_universe(UNIVERSES / f"{name}.csv")
    }
    assert benchmarks == {"VUKG", "IVV.US", "SONIA"}
    assert benchmarks.isdisjoint(screened)


# total-return series ------------------------------------------------------------------


def test_an_index_series_is_total_return_in_its_own_currency(bench):
    s = series(bench["IVV.US"], date(2026, 11, 6), max_age=MAX_AGE)
    assert s.currency == "USD"
    day = s.at(date(2026, 11, 3))
    assert day.close == Decimal("561")
    assert day.open == Decimal("500") * Decimal("561") / Decimal("510")  # adjusted open
    assert s.change(date(2026, 11, 3), date(2026, 11, 6)) == Decimal("577.5") / day.open - 1
    assert s.change(date(2026, 11, 3), date(2026, 11, 6), start_at="close") == (
        Decimal("577.5") / Decimal("561") - 1
    )


def test_a_series_is_cut_at_as_of(bench):
    s = series(bench["VUKG"], date(2026, 11, 4), max_age=MAX_AGE)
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
            cash={"SONIA": more_cash},
        )
    )
    for symbol in ("VUKG", "IVV.US", "SONIA"):
        assert series(a[symbol], as_of, max_age=MAX_AGE) == series(
            b[symbol], as_of, max_age=MAX_AGE
        )
    rates = [RateRow(date(2026, 11, d), Decimal("1.25")) for d in (2, 3, 4)]
    future = [*rates, RateRow(date(2026, 11, 5), Decimal("9"))]
    s = series(a["IVV.US"], as_of, max_age=MAX_AGE)
    assert converted(s, "GBP", rates, max_age=MAX_AGE) == converted(
        s, "GBP", future, max_age=MAX_AGE
    )


def test_a_missing_bar_is_a_gap_with_its_reason(tmp_path):
    holey = IVV_BARS.replace("2026-11-04,510,520,505,515,566.5,1000\n", "")
    bench = load_benchmarks(
        write_benchmarks(tmp_path / "b", bars={"VUKG": VUKG_BARS, "IVV.US": holey})
    )
    s = series(bench["IVV.US"], date(2026, 11, 6), max_age=MAX_AGE)
    gap = s.change(date(2026, 11, 4), date(2026, 11, 6))
    assert isinstance(gap, Gap)
    assert gap.reason == "no IVV.US bar on 2026-11-04"
    assert isinstance(s.change(date(2026, 11, 6), date(2026, 11, 3)), Gap)


def test_stale_data_is_reported_not_hidden(bench):
    fresh = series(bench["VUKG"], date(2026, 11, 9), max_age=MAX_AGE)
    assert fresh.stale is None
    old = series(bench["VUKG"], date(2026, 11, 13), max_age=MAX_AGE)
    assert old.stale == ("VUKG data ends on 2026-11-06, 5 weekdays before 2026-11-13 (more than 3)")
    with pytest.raises(Exception, match="no VUKG data on or before 2026-10-30"):
        series(bench["VUKG"], date(2026, 10, 30), max_age=MAX_AGE)


# cash ---------------------------------------------------------------------------------


def test_sonia_accrues_daily_act_365_from_the_days_before(bench):
    s = series(bench["SONIA"], date(2026, 11, 9), max_age=MAX_AGE)
    daily = 1 + Decimal("3.65") / 100 / 365  # 1.0001
    assert s.at(date(2026, 11, 2)).close == 1
    assert s.at(date(2026, 11, 3)).close == daily
    # Friday's rate runs three nights to Monday; the weekend is accrued too
    assert s.at(date(2026, 11, 7)).close == daily**4 * daily
    assert s.at(date(2026, 11, 9)).close == daily**4 * (1 + 3 * Decimal("3.65") / 100 / 365)
    assert s.at(date(2026, 11, 9)).open == s.at(date(2026, 11, 9)).close
    assert s.change(date(2026, 11, 3), date(2026, 11, 5)) == daily**3 / daily - 1


def test_cash_past_its_last_rate_by_more_than_the_limit_is_a_gap(bench):
    s = series(bench["SONIA"], date(2026, 11, 13), max_age=MAX_AGE)
    assert s.at(date(2026, 11, 11)).close > 1  # 3 weekdays after Friday's rate
    gap = s.at(date(2026, 11, 12))
    assert isinstance(gap, Gap)
    assert "SONIA" in gap.reason and "2026-11-06" in gap.reason
    assert s.stale is not None


# in pounds ----------------------------------------------------------------------------


def test_a_dollar_tracker_is_converted_at_the_platforms_rate_for_each_day(bench):
    s = series(bench["IVV.US"], date(2026, 11, 6), max_age=MAX_AGE)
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
    s = series(bench["IVV.US"], date(2026, 11, 6), max_age=1)
    gbp = converted(s, "GBP", [RateRow(date(2026, 11, 3), Decimal("1.3"))], max_age=1)
    assert gbp.at(date(2026, 11, 2)).reason == "no GBPUSD rate on or before 2026-11-02"
    assert gbp.at(date(2026, 11, 4)).close == Decimal("566.5") / Decimal("1.3")
    assert gbp.at(date(2026, 11, 5)).reason == (
        "the GBPUSD rate of 2026-11-03 is 2 weekdays old on 2026-11-05 (more than 1)"
    )


def test_a_pound_benchmark_is_unchanged_by_conversion(bench):
    s = series(bench["VUKG"], date(2026, 11, 6), max_age=MAX_AGE)
    assert converted(s, "GBP", [], max_age=MAX_AGE) is s


def test_in_base_reads_the_platforms_own_stored_rates_cut_at_as_of(tmp_path, bench):
    rates = "date,rate\n2026-11-02,1.25\n2026-11-03,1.30\n2026-11-04,1.20\n2026-11-05,9.99\n"
    data = write_dir(tmp_path / "market_data", rates={"GBPUSD": rates})
    provider = FileDataProvider(data)
    s = series(bench["IVV.US"], date(2026, 11, 4), max_age=MAX_AGE)
    gbp = in_base(s, provider, "GBP", max_age=MAX_AGE)
    assert gbp.at(date(2026, 11, 4)).close == Decimal("566.5") / Decimal("1.20")
    assert gbp == converted(s, "GBP", provider.fx_rates("GBPUSD", date(2026, 11, 4)), max_age=3)


def test_an_unreadable_rate_file_makes_every_day_a_gap_with_its_reason(tmp_path, bench):
    data = write_dir(tmp_path / "market_data", rates={"GBPUSD": "date,rate\n2026-11-07,1.2\n"})
    s = series(bench["IVV.US"], date(2026, 11, 6), max_age=MAX_AGE)
    gbp = in_base(s, FileDataProvider(data), "GBP", max_age=MAX_AGE)
    assert gbp.levels == ()
    assert len(gbp.gaps) == 5
    assert all("Saturday" in g.reason for g in gbp.gaps)


def test_a_series_needs_a_date_not_a_datetime(bench):
    from datetime import datetime

    with pytest.raises(Exception, match="as_of must be a date"):
        series(bench["VUKG"], datetime(2026, 11, 6), max_age=MAX_AGE)  # type: ignore[arg-type]


def test_closes_is_the_plain_cut_series_the_ledger_engine_takes(bench):
    s = series(bench["IVV.US"], date(2026, 11, 4), max_age=MAX_AGE)
    assert s.closes() == (
        (date(2026, 11, 2), Decimal("550")),
        (date(2026, 11, 3), Decimal("561")),
        (date(2026, 11, 4), Decimal("566.5")),
    )
