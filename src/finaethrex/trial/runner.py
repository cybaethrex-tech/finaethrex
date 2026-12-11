"""One trial run, in order (docs/trial.md, section 1):

1. Open the trial database: refused unless it was created as one (trial.db).
2. Refused if the trial stopped early (its stop file exists).
3. For a live run: refused unless the approved budget allows another paid run.
4. The price update (free).
5. The early stop (finaethrex.trial.record): every earlier trial run's rules are
   checked again, and the account's daily values are worked out from the simulated
   fills up to this run's date. A breach, or a fall of 15% from the highest value,
   writes the stop file and refuses the run.
6. The weekly research run (screen, analyst, proposer and the unchanged risk gate) on
   the trial database, against the trial's own simulated account
   (finaethrex.trial.account), with the analyst's cost cap at the per-run maximum.
   Every account state handed to the gate is stored whole, for replay.
7. This run's rules are checked: a breach writes the stop file.

Fills are simulated from the stored prices each time the account is read, so the fills
of this run's orders show from the next run. The runner has no path to a broker: it
imports nothing from ``finaethrex.broker``, and the pipeline writes proposals and
verdicts, never orders, approvals or fills.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Protocol

from finaethrex.analyst.llm import LLMClient
from finaethrex.data import FileDataProvider
from finaethrex.pipeline import Configs, WeeklyResult, run_weekly
from finaethrex.pipeline.weekly import default_as_of
from finaethrex.risk import AccountState
from finaethrex.store import Store, migrate
from finaethrex.trial.account import SimulatedAccount, trial_setup
from finaethrex.trial.book import Setup, placed_orders
from finaethrex.trial.budget import Spend, check_budget, trial_spend
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import (
    Marker,
    TrialRefused,
    check_not_closed,
    check_not_stopped,
    open_trial_db,
)
from finaethrex.trial.record import (
    RecordingAccount,
    early_stop_reasons,
    ensure_tables,
    run_breaches,
    write_stop,
)

ANALYSTS = ("live", "stub")


class TrialAccount(Protocol):
    """The simulated account the gate sees. Never the real snapshots."""

    def account_state(self, now: datetime) -> AccountState: ...

    def describe(self) -> str: ...


AccountFactory = Callable[[Store, Marker, Setup, FileDataProvider], TrialAccount]


@dataclass(frozen=True)
class TrialRunResult:
    result: WeeklyResult
    spend_before: Spend
    spend_after: Spend
    stopped: tuple[str, ...] = ()  # why this run's rules check stopped the trial


def run_trial(
    db: Path,
    *,
    data_dir: Path,
    configs: Configs,
    trial_config: TrialConfig,
    analyst: str,
    client: Callable[[], LLMClient],
    account_factory: AccountFactory | None = SimulatedAccount,
    import_prices: Callable[[], None],
    clock: Callable[[], datetime],
    ledger_config: Path,
    as_of: date | None = None,
    rerun: bool = False,
) -> TrialRunResult:
    """Raises TrialRefused before anything is written to the trial database, or the
    pipeline's own PipelineRefused / StepFailed."""
    if analyst not in ANALYSTS:
        raise TrialRefused(f"analyst must be one of {', '.join(ANALYSTS)}, got {analyst!r}")
    pricing = configs.analyst.pricing.currency
    if pricing != trial_config.cost_currency:
        raise TrialRefused(
            f"the trial's budget is in {trial_config.cost_currency} but the analyst's "
            f"prices are in {pricing}"
        )
    store, _ = open_trial_db(db)  # refused here, before any lock file is made beside it
    store.conn.close()
    with _one_run_at_a_time(Path(db).resolve()):
        return _run(
            Path(db),
            data_dir=data_dir,
            configs=configs,
            trial_config=trial_config,
            analyst=analyst,
            client=client,
            account_factory=account_factory,
            import_prices=import_prices,
            clock=clock,
            ledger_config=ledger_config,
            as_of=as_of,
            rerun=rerun,
        )


def check_no_copied_entries_today(
    store: Store, marker: Marker, configs: Configs, now: datetime
) -> None:
    """The proposer skips a symbol already proposed for entry today, in any run. A
    real proposal copied in on the day of the copy would quietly remove that symbol
    from the trial's run, so the trial does not run that day: refused, not guessed."""
    zone = configs.proposer.zone
    day = now.astimezone(zone).date()
    start = datetime.combine(day, time(0), zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(0), zone).astimezone(UTC)
    rows = store.conn.execute(
        "SELECT DISTINCT symbol FROM proposals WHERE intent = 'entry' AND run_id <= ?"
        " AND created_at >= ? AND created_at < ? ORDER BY symbol",
        (
            marker.last_copied_run_id,
            start.isoformat(timespec="microseconds"),
            end.isoformat(timespec="microseconds"),
        ),
    ).fetchall()
    if rows:
        symbols = ", ".join(r[0] for r in rows)
        raise TrialRefused(
            f"the copied real runs proposed entries today ({symbols}); the proposer would "
            "skip them in the trial. Run the trial from tomorrow"
        )


@contextmanager
def _one_run_at_a_time(db: Path):
    lock = db.with_name(db.name + ".trial-lock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TrialRefused("another trial run is in progress") from None
        yield
    finally:
        os.close(fd)


def _run(
    db: Path,
    *,
    data_dir: Path,
    configs: Configs,
    trial_config: TrialConfig,
    analyst: str,
    client: Callable[[], LLMClient],
    account_factory: AccountFactory | None,
    import_prices: Callable[[], None],
    clock: Callable[[], datetime],
    ledger_config: Path,
    as_of: date | None,
    rerun: bool,
) -> TrialRunResult:
    store, marker = open_trial_db(db)
    try:
        check_not_closed(db)
        check_not_stopped(db)
        check_no_copied_entries_today(store, marker, configs, clock())
        spend = (
            check_budget(store, marker, trial_config)
            if analyst == "live"
            else trial_spend(store, marker, trial_config)
        )
        if account_factory is None:
            raise TrialRefused(
                "no simulated account was given, and the real account snapshots are never used"
            )
        setup = trial_setup(configs, trial_config, ledger_config)
        llm = client()  # the key is read only once every check has passed
        import_prices()
        migrate(store.conn, clock())
        ensure_tables(store)
        provider = FileDataProvider(data_dir)
        day = as_of or default_as_of(
            clock().astimezone(configs.proposer.zone).date(), configs.calendar
        )
        cap = trial_config.max_cost_per_run
        placed = placed_orders(store, marker.last_copied_run_id)
        reasons = early_stop_reasons(store, marker, placed, provider, setup, day, cap)
        if reasons:
            write_stop(db, reasons, clock())
            raise TrialRefused("the trial stopped early: " + "; ".join(reasons))
        account = RecordingAccount(account_factory(store, marker, setup, provider), store)
        result = run_weekly(
            store,
            provider,
            llm,
            configs,
            account,
            as_of=day,
            analyst=analyst,
            data_dir=str(data_dir),
            rerun=rerun,
            clock=clock,
            max_cost=trial_config.max_cost_per_run if analyst == "live" else None,
            own_runs_after=marker.last_copied_run_id,
        )
        breaches = run_breaches(store, result.run.id, setup.limits, cap)
        if breaches:
            write_stop(db, breaches, clock())
        return TrialRunResult(
            result, spend, trial_spend(store, marker, trial_config), tuple(breaches)
        )
    finally:
        store.conn.close()
