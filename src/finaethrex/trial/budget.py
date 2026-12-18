"""What the trial's runs have cost, and whether another paid run is allowed.

A trial run is a run after the marker's ``last_copied_run_id``. Each counts at:

- its ``analyst_runs.estimated_cost``, when it has one, unless a call failed in
  transport (a timeout may be billed but reports no usage): then at least the cap;
- $0 when it failed at a step before the analyst (universe, screen or packs): no call
  was made. A run refused before it started was never written, so costs nothing;
- otherwise the full per-run cap: a run still open, abandoned, or stopped part-way may
  have made calls whose cost was never recorded.

A run that made any call, or is counted at more than $0, is a paid run. Another paid run is
allowed only while the paid runs so far are fewer than the approved number, and the
cost so far plus the per-run cap stays within the approved total. It is also allowed only
on a date the owner approved (``paid_run_dates``), and once on it. A date that is missed,
or whose run failed, is not made up on another day: the owner is asked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from finaethrex.store import Store
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import Marker, TrialRefused

FREE_STEPS = frozenset({"universe", "screen", "packs"})


@dataclass(frozen=True)
class RunCost:
    run_id: int
    cost: Decimal
    why: str
    paid: bool


@dataclass(frozen=True)
class Spend:
    runs: tuple[RunCost, ...]

    @property
    def total(self) -> Decimal:
        return sum((r.cost for r in self.runs), Decimal(0))

    @property
    def paid_runs(self) -> int:
        return sum(1 for r in self.runs if r.paid)


def trial_spend(store: Store, marker: Marker, config: TrialConfig) -> Spend:
    rows = store.conn.execute(
        "SELECT r.id, a.estimated_cost, a.cost_currency, f.step, a.calls, p.analyst, "
        "(SELECT COUNT(*) FROM analyses x WHERE x.run_id = r.id AND x.kind = 'call' "
        " AND x.failure_reason IN ('timeout', 'transport_error')) "
        "FROM runs r "
        "LEFT JOIN analyst_runs a ON a.run_id = r.id "
        "LEFT JOIN run_failures f ON f.run_id = r.id "
        "LEFT JOIN pipeline_runs p ON p.run_id = r.id "
        "WHERE r.id > ? ORDER BY r.id",
        (marker.last_copied_run_id,),
    ).fetchall()
    runs = []
    cap = config.max_cost_per_run
    for run_id, cost, currency, step, calls, analyst, lost in rows:
        if analyst == "stub":
            runs.append(RunCost(run_id, Decimal(0), "stub analyst: no paid call", False))
        elif cost is not None:
            if currency != config.cost_currency:
                raise TrialRefused(
                    f"run {run_id}'s cost is in {currency}, not {config.cost_currency}"
                )
            estimate = Decimal(cost)
            if lost:
                why = f"{lost} call(s) failed in transport: counted at the cap at least"
                runs.append(RunCost(run_id, max(estimate, cap), why, True))
            else:
                runs.append(
                    RunCost(run_id, estimate, "recorded estimate", calls > 0 or estimate > 0)
                )
        elif step in FREE_STEPS:
            why = f"failed at {step}, before the analyst"
            runs.append(RunCost(run_id, Decimal(0), why, False))
        else:
            why = "no cost recorded" + (f" (failed at {step})" if step else "")
            runs.append(RunCost(run_id, cap, why + ": counted at the cap", True))
    return Spend(tuple(runs))


class BudgetSpent(TrialRefused):
    """The approved paid runs or total are used up: only this means free updates. Any
    other refusal (a damaged cost record, say) is raised as it is."""


def check_budget(store: Store, marker: Marker, config: TrialConfig) -> Spend:
    """The spend so far; raises BudgetSpent if another paid run is not approved."""
    spend = trial_spend(store, marker, config)
    if spend.paid_runs >= config.approved_paid_runs:
        raise BudgetSpent(
            f"{spend.paid_runs} paid runs made, {config.approved_paid_runs} approved: "
            "ask the owner before any further paid run"
        )
    if spend.total + config.max_cost_per_run > config.approved_total_cost:
        raise BudgetSpent(
            f"{spend.total} {config.cost_currency} spent; another run could take it past "
            f"the approved {config.approved_total_cost}: ask the owner"
        )
    return spend


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def check_paid_day(store: Store, spend: Spend, config: TrialConfig, today: date, zone: ZoneInfo):
    """Raises BudgetSpent unless ``today`` (in ``zone``) is an approved date with no paid
    run on it yet."""
    if today not in config.paid_run_dates:
        later = [d for d in config.paid_run_dates if d > today]
        if not later:
            raise BudgetSpent("no approved paid-run date is left: ask the owner for more")
        raise BudgetSpent(
            f"{_day(today)} is not an approved paid-run date; the next is {_day(later[0])}"
        )
    for run in spend.runs:
        if run.paid:
            (started,) = store.conn.execute(
                "SELECT started_at FROM runs WHERE id = ?", (run.run_id,)
            ).fetchone()
            if datetime.fromisoformat(started).astimezone(zone).date() == today:
                raise BudgetSpent(f"run {run.run_id} was already today's paid run")
