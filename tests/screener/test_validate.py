"""Bad data: one bad instrument is excluded; a broken feed stops the screen."""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pytest

from finaethrex.screener import (
    Bar,
    ExclusionCode,
    Fundamentals,
    Instrument,
    ScreenerInputError,
    screen,
)
from finaethrex.screener.screen import lookback_start
from tests.screener.helpers import AS_OF, by_symbol, calendar, config, universe

MOMO = by_symbol("MOMO")


def with_bar(i: int, **changes) -> Instrument:
    bars = list(MOMO.bars)
    bars[i] = replace(bars[i], **changes)
    return replace(MOMO, symbol="BAD", bars=tuple(bars))


def bad_reason(instrument: Instrument) -> str:
    """Screen the fixture plus ``instrument`` and return its bad_data detail."""
    others = [i for i in universe() if i.symbol != "BADDATA"]
    result = screen([*others, instrument], AS_OF, config())
    (e,) = [e for e in result.excluded if e.symbol == instrument.symbol]
    assert e.code is ExclusionCode.BAD_DATA
    return e.detail


B = MOMO.bars
IN = -20  # a bar inside the lookback window, so it is checked
DATES = [b.date for b in B]
MON_29_DEC = DATES.index(date(2025, 12, 29))  # after Fri 24 Dec and the 25-26 Dec holidays


@pytest.mark.parametrize(
    ("instrument", "message"),
    [
        (replace(MOMO, symbol="BAD", bars=(B[1], B[0], *B[2:])), "is out of order"),
        (replace(MOMO, symbol="BAD", bars=(B[0], B[0], *B[1:])), "is duplicated"),
        (with_bar(IN, close=Decimal(0)), "close must be positive"),
        (with_bar(IN, low=Decimal("-1")), "low must be positive"),
        (with_bar(IN, open=10.5), "open must be a Decimal, got float"),
        (with_bar(IN, close=Decimal("NaN")), "close must be positive"),
        (with_bar(IN, high=Decimal("0.01")), "is below low"),
        (with_bar(IN, close=B[IN].high + 1, open=B[IN].open), "outside low-high"),
        (with_bar(IN, volume=-1), "volume must be a non-negative int"),
        (with_bar(IN, volume=1.0), "volume must be a non-negative int"),
        (with_bar(5, date=date(2026, 3, 9)), "out of order"),  # the next bar is earlier
        (with_bar(-3, date=date(2026, 11, 22)), "out of order"),
        (with_bar(MON_29_DEC, date=date(2025, 12, 27)), "non-trading day"),  # a Saturday
        (with_bar(MON_29_DEC, date=date(2025, 12, 26)), "non-trading day"),  # a listed holiday
        (with_bar(0, date=datetime(2025, 9, 24)), "date must be a date"),
        (replace(MOMO, symbol="BAD", bars=[*B[:3], "bar", *B[3:]]), "is a str, not a Bar"),
        (replace(MOMO, symbol="BAD", currency=None), "currency must be a string"),
        (replace(MOMO, symbol="BAD", bars=None), "bars must be a sequence"),
        (
            replace(MOMO, symbol="BAD", fundamentals=(MOMO.fundamentals[0],) * 2),
            "share a published_on date",
        ),
        (
            replace(MOMO, symbol="BAD", fundamentals=(replace(MOMO.fundamentals[0], roe=0.2),)),
            "roe must be a finite Decimal",
        ),
        (
            replace(
                MOMO,
                symbol="BAD",
                fundamentals=(replace(MOMO.fundamentals[0], market_cap=Decimal(-1)),),
            ),
            "market_cap is negative",
        ),
        (
            replace(
                MOMO,
                symbol="BAD",
                fundamentals=(replace(MOMO.fundamentals[0], published_on="2026-03-12"),),
            ),
            "published_on must be a date",
        ),
    ],
)
def test_bad_instrument_is_excluded_with_the_detail(instrument, message):
    assert message in bad_reason(instrument)


def test_a_weekend_bar_after_as_of_is_dropped_not_bad():
    weekend = with_bar(-1, date=date(2026, 11, 28))  # Saturday, after as_of
    result = screen([weekend], AS_OF, config())
    assert all(e.code is not ExclusionCode.BAD_DATA for e in result.excluded)


def test_bad_data_after_as_of_is_ignored():
    future = Bar(date(2026, 12, 1), Decimal(-5), Decimal(1), Decimal(9), Decimal(0), Decimal(0), -3)
    bad_future_fundamentals = Fundamentals(date(2027, 1, 5), Decimal("NaN"), None, None)
    inst = replace(
        MOMO, bars=(*MOMO.bars, future), fundamentals=(*MOMO.fundamentals, bad_future_fundamentals)
    )
    others = [i for i in universe() if i.symbol != "MOMO"]
    assert screen([*others, inst], AS_OF, config()) == screen(universe(), AS_OF, config())


def test_one_bad_instrument_in_the_fixture_does_not_stop_the_run():
    result = screen(universe(), AS_OF, config())  # 1 of 22 bad: 4.5% <= 5%
    assert [e.symbol for e in result.excluded if e.code is ExclusionCode.BAD_DATA] == ["BADDATA"]


def test_too_much_bad_data_stops_the_screen():
    second_bad = with_bar(IN, high=Decimal("0.01"))  # 2 of 23 bad: 8.7% > 5%
    with pytest.raises(ScreenerInputError, match="2 of 23 instruments have bad data"):
        screen([*universe(), second_bad], AS_OF, config())


def test_bad_data_threshold_is_from_config():
    second_bad = with_bar(IN, high=Decimal("0.01"))
    result = screen([*universe(), second_bad], AS_OF, config(max_bad_data_pct=Decimal(10)))
    assert sum(e.code is ExclusionCode.BAD_DATA for e in result.excluded) == 2
    with pytest.raises(ScreenerInputError, match="bad data"):
        screen(universe(), AS_OF, config(max_bad_data_pct=Decimal(0)))


def test_exactly_at_the_threshold_is_allowed():
    """1 bad of 20 is exactly 5%: allowed (only more than 5% stops the screen)."""
    good = [i for i in universe() if i.symbol != "BADDATA"][:19]
    result = screen([*good, by_symbol("BADDATA")], AS_OF, config())
    assert result.universe_size == 20


def test_duplicate_symbol_stops_the_screen():
    with pytest.raises(ScreenerInputError, match="more than once: MOMO"):
        screen([*universe(), MOMO], AS_OF, config())


@pytest.mark.parametrize(
    ("universe_value", "message"),
    [
        ([], "universe is empty"),
        ("MOMO", "must be a sequence"),
        ([MOMO, "CALM"], r"universe\[1\] is a str"),
        ([replace(MOMO, symbol="")], "has no symbol"),
        ([replace(MOMO, symbol=None)], "has no symbol"),
    ],
)
def test_unusable_universe(universe_value, message):
    with pytest.raises(ScreenerInputError, match=message):
        screen(universe_value, AS_OF, config())


def test_as_of_and_config_types():
    with pytest.raises(ScreenerInputError, match="as_of must be a date"):
        screen(universe(), datetime(2026, 11, 27), config())
    with pytest.raises(ScreenerInputError, match="config must be a ScreenerConfig"):
        screen(universe(), AS_OF, {})


# only the bars the screen reads are checked ------------------------------------------


def screened(instrument: Instrument):
    (s,) = [s for s in screen([instrument], AS_OF, config()).scored]
    return s


def test_bad_bars_before_the_lookback_window_are_ignored():
    """A weekend- or holiday-dated bar, or a bad price, years before the window."""
    window_start = lookback_start(calendar(), AS_OF, config())
    assert B[5].date < B[6].date < window_start
    for bad in (
        with_bar(0, date=date(2025, 9, 20)),  # a Saturday
        with_bar(0, date=date(2025, 8, 25)),  # a listed holiday
        with_bar(5, close=Decimal(0)),
        with_bar(5, high=Decimal("0.01")),
    ):
        assert screened(bad).symbol == "BAD"


def test_ignored_bars_do_not_change_the_result():
    clean = replace(MOMO, symbol="BAD")
    assert screened(with_bar(5, close=Decimal(0))) == screened(clean)


def test_the_bar_before_the_window_is_still_checked():
    """It ends the first gap in the window, so it is read and must be valid."""
    window_start = lookback_start(calendar(), AS_OF, config())
    before = max(i for i, d in enumerate(DATES) if d < window_start)
    assert "close must be positive" in bad_reason(with_bar(before, close=Decimal(0)))
