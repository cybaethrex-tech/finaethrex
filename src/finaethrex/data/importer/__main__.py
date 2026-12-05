"""Download real market data into a data directory the pipeline reads.

    pip install -e ".[yfinance]"
    python -m finaethrex.data.importer --universe ftse100 --out market_data
    python -m finaethrex.pipeline weekly --analyst live --data market_data --db finaethrex.db

This is the only part of the platform that goes to the network for market data; the
pipeline and the tests read files. A symbol the provider cannot supply is reported and
left out. If fewer than ``--min-coverage`` percent of the universe arrive, nothing is
written. The output is checked with the pipeline's own loader before it replaces
anything.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

from finaethrex.data.importer.sources import SOURCES, SourceError, UniverseEntry, make_source
from finaethrex.data.importer.writer import write_directory
from finaethrex.data.provider import DataError
from finaethrex.screener import TradingCalendar
from finaethrex.screener import load_config as load_screener_config

ROOT = Path(__file__).resolve().parents[4]
REFUSED = 2


def load_universe(path: Path) -> list[UniverseEntry]:
    """symbol,name and one ticker column per provider. Raises ValueError."""
    with open(path, newline="") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if fields[:2] != ["symbol", "name"]:
            raise ValueError(f"{path}: the first columns must be symbol,name")
        entries, seen = [], set()
        for i, row in enumerate(reader, start=2):
            symbol, name = (row.get("symbol") or "").strip(), (row.get("name") or "").strip()
            if not symbol or not name:
                raise ValueError(f"{path}:{i}: symbol and name are required")
            if symbol in seen:
                raise ValueError(f"{path}:{i}: {symbol} appears twice")
            seen.add(symbol)
            tickers = {k: v.strip() for k, v in row.items() if k in fields[2:] and v and v.strip()}
            entries.append(UniverseEntry(symbol, name, tickers))
    if not entries:
        raise ValueError(f"{path}: no symbols")
    return entries


def universe_path(value: str, config_dir: Path) -> Path:
    """A path, or the name of a file in config/universes/."""
    p = Path(value)
    return p if p.suffix == ".csv" or p.exists() else config_dir / "universes" / f"{value}.csv"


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
    parser.add_argument("--provider", default="yfinance", choices=sorted(SOURCES))
    parser.add_argument("--universe", required=True, help="ftse100, or a CSV path")
    parser.add_argument("--out", type=Path, required=True, help="the data directory to write")
    parser.add_argument("--years", type=int, default=2, help="years of daily prices (default 2)")
    parser.add_argument("--replace", action="store_true", help="overwrite --out if it exists")
    parser.add_argument("--min-coverage", type=float, default=90.0, metavar="PCT")
    parser.add_argument("--delay", type=float, default=0.5, help="seconds between symbols")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    args = parser.parse_args(argv)

    if args.out.exists() and not args.replace:
        print(f"refused: {args.out} exists: pass --replace to overwrite it", file=err)
        return REFUSED
    try:
        entries = load_universe(universe_path(args.universe, args.config_dir))
        calendar = TradingCalendar(load_screener_config(args.config_dir / "screener.toml").holidays)
        source = make_source(args.provider, environ, calendar)
    except (OSError, ValueError, SourceError) as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED

    end = datetime.now(UTC).date()
    start = end - timedelta(days=366 * args.years)
    downloads, failed = [], []
    for i, entry in enumerate(entries):
        if i:
            sleep(args.delay)
        try:
            d = source.fetch(entry, start, end)
        except SourceError as exc:
            failed.append(entry.symbol)
            print(f"{entry.symbol}: skipped: {exc}", file=err)
            continue
        downloads.append(d)
        note = f", {d.dropped_bars} bad bars dropped" if d.dropped_bars else ""
        print(
            f"{entry.symbol}: {len(d.bars)} bars, {len(d.fundamentals)} fundamentals, "
            f"{len(d.evidence)} news{note}",
            file=out,
        )

    coverage = 100 * len(downloads) / len(entries)
    if coverage < args.min_coverage:
        print(
            f"refused: only {len(downloads)} of {len(entries)} symbols arrived "
            f"({coverage:.0f}% < {args.min_coverage:g}%); nothing written",
            file=err,
        )
        return REFUSED
    try:
        n = write_directory(downloads, args.out, replace=args.replace)
    except (DataError, OSError, ValueError) as exc:
        print(f"refused: the download did not pass the data checks: {exc}", file=err)
        return REFUSED
    skipped = f"; skipped {len(failed)}: {', '.join(failed)}" if failed else ""
    print(f"wrote {n} symbols to {args.out} from {args.provider}{skipped}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
