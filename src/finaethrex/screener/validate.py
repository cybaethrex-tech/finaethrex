"""Structural checks on one instrument, after cutting it at ``as_of``.

Structurally invalid data excludes just that instrument (reason ``bad_data``). Only
problems the feed as a whole is responsible for raise :class:`ScreenerInputError`:
see ``screen.screen`` for the universe-level checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar, Fundamentals, Instrument


class ScreenerInputError(ValueError):
    """The universe as a whole is unusable: the screen produces no result."""


class BadData(Exception):
    """One instrument's data is structurally invalid (recorded, not raised further)."""


@dataclass(frozen=True)
class KnownData:
    """An instrument as it was knowable on ``as_of``."""

    bars: tuple[Bar, ...]  # on or before as_of, in date order
    fundamentals: Fundamentals | None  # the latest published on or before as_of


def _is_date(value: Any) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _check_price(value: Any, where: str) -> None:
    if not isinstance(value, Decimal):
        raise BadData(f"{where} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite() or value <= 0:
        raise BadData(f"{where} must be positive, got {value}")


def _check_optional_decimal(value: Any, where: str) -> None:
    if value is None:
        return
    if not isinstance(value, Decimal) or not value.is_finite():
        raise BadData(f"{where} must be a finite Decimal or None, got {value!r}")


def _cut_bars(bars: Any, as_of: date) -> list[Bar]:
    if not isinstance(bars, (tuple, list)):
        raise BadData(f"bars must be a sequence of Bar, got {type(bars).__name__}")
    for i, bar in enumerate(bars):
        if not isinstance(bar, Bar):
            raise BadData(f"bars[{i}] is a {type(bar).__name__}, not a Bar")
        if not _is_date(bar.date):
            raise BadData(f"bars[{i}].date must be a date, got {type(bar.date).__name__}")
    return [b for b in bars if b.date <= as_of]


def _check_bars(bars: list[Bar], calendar: TradingCalendar) -> None:
    for bar in bars:
        where = f"bar {bar.date}"
        if not calendar.is_trading_day(bar.date):
            raise BadData(f"{where} falls on a non-trading day (weekend or listed holiday)")
        for name in ("open", "high", "low", "close", "adj_close"):
            _check_price(getattr(bar, name), f"{where} {name}")
        if not isinstance(bar.volume, int) or isinstance(bar.volume, bool) or bar.volume < 0:
            raise BadData(f"{where} volume must be a non-negative int, got {bar.volume!r}")
        if bar.high < bar.low:
            raise BadData(f"{where} high {bar.high} is below low {bar.low}")
        if not bar.low <= min(bar.open, bar.close) or not max(bar.open, bar.close) <= bar.high:
            raise BadData(
                f"{where} open {bar.open} / close {bar.close} outside low-high {bar.low}-{bar.high}"
            )


def _known_fundamentals(items: Any, as_of: date) -> Fundamentals | None:
    if not isinstance(items, (tuple, list)):
        raise BadData(f"fundamentals must be a sequence, got {type(items).__name__}")
    known: list[Fundamentals] = []
    for i, item in enumerate(items):
        if not isinstance(item, Fundamentals):
            raise BadData(f"fundamentals[{i}] is a {type(item).__name__}, not Fundamentals")
        if not _is_date(item.published_on):
            raise BadData(f"fundamentals[{i}].published_on must be a date")
        if item.published_on <= as_of:
            known.append(item)
    dates = [f.published_on for f in known]
    if len(set(dates)) != len(dates):
        raise BadData("two fundamentals snapshots share a published_on date")
    if not known:
        return None
    latest = max(known, key=lambda f: f.published_on)
    where = f"fundamentals published {latest.published_on}"
    _check_optional_decimal(latest.roe, f"{where} roe")
    _check_optional_decimal(latest.debt_to_equity, f"{where} debt_to_equity")
    _check_optional_decimal(latest.market_cap, f"{where} market_cap")
    if not isinstance(latest.debt_assumed_zero, bool):
        raise BadData(f"{where} debt_assumed_zero must be True or False")
    if latest.debt_assumed_zero and latest.debt_to_equity != 0:
        raise BadData(f"{where} debt_assumed_zero needs debt_to_equity 0")
    if latest.market_cap is not None and latest.market_cap < 0:
        raise BadData(f"{where} market_cap is negative: {latest.market_cap}")
    return latest


def check_symbol(instrument: Any, index: int) -> str:
    """The instrument's symbol. Anything without a usable symbol cannot even be
    recorded as excluded, so it fails the whole screen."""
    if not isinstance(instrument, Instrument):
        raise ScreenerInputError(
            f"universe[{index}] is a {type(instrument).__name__}, not an Instrument"
        )
    if not isinstance(instrument.symbol, str) or not instrument.symbol.strip():
        raise ScreenerInputError(f"universe[{index}] has no symbol")
    return instrument.symbol


def _check_order(bars: list[Bar]) -> None:
    previous: date | None = None
    for bar in bars:
        if previous is not None and bar.date <= previous:
            order = "duplicated" if bar.date == previous else "out of order"
            raise BadData(f"bar {bar.date} is {order} (after {previous})")
        previous = bar.date


def _read_tail(bars: list[Bar], window_start: date, min_bars: int) -> list[Bar]:
    """The bars the screen reads: the last ``min_bars`` bars (every bar window fits in
    them), every bar from ``window_start`` on, and the one bar before those, which ends
    the first gap in the window. Older bars are never read, so they are not checked.
    """
    first_in_window = len(bars)
    while first_in_window > 0 and bars[first_in_window - 1].date >= window_start:
        first_in_window -= 1
    keep_from = max(0, min(first_in_window, len(bars) - min_bars) - 1)
    return bars[keep_from:]


def known_data(
    instrument: Instrument,
    as_of: date,
    calendar: TradingCalendar,
    *,
    window_start: date,
    min_bars: int,
) -> KnownData:
    """Cut the instrument at ``as_of`` and check what remains; raise BadData if invalid.

    Only bar dates are looked at after ``as_of`` (to know what to drop): everything
    else about later bars and fundamentals is ignored. Every bar up to ``as_of`` must
    be a Bar with a date, in order; beyond that, only the bars the screen reads (see
    :func:`_read_tail`) are checked and returned, so a bad bar years before the window
    cannot exclude the instrument.
    """
    if not isinstance(instrument.currency, str):
        raise BadData(f"currency must be a string, got {type(instrument.currency).__name__}")
    bars = _cut_bars(instrument.bars, as_of)
    _check_order(bars)
    bars = _read_tail(bars, window_start, min_bars)
    _check_bars(bars, calendar)
    fundamentals = _known_fundamentals(instrument.fundamentals, as_of)
    return KnownData(tuple(bars), fundamentals)
