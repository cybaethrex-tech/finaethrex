"""What a proposal would have done if it had been placed (docs/design/outcome-ledger.md,
L3): its stored terms simulated on the data source, with estimated costs, the market's
tracker and the cash rate over the same days, and the figures in pounds.

Unlike the engine (``finaethrex.ledger``, which imports nothing else from finaethrex),
this layer reads the store through its existing methods and the data source, and is
imported only by the dashboard. Display only: nothing here is written anywhere, and
nothing is computed that the approve flow reads. Computed on each request.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.data.benchmarks import (
    BENCHMARKS_DIR,
    PUBLIC_DISPLAY,
    PUBLISHER_ENV,
    cash_for,
    index_for,
    load_benchmarks,
    notice_text,
    series,
)
from finaethrex.data.fx import FxRate, RateRow, mark_rate
from finaethrex.data.provider import DataError
from finaethrex.ledger.costs import CostSettings, trade_costs
from finaethrex.ledger.models import (
    CONTEXT,
    MAX_DIGITS,
    BenchmarkPoint,
    BenchmarkWindow,
    Costs,
    Rules,
    Terms,
    TradeResult,
    Unavailable,
)
from finaethrex.ledger.sim import benchmark_window, simulate
from finaethrex.markets import MARKETS, MarketError, check_listing
from finaethrex.screener.calendar import TradingCalendar

# When each market's regular session opens, in its own zone: a proposal can first be
# placed in a session that opens after its run finished.
OPENS = {"LSE": time(8, 0), "US": time(9, 30)}
MAX_SEARCH_DAYS = 31
HUNDRED = Decimal(100)
ONE = Decimal(1)


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LedgerSetup:
    rules: Rules
    costs: CostSettings
    calendars: Mapping[str, TradingCalendar]
    base_currency: str
    fx_conversion_cost_pct: Decimal  # the risk settings', read only
    max_rate_age_weekdays: int  # the risk settings', read only
    benchmarks_dir: Path
    # The site operator's legal name (FINAETHREX_PUBLISHER), for notices that must name
    # it (SOFR); None when unset. Only this named value, never the process environment.
    publisher: str | None = None
    # Also show benchmarks whose terms allow only private use (a local dashboard started
    # with --private-benchmarks). Off, as on the public demo: only PUBLIC_DISPLAY.
    private_benchmarks: bool = False

    def notice_environ(self) -> Mapping[str, str]:
        """The one setting the benchmarks reader looks up, built where it is used."""
        return {} if self.publisher is None else {PUBLISHER_ENV: self.publisher}


@dataclass(frozen=True)
class BenchmarkLine:
    role: str  # "index" or "cash"
    name: str
    window: BenchmarkWindow | None
    reason: str | None = None  # why there is no window
    notice: str | None = None  # the source's complete notice, shown beside the figure
    stale: str | None = None


@dataclass(frozen=True)
class PoundFigures:
    pair: str
    entry_rate: FxRate | None = None
    exit_rate: FxRate | None = None
    before: Decimal | None = None
    after: Decimal | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Outcome:
    currency: str
    qty: Decimal
    reason: str | None = None  # why it was not simulated at all
    result: TradeResult | None = None
    terms: Terms | None = None
    evaluate_to: date | None = None
    costs: Costs | None = None
    cost_notes: tuple[str, ...] = ()
    profit_before: Decimal | None = None
    profit_after: Decimal | None = None
    pounds: PoundFigures | None = None
    benchmarks: tuple[BenchmarkLine, ...] = ()
    excess_after: Decimal | None = None  # return after costs minus the tracker's
    excess_before: Decimal | None = None


def earliest_fill(
    calendar: TradingCalendar, market: str, after: date, finished_at: datetime
) -> date:
    """The first session after ``after`` whose open (in the market's own zone) is
    strictly after the run finished: the first day the order could have been placed."""
    zone = MARKETS[market].zone
    day = after
    for _ in range(MAX_SEARCH_DAYS):
        day += timedelta(days=1)
        opens = datetime.combine(day, OPENS[market], tzinfo=zone)
        if calendar.is_trading_day(day) and opens > finished_at:
            return day
    raise ValueError(f"no {market} session within {MAX_SEARCH_DAYS} days after {after}")


def _market_as_of(store: Any, run_id: int, market: str, reference: date) -> date:
    """A: the market's data date for the run, as the pipeline recorded it; the reference
    date when the run has no pipeline record."""
    recorded = store.get_pipeline_run(run_id)
    if recorded is None:
        return reference
    day = recorded.market_dates.get(market, recorded.as_of)
    return max(day, reference)


def data_end(data: Any, market: str, today: date) -> date | None:
    """E: the last date with a bar for any of the market's symbols, on or before today.
    A share whose bars stop before it is missing data, not a trade still open."""
    symbols = [i.symbol for i in data.universe(today) if i.market == market]
    ends = [b[-1].date for b in data.bars(symbols, today).values() if b]
    return max(ends, default=None)


def _previous_session(calendar: TradingCalendar, day: date) -> date | None:
    for _ in range(MAX_SEARCH_DAYS):
        day -= timedelta(days=1)
        if calendar.is_trading_day(day):
            return day
    return None


def _point(day: date, level: Decimal) -> BenchmarkPoint:
    """A level rounded to the engine's 15 significant digits: an accrued cash level
    carries 28, and a change over a window is unaffected below the 13th decimal."""
    with localcontext(Context(prec=MAX_DIGITS)):
        return BenchmarkPoint(day, +level)


def benchmark_lines(
    setup: LedgerSetup, market: str, currency: str, result: TradeResult, evaluate_to: date
) -> tuple[BenchmarkLine, ...]:
    """The market's tracker and the cash rate in the trade's currency, over the trade's
    days; each with its reason when there is no figure, never an estimate. Unless the
    setup allows private benchmarks, one whose source's terms do not clearly allow a
    public website is not read at all and says it is not shown on the demo."""
    keys = {"index": market, "cash": currency}
    shown = {
        role
        for role, _ in ROLES
        if setup.private_benchmarks or (role, keys[role]) in PUBLIC_DISPLAY
    }
    hidden = {
        role: BenchmarkLine(role, label, None, NOT_ON_DEMO)
        for role, label in ROLES
        if role not in shown
    }
    if not shown:
        return tuple(hidden[r] for r, _ in ROLES)
    try:
        benchmarks = load_benchmarks(setup.benchmarks_dir, public_only=not setup.private_benchmarks)
    except DataError as exc:
        return tuple(hidden.get(r) or BenchmarkLine(r, n, None, str(exc)) for r, n in ROLES)
    calendar = setup.calendars.get(market)
    start = None if calendar is None else _previous_session(calendar, result.entry_date)
    lines = []
    pickers = (
        lambda: index_for(benchmarks, market),
        lambda: cash_for(benchmarks, currency),
    )
    for (role, label), pick in zip(ROLES, pickers, strict=True):
        if role in hidden:
            lines.append(hidden[role])
            continue
        try:
            b = pick()
        except DataError as exc:
            lines.append(BenchmarkLine(role, label, None, str(exc)))
            continue
        try:
            s = series(
                b,
                evaluate_to,
                setup.calendars.get(b.market),
                max_age=setup.max_rate_age_weekdays,
                environ=setup.notice_environ(),
            )
            notice = notice_text(s, setup.notice_environ())  # stored notices may name {publisher}
        except DataError as exc:
            lines.append(BenchmarkLine(role, b.name, None, str(exc)))
            continue
        window = benchmark_window(s.points(_point, around=start), calendar, result)
        if isinstance(window, Unavailable):
            lines.append(BenchmarkLine(role, b.name, None, window.reason, notice, s.stale))
        else:
            lines.append(BenchmarkLine(role, b.name, window, None, notice, s.stale))
    return tuple(lines)


ROLES = (("index", "the market's index tracker"), ("cash", "the cash rate"))
NOT_ON_DEMO = (
    "not shown on the demo: its source's terms do not clearly allow showing it on a public website"
)


def _rate(rates: Iterable[RateRow], pair: str, day: date, max_age: int) -> FxRate | str:
    rate = mark_rate(tuple(rates), pair, day, max_age=max_age)
    if rate is None:
        return f"no {pair} rate on or before {day}"
    if rate.stale:
        return f"the {pair} rate for {day} is from {rate.date}, {rate.age} weekdays old"
    return rate


def pound_figures(
    qty: Any,
    result: TradeResult,
    costs: Costs,
    rates: Iterable[RateRow],
    pair: str,
    *,
    max_age: int,
) -> PoundFigures:
    """The profit in the account's currency, each leg at the stored rate of its own day
    (``pair`` is base + trade currency: trade currency per unit of base)."""
    rates = tuple(rates)
    end_date = result.exit_date or result.mark_date
    end_price = result.exit_price if result.exit_date else result.mark_price
    if result.entry_date is None or end_date is None or end_price is None:
        return PoundFigures(pair, reason="the trade was not filled")
    entry, leave = (
        _rate(rates, pair, result.entry_date, max_age),
        _rate(rates, pair, end_date, max_age),
    )
    for r in (entry, leave):
        if isinstance(r, str):
            return PoundFigures(pair, reason=r)
    with localcontext(CONTEXT):
        q = Decimal(qty)
        paid, got = q * result.entry_price, q * end_price
        before = got / leave.rate - paid / entry.rate
        after = (
            got * (ONE - costs.sell_pct / HUNDRED) / leave.rate
            - paid * (ONE + costs.buy_pct / HUNDRED) / entry.rate
        )
    return PoundFigures(pair, entry, leave, before, after)


def market_at_read_time(
    store: Any, data: Any, symbol: str, currency: str
) -> tuple[str | None, str]:
    """For a row written before markets were stored (migration 0011): work the market out
    at read time as the platform does elsewhere (data/packs.py own_markets): the owner's
    correction first, then the data source's listing; and it must fit the symbol and
    currency. Only read: the row is not changed. (market, "") or (None, the reason)."""
    try:
        market = store.market_corrections().get(symbol) or data.market(symbol)
    except (ValueError, KeyError):
        return None, (
            f"its market was not stored, and the data does not list {symbol}, "
            "so it cannot be worked out"
        )
    try:
        check_listing(symbol, market, currency, symbol)
    except MarketError as exc:
        return None, f"its market was not stored, and {market} does not fit: {exc}"
    return market, ""


def proposal_outcome(
    setup: LedgerSetup, store: Any, data: Any, proposal: Any, today: date
) -> Outcome | None:
    """What ``proposal`` would have done by the data's last day; None only for an exit
    (nothing to simulate). An entry that cannot be simulated gets its reason, so None
    never stands for one: the card reads None as the ledger being off."""
    o = proposal.order
    if str(o.intent) != "entry":
        return None
    currency, market = str(o.currency), proposal.market

    def skip(reason: str) -> Outcome:
        return Outcome(currency, o.qty, reason=reason)

    if str(o.side) != "buy":
        return skip("only buy entries are simulated")
    if proposal.reference_price is None or proposal.reference_date is None:
        return skip("no stored reference price or date: written before the proposer kept them")
    if any(v is None for v in (o.entry_price, o.stop, o.target)):
        return skip("no stored entry price, stop or target")

    if market is None:
        market, why = market_at_read_time(store, data, o.symbol, currency)
        if market is None:
            return skip(why)
    run = store.get_run(proposal.run_id)
    if run.finished_at is None:
        return skip(
            f"run #{run.id} has not finished, so the first day it could be placed is not known"
        )
    calendar = setup.calendars.get(market)
    if calendar is None:
        return skip(f"no trading calendar for market {market}")
    as_of = _market_as_of(store, proposal.run_id, market, proposal.reference_date)
    try:
        terms = Terms(
            reference_date=proposal.reference_date,
            reference_price=proposal.reference_price,
            as_of=as_of,
            earliest_fill=earliest_fill(calendar, market, as_of, run.finished_at),
            limit=o.entry_price,
            stop=o.stop,
            target=o.target,
        )
        bars = data.bars([o.symbol], today)[o.symbol]
        evaluate_to = data_end(data, market, today)
        # Inside the try: costs the engine refuses give a reason, never an error, so
        # this display-only card cannot take down the page where orders are approved.
        costs, notes = trade_costs(
            setup.costs,
            market=market,
            currency=currency,
            base_currency=setup.base_currency,
            fx_conversion_cost_pct=setup.fx_conversion_cost_pct,
        )
    except (ValueError, KeyError) as exc:  # DataError is a ValueError
        return skip(str(exc))
    if evaluate_to is None:
        return skip(f"no {market} prices in the data")
    result = simulate(terms, bars, calendar, setup.rules, costs, evaluate_to)
    out = Outcome(currency, o.qty, None, result, terms, evaluate_to, costs, notes)
    if result.entry_date is None or result.return_before_costs is None:
        return out
    end_price = result.exit_price if result.exit_date else result.mark_price
    with localcontext(CONTEXT):
        q = Decimal(o.qty)
        before = q * (end_price - result.entry_price)
        after = q * (
            end_price * (ONE - costs.sell_pct / HUNDRED)
            - result.entry_price * (ONE + costs.buy_pct / HUNDRED)
        )
    pounds = None
    if currency != setup.base_currency:
        pair = setup.base_currency + currency
        try:
            rates = data.fx_rates(pair, today)
        except (ValueError, KeyError) as exc:
            pounds = PoundFigures(pair, reason=str(exc))
        else:
            pounds = pound_figures(
                o.qty, result, costs, rates, pair, max_age=setup.max_rate_age_weekdays
            )
    lines = benchmark_lines(setup, market, currency, result, evaluate_to)
    tracker = lines[0].window
    excess_after = excess_before = None
    if tracker is not None and currency == MARKETS[market].currency:  # like with like
        with localcontext(CONTEXT):
            excess_after = result.return_after_costs - tracker.change
            excess_before = result.return_before_costs - tracker.change
    return Outcome(
        currency,
        o.qty,
        None,
        result,
        terms,
        evaluate_to,
        costs,
        notes,
        before,
        after,
        pounds,
        lines,
        excess_after,
        excess_before,
    )


def symbol_outcomes(
    setup: LedgerSetup, store: Any, data: Any, proposals: Iterable[Any], today: date
) -> dict[int, Outcome]:
    """Each entry proposal's outcome, by proposal id. The card is display only and sits
    on the page where orders are approved, so any error in one proposal's simulation
    becomes that proposal's reason (and is logged); it never takes the page down."""
    found = {}
    for p in proposals:
        try:
            out = proposal_outcome(setup, store, data, p, today)
        except Exception as exc:  # noqa: BLE001 - display only: see the docstring
            log.exception("outcome ledger: proposal #%s could not be simulated", p.id)
            if str(p.order.intent) != "entry":
                continue
            reason = f"could not be simulated ({type(exc).__name__}: {exc})"
            out = Outcome(str(p.order.currency), p.order.qty, reason=reason)
        if out is not None:
            found[p.id] = out
    return found


__all__ = [
    "BENCHMARKS_DIR",
    "BenchmarkLine",
    "LedgerSetup",
    "Outcome",
    "PoundFigures",
    "benchmark_lines",
    "data_end",
    "earliest_fill",
    "market_at_read_time",
    "pound_figures",
    "proposal_outcome",
    "symbol_outcomes",
]
