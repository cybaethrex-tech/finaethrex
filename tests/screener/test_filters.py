"""Each eligibility filter, on the fixture and at its boundaries."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.screener import ExclusionCode, Instrument, screen
from tests.screener.helpers import (
    AS_OF,
    by_symbol,
    calendar,
    config,
    series,
    trading_days_ending,
    universe,
)


def excluded(result):
    return {e.symbol: e for e in result.excluded}


@pytest.fixture(scope="module")
def result():
    return screen(universe(), AS_OF, config())


@pytest.mark.parametrize(
    ("symbol", "code", "value", "detail"),
    [
        (
            "USDCO",
            ExclusionCode.CURRENCY,
            "USD",
            "a LSE line priced in USD: LSE lines are screened only in GBP",
        ),
        ("PENCE", ExclusionCode.CURRENCY, "GBX", "GBX (pence) is not screened"),
        ("YOUNG", ExclusionCode.HISTORY, 200, "200 bars on or before as_of, need 252"),
        ("STALE", ExclusionCode.STALE, 6, "last bar 2026-11-19 is 6 trading days"),
        ("GAPPY", ExclusionCode.GAP, 6, "6 missing trading days between 2026-07-09"),
        ("PENNY", ExclusionCode.PRICE, Decimal("0.07"), "last close 0.07 is below the minimum"),
        ("THIN", ExclusionCode.LIQUIDITY, Decimal("139736.77"), "median 60-bar traded value"),
        ("BADDATA", ExclusionCode.BAD_DATA, None, "high 22.64 is below low 23.00"),
    ],
)
def test_fixture_exclusions(result, symbol, code, value, detail):
    e = excluded(result)[symbol]
    assert e.code is code
    assert e.value == value
    assert detail in e.detail


def test_exactly_the_intended_instruments_are_excluded(result):
    assert set(excluded(result)) == {
        "USDCO", "PENCE", "YOUNG", "STALE", "GAPPY", "PENNY", "THIN", "BADDATA",
    }  # fmt: skip


@pytest.mark.parametrize("symbol", ["EDGEHIST", "EDGESTALE", "EDGEGAP"])
def test_boundary_cases_pass(result, symbol):
    assert symbol in {s.symbol for s in result.scored}


def test_edge_fixtures_sit_exactly_on_the_boundary():
    assert len(by_symbol("EDGEHIST").bars) == 252
    assert by_symbol("EDGESTALE").bars[-1].date == date(2026, 11, 20)  # 5 trading days


def test_first_failing_filter_is_the_reason():
    """A USD instrument that is also short, stale and cheap is excluded for currency."""
    bad_everything = Instrument(
        "MULTI",
        "USD",
        series([Decimal("0.10")] * 10, end=date(2026, 10, 1)),
        (),
        market="LSE",
    )
    result = screen([*universe(), bad_everything], AS_OF, config())
    assert excluded(result)["MULTI"].code is ExclusionCode.CURRENCY


def test_no_bars_on_or_before_as_of_is_insufficient_history():
    early = replace(by_symbol("MOMO"), symbol="EARLY")
    holidays = (date(2023, 12, 25), date(2024, 1, 1), *config().lse_holidays)
    result = screen([*universe(), early], date(2024, 1, 2), config(lse_holidays=holidays))
    e = excluded(result)["EARLY"]
    assert (e.code, e.value) == (ExclusionCode.HISTORY, 0)


def test_staleness_counts_trading_days_not_calendar_days():
    """A last bar on Thu 24 Dec is 1 trading day old on Tue 29 Dec over Christmas."""
    cal_config = config(eligibility__max_stale_trading_days=1)
    closes = [Decimal(10)] * 260
    inst = Instrument("XMAS", "GBP", series(closes, end=date(2026, 12, 24)), (), market="LSE")
    other = Instrument("OTHER", "GBP", series(closes, end=date(2026, 12, 29)), (), market="LSE")
    result = screen([inst, other], date(2026, 12, 29), cal_config)
    assert {s.symbol for s in result.scored} == {"XMAS", "OTHER"}


def test_gaps_before_the_lookback_window_are_ignored():
    """A long gap more than a year before as_of does not exclude."""
    closes = [Decimal(10)] * 400
    bars = list(series(closes))
    del bars[20:40]  # 20 missing trading days, ~1.5 years before as_of
    inst = Instrument("OLDGAP", "GBP", tuple(bars), (), market="LSE")
    result = screen([inst], AS_OF, config())
    assert [s.symbol for s in result.scored] == ["OLDGAP"]

    del bars[-50:-43]  # 7 missing, inside the window
    result = screen([replace(inst, bars=tuple(bars))], AS_OF, config())
    e = excluded(result)["OLDGAP"]
    assert (e.code, e.value) == (ExclusionCode.GAP, 7)


def test_price_and_liquidity_boundaries_are_inclusive():
    closes = [Decimal("0.10")] * 260
    # close 0.10 * volume 5000000 = exactly the minimum traded value.
    inst = Instrument("EDGE", "GBP", series(closes, volume=5_000_000), (), market="LSE")
    assert [s.symbol for s in screen([inst], AS_OF, config()).scored] == ["EDGE"]

    cheaper = replace(inst, bars=series([Decimal("0.09")] * 260, volume=6_000_000))
    assert excluded(screen([cheaper], AS_OF, config()))["EDGE"].code is ExclusionCode.PRICE

    thinner = replace(inst, bars=series(closes, volume=4_999_999))
    assert excluded(screen([thinner], AS_OF, config()))["EDGE"].code is ExclusionCode.LIQUIDITY


def test_median_not_mean_traded_value():
    """One huge day does not make an illiquid instrument liquid."""
    bars = list(series([Decimal(10)] * 260, volume=1_000))
    bars[-1] = replace(bars[-1], volume=10_000_000_000)
    inst = Instrument("SPIKE", "GBP", tuple(bars), (), market="LSE")
    e = excluded(screen([inst], AS_OF, config()))["SPIKE"]
    assert (e.code, e.value) == (ExclusionCode.LIQUIDITY, Decimal(10_000))


def _gap_across_window_start(before: int, inside: int) -> Instrument:
    """Flat bars with a gap: ``before`` missing days before the window, ``inside`` in it."""
    days = trading_days_ending(AS_OF, 400)
    start = calendar().window_start(AS_OF, config().eligibility.gap_lookback_trading_days)
    i = days.index(start)
    bars = list(series([Decimal(10)] * 400))
    del bars[i - before : i + inside]
    return Instrument("EDGE", "GBP", tuple(bars), (), market="LSE")


def test_a_gap_crossing_the_window_start_counts_only_its_days_inside():
    """A 30-day halt that ended 2 trading days into the window is a 2-day gap."""
    result = screen([_gap_across_window_start(before=28, inside=2)], AS_OF, config())
    assert [s.symbol for s in result.scored] == ["EDGE"]


def test_a_gap_crossing_the_window_start_still_excludes_on_its_days_inside():
    result = screen([_gap_across_window_start(before=10, inside=8)], AS_OF, config())
    e = excluded(result)["EDGE"]
    assert (e.code, e.value) == (ExclusionCode.GAP, 8)
