"""Raw measurements on one instrument's bars. Pure functions over closes and volumes.

All windows count bars, newest last. Money (prices, traded value) stays Decimal;
returns and volatility are floats.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from decimal import Decimal

from finaethrex.screener.models import Bar

TRADING_DAYS_PER_YEAR = 252


def median_traded_value(bars: Sequence[Bar], window: int) -> Decimal:
    """Median of close * volume over the last ``window`` bars."""
    values = [b.close * b.volume for b in bars[-window:]]
    return statistics.median(values)


def momentum_return(closes: Sequence[Decimal], lookback: int, skip: int) -> float:
    """Return from ``lookback`` bars ago to ``skip`` bars before the last bar.

    With lookback 252 and skip 21: close[-22] / close[-252] - 1, the 12-month return
    leaving out the most recent month.
    """
    start = closes[-lookback]
    end = closes[-1 - skip]
    return float(end / start - 1)


def sma(closes: Sequence[Decimal], window: int) -> Decimal:
    """Simple moving average of the last ``window`` closes."""
    return sum(closes[-window:], Decimal(0)) / window


def realised_volatility(
    closes: Sequence[Decimal], window: int, periods_per_year: int = TRADING_DAYS_PER_YEAR
) -> float:
    """Annualised sample standard deviation of the last ``window`` daily log returns.
    ``periods_per_year``: 252 trading days for shares, 365 for crypto (every day)."""
    tail = closes[-(window + 1) :]
    returns = [math.log(float(tail[i] / tail[i - 1])) for i in range(1, len(tail))]
    return statistics.stdev(returns) * math.sqrt(periods_per_year)


def ratio_minus_one(numerator: Decimal, denominator: Decimal) -> float:
    return float(numerator / denominator - 1)
