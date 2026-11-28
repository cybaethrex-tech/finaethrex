"""The trading calendar: weekdays, minus the holidays listed in the config.

Used to measure staleness and gaps in trading days. Windows over prices (momentum,
moving averages, volatility, liquidity) count bars, not calendar days.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta

ONE_DAY = timedelta(days=1)


class TradingCalendar:
    def __init__(self, holidays: Iterable[date] = ()) -> None:
        self.holidays = frozenset(holidays)
        self.years_covered = frozenset(d.year for d in self.holidays)

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def count_after(self, start: date, end: date) -> int:
        """Trading days d with start < d <= end (0 if end <= start)."""
        count = 0
        day = start + ONE_DAY
        while day <= end:
            if self.is_trading_day(day):
                count += 1
            day += ONE_DAY
        return count

    def missing_between(self, earlier: date, later: date) -> int:
        """Trading days strictly between two dates: the bars missing between them."""
        return self.count_after(earlier, later - ONE_DAY)

    def window_start(self, end: date, trading_days: int) -> date:
        """The first of the last ``trading_days`` trading days ending on or before ``end``."""
        if trading_days < 1:
            raise ValueError("trading_days must be at least 1")
        day = end
        found = 0
        while True:
            if self.is_trading_day(day):
                found += 1
                if found == trading_days:
                    return day
            day -= ONE_DAY
