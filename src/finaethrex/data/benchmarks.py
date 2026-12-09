"""The benchmark reference set: index trackers and a cash rate, never screened.

Layout, in its own directory beside the screened data (``market_data/benchmarks/``)::

    manifest.json     {"benchmarks": {"VUKG": {"name": "...", "currency": "GBP",
                                               "market": "LSE", "role": "index"}}}
    bars/VUKG.csv     date,open,high,low,close,adj_close,volume   (role "index")
    cash/SONIA.csv    date,rate   (role "cash": percent a year, signed; one per business day)

A cash entry may carry ``"notice"``: the text its source requires beside its figures.

Written by ``python -m finaethrex.data.importer.benchmarks`` and read here, with the same
strict checks as the screened data (:func:`finaethrex.data.files.read_bars` and
:func:`~finaethrex.data.files.read_rates`). The screened provider reads only its own
manifest, so a benchmark can never be screened, analysed or proposed.

:func:`series` gives a benchmark's **total-return** level per day in its own currency, cut
at an as_of. An index tracker's level is its adjusted close (dividends reinvested; the
adjusted open is the open scaled by that day's ``adj_close / close``). A cash rate
(SONIA for pounds, SOFR for dollars, so each trade is compared in its own currency) has
a level on every session of its market's calendar, compounded only from rates dated
before that session (:func:`_accrue`).

**Levels are only comparable within one fetch.** Yahoo's adjusted closes are rescaled
back through history whenever a new dividend is paid, so the same day's adjusted close
differs between two downloads; only a ratio of two levels read from the same directory
is meaningful. Callers (the ledger's build, L3) must recompute from the current files
and never store absolute levels to compare with a later fetch. Cash levels restart at 1
after a break in the rates (:attr:`Level.chain`), so they are no better.

:func:`converted` (or :func:`in_base`, which reads the platform's own stored rates
through the data source) turns a series into pounds at the rate on or before each day.
Nothing is guessed or filled: a day without a level is a :class:`Gap` with the reason.

A cash source's required notice is stored with its series (``notice``). It may name the
publisher as ``{publisher}``: :func:`notice_text` fills that in from the environment
(:data:`PUBLISHER_ENV`, the legal name of whoever operates the site) and refuses with
:class:`PublisherNotConfigured` when it is not set, so no page can show the figures
without a complete notice.
"""

from __future__ import annotations

import os
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from finaethrex.data.files import (
    BARS_DIR,
    MANIFEST,
    RATES_HEADER,
    _check_order,
    _date,
    _decimal_text,
    _exact_keys,
    _read_json,
    check_currency,
    read_bars,
)
from finaethrex.data.fx import FxRate, RateRow, check_pair, mark_rate
from finaethrex.data.provider import DataError
from finaethrex.markets import MarketError, check_listing
from finaethrex.risk.fx import weekdays_after
from finaethrex.risk.gate import SYMBOL_RE
from finaethrex.screener.models import Bar

if TYPE_CHECKING:
    from finaethrex.data.provider import DataProvider
    from finaethrex.screener.calendar import TradingCalendar

BENCHMARKS_DIR = "benchmarks"
CASH_DIR = "cash"
INDEX, CASH = "index", "cash"
ENTRY_KEYS = {"name", "currency", "market", "role"}
OPTIONAL_KEYS = {"notice"}
COMMAND = "python -m finaethrex.data.importer.benchmarks --data <data directory>"
# Days in a year for a cash rate, by currency: SONIA is ACT/365, SOFR ACT/360.
DAY_BASIS = {"GBP": 365, "USD": 360}
# Cash rates whose source's terms make the notice name the site's publisher (SOFR: the
# New York Fed). No level of these is given out without a configured publisher.
NEEDS_PUBLISHER = {"USD"}
# The benchmarks whose source's terms clearly allow showing them on a public website, as
# (role, market) for an index tracker and (role, currency) for a cash rate. Read on
# 9 December 2026:
# - SOFR (USD cash): the New York Fed's Terms of Use license use, copying and distribution
#   "for your personal or business purposes", with their notice naming the publisher.
# - not SONIA: the Bank of England's database is under the Open Government Licence, but
#   its SONIA page lists "the redistribution of SONIA data to clients" as needing a direct
#   licence; whether a public page is that is not settled, so it is not shown.
# - not the index trackers: they come from Yahoo through yfinance, and Yahoo's terms bar
#   automated collection and say "You must not redistribute information displayed on or
#   provided by Yahoo Finance."
# Everything else is shown only on a dashboard started with --private-benchmarks.
PUBLIC_DISPLAY = frozenset({(CASH, "USD")})
# A cash rate older than this many weekdays on a session ends its chain: a hole in the
# published rates, not a weekend or a bank holiday. Separate from FX staleness.
MAX_RATE_GAP_WEEKDAYS = 4
PUBLISHER_ENV = "FINAETHREX_PUBLISHER"


class PublisherNotConfigured(DataError):
    """A notice names the site's publisher, and none is configured."""


@dataclass(frozen=True)
class Benchmark:
    symbol: str
    name: str
    currency: str
    market: str  # the trades it is compared with; for cash, the calendar it is set on
    role: str  # "index" or "cash"
    bars: tuple[Bar, ...] = ()  # an index's
    rates: tuple[RateRow, ...] = ()  # cash: percent a year
    # The source's required notice as stored, perhaps naming ``{publisher}``: never show
    # it as is, call notice_text().
    notice: str | None = None


P = TypeVar("P")


def _pair(day: date, level: Decimal) -> Any:
    return (day, level)


@dataclass(frozen=True)
class Level:
    """A total-return level on one day. ``rate`` is the exchange rate it was converted
    at (None in the benchmark's own currency). Cash has one level a day: open = close."""

    date: date
    open: Decimal
    close: Decimal
    rate: FxRate | None = None
    chain: int = 0  # cash: levels restart at 1 after a break; never compare across chains


@dataclass(frozen=True)
class Gap:
    """No level on ``date``, and why."""

    date: date
    reason: str


@dataclass(frozen=True)
class Series:
    symbol: str
    role: str
    market: str
    currency: str  # of the levels
    as_of: date
    data_ends: date  # the date of the last level
    levels: tuple[Level, ...]
    gaps: tuple[Gap, ...] = ()  # days in range with no level (e.g. no usable rate)
    stale: str | None = None  # set when the last level is too long before as_of
    # The source's required notice as stored, perhaps naming ``{publisher}``: never show
    # it as is, call notice_text().
    notice: str | None = None

    def at(self, day: date) -> Level | Gap:
        """The level on ``day``, or a Gap saying why there is none."""
        if day > self.as_of:
            return Gap(day, f"{day} is after the {self.symbol} series' as_of {self.as_of}")
        for item in (*self.levels, *self.gaps):
            if item.date == day:
                return item
        if self.role == INDEX:
            return Gap(day, f"no {self.symbol} bar on {day}")
        return Gap(day, f"no {self.symbol} level on {day}: not a session, or no rate")

    def points(
        self, point: Callable[[date, Decimal], P] = _pair, *, around: date | None = None
    ) -> tuple[P, ...]:
        """``point(date, level at the close)`` per level, oldest first: the plain,
        already-cut series the ledger engine takes. Pass L1's ``BenchmarkPoint`` to get
        exactly its type. Days without a level are left out, never filled. ``around``:
        only the chain holding that day's level, and nothing when that day has none (the
        ledger needs a level on the day a window starts), so a window that starts there
        never spans a break in the rates."""
        levels = self.levels
        if around is not None:
            at = self.at(around)
            levels = (
                () if isinstance(at, Gap) else tuple(lv for lv in levels if lv.chain == at.chain)
            )
        return tuple(point(lv.date, lv.close) for lv in levels)

    def change(
        self,
        start: date,
        end: date,
        *,
        start_at: Literal["open", "close"] = "open",
        end_at: Literal["open", "close"] = "close",
    ) -> Decimal | Gap:
        """The total return from ``start``'s open (or close) to ``end``'s close (or
        open), as a fraction; a Gap when either day has no level."""
        if end < start:
            return Gap(end, f"{end} is before {start}")
        first, last = self.at(start), self.at(end)
        if isinstance(first, Gap):
            return first
        if isinstance(last, Gap):
            return last
        if first.chain != last.chain:
            return Gap(end, f"{start} to {end} spans a break in the {self.symbol} rates")
        return getattr(last, end_at) / getattr(first, start_at) - 1


def notice_text(item: Series | Benchmark, environ: Mapping[str, str]) -> str | None:
    """The notice to show beside ``item``'s figures, with ``{publisher}`` filled in from
    :data:`PUBLISHER_ENV`; None when its source needs none. Raises
    :class:`PublisherNotConfigured` when the notice names the publisher and none is set:
    the figures must not be shown without their complete notice."""
    if item.notice is None or "{publisher}" not in item.notice:
        if item.role == CASH and item.currency in NEEDS_PUBLISHER:
            raise DataError(f"{item.symbol}: the stored notice must name {{publisher}}")
        return item.notice
    publisher = (environ.get(PUBLISHER_ENV) or "").strip()
    if not publisher:
        raise PublisherNotConfigured(
            f"publisher not configured: set {PUBLISHER_ENV} to the legal name of the person "
            f"or company operating the site before showing {item.symbol}"
        )
    return item.notice.replace("{publisher}", publisher)


# reading ------------------------------------------------------------------------------


def shown_publicly(entry: object) -> bool:
    """Whether a manifest entry is in :data:`PUBLIC_DISPLAY`, from its raw fields."""
    if not isinstance(entry, dict):
        return False
    key = entry.get("market") if entry.get("role") == INDEX else entry.get("currency")
    return (entry.get("role"), key) in PUBLIC_DISPLAY


def load_benchmarks(root: Path, *, public_only: bool = False) -> dict[str, Benchmark]:
    """Read and check the benchmarks directory ``root``. Raises DataError on the first
    problem, naming the file. With ``public_only`` (the public demo), an entry not in
    :data:`PUBLIC_DISPLAY` is skipped before anything of it is checked or read, so a
    fault in one cannot hide a shown benchmark or put its path on a page."""
    root = Path(root)
    if not root.is_dir():
        raise DataError(f"{root}: not a directory; fetch the benchmarks with {COMMAND}")
    manifest = _exact_keys(_read_json(root / MANIFEST), {"benchmarks"}, str(root / MANIFEST))
    entries = manifest["benchmarks"]
    if not isinstance(entries, dict) or not entries:
        raise DataError(f"{root / MANIFEST}: benchmarks must be a non-empty object")
    out: dict[str, Benchmark] = {}
    skipped: set[str] = set()  # listed but not public: their files are not looked at
    for symbol in sorted(entries):
        if public_only and not shown_publicly(entries[symbol]):
            skipped.add(symbol)
            continue
        where = f"{root / MANIFEST} {symbol}"
        if not SYMBOL_RE.fullmatch(symbol):
            raise DataError(f"{where}: not a valid symbol")
        given = (
            entries[symbol].keys() & OPTIONAL_KEYS if isinstance(entries[symbol], dict) else set()
        )
        entry = _exact_keys(entries[symbol], ENTRY_KEYS | given, where)
        notice = entry.get("notice")
        if notice is not None and (not isinstance(notice, str) or not notice.strip()):
            raise DataError(f"{where}.notice must be a non-empty string")
        if not isinstance(entry["name"], str) or not entry["name"].strip():
            raise DataError(f"{where}.name must be a non-empty string")
        currency = check_currency(entry["currency"], f"{where}.currency")
        if entry["role"] == CASH and currency in NEEDS_PUBLISHER:
            if not notice or "{publisher}" not in notice:
                raise DataError(
                    f"{where}: the stored notice of a {currency} cash rate must name "
                    f"{{publisher}}; fetch it again with {COMMAND}"
                )
        try:
            check_listing(symbol, entry["market"], currency, where)
        except MarketError as exc:
            raise DataError(str(exc)) from None
        role = entry["role"]
        if role == INDEX:
            if any(b.role == INDEX and b.market == entry["market"] for b in out.values()):
                raise DataError(f"{where}: more than one index benchmark for {entry['market']}")
            bars, rates = read_bars(root / BARS_DIR / f"{symbol}.csv"), ()
        elif role == CASH:
            if currency not in DAY_BASIS:
                raise DataError(f"{where}: no day count known for {currency} cash")
            if any(b.role == CASH and b.currency == currency for b in out.values()):
                raise DataError(f"{where}: more than one {currency} cash benchmark")
            bars, rates = (), _read_cash(root / CASH_DIR / f"{symbol}.csv")
        else:
            raise DataError(f"{where}.role must be {INDEX} or {CASH}, got {role!r}")
        out[symbol] = Benchmark(
            symbol, entry["name"], currency, entry["market"], role, bars, rates, notice
        )
    for folder, role in ((BARS_DIR, INDEX), (CASH_DIR, CASH)):
        for path in sorted((root / folder).glob("*")) if (root / folder).is_dir() else []:
            if path.suffix == ".csv" and path.stem in skipped:
                continue
            if path.suffix != ".csv" or path.stem not in out or out[path.stem].role != role:
                raise DataError(f"{path}: not an {role} benchmark in the manifest")
    return out


def _read_cash(path: Path) -> tuple[RateRow, ...]:
    """A cash rate's file: like an exchange rate's, but a rate may be zero or negative."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise DataError(f"{path}: file not found") from exc
    lines = text.splitlines()
    if not lines or lines[0].split(",") != RATES_HEADER:
        raise DataError(f"{path}: the header must be {','.join(RATES_HEADER)}")
    rows = []
    for n, line in enumerate(lines[1:], start=2):
        where = f"{path} line {n}"
        fields = line.split(",")
        if len(fields) != 2:
            raise DataError(f"{where}: expected 2 fields, got {len(fields)}")
        day = _date(fields[0], f"{where} date")
        if day.weekday() >= 5:
            raise DataError(f"{where}: {day} is a {day:%A}; rates are dated on weekdays")
        rows.append(RateRow(day, _decimal_text(fields[1], f"{where} rate", negative=True)))
    if not rows:
        raise DataError(f"{path}: no rates")
    _check_order([r.date for r in rows], str(path))
    return tuple(rows)


def index_for(benchmarks: Mapping[str, Benchmark], market: str) -> Benchmark:
    """The index tracker the trades of ``market`` are compared with."""
    for b in benchmarks.values():
        if b.role == INDEX and b.market == market:
            return b
    raise DataError(f"no index benchmark for market {market}; fetch them with {COMMAND}")


def cash_for(benchmarks: Mapping[str, Benchmark], currency: str) -> Benchmark:
    """The cash rate in ``currency``: like with like, a dollar trade against SOFR."""
    for b in benchmarks.values():
        if b.role == CASH and b.currency == currency:
            return b
    raise DataError(f"no {currency} cash benchmark; fetch them with {COMMAND}")


# total-return series ------------------------------------------------------------------


def series(
    benchmark: Benchmark,
    as_of: date,
    calendar: TradingCalendar | None,
    *,
    max_age: int,
    max_gap: int = MAX_RATE_GAP_WEEKDAYS,
    environ: Mapping[str, str] = os.environ,
) -> Series:
    """``benchmark``'s total-return levels in its own currency, from nothing dated after
    ``as_of``. ``calendar`` is the market's trading calendar, required for cash (a level
    on each session). ``stale`` is set when the last level is more than ``max_age``
    weekdays before as_of. Raises DataError when there is no level on or before as_of.

    A cash rate whose notice names the publisher (SOFR) needs it in ``environ``
    (:data:`PUBLISHER_ENV`, the process environment by default): without it this raises
    :class:`PublisherNotConfigured`, so no level of it reaches a page without its
    complete notice. The notice stays as stored: show it through :func:`notice_text`."""
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise DataError("as_of must be a date")
    b = benchmark
    notice_text(b, environ)  # raises PublisherNotConfigured when it names one and none is set
    if b.role == INDEX:
        levels = tuple(
            Level(bar.date, bar.open * bar.adj_close / bar.close, bar.adj_close)
            for bar in b.bars
            if bar.date <= as_of
        )
        gaps: tuple[Gap, ...] = ()
    elif calendar is None:
        raise DataError(f"{b.symbol}: a cash series needs its market's trading calendar")
    else:
        rates = [r for r in b.rates if r.date <= as_of]
        levels, gaps = _accrue(b.symbol, rates, as_of, calendar, DAY_BASIS[b.currency], max_gap)
    if not levels:
        some_rate = b.role == CASH and any(r.date <= as_of for r in b.rates)
        raise DataError(
            f"no {b.symbol} data on or before {as_of}"
            + (": no session after a fresh rate" if some_rate else "")
        )
    last = levels[-1].date
    age = weekdays_after(last, as_of)
    stale = (
        f"{b.symbol} data ends on {last}, {age} weekdays before {as_of} (more than {max_age})"
        if age > max_age
        else None
    )
    return Series(
        b.symbol, b.role, b.market, b.currency, as_of, last, levels, gaps, stale, b.notice
    )


def _accrue(
    symbol: str,
    rates: Sequence[RateRow],
    as_of: date,
    calendar: TradingCalendar,
    basis: int,
    max_gap: int,
) -> tuple[tuple[Level, ...], tuple[Gap, ...]]:
    """A level on sessions after the first rate, up to as_of. Everything about a session
    D, whether it has a level and what it is, comes from rates dated strictly BEFORE D:
    a rate dated D is published the next business day.

    D's last earlier rate more than ``max_gap`` weekdays old: D is a Gap and any chain
    ends. Otherwise, with no chain running, a new chain starts at 1 on D; with one
    running, D's level is the previous session's grown by each rate in force between
    them over its own calendar days (simple, ACT/``basis``), as SONIA and SOFR compound:
    a SOFR rate published on Good Friday earns its own three days to Monday."""
    levels: list[Level] = []
    gaps: list[Gap] = []
    dates = [r.date for r in rates]
    chain, level, prev = -1, Decimal(1), None
    day = dates[0] if dates else as_of + timedelta(days=1)
    while day <= as_of:
        if calendar.is_trading_day(day):
            k = bisect_left(dates, day) - 1  # the last rate dated before the session
            before = rates[k] if k >= 0 else None
            if before is None:
                gaps.append(Gap(day, f"no {symbol} rate dated before {day}"))
            elif weekdays_after(before.date, day) > max_gap:
                prev = None  # the chain ends, and nothing fresh can start a new one
                gaps.append(Gap(day, f"no {symbol} rate in the {max_gap} weekdays before "
                                     f"{day}: the last is of {before.date}"))  # fmt: skip
            elif prev is None:
                chain, level, prev = chain + 1, Decimal(1), day
                levels.append(Level(day, level, level, None, chain))
            else:
                level *= _growth(rates, dates, prev, day, basis)
                levels.append(Level(day, level, level, None, chain))
                prev = day
        day += timedelta(days=1)
    return tuple(levels), tuple(gaps)


def _growth(
    rates: Sequence[RateRow], dates: list[date], start: date, end: date, basis: int
) -> Decimal:
    """Growth from session ``start`` to session ``end``: the rate in force at ``start``
    (the last dated on or before it), then each rate dated before ``end``, each over its
    own calendar days."""
    i = bisect_right(dates, start) - 1
    growth, since = Decimal(1), start
    while i + 1 < len(rates) and dates[i + 1] < end:
        growth *= 1 + rates[i].rate * (dates[i + 1] - since).days / (100 * basis)
        i, since = i + 1, dates[i + 1]
    return growth * (1 + rates[i].rate * (end - since).days / (100 * basis))


def converted(s: Series, base: str, rates: Sequence[RateRow], *, max_age: int) -> Series:
    """``s`` in ``base`` (pounds), each day's level divided by the ``base + currency``
    rate on or before that day (the rows given, none after ``s.as_of``). A day whose
    rate is missing or more than ``max_age`` weekdays old is a Gap. ``s`` itself when it
    is already in ``base``."""
    if s.currency == base:
        return s
    pair = base + s.currency
    check_pair(pair, "the conversion asked for")
    known = [r for r in rates if r.date <= s.as_of]
    levels, gaps = [], list(s.gaps)
    for lv in s.levels:
        rate = mark_rate(known, pair, lv.date, max_age=max_age)
        if rate is None:
            gaps.append(Gap(lv.date, f"no {pair} rate on or before {lv.date}"))
        elif rate.stale:
            gaps.append(Gap(lv.date, f"the {pair} rate of {rate.date} is {rate.age} weekdays "
                                     f"old on {lv.date} (more than {max_age})"))  # fmt: skip
        else:
            levels.append(
                Level(lv.date, rate.to_base(lv.open), rate.to_base(lv.close), rate, lv.chain)
            )
    gaps.sort(key=lambda g: g.date)
    return replace(s, currency=base, levels=tuple(levels), gaps=tuple(gaps))


def in_base(s: Series, provider: DataProvider, base: str, *, max_age: int) -> Series:
    """:func:`converted` at the platform's own stored rates, read through the data
    source cut at ``s.as_of``: the same series the risk gate and holdings card read. A
    rate file that cannot be read makes every day a Gap with its reason."""
    if s.currency == base:
        return s
    try:
        rows = provider.fx_rates(base + s.currency, s.as_of)
    except DataError as exc:
        gaps = tuple(Gap(lv.date, str(exc)) for lv in s.levels)
        return replace(s, currency=base, levels=(), gaps=gaps)
    return converted(s, base, rows, max_age=max_age)
