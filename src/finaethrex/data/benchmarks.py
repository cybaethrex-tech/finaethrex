"""The benchmark reference set: index trackers and a cash rate, never screened.

Layout, in its own directory beside the screened data (``market_data/benchmarks/``)::

    manifest.json     {"benchmarks": {"VUKG": {"name": "...", "currency": "GBP",
                                               "market": "LSE", "role": "index"}}}
    bars/VUKG.csv     date,open,high,low,close,adj_close,volume   (role "index")
    cash/SONIA.csv    date,rate   (role "cash": percent a year, one row per business day)

A cash entry may carry ``"notice"``: the text its source requires beside its figures.

Written by ``python -m finaethrex.data.importer.benchmarks`` and read here, with the same
strict checks as the screened data (:func:`finaethrex.data.files.read_bars` and
:func:`~finaethrex.data.files.read_rates`). The screened provider reads only its own
manifest, so a benchmark can never be screened, analysed or proposed.

:func:`series` gives a benchmark's **total-return** level per day in its own currency, cut
at an as_of: an index tracker's level is its adjusted close (dividends reinvested; the
adjusted open is the open scaled by that day's ``adj_close / close``). A cash rate
(SONIA for pounds, SOFR for dollars, so each trade is compared in its own currency) is a
level on each publication day, compounded from the earlier rates (:func:`_accrue`).
:func:`converted` (or :func:`in_base`, which reads the platform's own stored rates
through the data source) turns a series into pounds at the rate on or before each day.

Nothing is guessed or filled: a day without a level is a :class:`Gap` with the reason.
A cash source's required notice is stored with its series (``notice``), for the pages.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from finaethrex.data.files import (
    BARS_DIR,
    MANIFEST,
    _exact_keys,
    _read_json,
    check_currency,
    read_bars,
    read_rates,
)
from finaethrex.data.fx import FxRate, RateRow, check_pair, mark_rate
from finaethrex.data.provider import DataError
from finaethrex.markets import MarketError, check_listing
from finaethrex.risk.fx import weekdays_after
from finaethrex.risk.gate import SYMBOL_RE
from finaethrex.screener.models import Bar

if TYPE_CHECKING:
    from finaethrex.data.provider import DataProvider

BENCHMARKS_DIR = "benchmarks"
CASH_DIR = "cash"
INDEX, CASH = "index", "cash"
ENTRY_KEYS = {"name", "currency", "market", "role"}
OPTIONAL_KEYS = {"notice"}
COMMAND = "python -m finaethrex.data.importer.benchmarks --data <data directory>"
# Days in a year for a cash rate, by currency: SONIA is ACT/365, SOFR ACT/360.
DAY_BASIS = {"GBP": 365, "USD": 360}


@dataclass(frozen=True)
class Benchmark:
    symbol: str
    name: str
    currency: str
    market: str  # the trades it is compared with; for cash, the calendar it is set on
    role: str  # "index" or "cash"
    bars: tuple[Bar, ...] = ()  # an index's
    rates: tuple[RateRow, ...] = ()  # cash: percent a year
    notice: str | None = None  # the source's required notice: show it with the figures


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
    data_ends: date  # the last bar or rate on or before as_of
    levels: tuple[Level, ...]
    gaps: tuple[Gap, ...] = ()  # days in range with no level (e.g. no usable rate)
    stale: str | None = None  # set when the data ends too long before as_of
    notice: str | None = None  # the source's required notice: show it with the figures

    def at(self, day: date) -> Level | Gap:
        """The level on ``day``, or a Gap saying why there is none."""
        if day > self.as_of:
            return Gap(day, f"{day} is after the {self.symbol} series' as_of {self.as_of}")
        for item in (*self.levels, *self.gaps):
            if item.date == day:
                return item
        if self.role == INDEX:
            return Gap(day, f"no {self.symbol} bar on {day}")
        last = self.levels[-1].date if self.levels else None
        return Gap(day, f"no {self.symbol} level on {day}: levels are on its publication "
                        f"days, the last on {last}")  # fmt: skip

    def points(self, point: Callable[[date, Decimal], P] = _pair) -> tuple[P, ...]:
        """``point(date, level at the close)`` per level, oldest first: the plain,
        already-cut series the ledger engine takes. Pass L1's ``BenchmarkPoint`` to get
        exactly its type. Days without a level are left out, never filled."""
        return tuple(point(lv.date, lv.close) for lv in self.levels)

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
        return getattr(last, end_at) / getattr(first, start_at) - 1


# reading ------------------------------------------------------------------------------


def load_benchmarks(root: Path) -> dict[str, Benchmark]:
    """Read and check the benchmarks directory ``root``. Raises DataError on the first
    problem, naming the file."""
    root = Path(root)
    if not root.is_dir():
        raise DataError(f"{root}: not a directory; fetch the benchmarks with {COMMAND}")
    manifest = _exact_keys(_read_json(root / MANIFEST), {"benchmarks"}, str(root / MANIFEST))
    entries = manifest["benchmarks"]
    if not isinstance(entries, dict) or not entries:
        raise DataError(f"{root / MANIFEST}: benchmarks must be a non-empty object")
    out: dict[str, Benchmark] = {}
    for symbol in sorted(entries):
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
            if path.suffix != ".csv" or path.stem not in out or out[path.stem].role != role:
                raise DataError(f"{path}: not an {role} benchmark in the manifest")
    return out


def _read_cash(path: Path) -> tuple[RateRow, ...]:
    if not path.is_file():
        raise DataError(f"{path}: file not found")
    return read_rates(path)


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


def series(benchmark: Benchmark, as_of: date, *, max_age: int) -> Series:
    """``benchmark``'s total-return levels in its own currency, from nothing dated after
    ``as_of``. ``stale`` is set when its data ends more than ``max_age`` weekdays before
    as_of; a cash level more than ``max_age`` weekdays after its last rate is a Gap.
    Raises DataError when there is no data on or before as_of."""
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise DataError("as_of must be a date")
    b = benchmark
    if b.role == INDEX:
        bars = [bar for bar in b.bars if bar.date <= as_of]
        last = bars[-1].date if bars else None
        levels = tuple(
            Level(bar.date, bar.open * bar.adj_close / bar.close, bar.adj_close) for bar in bars
        )
    else:
        rates = [r for r in b.rates if r.date <= as_of]
        last = rates[-1].date if rates else None
        levels = _accrue(rates, DAY_BASIS[b.currency], max_age)
    if last is None:
        raise DataError(f"no {b.symbol} data on or before {as_of}")
    age = weekdays_after(last, as_of)
    stale = (
        f"{b.symbol} data ends on {last}, {age} weekdays before {as_of} (more than {max_age})"
        if age > max_age
        else None
    )
    return Series(b.symbol, b.role, b.market, b.currency, as_of, last, levels, (), stale, b.notice)


def _accrue(rates: Sequence[RateRow], basis: int, max_age: int) -> tuple[Level, ...]:
    """A level on each publication day: 1 on the first, then each next level is the one
    before grown by its rate for the calendar days between (simple, ACT/``basis``: a
    Friday rate earns three days to Monday), as SONIA and SOFR are compounded. A level
    on D never uses the rate dated D (published the next business day). Stops at a hole
    of more than ``max_age`` weekdays: nothing after it can be chained honestly."""
    if not rates:
        return ()
    level = Decimal(1)
    out = [Level(rates[0].date, level, level)]
    for prev, row in zip(rates, rates[1:], strict=False):
        if weekdays_after(prev.date, row.date) > max_age:
            break
        level *= 1 + prev.rate * (row.date - prev.date).days / (100 * basis)
        out.append(Level(row.date, level, level))
    return tuple(out)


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
            levels.append(Level(lv.date, rate.to_base(lv.open), rate.to_base(lv.close), rate))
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
