"""One trial run, in order (docs/trial.md, section 1):

1. Open the trial database: refused unless it was created as one (trial.db).
2. Refused if the trial stopped early (its stop file exists).
3. For a live run: refused unless the approved budget allows another paid run.
4. The price update (free).
5. The weekly research run (screen, analyst, proposer and the unchanged risk gate) on
   the trial database, against the trial's own simulated account, with the analyst's
   cost cap at the per-run maximum.

Simulated fills (T3) follow the research run. The runner has no path to a broker: it
imports nothing from ``finaethrex.broker``, and the pipeline writes proposals and
verdicts, never orders, approvals or fills.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from finaethrex.analyst.llm import LLMClient
from finaethrex.data import FileDataProvider
from finaethrex.pipeline import Configs, WeeklyResult, run_weekly
from finaethrex.pipeline.weekly import default_as_of
from finaethrex.risk import AccountState
from finaethrex.store import Store, migrate
from finaethrex.trial.budget import Spend, check_budget, trial_spend
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import Marker, TrialRefused, check_not_stopped, open_trial_db

ANALYSTS = ("live", "stub")


class TrialAccount(Protocol):
    """The simulated account the gate sees (T3). Never the real snapshots."""

    def account_state(self, now: datetime) -> AccountState: ...

    def describe(self) -> str: ...


AccountFactory = Callable[[Store, Marker, TrialConfig, Configs], TrialAccount]


@dataclass(frozen=True)
class TrialRunResult:
    result: WeeklyResult
    spend_before: Spend
    spend_after: Spend


def run_trial(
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
    as_of: date | None = None,
    rerun: bool = False,
) -> TrialRunResult:
    """Raises TrialRefused before anything is written to the trial database, or the
    pipeline's own PipelineRefused / StepFailed."""
    if analyst not in ANALYSTS:
        raise TrialRefused(f"analyst must be one of {', '.join(ANALYSTS)}, got {analyst!r}")
    store, marker = open_trial_db(db)
    try:
        check_not_stopped(db)
        spend = (
            check_budget(store, marker, trial_config)
            if analyst == "live"
            else trial_spend(store, marker, trial_config)
        )
        if account_factory is None:
            raise TrialRefused(
                "no simulated account: the trial's simulator (T3) is not installed, and the "
                "real account snapshots are never used"
            )
        llm = client()  # the key is read only once every check has passed
        import_prices()
        migrate(store.conn, clock())
        account = account_factory(store, marker, trial_config, configs)
        day = as_of or default_as_of(
            clock().astimezone(configs.proposer.zone).date(), configs.calendar
        )
        result = run_weekly(
            store,
            FileDataProvider(data_dir),
            llm,
            configs,
            account,
            as_of=day,
            analyst=analyst,
            data_dir=str(data_dir),
            rerun=rerun,
            clock=clock,
            max_cost=trial_config.max_cost_per_run if analyst == "live" else None,
        )
        return TrialRunResult(result, spend, trial_spend(store, marker, trial_config))
    finally:
        store.conn.close()
