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
from finaethrex.screener.config import PENCE_CURRENCY, ScreenerConfig, Thresholds
from finaethrex.screener.metrics import median_traded_value
from finaethrex.screener.models import Bar, ExclusionCode
from finaethrex.screener.validate import ScreenerInputError

Failure = tuple[ExclusionCode, str, Any]


@dataclass(frozen=True)
class FilterInput:
    currency: str
    bars: tuple[Bar, ...]
    as_of: date
    config: ScreenerConfig
    calendar: TradingCalendar
    market: str  # "LSE" or "US": whose currency rules and thresholds apply

    @property
    def thresholds(self) -> Thresholds:
        """The thresholds in the line's own currency. Only read after ``currency`` has
        passed, so the market screens that currency."""
        found = self.config.thresholds(self.market, self.currency)
        if found is None:  # currency() runs first and excludes such a line
            raise ScreenerInputError(
                f"{self.market} is not screened in {self.currency}: no thresholds to apply"
            )
        return found


def currency(x: FilterInput) -> Failure | None:
    """A line is screened only in a currency its market's config table lists
    (``[markets.<MARKET>.<CURRENCY>]``); a London line in USD or EUR is not, by default."""
    if x.currency == PENCE_CURRENCY:
        detail = "GBX (pence) is not screened: prices must be in pounds"
    elif x.config.thresholds(x.market, x.currency) is None:
        listed = ", ".join(x.config.markets[x.market].thresholds)
        detail = (
            f"a {x.market} line priced in {x.currency}: {x.market} lines are screened "
            f"only in {listed}"
        )
    else:
        return None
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
    minimum = x.thresholds.min_price
    last = x.bars[-1].close
    if last >= minimum:
        return None
    detail = f"last close {last} is below the minimum {minimum} {x.currency}"
    return ExclusionCode.PRICE, detail, last


def liquidity(x: FilterInput) -> Failure | None:
    window = x.config.eligibility.liquidity_window
    minimum = x.thresholds.min_median_traded_value
    value = median_traded_value(x.bars, window)
    if value >= minimum:
        return None
    detail = f"median {window}-bar traded value {value} is below the minimum {minimum} {x.currency}"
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
