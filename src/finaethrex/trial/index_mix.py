"""The index mix beside the trial's result (docs/trial.md, section 2): 70% VUKG and 30%
IVV.US in pounds, rebalanced daily, dividends reinvested, from the close of the trial's
start date to the close of the last London day its account is worked out for.

The days are London's trading days. On one without a New York session IVV.US carries its
last close forward, and the rate its last stored value; one more than 5 weekdays old stops
the measure. Both trackers come from one download and only ratios within it are used.
Anything missing gives "not available" with the reason: never an estimate, and never a
reason for the page to fail. For information only until the period ends. Local page only:
the trackers' figures may not go on the public website (owner, 9 and 18 Dec 2026)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.data.benchmarks import (
    BENCHMARKS_DIR,
    Level,
    index_for,
    load_benchmarks,
    series,
)
from finaethrex.data.fx import mark_rate, weekdays_after
from finaethrex.ledger.models import CONTEXT
from finaethrex.screener import TradingCalendar
from finaethrex.trial.book import MAX_CARRY_WEEKDAYS

logger = logging.getLogger(__name__)

UK_WEIGHT, US_WEIGHT = Decimal("0.7"), Decimal("0.3")
PAIR = "GBPUSD"


@dataclass(frozen=True)
class IndexMix:
    start: date
    end: date
    change_pct: Decimal | None  # None: not available
    reason: str | None = None


class _Missing(Exception):
    pass


def _carried(levels: tuple[Level, ...], day: date, name: str) -> Decimal:
    known = [lv for lv in levels if lv.date <= day]
    if not known:
        raise _Missing(f"no {name} price on or before {day}")
    if weekdays_after(known[-1].date, day) > MAX_CARRY_WEEKDAYS:
        raise _Missing(f"the last {name} price before {day} is from {known[-1].date}")
    return known[-1].close


def _rate(rates: Any, day: date) -> Decimal:
    found = mark_rate(rates, PAIR, day, max_age=MAX_CARRY_WEEKDAYS)
    if found is None or found.stale:
        raise _Missing(f"no {PAIR} rate for {day}")
    return found.rate


def _change(
    provider: Any, root: Path, calendars: Any, start: date, end: date, us_end: date
) -> Decimal:
    sets = load_benchmarks(root)
    uk = series(index_for(sets, "LSE"), end, None, max_age=MAX_CARRY_WEEKDAYS)
    us = series(index_for(sets, "US"), end, None, max_age=MAX_CARRY_WEEKDAYS)
    uk_levels = {lv.date: lv.close for lv in uk.levels}
    us_days = {lv.date for lv in us.levels}
    rates = provider.fx_rates(PAIR, end)
    london: TradingCalendar = calendars["LSE"]
    level, before, day = Decimal(1), None, start
    while day <= end:
        if london.is_trading_day(day):
            if day not in uk_levels:
                raise _Missing(f"no VUKG price on {day}")
            # A New York session the account has reached must have its own price: a
            # missing one is not a holiday to carry over.
            if calendars["US"].is_trading_day(day) and day <= us_end and day not in us_days:
                raise _Missing(f"no IVV.US price on {day}")
            now = (uk_levels[day], _carried(us.levels, day, "IVV.US") / _rate(rates, day))
            if before is not None:
                level *= UK_WEIGHT * now[0] / before[0] + US_WEIGHT * now[1] / before[1]
            before = now
        day += timedelta(days=1)
    return (level - 1) * 100


def index_mix(
    provider: Any, data_dir: Path, calendars: Any, start: date, upto: dict[str, date]
) -> IndexMix:
    """Never raises: what cannot be worked out says why."""
    end = upto["LSE"]
    try:
        with localcontext(CONTEXT):
            root = Path(data_dir) / BENCHMARKS_DIR
            change = _change(provider, root, calendars, start, end, upto["US"])
        return IndexMix(start, end, change)
    except _Missing as exc:
        return IndexMix(start, end, None, str(exc))
    except Exception as exc:  # noqa: BLE001 - the comparison is extra, never a reason to fail
        logger.warning("index mix: %s", exc)
        return IndexMix(start, end, None, "the index prices are missing or cannot be read")
