"""The trial's current state as text, until the Trial page (T4) exists.

Read only: the same book the runner simulates, as of the last trial run's dates. Every
figure is simulated with paper money; nothing here is an order, a fill or a holding.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.ledger.models import CONTEXT
from finaethrex.markets import BASE_MARKET
from finaethrex.store import Store
from finaethrex.trial.book import (
    Book,
    Setup,
    SimulationError,
    Status,
    _Data,
    _pounds,
    account_value,
    own_runs,
    placed_orders,
    run_dates,
    simulate_book,
)
from finaethrex.trial.db import Marker
from finaethrex.trial.updated import latest_upto

PENNY = Decimal("0.01")


def _money(amount: Decimal) -> str:
    return f"£{amount.quantize(PENNY):,}"


def _signed(amount: Decimal) -> str:
    q = amount.quantize(PENNY)
    return f"+£{q:,}" if q >= 0 else f"-£{-q:,}"


def book_lines(book: Book, provider: Any, setup: Setup, day: date) -> list[str]:
    """The book on ``day`` (the London date): cash, waiting orders, open positions,
    closed trades and the account value, all in pounds unless a price says otherwise."""
    lines = [
        "SIMULATED with paper money: no broker, no real order.",
        f"As of: {', '.join(f'{m} {d.isoformat()}' for m, d in sorted(book.upto.items()))}",
        f"Simulated cash: {_money(book.cash)} (started at {_money(book.starting_cash)})",
    ]
    waiting = book.with_status(Status.WAITING)
    lines.append(f"Simulated waiting orders: {len(waiting)}")
    for t in waiting:
        o = t.entry.order
        lines.append(
            f"  {o.symbol} buy {o.qty} at {o.entry_price} {o.currency}, "
            f"stop {o.stop}, target {o.target} (placed {t.entry.market_as_of.isoformat()})"
        )
    data = _Data(provider, (), day)
    held = book.with_status(Status.OPEN)
    lines.append(f"Simulated open positions: {len(held)}")
    for t in held:
        o, r = t.entry.order, t.result
        # As if sold at the last close, less the sale's cost, as a closed trade is.
        with localcontext(CONTEXT):
            sale = Decimal(t.qty) * r.mark_price * (1 - t.costs.sell_pct / 100)
        now = _pounds(sale, t.entry, day, data, setup.limits)
        lines.append(
            f"  {o.symbol} {t.qty} bought {r.entry_date.isoformat()} at {r.entry_price} "
            f"{o.currency}, last close {r.mark_price} ({r.mark_date.isoformat()}), "
            f"stop {o.stop}, target {o.target}: {_signed(now - t.paid)} after costs"
            + (" (limits not yet checked: prices incomplete)" if t.undecided else "")
        )
    closed = book.with_status(Status.CLOSED)
    lines.append(f"Simulated closed trades: {len(closed)}")
    for t in closed:
        o = t.entry.order
        how = "exit order" if t.exited_by_order else t.result.ended.value
        lines.append(
            f"  {o.symbol} {t.qty} bought {t.result.entry_date.isoformat()} at "
            f"{t.result.entry_price}, sold {t.exit_date.isoformat()} at {t.exit_price} "
            f"{o.currency} ({how}): {_signed(t.received - t.paid)} after costs"
        )
    stopped = book.with_status(Status.LIMIT_CANCELLED)
    lines.append(f"Simulated orders cancelled at the fill: {len(stopped)}")
    for t in stopped:
        o = t.entry.order
        lines.append(
            f"  {o.symbol} buy {o.qty} at {o.entry_price} {o.currency} "
            f"(placed {t.entry.market_as_of.isoformat()}): {t.cancelled}"
        )
    gone = {
        s: len(book.with_status(s)) for s in (Status.NOT_FILLED, Status.CANCELLED, Status.REPLACED)
    }
    lines.append(
        "Simulated entries that never filled: "
        + ", ".join(f"{n} {s.value.replace('_', ' ')}" for s, n in gone.items())
    )
    lines.append(f"Simulated account value: {_money(account_value(book, provider, setup, day))}")
    return lines


def state_lines(
    store: Store, marker: Marker, provider: Any, setup: Setup, db: Path | None = None
) -> list[str]:
    runs = own_runs(store, marker.last_copied_run_id)
    if not runs:
        return [
            "SIMULATED with paper money: no broker, no real order.",
            "No trial run has finished yet.",
            f"Simulated cash: {_money(setup.starting_cash)}",
        ]
    record = store.get_pipeline_run(runs[-1])
    if record is None:
        raise SimulationError(f"trial run {runs[-1]} has no pipeline record")
    # the later of the last paid run and the last free update, market by market
    upto = latest_upto(db, run_dates(record.as_of, record.market_dates))
    placed = placed_orders(store, marker.last_copied_run_id)
    book = simulate_book(placed, provider, setup, upto)
    lines = book_lines(book, provider, setup, upto[BASE_MARKET])
    lines.insert(1, f"Trial runs finished: {len(runs)}, the last is run {runs[-1]}")
    return lines
