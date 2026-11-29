"""Daily bars: the single as_of cut, the checks on the bars that are read, and ATR.

True range and ATR, exactly:

* For a bar t with a previous bar t-1 (the previous bar in the series, whatever the
  gap in dates), the true range is

      TR_t = max(H_t - L_t, |H_t - C_{t-1}|, |L_t - C_{t-1}|)

* ATR(n) is the simple average of the last n true ranges:

      ATR(n) = (TR_{k-n+1} + ... + TR_k) / n

  where k is the last bar on or before as_of. It needs the last n + 1 bars. It is not
  Wilder's smoothing, which would depend on how much history was supplied.

All arithmetic is Decimal with the default context (28 significant digits); the ATR is
not rounded.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from finaethrex.screener import Bar, TradingCalendar


class BadBars(ValueError):
    """A symbol's bars cannot be used: it gets no entry."""


def cut(bars: Any, as_of: date) -> tuple[Bar, ...]:
    """The bars on or before ``as_of``, checked to be Bars with dates in strictly
    increasing order. Everything after ``as_of`` is dropped unread, apart from its date."""
    if not isinstance(bars, (tuple, list)):
        raise BadBars(f"bars must be a sequence of Bar, got {type(bars).__name__}")
    for i, bar in enumerate(bars):
        if not isinstance(bar, Bar):
            raise BadBars(f"bars[{i}] is a {type(bar).__name__}, not a Bar")
        if not isinstance(bar.date, date) or isinstance(bar.date, datetime):
            raise BadBars(f"bars[{i}].date must be a date")
    known = [b for b in bars if b.date <= as_of]
    for earlier, later in zip(known, known[1:], strict=False):
        if later.date <= earlier.date:
            order = "duplicated" if later.date == earlier.date else "out of order"
            raise BadBars(f"bar {later.date} is {order} (after {earlier.date})")
    return tuple(known)


def check_read(bars: Sequence[Bar], calendar: TradingCalendar) -> None:
    """Check the bars that are read: trading days, positive prices, a consistent range."""
    for bar in bars:
        where = f"bar {bar.date}"
        if not calendar.is_trading_day(bar.date):
            raise BadBars(f"{where} falls on a non-trading day")
        for name in ("open", "high", "low", "close"):
            value = getattr(bar, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise BadBars(f"{where} {name} must be a positive Decimal, got {value!r}")
        if not bar.low <= min(bar.open, bar.close) or not max(bar.open, bar.close) <= bar.high:
            raise BadBars(f"{where} open/close outside low-high {bar.low}-{bar.high}")


def true_range(bar: Bar, previous_close: Decimal) -> Decimal:
    return max(
        bar.high - bar.low,
        abs(bar.high - previous_close),
        abs(bar.low - previous_close),
    )


def average_true_range(bars: Sequence[Bar], period: int) -> Decimal:
    """ATR(period) over the last ``period + 1`` bars (see the module docstring)."""
    if len(bars) < period + 1:
        raise ValueError(f"ATR({period}) needs {period + 1} bars, got {len(bars)}")
    window = bars[-(period + 1) :]
    ranges = [true_range(bar, prev.close) for prev, bar in zip(window, window[1:], strict=False)]
    return sum(ranges, Decimal(0)) / Decimal(period)
