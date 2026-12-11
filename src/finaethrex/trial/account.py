"""The simulated account the trial's runs are gated against (docs/trial.md, section 1).

Each time the pipeline asks, the whole account is worked out again from the trial's own
placed orders and the stored prices (:mod:`finaethrex.trial.book`), as of the dates of
the run now open. It never reads the copied real account: no snapshot, order, approval
or fill, and no proposal of a copied run.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from finaethrex.ledger import load_rules
from finaethrex.ledger.costs import load_costs
from finaethrex.markets import MARKETS
from finaethrex.pipeline import Configs
from finaethrex.risk import AccountState
from finaethrex.store import Store
from finaethrex.trial.book import (
    Setup,
    SimulationError,
    gate_account,
    placed_orders,
    run_dates,
    simulate_book,
)
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import Marker


def trial_setup(configs: Configs, trial_config: TrialConfig, ledger_config: Path) -> Setup:
    """The simulation's settings: the trial's cash, the unchanged risk limits, and the
    ledger's rules and estimated costs (config/ledger.toml, the confirmed placeholder
    spreads included)."""
    return Setup(
        starting_cash=trial_config.starting_cash,
        limits=configs.limits,
        rules=load_rules(ledger_config),
        costs=load_costs(ledger_config),
        calendars={m: configs.screener.calendar_for(m) for m in MARKETS},
        zone=configs.proposer.zone,
    )


class SimulatedAccount:
    def __init__(self, store: Store, marker: Marker, setup: Setup, provider: Any) -> None:
        self.store = store
        self.marker = marker
        self.setup = setup
        self.provider = provider

    def account_state(self, now: datetime) -> AccountState:
        runs = self.store.open_runs()
        if len(runs) != 1:
            raise SimulationError(
                f"the simulated account is read during a run; {len(runs)} runs are open"
            )
        record = self.store.get_pipeline_run(runs[0].id)
        if record is None:
            raise SimulationError(f"run {runs[0].id} has no pipeline record")
        upto = run_dates(record.as_of, record.market_dates)
        placed = placed_orders(self.store, self.marker.last_copied_run_id)
        book = simulate_book(placed, self.provider, self.setup, upto)
        return gate_account(book, placed, self.provider, self.setup, now)

    def describe(self) -> str:
        return (
            f"Simulated paper account of the trial: {self.setup.starting_cash} at the start, "
            "worked out from the trial's own orders and the stored daily prices."
        )
