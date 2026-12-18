"""What the local Trial page shows (docs/trial.md, section 3): read only, every figure
simulated with paper money.

The book is the same one the runner simulates (``trial/book.py``), as of the last trial
run's dates. Results are in pounds after estimated costs first, then before costs; R is
worked out from the trade itself (its fill, its exit or its last close, and its planned
risk per share), as the outcome ledger does, so a trade closed by a passed exit uses that
exit's price.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.ledger.models import CONTEXT
from finaethrex.markets import BASE_MARKET
from finaethrex.store import Store
from finaethrex.trial.book import (
    Book,
    Placed,
    Setup,
    SimulationError,
    Status,
    Trade,
    _Data,
    _pounds,
    account_value,
    own_runs,
    placed_orders,
    run_dates,
    simulate_book,
)
from finaethrex.trial.budget import Spend, trial_spend
from finaethrex.trial.config import TrialConfig
from finaethrex.trial.corrections import Correction, mark_for
from finaethrex.trial.db import Marker
from finaethrex.trial.index_mix import IndexMix, index_mix
from finaethrex.trial.record import read_stop
from finaethrex.trial.updated import latest_upto

HUNDRED = Decimal(100)
PERIOD_DAYS = 84  # docs/trial.md, section 2: at least 12 weeks
TRADES_TO_JUDGE = 30
NOTICE = "Simulated with paper money. Too few trades to judge accuracy until 30 are closed."
NO_VERDICT = (
    "No figure is a verdict before the measurement period ends; the first days show the "
    "mechanics only."
)


@dataclass(frozen=True)
class Result:
    """A trade's result: in pounds, in R and in percent of what was paid (in pounds),
    after estimated costs and before."""

    pounds_after: Decimal
    pounds_before: Decimal
    r_after: Decimal
    r_before: Decimal
    pct_after: Decimal
    pct_before: Decimal


@dataclass(frozen=True)
class Row:
    symbol: str
    market: str
    currency: str
    qty: int
    placed: date  # the run's date in its market
    limit: Decimal
    stop: Decimal
    target: Decimal
    entry_date: date | None = None
    entry_price: Decimal | None = None
    exit_date: date | None = None  # closed: the sale; open: the last close
    exit_price: Decimal | None = None
    how: str | None = None  # how it closed, or why it did not fill
    result: Result | None = None
    undecided: bool = False
    note: str | None = None  # a mark about the order's own inputs (trial/corrections.py)
    paid: Decimal | None = None  # pounds, the buy with its estimated costs; None: not bought


@dataclass(frozen=True)
class Proposals:
    entries_placed: int  # treated as placed without human approval
    exits_placed: int
    blocked: int  # the gate's verdict was not PASS
    too_small: int  # sized to zero whole shares
    too_small_symbols: tuple[str, ...]
    blocked_entries: int = 0  # entries sized, then blocked by the gate

    @property
    def too_small_rate(self) -> Decimal | None:
        """The share of the entries that got as far as sizing that came to zero shares,
        in percent: those placed, those sized and then blocked, and those sized to zero."""
        total = self.entries_placed + self.blocked_entries + self.too_small
        if total == 0:
            return None
        with localcontext(CONTEXT):
            return Decimal(self.too_small) * HUNDRED / Decimal(total)


@dataclass(frozen=True)
class TrialView:
    started: date | None  # the first run's as_of
    upto: dict[str, date] | None
    runs: int
    starting_cash: Decimal
    cash: Decimal
    value: Decimal
    waiting: tuple[Row, ...]
    open: tuple[Row, ...]
    closed: tuple[Row, ...]
    cancelled_at_fill: tuple[Row, ...]
    never_filled: dict[str, int]
    proposals: Proposals
    spend: Spend
    trial_config: TrialConfig
    stop: dict | None
    placeholder_spreads: bool
    spreads: dict[str, Decimal]  # full width, by market, as config/ledger.toml sets them
    index: IndexMix | None = None  # the index mix over the same days; None: not asked for

    @property
    def period_end_earliest(self) -> date | None:
        return None if self.started is None else self.started + timedelta(days=PERIOD_DAYS)

    @property
    def change_pct(self) -> Decimal:
        with localcontext(CONTEXT):
            return (self.value - self.starting_cash) * HUNDRED / self.starting_cash

    @property
    def closed_count(self) -> int:
        """Closed trades towards the 30: a close not yet checked against the limits (its
        fill is past the day both markets' prices reach) may still be cancelled."""
        return sum(1 for r in self.closed if not r.undecided)

    @property
    def closed_unchecked(self) -> int:
        return sum(1 for r in self.closed if r.undecided)


def _result(t: Trade, sale_price: Decimal, sale_day: date, data: _Data, setup: Setup) -> Result:
    """As if sold at ``sale_price`` on ``sale_day``, after the sale's estimated cost."""
    o, r = t.entry.order, t.result
    qty = Decimal(t.qty)
    risk = o.entry_price - o.stop
    with localcontext(CONTEXT):
        got = sale_price * (1 - t.costs.sell_pct / HUNDRED)
        paid = r.entry_price * (1 + t.costs.buy_pct / HUNDRED)
        received = _pounds(qty * got, t.entry, sale_day, data, setup.limits)
        bought = _pounds(qty * r.entry_price, t.entry, r.entry_date, data, setup.limits)
        before = _pounds(qty * sale_price, t.entry, sale_day, data, setup.limits) - bought
        return Result(
            pounds_after=received - t.paid,
            pounds_before=before,
            r_after=(got - paid) / risk,
            r_before=(sale_price - r.entry_price) / risk,
            pct_after=(received - t.paid) * HUNDRED / t.paid,
            pct_before=before * HUNDRED / bought,
        )


def _row(t: Trade, **kw: Any) -> Row:
    o = t.entry.order
    return Row(
        symbol=o.symbol,
        market=t.entry.market,
        currency=o.currency,
        qty=t.qty,
        placed=t.entry.market_as_of,
        limit=o.entry_price,
        stop=o.stop,
        target=o.target,
        **kw,
    )


def _rows(
    book: Book, data: _Data, setup: Setup, note: Callable[[Placed], str | None] = lambda p: None
) -> dict[Status, tuple[Row, ...]]:
    out: dict[Status, list[Row]] = {s: [] for s in Status}
    for t in book.trades:
        r = t.result
        if t.status is Status.OPEN:
            row = _row(
                t,
                entry_date=r.entry_date,
                entry_price=r.entry_price,
                exit_date=r.mark_date,
                exit_price=r.mark_price,
                result=_result(t, r.mark_price, r.mark_date, data, setup),
                undecided=t.undecided,
                paid=t.paid,
            )
        elif t.status is Status.CLOSED:
            how = "exit order" if t.exited_by_order else r.ended.value.replace("_", " ")
            row = _row(
                t,
                entry_date=r.entry_date,
                entry_price=r.entry_price,
                exit_date=t.exit_date,
                exit_price=t.exit_price,
                how=how,
                result=_result(t, t.exit_price, t.exit_date, data, setup),
                undecided=t.undecided,
                paid=t.paid,
            )
        elif t.status is Status.LIMIT_CANCELLED:
            row = _row(t, entry_date=r.entry_date, how=t.cancelled)
        else:
            row = _row(t, how=t.status.value.replace("_", " "))
        out[t.status].append(replace(row, note=note(t.entry)))
    return {s: tuple(rows) for s, rows in out.items()}


def _proposals(store: Store, marker: Marker, placed: tuple) -> Proposals:
    runs = own_runs(store, marker.last_copied_run_id)
    too_small: list[str] = []
    blocked = blocked_entries = 0
    for run_id in runs:
        row = store.conn.execute(
            "SELECT result_json FROM proposer_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is not None:
            for s in json.loads(row[0]).get("skipped", []):
                if s.get("reason") == "size_zero":
                    too_small.append(s.get("symbol", "?"))
        blocked += store.conn.execute(
            "SELECT COUNT(*) FROM proposals p WHERE p.run_id = ? AND COALESCE(("
            " SELECT v.decision FROM risk_verdicts v WHERE v.proposal_id = p.id"
            " ORDER BY v.id LIMIT 1), '') != 'PASS'",
            (run_id,),
        ).fetchone()[0]
        blocked_entries += store.conn.execute(
            "SELECT COUNT(*) FROM proposals p WHERE p.run_id = ? AND p.intent = 'entry'"
            " AND COALESCE((SELECT v.decision FROM risk_verdicts v WHERE v.proposal_id = p.id"
            " ORDER BY v.id LIMIT 1), '') != 'PASS'",
            (run_id,),
        ).fetchone()[0]
    return Proposals(
        entries_placed=sum(1 for p in placed if p.is_entry),
        exits_placed=sum(1 for p in placed if not p.is_entry),
        blocked=blocked,
        too_small=len(too_small),
        too_small_symbols=tuple(too_small),
        blocked_entries=blocked_entries,
    )


def trial_view(
    store: Store,
    marker: Marker,
    provider: Any,
    setup: Setup,
    trial_config: TrialConfig,
    db: Path,
    *,
    corrections: tuple[Correction, ...] = (),
    index_data: Path | None = None,
) -> TrialView:
    """Everything the page shows. ``corrections`` only mark rows. ``index_data`` is the data
    directory to read the index mix from; None leaves it out. Raises
    :class:`SimulationError` when the book cannot be worked out (the page then says so, as
    the runner would stop)."""
    runs = own_runs(store, marker.last_copied_run_id)
    spend = trial_spend(store, marker, trial_config)
    placed = placed_orders(store, marker.last_copied_run_id)
    common = {
        "runs": len(runs),
        "starting_cash": setup.starting_cash,
        "proposals": _proposals(store, marker, placed),
        "spend": spend,
        "trial_config": trial_config,
        "stop": read_stop(db),
        "placeholder_spreads": bool(setup.costs.placeholder_spreads),
        "spreads": dict(setup.costs.spread_pct),
    }
    if not runs:
        return TrialView(
            started=None,
            upto=None,
            cash=setup.starting_cash,
            value=setup.starting_cash,
            waiting=(),
            open=(),
            closed=(),
            cancelled_at_fill=(),
            never_filled={},
            **common,
        )
    first = store.get_pipeline_run(runs[0])
    last = store.get_pipeline_run(runs[-1])
    if first is None or last is None:
        raise SimulationError("a trial run has no pipeline record")
    # the later of the last paid run and the last free update, market by market
    upto = latest_upto(db, run_dates(last.as_of, last.market_dates))
    book = simulate_book(placed, provider, setup, upto)
    london = upto[BASE_MARKET]
    data = _Data(provider, (t.entry.symbol for t in book.trades), max(upto.values()))

    def note(p: Placed) -> str | None:
        return mark_for(corrections, marker.created_at, p.run_id, p.proposal_id, p.symbol)

    rows = _rows(book, data, setup, note)
    return TrialView(
        started=first.as_of,
        upto=upto,
        cash=book.cash,
        value=account_value(book, provider, setup, london),
        index=(
            None
            if index_data is None
            else index_mix(provider, index_data, setup.calendars, first.as_of, upto)
        ),
        waiting=rows[Status.WAITING],
        open=rows[Status.OPEN],
        closed=rows[Status.CLOSED],
        cancelled_at_fill=rows[Status.LIMIT_CANCELLED],
        never_filled={
            "not filled": len(rows[Status.NOT_FILLED]),
            "cancelled before a fill (opened at or below the stop)": len(rows[Status.CANCELLED]),
            "replaced by a later order": len(rows[Status.REPLACED]),
        },
        **common,
    )
