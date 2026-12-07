"""The data quality report: what one download found wrong, written as ``quality.json``.

The importer writes it into the data directory; the dashboard shows its summary line
on Home and the whole report on /data-quality. The data source keeps sending bad data in
new forms, and this report is where it shows up. The pipeline never reads it.

Counts, for the download and for each symbol written:

* ``symbols_downloaded`` / ``symbols_skipped``: written, and left out with a reason.
* ``bars_repaired``: bars the provider changed with its own price repair. With yfinance
  this is mostly dividend adjustments: correcting one dividend in ``adj_close`` marks
  every bar before it, so the count can be most of the history while the traded prices
  are untouched.
* ``bars_dropped``: bars the importer could not use (bad prices, holidays, duplicates).
* ``splits_applied``: splits that scaled a share count for a market cap.
* ``market_caps_left_out``: market caps that had a share count and a close, but were left
  out because the split history was missing or unusable.
* ``debt_assumed_zero``: fundamentals rows where a missing debt row counted as no debt.
* ``news_skipped``: stories left out, each with its reason.

And for each exchange rate written (``rates``, by pair): the number of daily rates, the
number dropped (weekend, bad or repeated), the date of the last one, and a warning when
that is more than one weekday before the newest price bar in the pair's quote currency
(the prices it values would have no rate for their last days). A report written before
rates were added has none.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Any

from finaethrex.data.fx import weekdays_after
from finaethrex.data.provider import DataError

QUALITY = "quality.json"
REPAIRED = (
    "with any repair (mostly rebuilt dividend adjustments)"  # what bars_repaired counts, in words
)


@dataclass(frozen=True)
class QualityCounts:
    symbols_downloaded: int
    symbols_skipped: int
    bars_repaired: int
    bars_dropped: int
    splits_applied: int
    market_caps_left_out: int
    debt_assumed_zero: int
    news_skipped: int


@dataclass(frozen=True)
class SymbolQuality:
    bars_repaired: int
    bars_dropped: int
    splits_applied: int
    market_caps_left_out: int
    debt_assumed_zero: int
    news_skipped: int
    skipped_items: tuple[str, ...]

    def problems(self) -> int:
        return sum(getattr(self, f.name) for f in fields(self) if f.name != "skipped_items")


@dataclass(frozen=True)
class RateQuality:
    rows: int
    dropped: int
    last: date
    warning: str | None = None


def _rate_warning(pair: str, last: date, downloads: list[Any]) -> str | None:
    """A warning when the rate ends more than one weekday before the newest price bar in
    its quote currency; None otherwise."""
    quote = pair[3:]
    newest = max(
        (date.fromisoformat(d.bars[-1]["date"]) for d in downloads if d.currency == quote),
        default=None,
    )
    if newest is None:
        return None
    behind = weekdays_after(last, newest)
    if behind <= 1:
        return None
    return (
        f"ends {last.isoformat()}, {behind} weekdays before the newest {quote} price "
        f"({newest.isoformat()})"
    )


@dataclass(frozen=True)
class QualityReport:
    provider: str
    downloaded_on: date
    universe: int
    written: tuple[str, ...]
    skipped_symbols: Mapping[str, str]
    totals: QualityCounts
    symbols: Mapping[str, SymbolQuality]
    rates: Mapping[str, RateQuality] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "downloaded_on": self.downloaded_on.isoformat(),
            "universe": self.universe,
            "written": list(self.written),
            "skipped_symbols": dict(sorted(self.skipped_symbols.items())),
            "totals": asdict(self.totals),
            "symbols": {
                s: asdict(q) | {"skipped_items": list(q.skipped_items)}
                for s, q in sorted(self.symbols.items())
            },
            "rates": {
                pair: {
                    "rows": q.rows,
                    "dropped": q.dropped,
                    "last": q.last.isoformat(),
                    "warning": q.warning,
                }
                for pair, q in sorted(self.rates.items())
            },
        }


def build_report(
    provider: str,
    downloaded_on: date,
    universe: int,
    downloads: Iterable[Any],
    skipped_symbols: Mapping[str, str],
    rates: Iterable[Any] = (),
) -> QualityReport:
    """The report for ``downloads`` (the written symbols, as importer Downloads) and
    ``rates`` (the written pairs, as importer RateDownloads)."""
    downloads = list(downloads)
    symbols = {
        d.symbol: SymbolQuality(
            bars_repaired=d.repaired_bars,
            bars_dropped=d.dropped_bars,
            splits_applied=d.splits_applied,
            market_caps_left_out=d.market_caps_left_out,
            debt_assumed_zero=sum(1 for f in d.fundamentals if f.get("debt_assumed_zero")),
            news_skipped=len(d.skipped),
            skipped_items=tuple(d.skipped),
        )
        for d in downloads
    }

    def total(name: str) -> int:
        return sum(getattr(q, name) for q in symbols.values())

    return QualityReport(
        provider=provider,
        downloaded_on=downloaded_on,
        universe=universe,
        written=tuple(sorted(symbols)),
        skipped_symbols=dict(sorted(skipped_symbols.items())),
        totals=QualityCounts(
            symbols_downloaded=len(symbols),
            symbols_skipped=len(skipped_symbols),
            bars_repaired=total("bars_repaired"),
            bars_dropped=total("bars_dropped"),
            splits_applied=total("splits_applied"),
            market_caps_left_out=total("market_caps_left_out"),
            debt_assumed_zero=total("debt_assumed_zero"),
            news_skipped=total("news_skipped"),
        ),
        symbols=symbols,
        rates={r.pair: _rate_quality(r, downloads) for r in rates},
    )


def _rate_quality(r: Any, downloads: list[Any]) -> RateQuality:
    last = date.fromisoformat(r.rows[-1]["date"])
    return RateQuality(len(r.rows), r.dropped, last, _rate_warning(r.pair, last, downloads))


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def summary_line(r: QualityReport) -> str:
    t = r.totals
    return (
        f"{r.provider}, downloaded {r.downloaded_on.isoformat()}: "
        f"{t.symbols_downloaded} of {r.universe} symbols, {t.symbols_skipped} skipped; "
        f"{_n(t.bars_repaired, 'bar', 'bars')} {REPAIRED}, "
        f"{_n(t.splits_applied, 'split', 'splits')} applied, "
        f"{_n(t.market_caps_left_out, 'market cap', 'market caps')} left out, "
        f"{t.debt_assumed_zero} with debt assumed zero, "
        f"{_n(t.news_skipped, 'news item', 'news items')} skipped"
        + "".join(
            f"; rates: {pair} to {q.last.isoformat()}"
            + (f" (warning: {pair} {q.warning})" if q.warning else "")
            for pair, q in sorted(r.rates.items())
        )
    )


# reading -------------------------------------------------------------------------------------


def read_quality(root: Path) -> QualityReport | None:
    """The report in ``root``, None when there is none. Raises DataError naming the file
    when it cannot be read or does not have the expected shape."""
    path = Path(root) / QUALITY
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise DataError(f"{path}: {exc}") from None
    try:
        data = json.loads(text)
        return _report(data)
    except (ValueError, TypeError, KeyError) as exc:
        raise DataError(f"{path}: not a quality report ({type(exc).__name__}: {exc})") from None


def _obj(value: Any, keys: Iterable[str], where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{where} must be an object")
    missing = set(keys) - value.keys()
    if missing:
        raise KeyError(f"{where} is missing {', '.join(sorted(missing))}")
    return value


def _int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{where} must be a whole number")
    return value


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{where} must be text")
    return value


def _counts(cls, value: Any, where: str, skip: tuple[str, ...] = ()):
    names = [f.name for f in fields(cls) if f.name not in skip]
    obj = _obj(value, names, where)
    return {n: _int(obj[n], f"{where}.{n}") for n in names}


def _report(data: Any) -> QualityReport:
    top = _obj(
        data,
        ("provider", "downloaded_on", "universe", "written", "skipped_symbols", "totals",
         "symbols"),
        "the report",
    )  # fmt: skip
    written = top["written"]
    if not isinstance(written, list):
        raise TypeError("written must be a list")
    skipped = _obj(top["skipped_symbols"], (), "skipped_symbols")
    symbols = {}
    for s, q in _obj(top["symbols"], (), "symbols").items():
        items = _obj(q, ("skipped_items",), f"symbols.{s}")["skipped_items"]
        if not isinstance(items, list):
            raise TypeError(f"symbols.{s}.skipped_items must be a list")
        symbols[_str(s, "a symbol")] = SymbolQuality(
            **_counts(SymbolQuality, q, f"symbols.{s}", skip=("skipped_items",)),
            skipped_items=tuple(_str(x, f"symbols.{s}.skipped_items") for x in items),
        )
    return QualityReport(
        provider=_str(top["provider"], "provider"),
        downloaded_on=date.fromisoformat(_str(top["downloaded_on"], "downloaded_on")),
        universe=_int(top["universe"], "universe"),
        written=tuple(_str(x, "written") for x in written),
        skipped_symbols={
            _str(k, "a symbol"): _str(v, f"skipped_symbols.{k}") for k, v in skipped.items()
        },  # fmt: skip
        totals=QualityCounts(**_counts(QualityCounts, top["totals"], "totals")),
        symbols=symbols,
        rates=_rates(top.get("rates", {})),  # absent from reports written before rates
    )


def _rates(value: Any) -> dict[str, RateQuality]:
    out = {}
    for pair, q in _obj(value, (), "rates").items():
        q = _obj(q, ("rows", "dropped", "last"), f"rates.{pair}")
        out[_str(pair, "a pair")] = RateQuality(
            rows=_int(q["rows"], f"rates.{pair}.rows"),
            dropped=_int(q["dropped"], f"rates.{pair}.dropped"),
            last=date.fromisoformat(_str(q["last"], f"rates.{pair}.last")),
            warning=None if q.get("warning") is None else _str(q["warning"], f"rates.{pair}"),
        )
    return out
