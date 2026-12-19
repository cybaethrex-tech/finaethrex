"""Where real market data comes from: one small interface, one class per provider.

A source turns a universe entry into a :class:`Download` in the data directory's own
terms (pounds not pence, Decimal text, dated evidence). The writer then lays it out in
the format :mod:`finaethrex.data.files` reads, so the pipeline never knows which provider
supplied it.

Adding a paid provider later means one new class with ``name``, ``needs`` (the
environment variables it reads its API key from) and ``fetch``, and one line in
:data:`SOURCES`. Keys come from the environment only: never from code, config or logs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol


class SourceError(RuntimeError):
    """The source could not supply usable data for one symbol."""


class Throttled(SourceError):
    """The source refused the request for sending too many: counted in the report."""


class Unsettled(SourceError):
    """The last day's prices are not final yet: worth asking again in a few minutes."""


@dataclass(frozen=True)
class UniverseEntry:
    symbol: str  # the platform's own symbol, e.g. "VOD", "BT.A" or "BA.US"
    name: str
    market: str  # "LSE" or "US" (see finaethrex.markets)
    tickers: Mapping[str, str]  # provider name -> that provider's ticker, e.g. "VOD.L"


@dataclass(frozen=True)
class Download:
    """One symbol's data, already in the data directory's terms."""

    symbol: str
    name: str
    market: str  # from the universe file
    currency: str  # ISO code of the prices below; never GBX
    bars: list[dict[str, str]]  # date, open, high, low, close, adj_close, volume as text
    fundamentals: list[dict[str, str | None]] = field(default_factory=list)
    evidence: list[dict[str, str]] = field(default_factory=list)
    dropped_bars: int = 0  # bars the source returned that could not be used
    skipped: list[str] = field(default_factory=list)  # items left out, each with its reason
    repaired_bars: int = 0  # bars the provider changed with its own price repair
    split_dates: list[str] = field(default_factory=list)  # split days: a jump there = no adjustment
    splits_applied: int = 0  # splits that scaled a share count for a market cap
    market_caps_left_out: int = 0  # had shares and a close, but the splits were unknown


@dataclass(frozen=True)
class RateDownload:
    """One currency pair's daily rates, already in the data directory's terms."""

    pair: str  # e.g. "GBPUSD": dollars per pound (see data.fx)
    rows: list[dict[str, str]]  # date, rate as text; weekdays, in date order
    dropped: int = 0  # rates the source returned that could not be used


@dataclass(frozen=True)
class CashDownload:
    """One cash rate's daily values, already in the benchmarks directory's terms."""

    symbol: str
    name: str
    market: str
    currency: str
    rows: list[dict[str, str]]  # date, rate (percent a year) as text; weekdays, in order
    dropped: int = 0  # values the source returned that could not be used
    notice: str | None = None  # what the source's terms require beside its figures


PLAIN_RATE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")  # signed: rates can be 0 or below


def cash_download(
    entry: UniverseEntry,
    values: Iterable[tuple[date | None, str]],
    fetched_on: date,
    currency: str,
    what: str,
    notice: str | None = None,
) -> CashDownload:
    """A CashDownload from (day, rate text) pairs; a day of None is an unreadable row.
    A value dated on or after the fetch day (not yet final), on a weekend, repeated,
    or not plain decimal text (a sign and zero are fine) is dropped and counted. Raises SourceError
    naming ``what`` when nothing is usable."""
    rows: dict[date, dict[str, str]] = {}
    dropped = 0
    for day, value in values:
        if (
            day is None
            or not PLAIN_RATE.fullmatch(value)
            or day >= fetched_on
            or day.weekday() >= 5
            or day in rows
        ):
            dropped += 1
            continue
        rows[day] = {"date": day.isoformat(), "rate": value}
    if not rows:
        raise SourceError(f"{what}: no usable daily values")
    out = [rows[d] for d in sorted(rows)]
    return CashDownload(entry.symbol, entry.name, entry.market, currency, out, dropped, notice)


class Source(Protocol):
    name: str

    def fetch(self, entry: UniverseEntry, start: date, end: date) -> Download:
        """Daily bars dated start..end (end excluded), fundamentals and recent news.
        Raises SourceError when the symbol cannot be supplied."""
        ...

    def fetch_rates(self, pair: str, start: date, end: date) -> RateDownload:
        """Daily rates for ``pair`` dated start..end (end excluded). Raises
        SourceError when they cannot be supplied."""
        ...


class CashSource(Protocol):
    """A cash rate (a benchmark, never screened): a second class of source."""

    name: str

    def fetch_cash(self, entry: UniverseEntry, start: date, end: date) -> CashDownload:
        """Daily rates dated start..end (end excluded). Raises SourceError when they
        cannot be supplied."""
        ...


SourceFactory = Callable[[Mapping[str, str], Any], Source]


def _yahoo(environ: Mapping[str, str], calendars: Any) -> Source:
    from finaethrex.data.importer.yahoo import YahooSource

    return YahooSource(calendars)


# name -> (factory, environment variables it needs). A paid provider adds a line here,
# e.g. "eodhd": (_eodhd, ("EODHD_API_KEY",)).
SOURCES: dict[str, tuple[SourceFactory, tuple[str, ...]]] = {
    "yfinance": (_yahoo, ()),
}


def _boe(environ: Mapping[str, str], calendars: Any) -> CashSource:
    from finaethrex.data.importer.boe import BoeSource

    return BoeSource()


def _nyfed(environ: Mapping[str, str], calendars: Any) -> CashSource:
    from finaethrex.data.importer.nyfed import NyFedSource

    return NyFedSource()


# Cash-rate sources for the benchmarks, in the same pattern.
CASH_SOURCES: dict[str, tuple[SourceFactory, tuple[str, ...]]] = {
    "boe": (_boe, ()),
    "nyfed": (_nyfed, ()),
}


def make_source(
    name: str,
    environ: Mapping[str, str],
    calendars: Any,
    sources: Mapping[str, tuple[SourceFactory, tuple[str, ...]]] = SOURCES,
) -> Any:
    """The named source from ``sources`` (:data:`SOURCES` or :data:`CASH_SOURCES`);
    ``calendars`` maps each market to its trading calendar. Raises SourceError naming
    any missing key variable."""
    if name not in sources:
        raise SourceError(f"unknown provider {name!r}; available: {', '.join(sorted(sources))}")
    factory, needs = sources[name]
    missing = [v for v in needs if not environ.get(v)]
    if missing:
        raise SourceError(f"provider {name} needs {', '.join(missing)} set in the environment")
    return factory(environ, calendars)
