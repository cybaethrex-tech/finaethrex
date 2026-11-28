from datetime import date

import pytest

from finaethrex.screener import TradingCalendar

XMAS = TradingCalendar([date(2026, 12, 25), date(2026, 12, 28)])


def test_weekends_and_holidays_are_not_trading_days():
    assert TradingCalendar().is_trading_day(date(2026, 11, 27))  # Friday
    assert not TradingCalendar().is_trading_day(date(2026, 11, 28))  # Saturday
    assert not TradingCalendar().is_trading_day(date(2026, 11, 29))  # Sunday
    assert not XMAS.is_trading_day(date(2026, 12, 25))
    assert TradingCalendar().is_trading_day(date(2026, 12, 25))


def test_count_after_excludes_start_and_includes_end():
    cal = TradingCalendar()
    assert cal.count_after(date(2026, 11, 20), date(2026, 11, 27)) == 5  # Fri to Fri
    assert cal.count_after(date(2026, 11, 27), date(2026, 11, 29)) == 0  # to Sunday
    assert cal.count_after(date(2026, 11, 27), date(2026, 11, 27)) == 0
    assert cal.count_after(date(2026, 11, 27), date(2026, 11, 20)) == 0


def test_holidays_are_not_counted():
    # Thu 24 Dec to Tue 29 Dec: Fri 25 and Mon 28 are holidays, so only Tue 29 counts.
    assert XMAS.count_after(date(2026, 12, 24), date(2026, 12, 29)) == 1
    assert XMAS.missing_between(date(2026, 12, 24), date(2026, 12, 29)) == 0


def test_missing_between_consecutive_trading_days_is_zero():
    cal = TradingCalendar()
    assert cal.missing_between(date(2026, 11, 27), date(2026, 11, 30)) == 0  # Fri, Mon
    assert cal.missing_between(date(2026, 11, 20), date(2026, 11, 27)) == 4


def test_window_start():
    cal = TradingCalendar()
    assert cal.window_start(date(2026, 11, 27), 1) == date(2026, 11, 27)
    assert cal.window_start(date(2026, 11, 27), 5) == date(2026, 11, 23)
    assert cal.window_start(date(2026, 11, 29), 1) == date(2026, 11, 27)  # from a Sunday
    assert XMAS.window_start(date(2026, 12, 29), 2) == date(2026, 12, 24)
    with pytest.raises(ValueError):
        cal.window_start(date(2026, 11, 27), 0)
