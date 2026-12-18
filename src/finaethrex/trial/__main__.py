"""The paper trial's command (docs/trial.md).

    python -m finaethrex.trial create --real finaethrex-real.db --db trial/finaethrex-trial.db
    python -m finaethrex.trial status --db trial/finaethrex-trial.db [--data trial/market_data]
    python -m finaethrex.trial run --db trial/finaethrex-trial.db --data trial/market_data \\
        --analyst live --key-file ~/.config/finaethrex/anthropic.key
    python -m finaethrex.trial summary --db trial/finaethrex-trial.db --data trial/market_data \\
        --out trial/summary.json

The API key is read only from ``--key-file`` (mode 600, owned by this user): never from
the command line or the environment, and never printed.
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from finaethrex.analyst.config import AnalystConfigError
from finaethrex.analyst.stub import STUB_FILE, StubClient
from finaethrex.data import FileDataProvider
from finaethrex.ledger.config import LedgerConfigError
from finaethrex.pipeline import Configs
from finaethrex.pipeline.config import PipelineConfigError
from finaethrex.pipeline.weekly import PipelineRefused, StepFailed
from finaethrex.proposer.config import ProposerConfigError
from finaethrex.risk.config import RiskConfigError
from finaethrex.screener.config import ScreenerConfigError
from finaethrex.store import StoreError
from finaethrex.trial.account import SimulatedAccount, trial_setup
from finaethrex.trial.book import Setup, SimulationError
from finaethrex.trial.budget import trial_spend
from finaethrex.trial.config import TrialConfig, TrialConfigError, load_trial_config
from finaethrex.trial.corrections import (
    FILE,
    Correction,
    CorrectionsError,
    load_corrections,
)
from finaethrex.trial.daily import daily
from finaethrex.trial.db import (
    TrialRefused,
    close_trial,
    create_trial_db,
    open_trial_db,
    open_trial_db_read_only,
    read_closed,
    stop_path,
)
from finaethrex.trial.keyfile import KeyFileError, read_key
from finaethrex.trial.record import read_stop
from finaethrex.trial.restore import restore_trial
from finaethrex.trial.runner import AccountFactory, run_trial
from finaethrex.trial.state import state_lines
from finaethrex.trial.summary import make_summary, write_summary
from finaethrex.trial.view import TrialView, trial_view

OK, FAILED, REFUSED = 0, 1, 2
ANTHROPIC_API = "https://api.anthropic.com"
# Read by the SDK from the environment even when a key is given: another token, another
# address, or request logging. The trial refuses to run with any of them set.
SDK_ENVIRONMENT = (
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_LOG",
)
UNIVERSES = ("ftse100", "us")
# What loading the configs for the simulated account can raise on a bad or missing file.
CONFIG_ERRORS = (
    AnalystConfigError,
    LedgerConfigError,
    PipelineConfigError,
    ProposerConfigError,
    RiskConfigError,
    ScreenerConfigError,
)


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None


def _cash(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except ArithmeticError:
        raise argparse.ArgumentTypeError(f"not an amount: {text!r}") from None
    if not (value.is_finite() and value > 0):
        raise argparse.ArgumentTypeError(f"must be above 0: {text!r}")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m finaethrex.trial", allow_abbrev=False)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser(
        "create", allow_abbrev=False, help="copy the real database into a new trial database"
    )
    c.add_argument("--real", type=Path, required=True)
    c.add_argument("--db", type=Path, required=True)
    k = sub.add_parser("close", allow_abbrev=False, help="mark a trial closed; its records stay")
    k.add_argument("--db", type=Path, required=True)
    k.add_argument("--reason", required=True)
    k.add_argument(
        "--starting-cash", type=_cash, required=True, help="the trial's own starting cash"
    )
    b = sub.add_parser(
        "restore",
        allow_abbrev=False,
        help="put a backup back; what was there is set aside, and the trial is left stopped",
    )
    b.add_argument("--db", type=Path, required=True)
    b.add_argument("--copy", type=Path, required=True, help="the backup, its .state.tgz beside it")
    s = sub.add_parser("status", allow_abbrev=False, help="the trial's runs and what they cost")
    s.add_argument("--db", type=Path, required=True)
    s.add_argument("--config-dir", type=Path, default=Path("config"))
    s.add_argument(
        "--data",
        type=Path,
        help="the trial's data directory: also print the simulated account's state",
    )
    d = sub.add_parser(
        "daily",
        allow_abbrev=False,
        help="the timer's step: a paid run while the budget allows one, else a free update",
    )
    d.add_argument("--db", type=Path, required=True)
    d.add_argument("--data", type=Path, required=True, help="the trial's data directory")
    d.add_argument("--key-file", type=Path, required=True, help="read only for a paid run")
    d.add_argument("--config-dir", type=Path, default=Path("config"))
    m = sub.add_parser(
        "summary",
        allow_abbrev=False,
        help="write the percentages-only summary for the demo server, checked",
    )
    m.add_argument("--db", type=Path, required=True)
    m.add_argument("--data", type=Path, required=True, help="the trial's data directory")
    m.add_argument("--out", type=Path, required=True, help="the summary file to write")
    m.add_argument(
        "--closed-db",
        type=Path,
        action="append",
        default=[],
        help="an earlier, closed trial's database (may be given more than once)",
    )
    m.add_argument(
        "--group-read",
        action="store_true",
        help="let the file's group read it (on the server, the website's user)",
    )
    m.add_argument("--config-dir", type=Path, default=Path("config"))
    r = sub.add_parser(
        "run", allow_abbrev=False, help="one trial run: prices, research, simulated fills"
    )
    r.add_argument("--db", type=Path, required=True)
    r.add_argument("--data", type=Path, required=True, help="the trial's data directory")
    r.add_argument("--analyst", choices=("live", "stub"), required=True)
    r.add_argument("--key-file", type=Path, help="needed for --analyst live (mode 600)")
    r.add_argument("--as-of", type=_date)
    r.add_argument("--rerun", action="store_true")
    r.add_argument("--skip-import", action="store_true", help="use the prices already there")
    r.add_argument("--config-dir", type=Path, default=Path("config"))
    return p


def _importer(data: Path, config_dir: Path) -> Callable[[], None]:
    def run() -> None:
        from finaethrex.data.importer.__main__ import main as importer_main

        argv = [a for u in UNIVERSES for a in ("--universe", u)]
        argv += ["--out", str(data), "--replace", "--config-dir", str(config_dir)]
        if importer_main(argv) != 0:
            raise TrialRefused("the price update failed: no research run was made")

    return run


def _client_factory(args: argparse.Namespace, configs: Configs):
    def make():
        if args.analyst == "stub":
            return StubClient.from_file(args.data / STUB_FILE)
        if args.key_file is None:
            raise TrialRefused("--analyst live needs --key-file")
        for name in SDK_ENVIRONMENT:
            if os.environ.get(name):
                raise TrialRefused(
                    f"{name} is set: unset it, so the key goes only to the Anthropic API"
                )
        key = read_key(args.key_file)
        import anthropic

        from finaethrex.analyst.anthropic_client import AnthropicClient

        model = configs.analyst.model
        sdk = anthropic.Anthropic(
            api_key=key,
            base_url=ANTHROPIC_API,
            timeout=float(model.timeout_seconds),
            max_retries=0,
        )
        return AnthropicClient(model, client=sdk)

    return make


def _view(
    db: Path,
    data: Path,
    setup: Setup,
    trial_config: TrialConfig,
    corrections: tuple[Correction, ...] = (),
) -> TrialView:
    """The trial as the local page shows it, read in one read-only transaction."""
    store, marker = open_trial_db_read_only(db)
    try:
        store.conn.execute("BEGIN")
        return trial_view(
            store,
            marker,
            FileDataProvider(data),
            setup,
            trial_config,
            db,
            corrections=corrections,
        )
    finally:
        store.conn.close()


def _summary(
    args: argparse.Namespace, configs: Configs, trial_config: TrialConfig, now: datetime
) -> bytes:
    if read_closed(args.db) is not None:
        raise TrialRefused(f"{args.db} is a closed trial: give it with --closed-db")
    setup = trial_setup(configs, trial_config, args.config_dir / "ledger.toml")
    earlier = []
    for db in args.closed_db:
        record = read_closed(db)
        if record is None:
            raise TrialRefused(f"{db} is not marked closed")
        own = replace(setup, starting_cash=record["starting_cash"])
        earlier.append((_view(db, args.data, own, trial_config), record["closed_at"].date()))
    try:
        corrections = load_corrections(args.config_dir / FILE)
    except (CorrectionsError, OSError) as exc:  # marks only: the figures do not need them
        print(f"no order is marked as corrected: {exc}", file=sys.stderr)
        corrections = ()
    view = _view(args.db, args.data, setup, trial_config, corrections)
    made_on = now.astimezone(configs.proposer.zone).date()
    return make_summary(view, made_on=made_on, earlier=tuple(earlier))


def main(
    argv: list[str] | None = None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    account_factory: AccountFactory | None = SimulatedAccount,
    out=None,
    err=None,
) -> int:
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    args = parser().parse_args(argv)
    try:
        if args.command == "create":
            marker = create_trial_db(args.real, args.db, now=clock())
            print(
                f"trial database {args.db} created from {args.real}; runs after "
                f"{marker.last_copied_run_id} are the trial's",
                file=out,
            )
            return OK
        if args.command == "close":
            path = close_trial(
                args.db, reason=args.reason, starting_cash=args.starting_cash, now=clock()
            )
            print(f"trial {args.db} closed ({path.name}): {args.reason}", file=out)
            return OK
        if args.command == "restore":
            restored = restore_trial(args.db, args.copy, now=clock())
            print(f"restored {args.copy} to {args.db}", file=out)
            if restored.set_aside is not None:
                print(f"what was there is in {restored.set_aside}", file=out)
            print("STOPPED: no paid run until the owner removes the stop file", file=out)
            for reason in restored.reasons:
                print(f"  {reason}", file=out)
            return OK
        trial_config = load_trial_config(args.config_dir / "trial.toml")
        if args.command == "status":
            store, marker = open_trial_db(args.db)
            try:
                spend = trial_spend(store, marker, trial_config)
                for r in spend.runs:
                    print(
                        f"run {r.run_id}: {r.cost} {trial_config.cost_currency} ({r.why})",
                        file=out,
                    )
                print(
                    f"paid runs {spend.paid_runs} of {trial_config.approved_paid_runs} "
                    f"approved; spent {spend.total} of {trial_config.approved_total_cost} "
                    f"{trial_config.cost_currency}",
                    file=out,
                )
                closed = read_closed(args.db)
                if closed is not None:
                    print(
                        f"CLOSED on {closed['closed_at'].date().isoformat()}: "
                        f"{closed['reason']} (started with {closed['starting_cash']})",
                        file=out,
                    )
                if stop_path(args.db).exists():
                    print(
                        "STOPPED EARLY: no paid run until the owner removes the stop file",
                        file=out,
                    )
                    stop = read_stop(args.db)
                    for reason in stop.get("reasons", []) if stop else []:
                        print(f"  {reason}", file=out)
                if args.data is None:
                    return OK
                # The budget and any stop are printed above, whatever happens here.
                try:
                    own = trial_config
                    if closed is not None:  # a closed trial: its own starting cash
                        own = replace(trial_config, starting_cash=closed["starting_cash"])
                    setup = trial_setup(
                        Configs.load(args.config_dir), own, args.config_dir / "ledger.toml"
                    )
                    state = state_lines(store, marker, FileDataProvider(args.data), setup, args.db)
                except (SimulationError, OSError, sqlite3.Error, *CONFIG_ERRORS) as exc:
                    print(f"refused: the simulated account cannot be shown: {exc}", file=err)
                    return REFUSED
            finally:
                store.conn.close()
            for line in state:
                print(line, file=out)
            return OK
        configs = Configs.load(args.config_dir)
        if args.command == "summary":
            try:
                raw = _summary(args, configs, trial_config, clock())
            except (StoreError, ValueError, KeyError, ArithmeticError) as exc:
                raise TrialRefused(f"no summary was written: {exc}") from exc
            write_summary(args.out, raw, group_read=args.group_read)
            print(f"summary written to {args.out}: no share prices, no values now", file=out)
            return OK
        if args.command == "daily":
            args.analyst = "live"
            step = daily(
                args.db,
                data_dir=args.data,
                configs=configs,
                trial_config=trial_config,
                client=_client_factory(args, configs),
                import_prices=_importer(args.data, args.config_dir),
                clock=clock,
                ledger_config=args.config_dir / "ledger.toml",
                account_factory=account_factory,
            )
            head = f"{step.kind} for {step.as_of.isoformat()}: {step.why}"
            if step.run_id is not None:
                head += f"; trial run {step.run_id} cost {step.cost} {trial_config.cost_currency}"
            print(head, file=out)
            for line in step.report:
                print(line, file=out)
            if step.problem:
                print(step.problem, file=err)
            if step.stopped:
                print("STOPPED EARLY: no paid run until the owner says so", file=err)
                for reason in step.stopped:
                    print(f"  {reason}", file=err)
            return FAILED if step.stopped or step.problem else OK
        importer = (lambda: None) if args.skip_import else _importer(args.data, args.config_dir)
        done = run_trial(
            args.db,
            data_dir=args.data,
            configs=configs,
            trial_config=trial_config,
            analyst=args.analyst,
            client=_client_factory(args, configs),
            account_factory=account_factory,
            import_prices=importer,
            clock=clock,
            ledger_config=args.config_dir / "ledger.toml",
            as_of=args.as_of,
            rerun=args.rerun,
        )
    except (
        TrialRefused,
        SimulationError,
        TrialConfigError,
        KeyFileError,
        PipelineRefused,
        OSError,
        sqlite3.Error,
    ) as exc:
        print(f"refused: {exc}", file=err)
        return REFUSED
    except StepFailed as exc:
        print(f"failed: {exc}", file=err)
        return FAILED
    a = done.result.analyst
    cost = "no analyst run" if a is None else f"{a.estimated_cost} {a.cost_currency}"
    capped = " (stopped by the cost cap)" if a is not None and a.cost_capped else ""
    print(
        f"trial run {done.result.run.id} {done.result.run.status.value}: {cost}{capped}", file=out
    )
    print(
        f"paid runs {done.spend_after.paid_runs} of {trial_config.approved_paid_runs}; spent "
        f"{done.spend_after.total} of {trial_config.approved_total_cost} "
        f"{trial_config.cost_currency}",
        file=out,
    )
    if done.stopped:
        print("STOPPED EARLY: this run broke a rule; no paid run until the owner says so", file=err)
        for reason in done.stopped:
            print(f"  {reason}", file=err)
        return FAILED
    return OK


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(main())
