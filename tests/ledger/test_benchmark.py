"""The benchmark window: the plain interface L2's reader plugs into (design, section 2)."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from finaethrex.ledger import BenchmarkPoint, Ended, EntryAt, TradeResult, benchmark_window
from tests.ledger.helpers import CALENDAR

MON, TUE, WED = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)
FRI = date(2026, 12, 4)

SERIES = [
    BenchmarkPoint(date(2026, 12, 3), Decimal("200")),
    BenchmarkPoint(FRI, Decimal("202")),
    BenchmarkPoint(MON, Decimal("204")),
    BenchmarkPoint(TUE, Decimal("212.1")),
    BenchmarkPoint(WED, Decimal("210")),
]

TARGET = TradeResult(
    Ended.TARGET,
    fill_day=1,
    entry_date=MON,
    entry_price=Decimal(99),
    entry_at=EntryAt.OPEN,
    exit_date=TUE,
    exit_price=Decimal(120),
)


def test_from_the_close_before_the_entry_to_the_close_of_the_exit_day():
    window = benchmark_window(SERIES, CALENDAR, TARGET)
    assert (window.start_date, window.end_date) == (FRI, TUE)
    assert window.change == Decimal("212.1") / Decimal("202") - 1


def test_an_exit_at_the_open_ends_at_the_close_before_the_exit_day():
    for ended in (Ended.STOP_GAP, Ended.TARGET_GAP):
        window = benchmark_window(SERIES, CALENDAR, replace(TARGET, ended=ended))
        assert (window.start_date, window.end_date) == (FRI, MON)


def test_an_open_trade_ends_at_its_mark_date():
    open_trade = replace(
        TARGET, ended=Ended.OPEN, exit_date=None, exit_price=None, mark_date=WED,
        mark_price=Decimal(110),
    )  # fmt: skip
    assert benchmark_window(SERIES, CALENDAR, open_trade).end_date == WED


def test_a_missing_exact_point_gives_nothing_rather_than_a_nearby_day():
    without_friday = [p for p in SERIES if p.date != FRI]
    assert benchmark_window(without_friday, CALENDAR, TARGET) is None
    without_tuesday = [p for p in SERIES if p.date != TUE]
    assert benchmark_window(without_tuesday, CALENDAR, TARGET) is None
    assert benchmark_window([], CALENDAR, TARGET) is None


def test_a_repeated_date_gives_nothing():
    assert benchmark_window(SERIES + [SERIES[1]], CALENDAR, TARGET) is None


def test_no_fill_means_no_window():
    for ended in (Ended.NOT_FILLED, Ended.CANCELLED, Ended.PENDING, Ended.NOT_SIMULATED):
        assert benchmark_window(SERIES, CALENDAR, TradeResult(ended)) is None


def test_the_previous_session_skips_holidays():
    # Entry on Tuesday 29 December: the session before is Thursday 24 December.
    points = [
        BenchmarkPoint(date(2026, 12, 24), Decimal(100)),
        BenchmarkPoint(date(2026, 12, 29), Decimal(101)),
    ]
    trade = replace(TARGET, entry_date=date(2026, 12, 29), exit_date=date(2026, 12, 29))
    window = benchmark_window(points, CALENDAR, trade)
    assert window.start_date == date(2026, 12, 24)


def test_the_order_of_the_series_does_not_matter():
    assert benchmark_window(SERIES[::-1], CALENDAR, TARGET) == benchmark_window(
        SERIES, CALENDAR, TARGET
    )


def test_a_calendar_without_trading_days_gives_nothing():
    class Closed:
        def is_trading_day(self, day):
            return False

    assert benchmark_window(SERIES, Closed(), TARGET) is None


def test_an_exit_before_the_entry_gives_nothing():
    backwards = replace(TARGET, entry_date=WED, exit_date=MON)
    assert benchmark_window(SERIES, CALENDAR, backwards) is None


def test_a_level_that_is_not_a_positive_decimal_gives_nothing():
    for bad in (Decimal(0), Decimal(-1), Decimal("NaN"), 202.0):
        broken = [replace(p, level=bad) if p.date == FRI else p for p in SERIES]
        assert benchmark_window(broken, CALENDAR, TARGET) is None
