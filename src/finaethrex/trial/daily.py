"""The timer's daily step (owner, 11 Dec 2026): a paid run while the budget allows one,
otherwise a free update, and a report in plain words after either.

* **A paid run** is the trial's run (``runner.run_trial``): prices, research, proposals,
  the gate, simulated fills.
* **A free update** makes no analyst call and costs nothing. It updates the prices, works
  the simulated account out again (fills, stops, targets, exits, the account value) and
  checks the early stop. The API key is never read. It runs when the approved paid runs
  are used up, or the next would pass the approved total, or the trial stopped early, so
  open positions are followed to their exits. No further paid run happens until the owner
  approves more in ``config/trial.toml``.
* **A closed trial** gets neither.

The report says what was bought or sold since the last report, what is waiting, and the
account value with its change since the start. It is printed and kept in ``reports/``
beside the database.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.data import FileDataProvider
from finaethrex.ledger.models import CONTEXT
from finaethrex.markets import BASE_MARKET, MARKETS
from finaethrex.pipeline import Configs
from finaethrex.pipeline.weekly import PipelineRefused, default_as_of
from finaethrex.trial.account import SimulatedAccount, trial_setup
from finaethrex.trial.book import (
    Book,
    Setup,
    SimulationError,
    Status,
    account_value,
    placed_orders,
    run_dates,
    session_on_or_before,
    simulate_book,
)
from finaethrex.trial.budget import BudgetSpent, check_budget, trial_spend
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.db import (
    TrialRefused,
    check_not_closed,
    open_trial_db,
    open_trial_db_read_only,
    stop_path,
)
from finaethrex.trial.record import early_stop_reasons, read_stop, write_stop
from finaethrex.trial.runner import _one_run_at_a_time, run_trial

PAID, FREE = "paid run", "free update"
HUNDRED = Decimal(100)
PENNY = Decimal("0.01")
LAST_REPORT_SUFFIX = ".trial-last-report"


@dataclass(frozen=True)
class Daily:
    kind: str  # PAID or FREE
    why: str  # why this kind
    as_of: date
    report: tuple[str, ...]
    stopped: tuple[str, ...] = ()
    run_id: int | None = None
    cost: Decimal | None = None
    problem: str | None = None  # something the owner must look at (exit not OK)


def paid_run_allowed(db: Path, trial_config: TrialConfig) -> tuple[bool, str]:
    """Whether today's step may be a paid run, and why not when it may not."""
    if stop_path(db).exists():
        return False, "the trial stopped early: no paid run until the owner says so"
    store, marker = open_trial_db_read_only(db)
    try:
        check_budget(store, marker, trial_config)
    except BudgetSpent as exc:  # any other refusal is raised as it is
        return False, f"{exc} (free updates continue)"
    finally:
        store.conn.close()
    return True, "the budget allows another paid run"


def _money(amount: Decimal) -> str:
    q = amount.quantize(PENNY)
    return f"-£{-q:,}" if q < 0 else f"£{q:,}"


def _day(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def plain_report(
    book: Book,
    provider: Any,
    setup: Setup,
    day: date,
    since: date | None,
    placed_now: tuple = (),
) -> list[str]:
    """In plain words: what was bought or sold after ``since`` up to ``day``, what is
    waiting, and the account value with its change since the start. Simulated."""

    def after(d: date | None) -> bool:
        return d is not None and d <= day and (since is None or d > since)

    lines = [f"Simulated paper trial, prices to {_day(day)} (no real order, no broker)."]
    if placed_now:
        lines.append("Placed by this run, without human approval:")
        for p in placed_now:
            o = p.order
            if p.is_entry:
                lines.append(
                    f"  buy {o.qty} {o.symbol} at {o.entry_price} {o.currency} or lower, "
                    f"stop {o.stop}, target {o.target}"
                )
            else:
                lines.append(f"  sell all {o.symbol} at the next open (an exit)")
    bought = [t for t in book.trades if t.result and after(t.result.entry_date)]
    bought = [t for t in bought if t.status in (Status.OPEN, Status.CLOSED)]
    sold = [t for t in book.with_status(Status.CLOSED) if after(t.exit_date)]
    cancelled = [t for t in book.with_status(Status.LIMIT_CANCELLED) if after(t.result.entry_date)]
    lines.append("Bought: " + ("nothing." if not bought else ""))
    for t in bought:
        o, r = t.entry.order, t.result
        lines.append(
            f"  {t.qty} {o.symbol} at {r.entry_price} {o.currency} on {_day(r.entry_date)}, "
            f"{_money(t.paid)} with estimated costs"
        )
    lines.append("Sold: " + ("nothing." if not sold else ""))
    for t in sold:
        o = t.entry.order
        how = "an exit order" if t.exited_by_order else t.result.ended.value.replace("_", " ")
        with localcontext(CONTEXT):
            gain = t.received - t.paid
        word = "gain" if gain >= 0 else "loss"
        lines.append(
            f"  {t.qty} {o.symbol} at {t.exit_price} {o.currency} on {_day(t.exit_date)} "
            f"({how}): a {word} of {_money(abs(gain))} after estimated costs"
        )
    for t in cancelled:
        o = t.entry.order
        lines.append(f"  Not bought: {o.symbol}, {t.cancelled}")
    waiting = book.with_status(Status.WAITING)
    lines.append(f"Waiting to fill: {len(waiting) or 'nothing'}" + ("." if not waiting else ""))
    for t in waiting:
        o = t.entry.order
        lines.append(
            f"  buy {o.qty} {o.symbol} at {o.entry_price} {o.currency} or lower "
            f"(placed {_day(t.entry.market_as_of)})"
        )
    held = book.with_status(Status.OPEN)
    lines.append(
        f"Holding: {', '.join(f'{t.qty} {t.entry.order.symbol}' for t in held) or 'nothing'}."
    )
    value = account_value(book, provider, setup, day)
    with localcontext(CONTEXT):
        change = value - setup.starting_cash
        pct = change * HUNDRED / setup.starting_cash
    word = "up" if change >= 0 else "down"
    lines.append(
        f"Account value: {_money(value)}, {word} {_money(abs(change))} "
        f"({abs(pct).quantize(PENNY)}%) since the start of {_money(setup.starting_cash)}. "
        "Simulated: costs paid so far taken off (placeholder spreads); positions at "
        "their last close, before the cost of selling."
    )
    return lines


def _last_report(db: Path) -> date | None:
    path = db.with_name(db.name + LAST_REPORT_SUFFIX)
    return date.fromisoformat(path.read_text().strip()) if path.exists() else None


def _keep(db: Path, day: date, lines: list[str]) -> None:
    """Kept beside the database; a later report for the same day never replaces one."""
    folder = db.parent / "reports"
    folder.mkdir(mode=0o700, exist_ok=True)
    n = 1
    while True:
        name = f"{db.stem}-{day.isoformat()}{'' if n == 1 else f'-{n}'}.txt"
        try:
            fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    mark = db.with_name(db.name + LAST_REPORT_SUFFIX)
    fd = os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(day.isoformat() + "\n")


def _report(
    db: Path, data_dir: Path, setup: Setup, upto: dict[str, date], run_id: int | None
) -> list[str]:
    store, marker = open_trial_db_read_only(db)
    try:
        store.conn.execute("BEGIN")
        placed = placed_orders(store, marker.last_copied_run_id)
        provider = FileDataProvider(data_dir)
        book = simulate_book(placed, provider, setup, upto)
        now = tuple(p for p in placed if p.run_id == run_id) if run_id is not None else ()
        day = upto[BASE_MARKET]
        lines = plain_report(book, provider, setup, day, _last_report(db), now)
    finally:
        store.conn.close()
    _keep(db, day, lines)
    return lines


def free_update(
    db: Path,
    *,
    data_dir: Path,
    configs: Configs,
    trial_config: TrialConfig,
    import_prices: Callable[[], None],
    clock: Callable[[], datetime],
    ledger_config: Path,
    why: str,
) -> Daily:
    """Prices, the simulated account and the early stop: no analyst, no cost."""
    db = Path(db)
    store, _ = open_trial_db(db)
    store.conn.close()
    check_not_closed(db)
    with _one_run_at_a_time(db.resolve()):
        check_not_closed(db)  # again, under the lock: a close may have just finished
        import_prices()
        setup = trial_setup(configs, trial_config, ledger_config)
        day = default_as_of(clock().astimezone(configs.proposer.zone).date(), configs.calendar)
        upto = {
            m: (day if m == BASE_MARKET else session_on_or_before(setup.calendars[m], day))
            for m in MARKETS
        }
        store, marker = open_trial_db_read_only(db)
        try:
            placed = placed_orders(store, marker.last_copied_run_id)
            provider = FileDataProvider(data_dir)
            # A missing close for an open or waiting trade is refused by the simulator
            # (SimulationError: "no bar on <day>, a trading day"), never valued stale.
            reasons = early_stop_reasons(
                store, marker, placed, provider, setup, day, trial_config.max_cost_per_run
            )
        finally:
            store.conn.close()
        stopped: tuple[str, ...] = ()
        if reasons and not stop_path(db).exists():  # said once, on the day it stops
            write_stop(db, reasons, clock())
            stopped = tuple(reasons)
        lines = _report(db, data_dir, setup, upto, None)
    return Daily(FREE, why, day, tuple(lines), stopped)


def daily(
    db: Path,
    *,
    data_dir: Path,
    configs: Configs,
    trial_config: TrialConfig,
    client: Callable[[], Any],
    import_prices: Callable[[], None],
    clock: Callable[[], datetime],
    ledger_config: Path,
    account_factory=SimulatedAccount,
) -> Daily:
    db = Path(db)
    store, _ = open_trial_db(db)  # refuses a database that is not a trial
    store.conn.close()
    check_not_closed(db)
    allowed, why = paid_run_allowed(db, trial_config)
    free = dict(
        data_dir=data_dir,
        configs=configs,
        trial_config=trial_config,
        import_prices=import_prices,
        clock=clock,
        ledger_config=ledger_config,
    )
    if not allowed:
        return free_update(db, **free, why=why)
    try:
        done = run_trial(
            db,
            data_dir=data_dir,
            configs=configs,
            trial_config=trial_config,
            analyst="live",
            client=client,
            account_factory=account_factory,
            import_prices=import_prices,
            clock=clock,
            ledger_config=ledger_config,
        )
    except (TrialRefused, PipelineRefused) as exc:
        # the account is still followed and reported; the refusal is said, not hidden
        problem = f"paid run refused: {exc}"
        update = free_update(db, **free, why=problem)
        stopped = update.stopped
        if not stopped and (stop := read_stop(db)) is not None:  # the run wrote it today
            stopped = tuple(stop.get("reasons", ()))
        return replace(update, stopped=stopped, problem=problem)
    record = done.result
    a = record.analyst
    paid = Daily(
        PAID,
        why,
        record.run.started_at.date(),
        (),
        done.stopped,
        record.run.id,
        None if a is None else a.estimated_cost,
    )
    try:
        setup = trial_setup(configs, trial_config, ledger_config)
        store, _ = open_trial_db_read_only(db)
        try:
            pipeline = store.get_pipeline_run(record.run.id)
        finally:
            store.conn.close()
        upto = run_dates(pipeline.as_of, pipeline.market_dates)
        lines = _report(db, data_dir, setup, upto, record.run.id)
    except (
        SimulationError,
        TrialRefused,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        ArithmeticError,
    ) as exc:  # the run is made and paid for: still say so, with its cost and stops
        return replace(paid, problem=f"the report could not be made: {exc!r}")
    return replace(paid, as_of=pipeline.as_of, report=tuple(lines))


def spent(db: Path, trial_config: TrialConfig):
    store, marker = open_trial_db_read_only(db)
    try:
        return trial_spend(store, marker, trial_config)
    finally:
        store.conn.close()
