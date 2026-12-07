"""Loads the saved screener fixtures and builds small instruments for focused tests."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

from finaethrex.screener import (
    Bar,
    Fundamentals,
    Instrument,
    ScreenerConfig,
    TradingCalendar,
    load_config,
)
from tests.screener.build_universe import CONFIG, UNIVERSE

AS_OF = date(2026, 11, 27)


def config(**changes: Any) -> ScreenerConfig:
    """The test config, with top-level fields or ``table__field`` keys replaced."""
    base = load_config(CONFIG)
    top: dict[str, Any] = {}
    tables: dict[str, dict[str, Any]] = {}
    for key, value in changes.items():
        if "__" in key:
            table, name = key.split("__")
            tables.setdefault(table, {})[name] = value
        else:
            top[key] = value
    for table, values in tables.items():
        top[table] = replace(getattr(base, table), **values)
    return replace(base, **top)


def _fundamentals(item: dict[str, Any]) -> Fundamentals:
    def dec(name: str) -> Decimal | None:
        return None if item[name] is None else Decimal(item[name])

    return Fundamentals(
        published_on=date.fromisoformat(item["published_on"]),
        roe=dec("roe"),
        debt_to_equity=dec("debt_to_equity"),
        market_cap=dec("market_cap"),
    )


def _instrument(item: dict[str, Any]) -> Instrument:
    bars = tuple(
        Bar(date.fromisoformat(d), Decimal(o), Decimal(h), Decimal(lo), Decimal(c), Decimal(c), v)
        for d, o, h, lo, c, v in item["bars"]
    )
    return Instrument(
        item["symbol"],
        item["currency"],
        bars,
        tuple(_fundamentals(f) for f in item["fundamentals"]),
        market="LSE",
    )


@cache
def universe() -> tuple[Instrument, ...]:
    data = json.loads(UNIVERSE.read_text())
    return tuple(_instrument(item) for item in data["instruments"])


def by_symbol(symbol: str) -> Instrument:
    (found,) = [i for i in universe() if i.symbol == symbol]
    return found


def calendar() -> TradingCalendar:
    return TradingCalendar(load_config(CONFIG).lse_holidays)


def flat_bar(day: date, close: Decimal | str, volume: int = 1_000_000) -> Bar:
    c = Decimal(close)
    return Bar(day, c, c, c, c, c, volume)


def trading_days_ending(end: date, count: int) -> list[date]:
    cal = calendar()
    days: list[date] = []
    day = end
    while len(days) < count:
        if cal.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def series(closes: list[Decimal], end: date = AS_OF, volume: int = 1_000_000) -> tuple[Bar, ...]:
    """Flat bars (open = high = low = close) on consecutive trading days ending at ``end``."""
    days = trading_days_ending(end, len(closes))
    return tuple(flat_bar(d, c, volume) for d, c in zip(days, closes, strict=True))


def future_bars(after: date, count: int, start_price: str = "999.00") -> tuple[Bar, ...]:
    """``count`` wild bars on trading days after ``after``."""
    cal = calendar()
    out = []
    day = after
    price = Decimal(start_price)
    while len(out) < count:
        day += timedelta(days=1)
        if cal.is_trading_day(day):
            out.append(Bar(day, price, price * 2, price / 2, price, price, 1))
            price = price * Decimal("1.5")
    return tuple(out)
