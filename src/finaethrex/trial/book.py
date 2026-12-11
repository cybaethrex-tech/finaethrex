"""The trial's simulated account (docs/trial.md, section 1): what the gate believes.

Everything here is worked out again, each time, from three things only:

* the trial's own placed orders: every proposal with a PASS verdict in a run that
  succeeded after the copy (``run_id > last_copied_run_id``). Copied real rows (orders,
  approvals, fills, snapshots, and every proposal of a copied run) are never read;
* the stored daily prices and exchange rates, cut at the dates being evaluated;
* the trial's starting cash, the ledger's rules and its estimated costs.

Nothing is kept between runs. (A price revision small enough to pass the
ledger's split check could still change a past fill; the stored states keep what the
gate actually saw.) Each entry is simulated by the
outcome ledger's engine (``finaethrex.ledger.simulate``): a limit buy that fills only when
a later session trades through the limit within 5 sessions, a stop on a touch, a target
when traded through, a time stop after 63 sessions, costs on each leg. On top of it:

* **An exit** the gate passed is a sell of the whole holding at the open of the first
  session after its run finished, unless the stop or target ended the trade first.
* **A replaced order.** A new entry for a symbol whose earlier order is still waiting
  to fill replaces it: the earlier one is cancelled at the new one's run.
* **Cash** is the starting cash, less each filled buy and plus each sale, in pounds at
  the stored rate of the leg's own day, after estimated costs.
* **A fill that would break a limit is cancelled (T3b).** A waiting order takes no
  position slot and adds no foreign exposure at the gate, so several could fill into a
  book over a limit. The fills are therefore taken again in order (fill day, London
  before New York, then the order the gate checked them), each against the book just
  before it: a fill that would take the open positions past ``max_open_positions``, the
  foreign holdings past ``max_foreign_exposure_pct`` of equity, or cash below
  ``min_cash_buffer_pct`` of equity is cancelled instead, and recorded as
  "cancelled: would break <limit>". On the safe side, a holding that ends on the fill
  day still counts as held, and its sale is not yet cash. Equity is that cash plus each
  holding at its last close before the fill day (a holding bought that day at its
  cost); the new fill counts at its cost after estimated costs. A foreign holding is
  valued at the stored rate of its last close's day: without one (more than 5 weekdays
  old), the account is unknown and the run stops, as for a missing bar. A fill is
  decided only once every market's prices are complete for its day, so a fill found
  later in a market whose prices were behind can never come before a fill already
  decided. Until then it is held, undecided (its slot and cost counted, so the gate
  never passes a second entry for it); it can only be cancelled later, never added back.

The gate's account (:func:`gate_account`) is that cash less the most each waiting order
could cost (as the gate itself debited it), the open trades at their last close,
start-of-day equity as the gate measures it, no result yet today (a trial run starts
before either market opens), the trial's own orders placed today and this week, and the
run's exchange rates.

A trade that cannot be simulated (a missing bar, revised prices, a missing rate) raises
:class:`SimulationError`: the account is unknown, so the run stops, never guesses.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from finaethrex.account import AccountUnavailable, day_window, week_window
from finaethrex.data.fx import FxRate, mark_rate, mark_rates
from finaethrex.ledger import Costs, Ended, Rules, Terms, TradeResult, simulate
from finaethrex.ledger.build import earliest_fill
from finaethrex.ledger.costs import CostSettings, trade_costs
from finaethrex.ledger.models import CONTEXT
from finaethrex.markets import BASE_MARKET, MARKETS
from finaethrex.risk import AccountState, Decision, ExchangeRate, Order, Position, RiskLimits
from finaethrex.risk.fx import Conversion, conversions, equity_for_risk
from finaethrex.screener import TradingCalendar
from finaethrex.store import RunStatus, Store

ONE = Decimal(1)
HUNDRED = Decimal(100)
MAX_SEARCH_DAYS = 31
# A rate carried to a day it was not published on may be at most this old (docs/trial.md,
# section 2); older stops the simulation rather than guess.
MAX_CARRY_WEEKDAYS = 5
CLOSED = frozenset({Ended.TARGET, Ended.TARGET_GAP, Ended.STOP, Ended.STOP_GAP, Ended.TIME_LIMIT})


class SimulationError(AccountUnavailable):
    """The simulated account cannot be worked out: the run stops rather than guess."""


@dataclass(frozen=True)
class Placed:
    """One order of the trial's own, treated as placed without human approval."""

    proposal_id: int
    run_id: int
    order: Order
    market: str
    placed_at: datetime  # the proposal's time: when the gate passed it
    run_finished_at: datetime
    market_as_of: date  # the run's date in this market
    reference_date: date | None
    reference_price: Decimal | None

    @property
    def symbol(self) -> str:
        return self.order.symbol

    @property
    def is_entry(self) -> bool:
        return self.order.intent == "entry"


class Status(StrEnum):
    WAITING = "waiting"  # the entry window is still running
    OPEN = "open"
    CLOSED = "closed"
    NOT_FILLED = "not_filled"
    CANCELLED = "cancelled"  # opened at or below the stop before any fill
    REPLACED = "replaced"  # a later entry for the symbol replaced it before it filled
    LIMIT_CANCELLED = "limit_cancelled"  # its fill would have broken a limit (T3b)


@dataclass(frozen=True)
class Trade:
    entry: Placed
    status: Status
    result: TradeResult | None
    costs: Costs
    exit_order: Placed | None = None  # the passed exit that closed or will close it
    exited_by_order: bool = False  # closed at the open by that exit
    exit_date: date | None = None
    exit_price: Decimal | None = None
    paid: Decimal | None = None  # pounds, the buy after costs
    received: Decimal | None = None  # pounds, the sale after costs
    cancelled: str | None = None  # "cancelled: would break <limit>" (LIMIT_CANCELLED)
    undecided: bool = False  # filled and held, but not yet checked against the limits

    @property
    def qty(self) -> int:
        return self.entry.order.qty


@dataclass(frozen=True)
class Book:
    starting_cash: Decimal
    trades: tuple[Trade, ...]
    upto: Mapping[str, date]

    @property
    def cash(self) -> Decimal:
        """Settled cash in pounds: every filled buy paid, every sale received."""
        with localcontext(CONTEXT):
            out = self.starting_cash
            for t in self.trades:
                out -= t.paid or 0
                out += t.received or 0
            return out

    def with_status(self, *statuses: Status) -> tuple[Trade, ...]:
        return tuple(t for t in self.trades if t.status in statuses)


@dataclass(frozen=True)
class Setup:
    """What the simulation needs besides the store and the data."""

    starting_cash: Decimal
    limits: RiskLimits
    rules: Rules
    costs: CostSettings
    calendars: Mapping[str, TradingCalendar]
    zone: ZoneInfo  # the proposer's: London's day and week


# the trial's own placed orders -----------------------------------------------------------


def own_runs(store: Store, last_copied_run_id: int) -> tuple[int, ...]:
    """The trial's own runs that succeeded, oldest first."""
    rows = store.conn.execute(
        "SELECT id FROM runs WHERE id > ? AND status = ? ORDER BY id",
        (last_copied_run_id, RunStatus.SUCCEEDED.value),
    ).fetchall()
    return tuple(r[0] for r in rows)


def placed_orders(
    store: Store, last_copied_run_id: int, before: datetime | None = None
) -> tuple[Placed, ...]:
    """Every proposal of the trial's own succeeded runs whose verdict was PASS, in the
    order the gate checked them. Copied runs are never read. ``before``: only runs that
    finished before it."""
    out = []
    for run_id in own_runs(store, last_copied_run_id):
        run = store.get_run(run_id)
        if before is not None and run.finished_at >= before:
            continue
        record = store.get_pipeline_run(run_id)
        if record is None:
            raise SimulationError(f"trial run {run_id} has no pipeline record")
        for p in store.get_proposals(run_id):
            # The proposer's verdict, read directly: never the approval, order or fill
            # tables, which the copy holds for the real account.
            first = store.conn.execute(
                "SELECT decision FROM risk_verdicts WHERE proposal_id = ? ORDER BY id LIMIT 1",
                (p.id,),
            ).fetchone()
            if first is None or first[0] != Decision.PASS.value:
                continue
            if p.market not in MARKETS:
                raise SimulationError(f"proposal {p.id} ({p.order.symbol}) has no known market")
            out.append(
                Placed(
                    proposal_id=p.id,
                    run_id=run_id,
                    order=p.order,
                    market=p.market,
                    placed_at=p.created_at,
                    run_finished_at=run.finished_at,
                    market_as_of=record.market_dates.get(p.market, record.as_of),
                    reference_date=p.reference_date,
                    reference_price=p.reference_price,
                )
            )
    return tuple(out)


# simulating them -------------------------------------------------------------------------


def first_session(calendar: TradingCalendar, market: str, after: date, finished: datetime) -> date:
    """The first session after ``after`` whose open is after ``finished``: the first day
    an order placed by that run could trade (the ledger's own rule)."""
    try:
        return earliest_fill(calendar, market, after, finished)
    except ValueError as exc:
        raise SimulationError(str(exc)) from None


def previous_session(calendar: TradingCalendar, day: date) -> date:
    for _ in range(MAX_SEARCH_DAYS):
        day -= timedelta(days=1)
        if calendar.is_trading_day(day):
            return day
    raise SimulationError(f"no trading day within {MAX_SEARCH_DAYS} days before {day}")


def session_on_or_before(calendar: TradingCalendar, day: date) -> date:
    return day if calendar.is_trading_day(day) else previous_session(calendar, day)


def _terms(p: Placed, calendar: TradingCalendar) -> Terms:
    o = p.order
    if p.reference_date is None or p.reference_price is None:
        raise SimulationError(f"{p.symbol} (proposal {p.proposal_id}) has no reference price")
    try:
        return Terms(
            reference_date=p.reference_date,
            reference_price=p.reference_price,
            as_of=p.market_as_of,
            earliest_fill=first_session(calendar, p.market, p.market_as_of, p.run_finished_at),
            limit=o.entry_price,
            stop=o.stop,
            target=o.target,
        )
    except ValueError as exc:
        raise SimulationError(f"{p.symbol} (proposal {p.proposal_id}): {exc}") from None


class _Data:
    """The bars and rates the simulation reads, loaded once, cut at ``upto``."""

    def __init__(self, provider: Any, symbols: Iterable[str], upto: date) -> None:
        self.provider = provider
        self.upto = upto
        try:
            self.bars = dict(provider.bars(sorted(set(symbols)), upto))
        except (ValueError, KeyError) as exc:  # DataError and UnknownSymbol are ValueErrors
            raise SimulationError(
                f"the prices of the trial's trades cannot be read: {exc}"
            ) from None
        self._rates: dict[str, tuple] = {}

    def rate(self, pair: str, day: date) -> Decimal:
        if pair not in self._rates:
            try:
                self._rates[pair] = tuple(self.provider.fx_rates(pair, self.upto))
            except (ValueError, KeyError) as exc:
                raise SimulationError(f"the {pair} rates cannot be read: {exc}") from None
        found = mark_rate(self._rates[pair], pair, day, max_age=MAX_CARRY_WEEKDAYS)
        if found is None:
            raise SimulationError(f"no {pair} rate on or before {day}")
        if found.stale:
            raise SimulationError(f"the {pair} rate for {day} is from {found.date}, too old")
        return found.rate


def _run(terms: Terms, p: Placed, data: _Data, setup: Setup, costs: Costs, to: date):
    result = simulate(
        terms, data.bars.get(p.symbol, ()), setup.calendars[p.market], setup.rules, costs, to
    )
    if result.ended is Ended.NOT_SIMULATED:
        raise SimulationError(f"{p.symbol} (proposal {p.proposal_id}): {result.reason}")
    return result


def _bar_on(data: _Data, p: Placed, day: date):
    found = [b for b in data.bars.get(p.symbol, ()) if b.date == day]
    if len(found) != 1:
        raise SimulationError(f"{p.symbol}: no single bar on {day} for its exit at the open")
    b = found[0]
    if not (0 < b.low <= b.open <= b.high):
        raise SimulationError(f"{p.symbol}: the bar on {day} has an open outside its range")
    return b


def _pounds(amount: Decimal, p: Placed, day: date, data: _Data, limits: RiskLimits) -> Decimal:
    currency = p.order.currency
    if currency == limits.base_currency:
        return amount
    rate = data.rate(limits.base_currency + currency, day)
    with localcontext(CONTEXT):
        return amount / rate


def simulate_book(
    placed: Sequence[Placed], provider: Any, setup: Setup, upto: Mapping[str, date]
) -> Book:
    """Every placed entry as it stands on ``upto`` (each market's last date to read)."""
    entries = [p for p in placed if p.is_entry]
    exits = [p for p in placed if not p.is_entry]
    data = _Data(provider, (p.symbol for p in entries), max(upto.values()))
    trades = []
    for i, e in enumerate(entries):
        calendar = setup.calendars[e.market]
        to = upto[e.market]
        costs, _ = trade_costs(
            setup.costs,
            market=e.market,
            currency=e.order.currency,
            base_currency=setup.limits.base_currency,
            fx_conversion_cost_pct=setup.limits.fx_conversion_cost_pct,
        )
        terms = _terms(e, calendar)
        later = next(
            (n for n in entries[i + 1 :] if n.symbol == e.symbol and n.run_id > e.run_id), None
        )
        if later is not None and later.market_as_of <= to:
            at_later = _run(terms, e, data, setup, costs, max(later.market_as_of, e.market_as_of))
            if at_later.ended is Ended.PENDING:
                trades.append(Trade(e, Status.REPLACED, at_later, costs))
                continue
        result = _run(terms, e, data, setup, costs, to)
        exit_order = next(
            (
                x
                for x in exits
                if x.symbol == e.symbol and x.run_id > e.run_id and x.market_as_of <= to
            ),
            None,
        )
        exited_at = None
        if exit_order is not None and result.entry_date is not None:
            at_exit = _run(
                terms, e, data, setup, costs, max(exit_order.market_as_of, e.market_as_of)
            )
            if at_exit.ended is Ended.OPEN:
                exit_day = first_session(
                    calendar, e.market, exit_order.market_as_of, exit_order.run_finished_at
                )
                before = previous_session(calendar, exit_day)
                result = _run(terms, e, data, setup, costs, min(to, before))
                if result.ended is Ended.OPEN and exit_day <= to:
                    exited_at = (exit_day, _bar_on(data, e, exit_day).open)
                elif result.ended is not Ended.OPEN:
                    exit_order = None  # the stop or target came first: the exit sold nothing
            else:
                exit_order = None  # it had already ended: the exit sold nothing
        else:
            exit_order = None
        trades.append(_trade(e, result, costs, exit_order, exited_at, data, setup))
    return Book(setup.starting_cash, _within_limits(trades, data, setup, upto), dict(upto))


# fills that would break a limit (T3b) -----------------------------------------------------

POSITION_COUNT = "position count"
FOREIGN_EXPOSURE = "foreign exposure"
CASH_BUFFER = "cash buffer"
MAX_CLOSED_DAYS = 14  # the longest run of days a market's calendar can be closed
_FILL_ORDER = {m: i for i, m in enumerate((BASE_MARKET, *sorted(set(MARKETS) - {BASE_MARKET})))}


def _held_value(t: Trade, day: date, data: _Data, limits: RiskLimits) -> Decimal:
    """A holding before ``day``'s fills: at its last close before ``day``, or at its cost
    when it was bought that day."""
    if t.result.entry_date >= day:
        return t.paid
    before = [b for b in data.bars.get(t.entry.symbol, ()) if b.date < day]
    if not before:
        raise SimulationError(f"{t.entry.symbol}: no close before {day} to value it")
    last = before[-1]
    with localcontext(CONTEXT):
        amount = Decimal(t.qty) * last.close
    return _pounds(amount, t.entry, last.date, data, limits)


def _complete_through(setup: Setup, upto: Mapping[str, date]) -> date:
    """The last day every market's prices are complete for: the day before each market's
    next session after its date, the earliest of those. A fill after it is not decided
    yet, since a fill found later in another market could come before it."""
    out = []
    for market, day in upto.items():
        calendar = setup.calendars[market]
        nxt = day + timedelta(days=1)
        for _ in range(MAX_CLOSED_DAYS):
            if calendar.is_trading_day(nxt):
                break
            nxt += timedelta(days=1)
        out.append(nxt - timedelta(days=1))
    return min(out)


def _within_limits(
    trades: list[Trade], data: _Data, setup: Setup, upto: Mapping[str, date]
) -> tuple[Trade, ...]:
    limits = setup.limits
    horizon = _complete_through(setup, upto)
    out = list(trades)
    filled = sorted(
        (i for i, t in enumerate(trades) if t.status in (Status.OPEN, Status.CLOSED)),
        key=lambda i: (trades[i].result.entry_date, _FILL_ORDER[trades[i].entry.market], i),
    )
    kept: list[Trade] = []
    for i in filled:
        t = trades[i]
        day = t.result.entry_date
        if day > horizon:
            # Not decided until every market's prices reach its day: a fill found later
            # could come before it. Until then it is held (its slot and cost counted),
            # so it can only ever be cancelled later, never added back. It sorts after
            # every decided fill, so no decision rests on it.
            out[i] = replace(t, undecided=True)
            kept.append(t)
            continue
        with localcontext(CONTEXT):
            cash = setup.starting_cash
            for k in kept:
                cash -= k.paid
                if k.exit_date is not None and k.exit_date < day:
                    cash += k.received
            held = [k for k in kept if k.exit_date is None or k.exit_date >= day]
            values = [(k, _held_value(k, day, data, limits)) for k in held]
            equity = cash + sum((v for _, v in values), Decimal(0))
            broken = []
            symbols = {k.entry.symbol for k in held}
            if t.entry.symbol not in symbols and len(symbols) + 1 > limits.max_open_positions:
                broken.append(POSITION_COUNT)
            if t.entry.order.currency != limits.base_currency:
                foreign = sum(
                    (v for k, v in values if k.entry.order.currency != limits.base_currency),
                    Decimal(0),
                )
                if foreign + t.paid > equity * limits.max_foreign_exposure_pct / 100:
                    broken.append(FOREIGN_EXPOSURE)
            if cash - t.paid < equity * limits.min_cash_buffer_pct / 100:
                broken.append(CASH_BUFFER)
        if broken:
            out[i] = Trade(
                t.entry,
                Status.LIMIT_CANCELLED,
                t.result,
                t.costs,
                cancelled="cancelled: would break " + ", ".join(broken),
            )
        else:
            kept.append(t)
    return tuple(out)


def _trade(e, result, costs, exit_order, exited_at, data, setup) -> Trade:
    limits = setup.limits
    qty = Decimal(e.order.qty)
    if result.ended is Ended.PENDING:
        return Trade(e, Status.WAITING, result, costs, exit_order)
    if result.ended is Ended.NOT_FILLED:
        return Trade(e, Status.NOT_FILLED, result, costs)
    if result.ended is Ended.CANCELLED:
        return Trade(e, Status.CANCELLED, result, costs)
    with localcontext(CONTEXT):
        paid = qty * result.entry_price * (ONE + costs.buy_pct / HUNDRED)
    paid = _pounds(paid, e, result.entry_date, data, limits)
    if exited_at is not None:
        day, price = exited_at
    elif result.ended in CLOSED:
        day, price = result.exit_date, result.exit_price
    else:  # OPEN
        return Trade(e, Status.OPEN, result, costs, exit_order, paid=paid)
    with localcontext(CONTEXT):
        got = qty * price * (ONE - costs.sell_pct / HUNDRED)
    received = _pounds(got, e, day, data, limits)
    return Trade(
        e,
        Status.CLOSED,
        result,
        costs,
        exit_order,
        exited_by_order=exited_at is not None,
        exit_date=day,
        exit_price=price,
        paid=paid,
        received=received,
    )


# the account the gate sees ---------------------------------------------------------------


def run_dates(as_of: date, market_dates: Mapping[str, date]) -> dict[str, date]:
    """Each market's date in a run: London's is the run's as_of."""
    return {m: (as_of if m == BASE_MARKET else market_dates.get(m, as_of)) for m in MARKETS}


def placed_between(placed: Iterable[Placed], start: datetime, end: datetime) -> tuple[Order, ...]:
    return tuple(p.order for p in placed if start <= p.placed_at < end)


def gate_account(
    book: Book,
    placed: Sequence[Placed],
    provider: Any,
    setup: Setup,
    now: datetime,
) -> AccountState:
    """The account the gate checks the trial's next orders against, at ``now``."""
    limits = setup.limits
    london = book.upto[BASE_MARKET]
    rates = _run_rates(provider, limits, book, london, now)
    convs, problems = conversions(rates, limits, now)
    cash = book.cash
    for t in book.with_status(Status.WAITING):
        o = t.entry.order
        conv = (
            Conversion.identity() if o.currency == limits.base_currency else convs.get(o.currency)
        )
        if conv is None:
            raise SimulationError(
                f"the order for {o.symbol} waiting to fill cannot be costed in pounds: "
                + problems.get(o.currency, f"no {limits.base_currency}{o.currency} rate")
            )
        with localcontext(CONTEXT):
            cash -= conv.paid_max(o.entry_price) * o.qty  # as the gate debited it
    positions = []
    for t in book.with_status(Status.OPEN):
        r = t.result
        positions.append(
            Position(
                symbol=t.entry.symbol,
                qty=t.qty,
                last_price=r.mark_price,
                currency=t.entry.order.currency,
                stale=False,  # the engine read every session up to its market's date
                price_date=r.mark_date,
                price_age=0,
            )
        )
    symbols = [p.symbol for p in positions]
    if len(set(symbols)) != len(symbols):
        raise SimulationError(f"a symbol is held twice in the simulation: {sorted(symbols)}")
    today = day_window(now, setup.zone)
    week = week_window(now, setup.zone)
    mine = [p for p in placed if p.placed_at < now]
    state = AccountState(
        cash=cash,
        positions=tuple(sorted(positions, key=lambda p: p.symbol)),
        start_of_day_equity=Decimal(0),
        pnl_today=Decimal(0),  # each run starts before either market opens
        placed_today=placed_between(mine, *today),
        placed_this_week=placed_between(mine, *week),
        fx_rates=rates,
    )
    return replace(state, start_of_day_equity=equity_for_risk(state, limits, now))


def _run_rates(provider, limits, book, london, now) -> tuple[ExchangeRate, ...]:
    """The rates the run marks, as the pipeline's snapshot step keeps them: each
    currency the markets or the trades use, only those the gate takes as fresh now."""
    currencies = {MARKETS[m].currency for m in MARKETS} | {
        t.entry.order.currency for t in book.trades
    }
    marked = mark_rates(
        provider, limits.base_currency, currencies, london, max_age=limits.max_rate_age_weekdays
    )
    found = tuple(
        ExchangeRate(r.pair, r.rate, r.date) for r in marked.values() if isinstance(r, FxRate)
    )
    convs, _ = conversions(found, limits, now)
    return tuple(sorted((r for r in found if r.pair[3:] in convs), key=lambda r: r.pair))


# the daily account value -----------------------------------------------------------------


def account_value(book: Book, provider: Any, setup: Setup, day: date) -> Decimal:
    """Settled cash plus each open trade at its close, in pounds at ``day``'s rate."""
    limits = setup.limits
    data = _Data(provider, (), day)
    value = book.cash
    for t in book.with_status(Status.OPEN):  # a waiting order's cash is still cash
        amount = Decimal(t.qty) * t.result.mark_price
        value += _pounds(amount, t.entry, day, data, limits)
    return value


def daily_values(
    placed: Sequence[Placed], provider: Any, setup: Setup, start: date, end: date
) -> tuple[tuple[date, Decimal], ...]:
    """The account's value at each London close from ``start`` to ``end``. A New York
    holding counts at its last session's close on or before the day."""
    london = setup.calendars[BASE_MARKET]
    out = []
    day = start
    while day <= end:
        if london.is_trading_day(day):
            upto = {m: session_on_or_before(setup.calendars[m], day) for m in MARKETS}
            known = [p for p in placed if p.market_as_of <= upto[p.market]]
            book = simulate_book(known, provider, setup, upto)
            out.append((day, account_value(book, provider, setup, day)))
        day += timedelta(days=1)
    return tuple(out)
