"""The weekly pipeline from the command line.

    python -m finaethrex.pipeline weekly --analyst stub --data sample_data \\
        --db finaethrex.db --as-of 2026-11-27 --starting-cash 100000
    python -m finaethrex.pipeline abandon --run 7 --db finaethrex.db

``--analyst`` has no default: ``live`` calls the Anthropic API and needs
ANTHROPIC_API_KEY; ``stub`` reads verdicts from ``stub_verdicts.json`` in the data
directory and is recorded, and shown, as not real AI output.

Exit codes: 0 the run succeeded (or was abandoned); 1 a step failed (the run is recorded
as failed, or, if recording that failed too, left open for ``abandon``); 2 refused: no
run was started. A refusal after the arguments are checked may already have created the
database file and brought its schema up to date, but it records no run.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from finaethrex.analyst.llm import LLMClient
from finaethrex.analyst.stub import STUB_FILE, StubClient, StubError
from finaethrex.data import FileDataProvider
from finaethrex.data.files import PLAIN_DECIMAL
from finaethrex.data.fx import MissingRate
from finaethrex.pipeline.account import PipelineAccount
from finaethrex.pipeline.weekly import (
    Configs,
    FailureNotRecorded,
    PipelineRefused,
    StepFailed,
    WeeklyResult,
    abandon,
    day_text,
    default_as_of,
    run_weekly,
)
from finaethrex.store import Store, StoreError, connect, migrate

API_KEY_ENV = "ANTHROPIC_API_KEY"
REFUSED = 2
FAILED = 1


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {text!r}") from None


def _cash(text: str) -> Decimal:
    if not PLAIN_DECIMAL.fullmatch(text):
        raise argparse.ArgumentTypeError(f"not a plain decimal amount: {text!r}")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a decimal amount: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("starting cash must be positive")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m finaethrex.pipeline")
    sub = p.add_subparsers(dest="command", required=True)

    w = sub.add_parser("weekly", help="run one weekly cycle, up to proposals")
    w.add_argument("--analyst", choices=("live", "stub"), required=True)
    w.add_argument("--data", type=Path, required=True, help="data directory")
    w.add_argument("--db", required=True, help="SQLite database file")
    w.add_argument("--as-of", type=_date, help="default: the last trading day before today")
    w.add_argument(
        "--starting-cash",
        type=_cash,
        help="cash for the first account snapshot; needed only while the store has none",
    )
    w.add_argument("--rerun", action="store_true", help="run again for an as_of that succeeded")
    w.add_argument("--config-dir", type=Path, default=Path("config"))

    a = sub.add_parser("abandon", help="close a run left open, as failed")
    a.add_argument("--run", type=int, required=True)
    a.add_argument("--db", required=True)
    a.add_argument("--reason", default="abandoned by the user: the run was no longer running")
    return p


def _client(args: argparse.Namespace, configs: Configs, environ: Mapping[str, str]) -> LLMClient:
    if args.analyst == "stub":
        return StubClient.from_file(args.data / STUB_FILE)
    if not environ.get(API_KEY_ENV, "").strip():
        raise PipelineRefused(f"--analyst live needs {API_KEY_ENV} in the environment")
    try:
        from finaethrex.analyst.anthropic_client import AnthropicClient
    except ImportError as exc:
        raise PipelineRefused(f"--analyst live needs the anthropic package: {exc}") from exc
    return AnthropicClient(configs.analyst.model)


def _report_rates(result: WeeklyResult, out) -> None:
    for rate in result.rates.values():
        if isinstance(rate, MissingRate):
            print(f"  rate {rate.pair}: missing ({rate.reason})", file=out)
            continue
        stale = f" (stale: {rate.age} weekdays old)" if rate.stale else ""
        print(f"  rate {rate.pair} {rate.rate} on {day_text(rate.date)}{stale}", file=out)


def _report(result: WeeklyResult, analyst: str, out) -> None:
    run = result.run
    summary = result.proposer
    stub = "  [STUB ANALYST: not real AI output]" if analyst == "stub" else ""
    print(f"run {run.id} {run.status.value}{stub}", file=out)
    if result.as_of is not None:
        dates = [f"London {day_text(result.as_of)}"] + [
            f"{market} {day_text(day)}" for market, day in sorted(result.market_dates.items())
        ]
        print(f"  dates: {', '.join(dates)}", file=out)
    for note in result.notes:
        print(f"  note: {note}", file=out)
    if result.screen is not None:
        print(
            f"  screened {result.screen.to_dict()['universe_size']}, "
            f"selected {len(result.screen.selected)}, "
            f"excluded {len(result.screen.excluded)}",
            file=out,
        )
    _report_rates(result, out)
    if result.analyst is not None:
        a = result.analyst
        print(
            f"  analysed {len(a.results)}: {len(a.buys)} buy, {len(a.sells)} sell, "
            f"{len(a.needs_attention)} need attention",
            file=out,
        )
    if summary is not None:
        print(
            f"  proposals {len(summary.proposals)}: {len(summary.passed)} passed the risk "
            f"gate, {len(summary.blocked)} blocked, {len(summary.skipped)} skipped",
            file=out,
        )


def weekly(
    args: argparse.Namespace,
    *,
    environ: Mapping[str, str],
    clock: Callable[[], datetime],
    out=sys.stdout,
    err=sys.stderr,
) -> int:
    try:
        configs = Configs.load(args.config_dir)
        client = _client(args, configs, environ)
    except (PipelineRefused, StubError, OSError, ValueError) as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED
    try:
        conn = connect(args.db)
    except (StoreError, sqlite3.Error) as exc:
        print(f"refused: could not open {args.db}: {type(exc).__name__}: {exc}", file=err)
        return REFUSED
    try:
        migrate(conn, clock())
        store = Store(conn)
        as_of = args.as_of or default_as_of(
            clock().astimezone(configs.proposer.zone).date(), configs.calendar
        )
        has_snapshot = store.latest_snapshot() is not None
        if not has_snapshot and args.starting_cash is None:
            print(
                "refused: the store has no account snapshot yet; pass --starting-cash",
                file=err,
            )
            return REFUSED
        if has_snapshot and args.starting_cash is not None:
            print(
                "note: --starting-cash is ignored: the account comes from the latest snapshot",
                file=err,
            )
        account = PipelineAccount(
            store,
            ZoneInfo(configs.proposer.market_timezone),
            None if has_snapshot else args.starting_cash,
        )
        try:
            result = run_weekly(
                store,
                FileDataProvider(args.data),
                client,
                configs,
                account,
                as_of=as_of,
                analyst=args.analyst,
                data_dir=str(args.data),
                rerun=args.rerun,
                clock=clock,
            )
        except PipelineRefused as exc:
            print(f"refused: {exc}", file=err)
            return REFUSED
        except StepFailed as exc:
            print(f"failed: {exc}. No proposal from this run can be approved.", file=err)
            return FAILED
        except FailureNotRecorded as exc:
            print(f"failed: {exc}. No proposal from this run can be approved.", file=err)
            return FAILED
        print(f"as_of {as_of}", file=out)
        _report(result, args.analyst, out)
        return 0
    except (StoreError, sqlite3.Error) as exc:
        # Every step's errors become StepFailed, so these come from opening the store or
        # starting the run. Starting is one transaction: no run was recorded.
        print(f"refused: could not start the run: {type(exc).__name__}: {exc}", file=err)
        return REFUSED
    finally:
        conn.close()


def abandon_command(
    args: argparse.Namespace, *, clock: Callable[[], datetime], out=sys.stdout, err=sys.stderr
) -> int:
    try:
        conn = connect(args.db)
    except (StoreError, sqlite3.Error) as exc:
        print(f"refused: could not open {args.db}: {type(exc).__name__}: {exc}", file=err)
        return REFUSED
    try:
        migrate(conn, clock())
        store = Store(conn)
        try:
            run = abandon(store, args.run, reason=args.reason, clock=clock)
        except StoreError as exc:
            print(f"refused: {exc}", file=err)
            return REFUSED
        print(f"run {run.id} closed as failed (abandoned)", file=out)
        return 0
    finally:
        conn.close()


def system_clock() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = system_clock,
    out=None,
    err=None,
) -> int:
    args = parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    out = out or sys.stdout
    err = err or sys.stderr
    if args.command == "weekly":
        return weekly(args, environ=environ, clock=clock, out=out, err=err)
    return abandon_command(args, clock=clock, out=out, err=err)


if __name__ == "__main__":
    raise SystemExit(main())
