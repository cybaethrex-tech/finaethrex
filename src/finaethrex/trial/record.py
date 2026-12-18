"""The trial's own results, and the checks that stop it early (docs/trial.md, section 2).

* **What the gate saw.** Every account state a trial run hands to the gate is stored,
  whole, in ``trial_gate_states`` in the trial database (a table of the trial's own:
  the store's schema and code are not changed). With the run's proposals, which the
  store keeps in the order the gate checked them, a verdict can be replayed later.
* **Rules held** (:func:`rule_breaches`, criterion 5): for each of the trial's runs,
  every order treated as placed has a PASS verdict; the stored account and the limits
  match the verdicts' hashes; the unchanged gate, re-run on that batch with the stored
  account and the verdicts' own time, gives the same decision for every order; no
  approval, order or fill is attached to any of the trial's proposals; and a live run
  stayed within its cost cap.
* **Stopping early**: a breach, or the account's value 15% or more below its highest
  daily close. Either writes the stop file beside the trial database, and every later
  run is refused until the owner removes it by hand.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.risk import (
    AccountState,
    ExchangeRate,
    Order,
    Position,
    RiskLimits,
    evaluate,
)
from finaethrex.risk.hashing import account_hash, limits_hash, order_hash
from finaethrex.store import Store
from finaethrex.store.codec import decode_ts, encode_ts
from finaethrex.trial.book import (
    Placed,
    Setup,
    SimulationError,
    daily_values,
    own_runs,
)
from finaethrex.trial.db import Marker, stop_path

EARLY_STOP_FALL = Decimal("0.15")  # 15% below the highest daily value (confirmed 9 Dec)

SCHEMA = """
CREATE TABLE IF NOT EXISTS trial_gate_states (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL,
    called_at TEXT NOT NULL,
    account_hash TEXT NOT NULL,
    account_json TEXT NOT NULL,
    UNIQUE (run_id, account_hash)
);
CREATE TRIGGER IF NOT EXISTS trial_gate_states_no_update
BEFORE UPDATE ON trial_gate_states
BEGIN SELECT RAISE(ABORT, 'trial_gate_states rows are never changed'); END;
CREATE TRIGGER IF NOT EXISTS trial_gate_states_no_delete
BEFORE DELETE ON trial_gate_states
BEGIN SELECT RAISE(ABORT, 'trial_gate_states rows are never deleted'); END;
"""


def ensure_tables(store: Store) -> None:
    store.conn.executescript(SCHEMA)


# storing an account state whole ----------------------------------------------------------


def _enc(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return {"bool": value}
    if isinstance(value, int):
        return {"int": str(value)}
    if isinstance(value, Decimal):
        return {"decimal": str(value)}
    if isinstance(value, str):
        return {"str": value}
    if isinstance(value, date) and not isinstance(value, datetime):
        return {"date": value.isoformat()}
    raise ValueError(f"cannot store a {type(value).__name__} in an account state")


def _dec(value: Any) -> Any:
    if value is None:
        return None
    ((kind, text),) = value.items()
    return {
        "bool": lambda t: t,
        "int": int,
        "decimal": Decimal,
        "str": str,
        "date": date.fromisoformat,
    }[kind](text)


def _fields(obj: Any, names: Sequence[str]) -> dict:
    return {n: _enc(getattr(obj, n)) for n in names}


ORDER = tuple(f.name for f in fields(Order))
POSITION = tuple(f.name for f in fields(Position))
RATE = tuple(f.name for f in fields(ExchangeRate))


def encode_state(state: AccountState) -> str:
    data = {
        "cash": _enc(state.cash),
        "positions": [_fields(p, POSITION) for p in state.positions],
        "start_of_day_equity": _enc(state.start_of_day_equity),
        "pnl_today": _enc(state.pnl_today),
        "placed_today": [_fields(o, ORDER) for o in state.placed_today],
        "placed_this_week": [_fields(o, ORDER) for o in state.placed_this_week],
        "fx_rates": [_fields(r, RATE) for r in state.fx_rates],
    }
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    if account_hash(decode_state(text)) != account_hash(state):
        raise ValueError("the account state does not survive being stored")  # never guess
    return text


def decode_state(text: str) -> AccountState:
    data = json.loads(text)

    def build(kind, rows):
        return tuple(kind(**{k: _dec(v) for k, v in row.items()}) for row in rows)

    return AccountState(
        cash=_dec(data["cash"]),
        positions=build(Position, data["positions"]),
        start_of_day_equity=_dec(data["start_of_day_equity"]),
        pnl_today=_dec(data["pnl_today"]),
        placed_today=build(Order, data["placed_today"]),
        placed_this_week=build(Order, data["placed_this_week"]),
        fx_rates=build(ExchangeRate, data["fx_rates"]),
    )


def record_state(store: Store, state: AccountState, now: datetime) -> None:
    """Store ``state`` for the run now open (the one asking)."""
    runs = store.open_runs()
    if len(runs) != 1:
        raise SimulationError(f"expected one open run to record the account for, found {len(runs)}")
    store.conn.execute(
        "INSERT OR IGNORE INTO trial_gate_states (run_id, called_at, account_hash, account_json)"
        " VALUES (?, ?, ?, ?)",
        (runs[0].id, encode_ts(now, "now"), account_hash(state), encode_state(state)),
    )


def recorded_states(store: Store, run_id: int) -> dict[str, AccountState]:
    rows = store.conn.execute(
        "SELECT account_hash, account_json FROM trial_gate_states WHERE run_id = ?", (run_id,)
    ).fetchall()
    return {h: decode_state(text) for h, text in rows}


class RecordingAccount:
    """Hands the gate the simulated account's state, and stores each one it hands over."""

    def __init__(self, inner: Any, store: Store) -> None:
        self.inner = inner
        self.store = store

    def account_state(self, now: datetime) -> AccountState:
        state = self.inner.account_state(now)
        record_state(self.store, state, now)
        return state

    def describe(self) -> str:
        return self.inner.describe()


# rules held ------------------------------------------------------------------------------


def run_breaches(
    store: Store, run_id: int, limits: RiskLimits, max_cost: Decimal | None
) -> list[str]:
    """What broke the rules in one of the trial's runs; empty when nothing did."""
    out: list[str] = []
    traces = [store.trace(p.id) for p in store.get_proposals(run_id)]
    for t in traces:
        sym = f"run {run_id}, {t.proposal.order.symbol} (proposal {t.proposal.id})"
        if len(t.risk_verdicts) != 1:
            out.append(f"{sym}: {len(t.risk_verdicts)} verdicts, expected the proposer's one")
        if t.approval is not None or t.order is not None or t.fills:
            out.append(f"{sym}: an approval, order or fill was written in the trial")
    if max_cost is not None:
        row = store.conn.execute(
            "SELECT estimated_cost FROM analyst_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is not None and Decimal(row[0]) > max_cost:
            out.append(f"run {run_id}: the analyst cost {row[0]}, over its cap of {max_cost}")
    if out or not traces:
        return out
    verdicts = [t.risk_verdicts[0] for t in traces]
    states = recorded_states(store, run_id)
    hashes = {v.account_hash for v in verdicts}
    times = {v.created_at for v in verdicts}
    if len(hashes) != 1 or len(times) != 1:
        return [f"run {run_id}: its verdicts were not made as one batch"]
    state = states.get(hashes.pop())
    if state is None:
        return [f"run {run_id}: the account the gate saw was not recorded"]
    if any(v.limits_hash != limits_hash(limits) for v in verdicts):
        return [f"run {run_id}: the limits are not the ones the gate used"]
    orders = [t.proposal.order for t in traces]
    if any(order_hash(o) != v.order_hash for o, v in zip(orders, verdicts, strict=True)):
        return [f"run {run_id}: a stored order is not the one the gate checked"]
    replayed = evaluate(orders, state, limits, now=times.pop())
    for t, v, r in zip(traces, verdicts, replayed, strict=True):
        if r.decision is not v.decision or r.codes != tuple(x.code for x in v.reasons):
            out.append(
                f"run {run_id}, {t.proposal.order.symbol}: the gate now gives "
                f"{r.decision.value} {list(map(str, r.codes))}, it gave {v.decision.value}"
            )
    return out


def rule_breaches(
    store: Store, marker: Marker, limits: RiskLimits, max_cost: Decimal | None
) -> list[str]:
    out: list[str] = []
    for run_id in own_runs(store, marker.last_copied_run_id):
        out += run_breaches(store, run_id, limits, max_cost)
    return out


# stopping early --------------------------------------------------------------------------


@dataclass(frozen=True)
class Drawdown:
    high_day: date
    high: Decimal
    day: date
    value: Decimal

    @property
    def fall(self) -> Decimal:
        return (self.high - self.value) / self.high


def worst_fall(values: Sequence[tuple[date, Decimal]]) -> Drawdown | None:
    """The deepest fall of any daily value below the highest one before it."""
    worst = None
    high_day = high = None
    for day, value in values:
        if high is None or value > high:
            high_day, high = day, value
        dd = Drawdown(high_day, high, day, value)
        if worst is None or dd.fall > worst.fall:
            worst = dd
    return worst


def early_stop_reasons(
    store: Store,
    marker: Marker,
    placed: Sequence[Placed],
    provider: Any,
    setup: Setup,
    upto_day: date,
    max_cost: Decimal | None,
) -> list[str]:
    """Why the trial must stop now, if it must: a rule broken, or a 15% fall."""
    reasons = rule_breaches(store, marker, setup.limits, max_cost)
    runs = own_runs(store, marker.last_copied_run_id)
    if runs:
        first = store.get_pipeline_run(runs[0]).as_of
        dd = worst_fall(daily_values(placed, provider, setup, first, upto_day))
        if dd is not None and dd.fall >= EARLY_STOP_FALL:
            reasons.append(
                f"the account's value on {dd.day} was {dd.fall:.1%} below its highest, on "
                f"{dd.high_day} (the early stop is 15%)"
            )
    return reasons


# The stop file's reason after a restore (trial/restore.py). It holds the trial until the
# owner has checked its paid runs, and is no finding about the trial itself.
RESTORED = "restored from a backup: the owner must check the paid runs made since it"


def stopped_by_itself(db: Path) -> bool:
    """Whether the stop file records the trial's own stop, or cannot be read. False with
    no stop file, and with one whose only reason is a restore."""
    if not stop_path(db).exists():
        return False
    try:
        return read_stop(db)["reasons"] != [RESTORED]
    except (OSError, ValueError, KeyError, TypeError):
        return True


def write_stop(db: Path, reasons: Sequence[str], now: datetime) -> Path:
    """The stop file, once; an existing one is left as it is, but one only a restore left
    gets these reasons too. Only the owner removes it."""
    path = stop_path(db)
    if path.exists() and not stopped_by_itself(db):
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            data = {"stopped_at": encode_ts(now, "now"), "reasons": [*reasons, RESTORED]}
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # whole, or the restore's still there: never none
        return path
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path
    with os.fdopen(fd, "w") as f:
        json.dump({"stopped_at": encode_ts(now, "now"), "reasons": list(reasons)}, f, indent=1)
    return path


def read_stop(db: Path) -> dict | None:
    path = stop_path(db)
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    data["stopped_at"] = decode_ts(data["stopped_at"])
    return data
