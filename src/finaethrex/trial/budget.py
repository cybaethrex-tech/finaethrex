"""What the trial's runs have cost, and whether another paid run is allowed.

A trial run is a run after the marker's ``last_copied_run_id``. Each counts at:

- its ``analyst_runs.estimated_cost``, when it has one;
- $0 when it failed at a step before the analyst (universe, screen or packs): no call
  was made. A run refused before it started was never written, so costs nothing;
- otherwise the full per-run cap: a run still open, abandoned, or stopped part-way may
  have made calls whose cost was never recorded.

A run that cost anything (or is counted at the cap) is a paid run. Another paid run is
allowed only while the paid runs so far are fewer than the approved number, and the
cost so far plus the per-run cap stays within the approved total.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from finaethrex.store import Store
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import Marker, TrialRefused

FREE_STEPS = frozenset({"universe", "screen", "packs"})


@dataclass(frozen=True)
class RunCost:
    run_id: int
    cost: Decimal
    why: str


@dataclass(frozen=True)
class Spend:
    runs: tuple[RunCost, ...]

    @property
    def total(self) -> Decimal:
        return sum((r.cost for r in self.runs), Decimal(0))

    @property
    def paid_runs(self) -> int:
        return sum(1 for r in self.runs if r.cost > 0)


def trial_spend(store: Store, marker: Marker, config: TrialConfig) -> Spend:
    rows = store.conn.execute(
        "SELECT r.id, a.estimated_cost, a.cost_currency, f.step "
        "FROM runs r "
        "LEFT JOIN analyst_runs a ON a.run_id = r.id "
        "LEFT JOIN run_failures f ON f.run_id = r.id "
        "WHERE r.id > ? ORDER BY r.id",
        (marker.last_copied_run_id,),
    ).fetchall()
    runs = []
    for run_id, cost, currency, step in rows:
        if cost is not None:
            if currency != config.cost_currency:
                raise TrialRefused(
                    f"run {run_id}'s cost is in {currency}, not {config.cost_currency}"
                )
            runs.append(RunCost(run_id, Decimal(cost), "recorded estimate"))
        elif step in FREE_STEPS:
            runs.append(RunCost(run_id, Decimal(0), f"failed at {step}, before the analyst"))
        else:
            why = "no cost recorded" + (f" (failed at {step})" if step else "")
            runs.append(RunCost(run_id, config.max_cost_per_run, why + ": counted at the cap"))
    return Spend(tuple(runs))


def check_budget(store: Store, marker: Marker, config: TrialConfig) -> Spend:
    """The spend so far; raises TrialRefused if another paid run is not approved."""
    spend = trial_spend(store, marker, config)
    if spend.paid_runs >= config.approved_paid_runs:
        raise TrialRefused(
            f"{spend.paid_runs} paid runs made, {config.approved_paid_runs} approved: "
            "ask the owner before any further paid run"
        )
    if spend.total + config.max_cost_per_run > config.approved_total_cost:
        raise TrialRefused(
            f"{spend.total} {config.cost_currency} spent; another run could take it past "
            f"the approved {config.approved_total_cost}: ask the owner"
        )
    return spend
