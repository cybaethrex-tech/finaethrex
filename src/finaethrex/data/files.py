"""A data source read from a directory of files.

Layout::

    manifest.json        {"symbols": {"QVRN": {"name": "Quarvenna Holdings", "currency": "GBP"}}}
    bars/QVRN.csv        date,open,high,low,close,adj_close,volume   (one row per day)
    fundamentals.json    {"QVRN": [{"published_on": "2026-03-12", "period_end": "2025-12-31",
                                    "roe": "0.15", "debt_to_equity": "0.40",
                                    "market_cap": "1250000000"}]}
                         (optional per row: "debt_assumed_zero": true, with
                          debt_to_equity "0": the filing had no debt row)
    evidence/QVRN.json   [{"id": "n1", "kind": "news", "source": "...",
                           "published_at": "2026-11-20T08:15:00+00:00", "text": "..."}]
    fx/GBPUSD.csv        date,rate   (optional; one row per weekday: see data.fx)

Every symbol in the manifest needs a bars file and an evidence file (which may hold an
empty list); fundamentals are optional per symbol. A file for a symbol the manifest
does not list is an error.

Strict, and all or nothing: the first problem anywhere raises :class:`DataError` naming
the file (and row), and the provider returns nothing. Refused:

* currency GBX (pence, in any case): prices must be in pounds;
* a JSON number where a Decimal is required: money and ratios are written as strings
  ("0.15") so they stay exact; a float would not;
* a price or volume in a CSV that is not plain decimal text (no exponent, NaN or
  infinity), a non-positive price, a bar whose high and low do not contain its open and
  close, a non-integer volume;
* bars or fundamentals out of date order, or two on the same date;
* unknown or missing keys, naive timestamps, duplicate evidence ids;
* in ``fx/<pair>.csv``: a rate that is not positive plain decimal text, a rate dated on a
  weekend, rates out of date order or repeated. These fail that pair only: asking for it
  raises :class:`DataError` naming the file, and the prices and other pairs still load.
  A file in ``fx/`` not named ``<pair>.csv`` for a valid pair is ignored.

The as_of cut happens in one place, :meth:`FileDataProvider._cut`, and every public
method reads through it, exchange rates included. Rows dated after ``as_of`` are dropped
there, not rejected, so an earlier as_of can be re-run on the same directory. Evidence is
cut by UTC day, as the analyst checks it: anything published before midnight UTC at the
end of ``as_of``.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.analyst.models import EvidenceItem, EvidenceKind, FundamentalsSnapshot
from finaethrex.data.fx import RateRow, check_pair
from finaethrex.data.provider import DataError, UnknownSymbol
from finaethrex.markets import MarketError, check_listing
from finaethrex.risk.gate import SYMBOL_RE
from finaethrex.screener.models import Bar, Fundamentals, Instrument

MANIFEST = "manifest.json"
FUNDAMENTALS = "fundamentals.json"
BARS_DIR = "bars"
EVIDENCE_DIR = "evidence"
FX_DIR = "fx"
RATES_HEADER = ["date", "rate"]
BARS_HEADER = ["date", "open", "high", "low", "close", "adj_close", "volume"]
FUNDAMENTAL_KEYS = {"published_on", "period_end", "roe", "debt_to_equity", "market_cap"}
OPTIONAL_FUNDAMENTAL_KEYS = {"debt_assumed_zero"}
EVIDENCE_KEYS = {"id", "kind", "source", "published_at", "text"}

PLAIN_DECIMAL = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
PLAIN_INT = re.compile(r"0|[1-9][0-9]*")
CURRENCY = re.compile(r"[A-Z]{3}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class _Fundamentals:
    published_on: date
    period_end: date
    roe: Decimal | None
    debt_to_equity: Decimal | None
    market_cap: Decimal | None
    debt_assumed_zero: bool


@dataclass(frozen=True)
class _Cut:
    symbols: dict[str, SymbolData]
    rates: dict[str, tuple[RateRow, ...]]


@dataclass(frozen=True)
class SymbolData:
    symbol: str
    name: str
    currency: str
    market: str
    bars: tuple[Bar, ...]
    fundamentals: tuple[_Fundamentals, ...]
    evidence: tuple[EvidenceItem, ...]


# parsing helpers ----------------------------------------------------------------------


def _no_float(text: str) -> Any:
    raise DataError(
        f"the JSON number {text} must be written as a string, so it stays an exact Decimal"
    )


def _no_constant(text: str) -> Any:
    raise DataError(f"{text} is not allowed in the data")


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise DataError(f"{path}: file not found") from exc
    try:
        return json.loads(text, parse_float=_no_float, parse_constant=_no_constant)
    except DataError as exc:
        raise DataError(f"{path}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise DataError(f"{path}: not valid JSON: {exc}") from None


def _exact_keys(value: Any, keys: set[str], where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise DataError(f"{where} must be an object")
    missing, unknown = keys - value.keys(), value.keys() - keys
    if missing:
        raise DataError(f"{where} is missing {', '.join(sorted(missing))}")
    if unknown:
        raise DataError(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
    return value


def _date(value: Any, where: str) -> date:
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise DataError(f"{where} must be a YYYY-MM-DD date, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise DataError(f"{where} is not a real date: {value!r}") from None


def _decimal_text(value: Any, where: str, *, negative: bool = False) -> Decimal:
    """A Decimal from plain decimal text. Rejects floats, exponents, NaN and infinity."""
    if isinstance(value, bool) or not isinstance(value, str):
        raise DataError(
            f'{where} must be a decimal written as a string (e.g. "0.15"), '
            f"got {type(value).__name__} {value!r}"
        )
    if not PLAIN_DECIMAL.fullmatch(value) or (value.startswith("-") and not negative):
        raise DataError(f"{where} must be plain decimal text, got {value!r}")
    return Decimal(value)


def _optional_decimal(value: Any, where: str, *, negative: bool) -> Decimal | None:
    return None if value is None else _decimal_text(value, where, negative=negative)


def check_currency(currency: Any, where: str) -> str:
    if not isinstance(currency, str):
        raise DataError(f"{where} must be a string")
    if currency.upper() == "GBX":
        raise DataError(f"{where} is {currency!r} (pence): prices must be in pounds (GBP)")
    if not CURRENCY.fullmatch(currency):
        raise DataError(f"{where} must be a 3-letter currency code, got {currency!r}")
    return currency


def _check_order(dates: list[date], where: str) -> None:
    for i in range(1, len(dates)):
        if dates[i] == dates[i - 1]:
            raise DataError(f"{where}: {dates[i]} appears more than once")
        if dates[i] < dates[i - 1]:
            raise DataError(f"{where}: {dates[i]} comes after {dates[i - 1]}: not in date order")


# the files ----------------------------------------------------------------------------


def read_bars(path: Path) -> tuple[Bar, ...]:
    try:
        handle = path.open(newline="", encoding="utf-8")
    except FileNotFoundError as exc:
        raise DataError(f"{path}: file not found") from exc
    with handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header != BARS_HEADER:
            raise DataError(f"{path}: the header must be {','.join(BARS_HEADER)}, got {header}")
        bars = []
        for line, row in enumerate(reader, start=2):
            where = f"{path} line {line}"
            if len(row) != len(BARS_HEADER):
                raise DataError(f"{where}: expected {len(BARS_HEADER)} fields, got {len(row)}")
            day = _date(row[0], f"{where} date")
            o, h, low, c = (_decimal_text(row[i], f"{where} {BARS_HEADER[i]}") for i in range(1, 5))
            if min(o, h, low, c) <= 0:
                raise DataError(f"{where}: prices must be positive")
            if not (low <= min(o, c) and h >= max(o, c)):
                raise DataError(f"{where}: high and low must contain open and close")
            adj = _decimal_text(row[5], f"{where} adj_close")
            if adj <= 0:
                raise DataError(f"{where} adj_close must be positive")
            if not PLAIN_INT.fullmatch(row[6]):
                raise DataError(f"{where} volume must be a whole number, got {row[6]!r}")
            bars.append(Bar(day, o, h, low, c, adj, int(row[6])))
    if not bars:
        raise DataError(f"{path}: no bars")
    _check_order([b.date for b in bars], str(path))
    return tuple(bars)


def read_rates(path: Path) -> tuple[RateRow, ...]:
    """One pair's daily rates. Weekdays only, in date order, each a positive decimal."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header != RATES_HEADER:
            raise DataError(f"{path}: the header must be {','.join(RATES_HEADER)}, got {header}")
        rows = []
        for line, row in enumerate(reader, start=2):
            where = f"{path} line {line}"
            if len(row) != len(RATES_HEADER):
                raise DataError(f"{where}: expected {len(RATES_HEADER)} fields, got {len(row)}")
            day = _date(row[0], f"{where} date")
            if day.weekday() >= 5:
                raise DataError(f"{where}: {day} is a {day:%A}; rates are dated on weekdays")
            rate = _decimal_text(row[1], f"{where} rate")
            if rate <= 0:
                raise DataError(f"{where} rate must be positive")
            rows.append(RateRow(day, rate))
    if not rows:
        raise DataError(f"{path}: no rates")
    _check_order([r.date for r in rows], str(path))
    return tuple(rows)


def load_rates(root: Path) -> tuple[dict[str, tuple[RateRow, ...]], dict[str, str]]:
    """(rates, errors), each by pair, from every ``fx/<pair>.csv`` under ``root``. A
    file that cannot be read is an error for its pair only; a file not named for a
    valid pair is not a rate file and is ignored. Both empty without an ``fx`` folder."""
    folder = root / FX_DIR
    rates: dict[str, tuple[RateRow, ...]] = {}
    errors: dict[str, str] = {}
    if not folder.is_dir():
        return rates, errors
    for path in sorted(folder.iterdir()):
        if path.suffix != ".csv" or not path.is_file():
            continue
        try:
            check_pair(path.stem, str(path))
        except DataError:
            continue
        try:
            rates[path.stem] = read_rates(path)
        except (DataError, OSError, UnicodeDecodeError) as exc:
            errors[path.stem] = str(exc) if isinstance(exc, DataError) else f"{path}: {exc}"
    return rates, errors


def read_fundamentals(value: Any, where: str) -> tuple[_Fundamentals, ...]:
    if not isinstance(value, list):
        raise DataError(f"{where} must be a list")
    out = []
    for i, item in enumerate(value):
        w = f"{where}[{i}]"
        given = item.keys() & OPTIONAL_FUNDAMENTAL_KEYS if isinstance(item, dict) else set()
        item = _exact_keys(item, FUNDAMENTAL_KEYS | given, w)
        published = _date(item["published_on"], f"{w}.published_on")
        period_end = _date(item["period_end"], f"{w}.period_end")
        if period_end > published:
            raise DataError(f"{w}: period_end {period_end} is after published_on {published}")
        de = _optional_decimal(item["debt_to_equity"], f"{w}.debt_to_equity", negative=True)
        assumed = item.get("debt_assumed_zero", False)
        if not isinstance(assumed, bool):
            raise DataError(f"{w}.debt_assumed_zero must be true or false")
        if assumed and de != 0:
            raise DataError(f"{w}.debt_assumed_zero needs debt_to_equity 0, not {de}")
        out.append(
            _Fundamentals(
                published,
                period_end,
                _optional_decimal(item["roe"], f"{w}.roe", negative=True),
                de,
                _optional_decimal(item["market_cap"], f"{w}.market_cap", negative=False),
                assumed,
            )
        )
    _check_order([f.published_on for f in out], f"{where} published_on")
    return tuple(out)


def read_evidence(path: Path) -> tuple[EvidenceItem, ...]:
    data = _read_json(path)
    if not isinstance(data, list):
        raise DataError(f"{path} must hold a list of evidence items")
    seen: set[str] = set()
    out = []
    for i, item in enumerate(data):
        w = f"{path}[{i}]"
        item = _exact_keys(item, EVIDENCE_KEYS, w)
        for key in ("id", "source", "text"):
            if not isinstance(item[key], str) or not item[key].strip():
                raise DataError(f"{w}.{key} must be a non-empty string")
        if item["id"] in seen:
            raise DataError(f"{w}: evidence id {item['id']!r} appears more than once")
        seen.add(item["id"])
        try:
            kind = EvidenceKind(item["kind"])
        except ValueError:
            raise DataError(f"{w}.kind must be news, filing or earnings") from None
        try:
            published = datetime.fromisoformat(item["published_at"])
        except (TypeError, ValueError):
            raise DataError(f"{w}.published_at must be an ISO timestamp") from None
        if published.utcoffset() is None:
            raise DataError(f"{w}.published_at must include a UTC offset")
        out.append(EvidenceItem(item["id"], kind, item["source"], published, item["text"]))
    return tuple(sorted(out, key=lambda e: (e.published_at, e.id)))


def load_directory(root: Path) -> dict[str, SymbolData]:
    """Read and check every file under ``root``. Raises DataError on the first problem."""
    if not root.is_dir():
        raise DataError(f"{root}: not a directory")
    manifest = _exact_keys(_read_json(root / MANIFEST), {"symbols"}, str(root / MANIFEST))
    entries = manifest["symbols"]
    if not isinstance(entries, dict) or not entries:
        raise DataError(f"{root / MANIFEST}: symbols must be a non-empty object")
    funds_path = root / FUNDAMENTALS
    funds = _read_json(funds_path) if funds_path.exists() else {}
    if not isinstance(funds, dict):
        raise DataError(f"{funds_path} must be an object of symbol to snapshots")

    for folder, suffix in ((BARS_DIR, ".csv"), (EVIDENCE_DIR, ".json")):
        for path in sorted((root / folder).glob("*")) if (root / folder).is_dir() else []:
            if path.suffix != suffix or path.stem not in entries:
                raise DataError(f"{path}: not a symbol in the manifest")
    stray = sorted(set(funds) - set(entries))
    if stray:
        raise DataError(f"{funds_path}: symbols not in the manifest: {', '.join(stray)}")

    out = {}
    for symbol in sorted(entries):
        where = f"{root / MANIFEST} {symbol}"
        if not isinstance(symbol, str) or not SYMBOL_RE.fullmatch(symbol):
            raise DataError(f"{where}: not a valid symbol")
        entry = _exact_keys(entries[symbol], {"name", "currency", "market"}, where)
        if not isinstance(entry["name"], str) or not entry["name"].strip():
            raise DataError(f"{where}.name must be a non-empty string")
        currency = check_currency(entry["currency"], f"{where}.currency")
        try:
            check_listing(symbol, entry["market"], currency, where)
        except MarketError as exc:
            raise DataError(str(exc)) from None
        out[symbol] = SymbolData(
            symbol=symbol,
            name=entry["name"],
            currency=currency,
            market=entry["market"],
            bars=read_bars(root / BARS_DIR / f"{symbol}.csv"),
            fundamentals=read_fundamentals(funds.get(symbol, []), f"{funds_path} {symbol}"),
            evidence=read_evidence(root / EVIDENCE_DIR / f"{symbol}.json"),
        )
    return out


# the provider -------------------------------------------------------------------------


def _cutoff(as_of: date) -> datetime:
    """Midnight UTC at the end of ``as_of``: evidence published before it is known."""
    return datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC) + timedelta(days=1)


class FileDataProvider:
    """A :class:`~finaethrex.data.provider.DataProvider` over a directory.

    The directory is read and checked on first use, not on construction, so a bad
    directory fails the pipeline's ``universe`` step and is recorded with the run.
    """

    def __init__(self, root: str | Path, *, max_cuts: int | None = None) -> None:
        self.root = Path(root)
        self._all: dict[str, SymbolData] | None = None
        self._rates: dict[str, tuple[RateRow, ...]] = {}
        self._rate_errors: dict[str, str] = {}
        self._cuts: dict[date, _Cut] = {}
        self._max_cuts = max_cuts  # None: keep every cut (one pipeline run asks for one)

    def _load(self) -> dict[str, SymbolData]:
        if self._all is None:
            symbols = load_directory(self.root)
            self._rates, self._rate_errors = load_rates(self.root)
            self._all = symbols
        return self._all

    def _known(self, as_of: date) -> dict[str, SymbolData]:
        return self._cut(as_of).symbols

    def _cut(self, as_of: date) -> _Cut:
        """The one as_of cut: every symbol and rate as it was knowable on ``as_of``."""
        if isinstance(as_of, datetime) or not isinstance(as_of, date):
            raise DataError("as_of must be a date")
        if as_of not in self._cuts:
            if self._max_cuts is not None and len(self._cuts) >= self._max_cuts:
                del self._cuts[next(iter(self._cuts))]  # drop the oldest
            cutoff = _cutoff(as_of)
            symbols = {
                symbol: SymbolData(
                    symbol=s.symbol,
                    name=s.name,
                    currency=s.currency,
                    market=s.market,
                    bars=tuple(b for b in s.bars if b.date <= as_of),
                    fundamentals=tuple(f for f in s.fundamentals if f.published_on <= as_of),
                    evidence=tuple(e for e in s.evidence if e.published_at < cutoff),
                )
                for symbol, s in self._load().items()
            }
            rates = {
                pair: tuple(r for r in rows if r.date <= as_of)
                for pair, rows in self._rates.items()
            }
            self._cuts[as_of] = _Cut(symbols, rates)
        return self._cuts[as_of]

    def _symbol(self, symbol: str, as_of: date) -> SymbolData:
        known = self._known(as_of)
        if symbol not in known:
            raise UnknownSymbol(f"{symbol} is not in {self.root / MANIFEST}")
        return known[symbol]

    def symbols(self) -> tuple[str, ...]:
        return tuple(self._load())

    def name(self, symbol: str) -> str:
        data = self._load()
        if symbol not in data:
            raise UnknownSymbol(f"{symbol} is not in {self.root / MANIFEST}")
        return data[symbol].name

    def universe(
        self, as_of: date, *, market_dates: Mapping[str, date] | None = None
    ) -> tuple[Instrument, ...]:
        dates = dict(market_dates or {})
        for market, day in dates.items():
            if isinstance(day, datetime) or not isinstance(day, date) or day > as_of:
                raise DataError(
                    f"the {market} date {day!r} must be a date, not after the run's as_of {as_of}"
                )
        out = []
        for s in self._known(as_of).values():
            day = dates.get(s.market, as_of)
            out.append(
                Instrument(
                    symbol=s.symbol,
                    currency=s.currency,
                    market=s.market,
                    bars=tuple(b for b in s.bars if b.date <= day),
                    fundamentals=tuple(
                        Fundamentals(
                            f.published_on,
                            f.roe,
                            f.debt_to_equity,
                            f.market_cap,
                            f.debt_assumed_zero,
                        )
                        for f in s.fundamentals
                        if f.published_on <= day
                    ),
                )
            )
        return tuple(out)

    def bars(self, symbols: Iterable[str], as_of: date) -> dict[str, tuple[Bar, ...]]:
        return {symbol: self._symbol(symbol, as_of).bars for symbol in symbols}

    def fundamentals(self, symbol: str, as_of: date) -> tuple[FundamentalsSnapshot, ...]:
        return tuple(
            FundamentalsSnapshot(
                published_on=f.published_on,
                period_end=f.period_end,
                values={
                    "roe": f.roe,
                    "debt_to_equity": f.debt_to_equity,
                    "market_cap": f.market_cap,
                },
                debt_assumed_zero=f.debt_assumed_zero,
            )
            for f in self._symbol(symbol, as_of).fundamentals
        )

    def evidence(self, symbol: str, as_of: date) -> tuple[EvidenceItem, ...]:
        return self._symbol(symbol, as_of).evidence

    def fx_rates(self, pair: str, as_of: date) -> tuple[RateRow, ...]:
        check_pair(pair, "the pair asked for")
        cut = self._cut(as_of)
        if pair in self._rate_errors:
            raise DataError(self._rate_errors[pair])
        return cut.rates.get(pair, ())

    def currency(self, symbol: str) -> str:
        data = self._load()
        if symbol not in data:
            raise UnknownSymbol(f"{symbol} is not in {self.root / MANIFEST}")
        return data[symbol].currency

    def market(self, symbol: str) -> str:
        data = self._load()
        if symbol not in data:
            raise UnknownSymbol(f"{symbol} is not in {self.root / MANIFEST}")
        return data[symbol].market
