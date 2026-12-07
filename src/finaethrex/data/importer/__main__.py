"""Download real market data into a data directory the pipeline reads.

    pip install -e ".[yfinance]"
    python -m finaethrex.data.importer --universe ftse100 --out market_data
    python -m finaethrex.pipeline weekly --analyst live --data market_data --db finaethrex.db

This is the only part of the platform that goes to the network for market data; the
pipeline and the tests read files. One bad company or one bad news item never fails the
download: a symbol that cannot be fetched, or whose data would not pass the pipeline's
checks, is skipped; a story or bar that cannot be used is left out. Every skip and its
reason is printed. A symbol whose close moves more than ``--max-daily-move-pct`` percent
in one day is skipped whole as bad data, on a split date too: the history is already
split-adjusted, so a jump there means the adjustment is missing. Nothing is written
only if more than ``--max-failed-pct`` percent of the universe failed. A written symbol
priced in another currency than the base brings that currency's rate (GBPUSD for
dollars) into ``fx/``. A rate is treated like a symbol: one that cannot be fetched, or
moves more than 10% in a day, skips every symbol priced in that currency with the reason.
A rate that ends more than one weekday before the newest price in its currency is a
warning in the quality report. The output is checked with the pipeline's own loader before
it replaces anything.

Every download writes ``quality.json`` (see :mod:`finaethrex.data.quality`) into the
output and prints its summary line; the dashboard shows it on Home.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from finaethrex.data.importer.checks import (
    DEFAULT_MAX_DAILY_MOVE_PCT,
    check_moves,
    check_rate_moves,
)
from finaethrex.data.importer.sources import SOURCES, SourceError, UniverseEntry, make_source
from finaethrex.data.importer.writer import check_download, write_directory
from finaethrex.data.provider import DataError
from finaethrex.data.quality import REPAIRED, build_report, summary_line
from finaethrex.risk.config import load_limits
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


def _positive_pct(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a percentage above 0, not {text!r}")
    return value


def _failed_pct(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not 0 <= value <= 100:  # also refuses nan, which would turn the guard off
        raise argparse.ArgumentTypeError(f"must be a percentage from 0 to 100, not {text!r}")
    return value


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
    parser.add_argument(
        "--max-failed-pct",
        type=_failed_pct,
        default=10.0,
        metavar="PCT",
        help="write nothing if more than this percent of the universe fails (default 10)",
    )
    parser.add_argument(
        "--max-daily-move-pct",
        type=_positive_pct,
        default=DEFAULT_MAX_DAILY_MOVE_PCT,
        metavar="PCT",
        help="skip a symbol whose close moves more than this in one day, split dates "
        f"included (default {DEFAULT_MAX_DAILY_MOVE_PCT})",
    )
    parser.add_argument("--delay", type=float, default=0.5, help="seconds between symbols")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    args = parser.parse_args(argv)

    if args.out.exists() and not args.replace:
        print(f"refused: {args.out} exists: pass --replace to overwrite it", file=err)
        return REFUSED
    try:
        entries = load_universe(universe_path(args.universe, args.config_dir))
        calendar = TradingCalendar(load_screener_config(args.config_dir / "screener.toml").holidays)
        base = load_limits(args.config_dir / "risk_limits.toml").base_currency
        source = make_source(args.provider, environ, calendar)
    except (OSError, ValueError, SourceError) as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED

    end = datetime.now(UTC).date()
    start = end - timedelta(days=366 * args.years)
    downloads, failed = [], {}
    for i, entry in enumerate(entries):
        if i:
            sleep(args.delay)
        try:
            d = source.fetch(entry, start, end)
            check_moves(d, args.max_daily_move_pct)
            check_download(d)  # the pipeline's own checks, on this symbol alone
        except SourceError as exc:
            failed[entry.symbol] = str(exc)
        except Exception as exc:  # anything at all for one symbol skips only that symbol
            failed[entry.symbol] = f"{type(exc).__name__}: {exc}"
        else:
            downloads.append(d)
            note = f", {d.dropped_bars} bad bars dropped" if d.dropped_bars else ""
            if d.repaired_bars:
                note += f", {d.repaired_bars} bars {REPAIRED}"
            print(
                f"{entry.symbol}: {len(d.bars)} bars, {len(d.fundamentals)} fundamentals, "
                f"{len(d.evidence)} news{note}",
                file=out,
            )
            for item in d.skipped:
                print(f"{entry.symbol}: left out {item}", file=err)
            continue
        print(f"{entry.symbol}: skipped: {failed[entry.symbol]}", file=err)

    # A rate for every other currency a written symbol is priced in. A rate is treated
    # like a symbol: when it cannot be fetched or is bad data, every symbol it would
    # value is skipped with the reason, and counts against --max-failed-pct below.
    rates = []
    for pair in sorted({base + d.currency for d in downloads if d.currency != base}):
        sleep(args.delay)
        try:
            r = source.fetch_rates(pair, start, end)
            check_rate_moves(r)
        except Exception as exc:  # anything at all skips only what this rate values
            reason = exc if isinstance(exc, SourceError) else f"{type(exc).__name__}: {exc}"
            for d in [d for d in downloads if base + d.currency == pair]:
                downloads.remove(d)
                failed[d.symbol] = f"no {pair} rate: {reason}"
                print(f"{d.symbol}: skipped: {failed[d.symbol]}", file=err)
            continue
        rates.append(r)
        dropped = f", {r.dropped} dropped" if r.dropped else ""
        print(f"{pair}: {len(r.rows)} daily rates to {r.rows[-1]['date']}{dropped}", file=out)

    failed_pct = 100 * len(failed) / len(entries)
    if failed_pct > args.max_failed_pct:
        print(
            f"refused: {len(failed)} of {len(entries)} symbols failed "
            f"({failed_pct:.0f}% > {args.max_failed_pct:g}%); nothing written",
            file=err,
        )
        return REFUSED
    report = build_report(args.provider, end, len(entries), downloads, failed, rates)
    for pair, q in report.rates.items():
        if q.warning:
            print(f"warning: {pair} {q.warning}", file=err)
    try:
        n = write_directory(
            downloads,
            args.out,
            replace=args.replace,
            report=report.to_dict(),
            warn=lambda message: print(f"warning: {message}", file=err),
            rates=rates,
        )
    except (DataError, OSError, ValueError) as exc:
        print(f"refused: the download did not pass the data checks: {exc}", file=err)
        return REFUSED
    skipped = f"; skipped {len(failed)}: {', '.join(sorted(failed))}" if failed else ""
    print(f"wrote {n} symbols to {args.out} from {args.provider}{skipped}", file=out)
    print(f"data quality: {summary_line(report)} (details in {args.out}/quality.json)", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
