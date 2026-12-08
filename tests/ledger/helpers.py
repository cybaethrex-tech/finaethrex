"""Small builders for the ledger engine's tests: bars on a real trading calendar."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from finaethrex.ledger import Costs, Rules, Terms
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar

# Friday 4 December 2026; Christmas Day and Boxing Day (moved to the 28th) are holidays.
D = date(2026, 12, 4)
CALENDAR = TradingCalendar([date(2026, 12, 25), date(2026, 12, 28), date(2027, 1, 1)])

# Set from the close on D (100.50, the reference bar below), with the run's as_of also D,
# made on D's evening: the first session that opens after it is Monday 7 December.
TERMS = Terms(
    reference_date=D,
    reference_price=Decimal("100.5"),
    as_of=D,
    earliest_fill=date(2026, 12, 7),
    limit=Decimal("100"),
    stop=Decimal("90"),
    target=Decimal("120"),
)
RULES = Rules(entry_window_sessions=5, max_holding_sessions=63, price_revision_pct=Decimal(1))
NO_COSTS = Costs(buy_pct=Decimal(0), sell_pct=Decimal(0))


def trading_days(after: date, n: int, calendar: TradingCalendar = CALENDAR) -> list[date]:
    """The first ``n`` trading days after ``after``."""
    days, day = [], after
    while len(days) < n:
        day += timedelta(days=1)
        if calendar.is_trading_day(day):
            days.append(day)
    return days


def bar(day: date, o, h, low, c, ratio="1") -> Bar:
    """A bar whose adjusted close is ``ratio`` times its close."""
    close = Decimal(str(c))
    return Bar(
        date=day,
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(low)),
        close=close,
        adj_close=close * Decimal(ratio),
        volume=1000,
    )


def series(*ohlc, start: date = D, ratio="1") -> list[Bar]:
    """Bars on consecutive trading days after ``start``, from (open, high, low, close)."""
    return [
        bar(d, *p, ratio=ratio) for d, p in zip(trading_days(start, len(ohlc)), ohlc, strict=True)
    ]


def reference(ratio="1") -> Bar:
    """The bar on the data date itself: the last close the levels were set from."""
    return bar(D, 101, 102, 99, 100.5, ratio=ratio)


def quiet(n: int, start: date) -> list[Bar]:
    """``n`` bars after ``start`` that touch neither the stop nor the target."""
    return series(*[(105, 108, 102, 105)] * n, start=start)
