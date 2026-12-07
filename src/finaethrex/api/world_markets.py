"""The sign-in page's world-markets strip: each exchange's local time, and for London
and New York whether the exchange is open right now.

Display-only and pure: worked out from the server's clock, the hours table below and,
for London and New York, the holiday lists the screener already keeps
(config/screener.toml [calendar]). Nothing on the strip may be untrue, so:

- London and New York show OPEN or CLOSED only when their holiday list covers the
  exchange's local year; otherwise, or with no calendar at all, they show their usual
  hours instead, as the other cards do. Open from the exact opening minute, closed
  from the exact closing minute, local time (zoneinfo, so summer time is right).
  Early closes (Christmas Eve, the day after Thanksgiving) are not in the lists: on
  those days the strip says OPEN until the normal close (docs/followups.md).
- Frankfurt, Tokyo, Hong Kong and Mumbai have no holiday list here, so they make no
  open or closed claim: they show their usual weekday hours as text.

Never a price, an index level or any other figure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from finaethrex.screener.calendar import TradingCalendar


@dataclass(frozen=True)
class Exchange:
    key: str  # the flag to draw
    city: str
    name: str
    zone: str
    sessions: tuple[tuple[time, time], ...]  # usual local hours, Monday to Friday
    calendar: str | None  # the screener calendar that backs an open/closed claim


# The one table: the hours text and the open/closed check both come from here.
EXCHANGES = (
    Exchange("gb", "London", "LSE", "Europe/London", ((time(8, 0), time(16, 30)),), "LSE"),
    Exchange("us", "New York", "NYSE", "America/New_York", ((time(9, 30), time(16, 0)),), "US"),
    Exchange("de", "Frankfurt", "Xetra", "Europe/Berlin", ((time(9, 0), time(17, 30)),), None),
    # TSE: the afternoon session runs to 15:30 since November 2024.
    Exchange(
        "jp",
        "Tokyo",
        "TSE",
        "Asia/Tokyo",
        ((time(9, 0), time(11, 30)), (time(12, 30), time(15, 30))),
        None,
    ),
    Exchange(
        "hk",
        "Hong Kong",
        "HKEX",
        "Asia/Hong_Kong",
        ((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))),
        None,
    ),
    Exchange("in", "Mumbai", "NSE", "Asia/Kolkata", ((time(9, 15), time(15, 30)),), None),
)


@dataclass(frozen=True)
class MarketCard:
    key: str
    city: str
    name: str
    local_time: str  # HH:MM, the exchange's local time
    iso: str  # the same moment, for <time datetime>
    hours: tuple[str, ...]  # the usual sessions, e.g. ("09:00 to 17:30",)
    is_open: bool | None  # None: no claim, show the hours instead


def hours_text(exchange: Exchange) -> tuple[str, ...]:
    return tuple(f"{start:%H:%M} to {end:%H:%M}" for start, end in exchange.sessions)


def status(
    exchange: Exchange, now: datetime, calendars: Mapping[str, TradingCalendar] | None
) -> bool | None:
    """True or False only when the holiday list backs it; None otherwise."""
    calendar = (calendars or {}).get(exchange.calendar) if exchange.calendar else None
    if calendar is None:
        return None
    local = _aware(now).astimezone(ZoneInfo(exchange.zone))
    if local.year not in calendar.years_covered:
        return None  # the list does not cover this year: no claim
    if not calendar.is_trading_day(local.date()):  # a weekend or a listed holiday
        return False
    clock = local.time().replace(second=0, microsecond=0)
    return any(start <= clock < end for start, end in exchange.sessions)


def world_markets(
    now: datetime, calendars: Mapping[str, TradingCalendar] | None = None
) -> tuple[MarketCard, ...]:
    cards = []
    for exchange in EXCHANGES:
        local = _aware(now).astimezone(ZoneInfo(exchange.zone))
        cards.append(
            MarketCard(
                key=exchange.key,
                city=exchange.city,
                name=exchange.name,
                local_time=f"{local:%H:%M}",
                iso=local.isoformat(timespec="minutes"),
                hours=hours_text(exchange),
                is_open=status(exchange, now, calendars),
            )
        )
    return tuple(cards)


def _aware(now: datetime) -> datetime:
    return now if now.tzinfo is not None else now.replace(tzinfo=UTC)
