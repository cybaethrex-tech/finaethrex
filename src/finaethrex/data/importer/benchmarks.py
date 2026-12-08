"""Download the benchmark reference set into ``<data>/benchmarks/``. Never screened.

    python -m finaethrex.data.importer.benchmarks --data market_data

Reads ``config/universes/benchmarks.csv`` (``symbol,name,market,role,currency`` then one
ticker column per provider): each ``index`` row is fetched like a screened share, through
:data:`~finaethrex.data.importer.sources.SOURCES` (Yahoo today, a paid provider later),
and each ``cash`` row through the :data:`~finaethrex.data.importer.sources.CASH_SOURCES`
entry it has a ticker for (the Bank of England for SONIA, the New York Fed for SOFR). A
source that delivers another currency than the row's is a failure. A cash source's
required notice is written into the manifest with its series. The set is small and each
member matters, so it is all or nothing: any failure writes nothing and the last good
set stays. The new set is checked with the reader
(:func:`finaethrex.data.benchmarks.load_benchmarks`) before it replaces the old.

The screened importer keeps ``<data>/benchmarks/`` when it replaces the data directory,
and refuses this universe file, so the two never mix.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from finaethrex.data.benchmarks import (
    BENCHMARKS_DIR,
    CASH,
    CASH_DIR,
    INDEX,
    load_benchmarks,
)
from finaethrex.data.files import BARS_DIR, BARS_HEADER, MANIFEST, RATES_HEADER, check_currency
from finaethrex.data.importer.__main__ import _check_market
from finaethrex.data.importer.checks import DEFAULT_MAX_DAILY_MOVE_PCT, check_moves
from finaethrex.data.importer.sources import (
    CASH_SOURCES,
    SOURCES,
    CashDownload,
    Download,
    SourceError,
    UniverseEntry,
    make_source,
)
from finaethrex.data.importer.writer import ImportLocked, data_lock
from finaethrex.data.provider import DataError
from finaethrex.markets import MARKETS
from finaethrex.screener import load_config as load_screener_config

ROOT = Path(__file__).resolve().parents[4]
UNIVERSE = ROOT / "config" / "universes" / "benchmarks.csv"
REFUSED = 2


@dataclass(frozen=True)
class BenchmarkRow:
    entry: UniverseEntry
    role: str  # "index" or "cash"
    currency: str  # what the source must deliver it in


def load_benchmark_universe(path: Path) -> list[BenchmarkRow]:
    """One row per benchmark: ``symbol,name,market,role,currency`` then one ticker column
    per provider; lines starting with # are comments. A cash row needs a ticker for one
    of :data:`CASH_SOURCES`. Raises ValueError."""
    with open(path, newline="") as fh:
        lines = [line for line in fh if not line.startswith("#")]
    reader = csv.DictReader(lines)
    fields = reader.fieldnames or []
    if fields[:5] != ["symbol", "name", "market", "role", "currency"]:
        raise ValueError(f"{path}: the first columns must be symbol,name,market,role,currency")
    out, seen = [], set()
    for row in reader:
        symbol, name, market, role, currency = ((row.get(k) or "").strip() for k in fields[:5])
        where = f"{path}: {symbol}"
        if role not in (INDEX, CASH):
            raise ValueError(f"{where}: role must be {INDEX} or {CASH}, not {role!r}")
        if symbol in seen:
            raise ValueError(f"{path}: {symbol} appears twice")
        _check_market(symbol, market, where)
        try:
            check_currency(currency, f"{where} currency")
        except DataError as exc:
            raise ValueError(str(exc)) from None
        seen.add(symbol)
        tickers = {k: v.strip() for k, v in row.items() if k in fields[5:] and v and v.strip()}
        if role == CASH and not tickers.keys() & CASH_SOURCES.keys():
            raise ValueError(f"{where}: no cash source ({', '.join(CASH_SOURCES)}) ticker")
        out.append(BenchmarkRow(UniverseEntry(symbol, name, market, tickers), role, currency))
    if not out:
        raise ValueError(f"{path}: no benchmarks")
    return out


def write_benchmarks(
    indexes: list[Download],
    cash: list[CashDownload],
    out: Path,
    *,
    warn: Callable[[str], None] = lambda message: None,
) -> None:
    """Build the set beside ``out``, check it with the reader, then swap it in, all under
    the data directory's import lock (ImportLocked if another import holds it). A failure
    to delete the previous set afterwards is passed to ``warn``."""
    out = Path(out).resolve()  # swap the real directory, never a symlink to it
    with data_lock(out.parent):
        fresh = Path(tempfile.mkdtemp(prefix=f".{out.name}.new-", dir=out.parent))
        old = None
        try:
            _write_set(indexes, cash, fresh)
            load_benchmarks(fresh)  # the reader's own checks, before anything is replaced
            if out.exists():
                old = Path(tempfile.mkdtemp(prefix=f".{out.name}.old-", dir=out.parent))
                old.rmdir()
                out.rename(old)
            fresh.rename(out)
        except BaseException:
            if old is not None and old.exists() and not out.exists():
                old.rename(out)
            shutil.rmtree(fresh, ignore_errors=True)
            raise
    if old is not None:
        try:
            shutil.rmtree(old)
        except OSError as exc:
            warn(f"the new benchmarks are in place, but the previous copy {old} could not "
                 f"be deleted ({exc}); remove it yourself")  # fmt: skip


def _write_set(indexes: list[Download], cash: list[CashDownload], root: Path) -> None:
    manifest = {
        d.symbol: {"name": d.name, "currency": d.currency, "market": d.market, "role": role}
        | ({"notice": d.notice} if getattr(d, "notice", None) else {})
        for role, group in ((INDEX, indexes), (CASH, cash))
        for d in group
    }
    (root / MANIFEST).write_text(json.dumps({"benchmarks": manifest}, indent=1) + "\n")
    for folder, header, items in (
        (BARS_DIR, BARS_HEADER, [(d.symbol, d.bars) for d in indexes]),
        (CASH_DIR, RATES_HEADER, [(c.symbol, c.rows) for c in cash]),
    ):
        (root / folder).mkdir()
        for symbol, rows in items:
            with open(root / folder / f"{symbol}.csv", "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=header, lineterminator="\n")
                w.writeheader()
                w.writerows(rows)


def main(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    out=sys.stdout,
    err=sys.stderr,
    sleep=time.sleep,
) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, required=True, help="the data directory")
    parser.add_argument("--universe", type=Path, default=UNIVERSE)
    parser.add_argument("--provider", default="yfinance", choices=sorted(SOURCES))
    parser.add_argument("--years", type=int, default=2, help="years of history (default 2)")
    parser.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    args = parser.parse_args(argv)

    if not args.data.is_dir():
        print(f"refused: {args.data} is not a directory", file=err)
        return REFUSED
    try:
        entries = load_benchmark_universe(args.universe)
        screener = load_screener_config(args.config_dir / "screener.toml")
        calendars = {market: screener.calendar_for(market) for market in MARKETS}
        index_source = make_source(args.provider, environ, calendars)
        cash_sources = {
            name: make_source(name, environ, calendars, CASH_SOURCES)
            for name in sorted({n for r in entries for n in r.entry.tickers} & CASH_SOURCES.keys())
        }
    except (OSError, ValueError, SourceError) as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED

    end = datetime.now(UTC).date()
    start = end - timedelta(days=366 * args.years)
    indexes, cash, failed = [], [], {}
    for i, row in enumerate(entries):
        entry = row.entry
        if i:
            sleep(args.delay)
        try:
            if row.role == INDEX:
                d = index_source.fetch(entry, start, end)
                check_moves(d, DEFAULT_MAX_DAILY_MOVE_PCT)
            else:
                name = next(n for n in cash_sources if n in entry.tickers)
                d = cash_sources[name].fetch_cash(entry, start, end)
            if d.currency != row.currency:
                raise SourceError(
                    f"{entry.symbol}: the source gave {d.currency}, not {row.currency}"
                )
            if row.role == INDEX:
                indexes.append(d)
                print(f"{entry.symbol}: {len(d.bars)} bars in {d.currency}", file=out)
            else:
                cash.append(d)
                print(
                    f"{entry.symbol}: {len(d.rows)} daily rates to {d.rows[-1]['date']}", file=out
                )
        except Exception as exc:  # any failure refuses the set below
            failed[entry.symbol] = str(exc) if isinstance(exc, SourceError) else repr(exc)
            print(f"{entry.symbol}: failed: {failed[entry.symbol]}", file=err)
    if failed:
        print(f"refused: {len(failed)} benchmarks failed; nothing written", file=err)
        return REFUSED
    target = args.data / BENCHMARKS_DIR
    try:
        write_benchmarks(
            indexes, cash, target, warn=lambda message: print(f"warning: {message}", file=err)
        )
    except ImportLocked as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED
    except (DataError, OSError) as exc:
        print(f"refused: the benchmarks did not pass the checks: {exc}; nothing written", file=err)
        return REFUSED
    print(f"wrote {len(entries)} benchmarks to {target}", file=out)
    for c in cash:
        if c.notice:
            print(f"{c.symbol}: its source's required notice is stored with it", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
