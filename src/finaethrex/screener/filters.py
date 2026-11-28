"""Eligibility filters, run in a fixed order; the first failure is the recorded reason.

Each filter takes the instrument's bars as known on ``as_of`` and returns ``None`` if it
passes, or ``(code, detail, value)`` if it fails.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.config import PENCE_CURRENCY, ScreenerConfig
from finaethrex.screener.metrics import median_traded_value
from finaethrex.screener.models import Bar, ExclusionCode

Failure = tuple[ExclusionCode, str, Any]


@dataclass(frozen=True)
class FilterInput:
    currency: str
    bars: tuple[Bar, ...]
    as_of: date
    config: ScreenerConfig
    calendar: TradingCalendar


def currency(x: FilterInput) -> Failure | None:
    base = x.config.base_currency
    if x.currency == base:
        return None
    if x.currency == PENCE_CURRENCY:
        detail = f"currency GBX (pence) is not {base}; prices must be in pounds"
    else:
        detail = f"currency {x.currency} is not the base currency {base}"
    return ExclusionCode.CURRENCY, detail, x.currency


def history(x: FilterInput) -> Failure | None:
    need = x.config.eligibility.min_history_bars
    have = len(x.bars)
    if have >= need:
        return None
    return ExclusionCode.HISTORY, f"{have} bars on or before as_of, need {need}", have


def stale(x: FilterInput) -> Failure | None:
    limit = x.config.eligibility.max_stale_trading_days
    last = x.bars[-1].date
    age = x.calendar.count_after(last, x.as_of)
    if age <= limit:
        return None
    detail = f"last bar {last} is {age} trading days before as_of, limit {limit}"
    return ExclusionCode.STALE, detail, age


def gaps(x: FilterInput) -> Failure | None:
    """The longest run of missing trading days between bars in the lookback window.

    Only missing days inside the window count: a gap that starts before the window and
    ends inside it counts from the window start. The gap after the last bar is
    staleness, checked by ``stale``.
    """
    e = x.config.eligibility
    start = x.calendar.window_start(x.as_of, e.gap_lookback_trading_days)
    day_before_start = start - timedelta(days=1)
    worst, where = 0, None
    for earlier, later in zip(x.bars, x.bars[1:], strict=False):
        if later.date < start:
            continue
        missing = x.calendar.missing_between(max(earlier.date, day_before_start), later.date)
        if missing > worst:
            worst, where = missing, (earlier.date, later.date)
    if worst <= e.max_gap_trading_days:
        return None
    detail = (
        f"{worst} missing trading days between {where[0]} and {where[1]}, "
        f"limit {e.max_gap_trading_days}"
    )
    return ExclusionCode.GAP, detail, worst


def price(x: FilterInput) -> Failure | None:
    minimum = x.config.eligibility.min_price
    last = x.bars[-1].close
    if last >= minimum:
        return None
    return ExclusionCode.PRICE, f"last close {last} is below the minimum {minimum}", last


def liquidity(x: FilterInput) -> Failure | None:
    e = x.config.eligibility
    value = median_traded_value(x.bars, e.liquidity_window)
    if value >= e.min_median_traded_value:
        return None
    detail = (
        f"median {e.liquidity_window}-bar traded value {value} is below the minimum "
        f"{e.min_median_traded_value}"
    )
    return ExclusionCode.LIQUIDITY, detail, value


FILTERS: tuple[Callable[[FilterInput], Failure | None], ...] = (
    currency,
    history,
    stale,
    gaps,
    price,
    liquidity,
)


def first_failure(x: FilterInput) -> Failure | None:
    for check in FILTERS:
        failure = check(x)
        if failure is not None:
            return failure
    return None
