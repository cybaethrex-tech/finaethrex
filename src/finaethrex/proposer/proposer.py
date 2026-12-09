"""The proposer: the analyst's agreed verdicts -> sized orders -> the risk gate -> the log.

Pure Python: no LLM, no network, no system clock (``now`` is passed in). Every number
on an order is set here by rule, and the quantity only by ``risk.size_position``.

1. Read the run's analyst outcomes from the store (exactly what was logged).
2. Exits: each agreed "sell" on a held position is a sell of the full held quantity.
3. Entries: each agreed "buy" in one of the config's ``entry_markets`` (any other is
   skipped as ``market_not_traded`` before slots are counted, so it uses none), with
   confidence >= min_confidence, not held and not
   already proposed today (London's day, in ``config.market_timezone``, for every
   market), ranked by confidence, then the
   screener's combined score, then symbol. At most as many as the free position slots
   and the weekly entry cap allow, counted the way the gate counts them. Each is priced
   from its bars on its own market's calendar, as of its own market's date (see
   ``pricing`` and ``bars``), and sized against the cash left after
   the entries ranked above it. A candidate that cannot be priced or sizes to zero is
   skipped with its reason and does not use a slot.
4. The whole batch, exits first, goes through ``risk.evaluate`` once. Every verdict,
   PASS or BLOCK, is stored. A blocked order is recorded and stops there: nothing is
   resized or changed to make it pass.
5. Proposals, verdicts and the proposer's run record (with its config) are written in
   one transaction: all of it or none of it.

Each market is read as of its own date: London's is the run's ``as_of``, another
market's is its date in ``market_dates`` (its last completed session; the run's ``as_of``
when none is given). Bars after a symbol's market date are dropped at one cut per
market, at the start; nothing else reads them. Exits need no bars: an exit takes its
quantity and currency from the holding, and the store gives it the holding's market.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.markets import BASE_MARKET, MARKETS
from finaethrex.proposer.bars import BadBars, average_true_range, check_read, cut
from finaethrex.proposer.config import ProposerConfig
from finaethrex.proposer.models import (
    Proposed,
    ProposerInputError,
    ProposerSummary,
    Skip,
    SkipReason,
)
from finaethrex.proposer.pricing import EntryPrices, limit_price, plain, stop_price, target_price
from finaethrex.risk import AccountState, Order, RiskLimits, evaluate, size_position
from finaethrex.risk.fx import conversions, equity_for_risk, foreign_exposure
from finaethrex.screener import Bar, TradingCalendar
from finaethrex.store import Analysis, RunStatus, Store


class CalendarNotCovered(ProposerInputError):
    """A market's holiday list does not cover a year that must be counted."""


class PricingSkipped(Exception):
    """An entry that cannot be priced, with the skip reason and its detail. Public so
    that code outside the proposer can call :func:`price_entry` (the outcome ledger)."""

    def __init__(self, reason: SkipReason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


# The names used inside this module.
_CalendarNotCovered = CalendarNotCovered
_Skipped = PricingSkipped


@dataclass(frozen=True)
class _Planned:
    analysis: Analysis
    order: Order
    prices: EntryPrices | None


def capacity(account: AccountState, limits: RiskLimits) -> tuple[int, str]:
    """How many entries may be built, and which limit binds, counted as the gate does:
    every held symbol uses a slot (an exit frees none until it fills), and every entry
    placed this week counts towards the weekly cap."""
    slots = limits.max_open_positions - len(account.positions)
    placed = sum(1 for o in account.placed_this_week if getattr(o, "intent", None) == "entry")
    weekly = limits.max_new_trades_per_week - placed
    if slots <= weekly:
        detail = f"{len(account.positions)} of {limits.max_open_positions} position slots used"
        return max(0, slots), detail
    detail = f"{placed} of {limits.max_new_trades_per_week} entries placed this week"
    return max(0, weekly), detail


def _require_years(
    calendar: TradingCalendar, start: date, end: date, market: str = BASE_MARKET
) -> None:
    for year in range(start.year, end.year + 1):
        if year not in calendar.years_covered:
            whose = "" if market == BASE_MARKET else f"{market} "
            raise _CalendarNotCovered(
                f"no {whose}holidays are listed for {year}: the holiday list is stale, so "
                "trading days cannot be counted; add that year's closures to the screener "
                "config"
            )


def price_entry(
    known: tuple[Bar, ...],
    config: ProposerConfig,
    calendar: TradingCalendar,
    as_of: date,
    market: str = BASE_MARKET,
) -> EntryPrices:
    """Price one entry from its bars, already cut at ``as_of``: the date of the market
    whose ``calendar`` this is. Raises PricingSkipped (or CalendarNotCovered)."""
    need = config.atr_period + 1
    if len(known) < need:
        raise _Skipped(
            SkipReason.INSUFFICIENT_BARS,
            f"{len(known)} bars on or before as_of, ATR({config.atr_period}) needs {need}",
        )
    window = known[-need:]
    _require_years(calendar, window[0].date, as_of, market)
    try:
        check_read(window, calendar)
    except BadBars as exc:
        raise _Skipped(SkipReason.BAD_BARS, str(exc)) from exc

    reference = window[-1]
    age = calendar.count_after(reference.date, as_of)
    if age > config.max_reference_age_trading_days:
        raise _Skipped(
            SkipReason.STALE_PRICE,
            f"last close {reference.date} is {age} trading days before as_of {as_of}, "
            f"limit {config.max_reference_age_trading_days}",
        )

    atr = plain(average_true_range(window, config.atr_period))
    if atr == 0:
        raise _Skipped(SkipReason.ZERO_ATR, "ATR is 0: the stop would equal the limit")
    precision = config.price_precision
    limit = limit_price(reference.close, config.max_entry_slippage_pct, precision)
    stop = stop_price(limit, atr, config.atr_multiple, precision)
    if stop <= 0:
        raise _Skipped(
            SkipReason.STOP_NOT_POSITIVE,
            f"stop {stop} = limit {limit} - {config.atr_multiple} x ATR {atr} is not positive",
        )
    target = target_price(limit, stop, config.reward_multiple, precision)
    return EntryPrices(
        reference_price=reference.close,
        reference_date=reference.date,
        atr=atr,
        limit=limit,
        stop=stop,
        target=target,
    )


def _cut_all(
    bars: Mapping[str, Any], days: Mapping[str, date]
) -> tuple[dict[str, tuple[Bar, ...]], dict]:
    """THE cut, one per market: the only place bars after a symbol's market date are
    seen (and only their dates). ``days`` maps each symbol that may be priced to its
    market's date; any other symbol's bars are not read at all."""
    known: dict[str, tuple[Bar, ...]] = {}
    errors: dict[str, str] = {}
    for symbol in sorted(set(bars) & set(days)):
        try:
            known[symbol] = cut(bars[symbol], days[symbol])
        except BadBars as exc:
            errors[symbol] = str(exc)
    return known, errors


def _proposed_today(
    store: Store, account: AccountState, config: ProposerConfig, now: datetime
) -> frozenset[str]:
    zone = config.zone
    day = now.astimezone(zone).date()
    start = datetime.combine(day, time(0), zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(0), zone).astimezone(UTC)
    placed = {o.symbol for o in account.placed_today if getattr(o, "intent", None) == "entry"}
    return store.entry_symbols_proposed(start, end) | placed


def _rank_key(analysis: Analysis, combined: Any) -> tuple:
    has_score = isinstance(combined, (int, float)) and not isinstance(combined, bool)
    return (
        -analysis.confidence,
        0 if has_score else 1,  # a missing score ranks after every present one
        -combined if has_score else 0,
        analysis.symbol,
    )


def _check_inputs(
    store: Store,
    run_id: int,
    bars: Any,
    account: Any,
    limits: Any,
    config: Any,
    calendars: Any,
    as_of: Any,
    market_dates: Any,
    now: Any,
) -> dict[str, date]:
    """Check the inputs; return each market's date (London's is the run's as_of)."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ProposerInputError("now must be a timezone-aware datetime")
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ProposerInputError("as_of must be a date")
    if not isinstance(config, ProposerConfig):
        raise ProposerInputError("config must be a ProposerConfig")
    if not isinstance(limits, RiskLimits):
        raise ProposerInputError("limits must be RiskLimits")
    config.check_against(limits)
    if not isinstance(calendars, Mapping):
        raise ProposerInputError("calendars must be a mapping of market to TradingCalendar")
    # Only London's calendar is required: it is the run's own. Another market without
    # one has its entries skipped (calendar_not_covered); its exits need no calendar.
    if not isinstance(calendars.get(BASE_MARKET), TradingCalendar):
        raise ProposerInputError(f"calendars must have a TradingCalendar for {BASE_MARKET}")
    if not isinstance(bars, Mapping):
        raise ProposerInputError("bars must be a mapping of symbol to a sequence of Bar")
    if not isinstance(account, AccountState):
        raise ProposerInputError("account must be an AccountState")
    if not isinstance(account.cash, Decimal) or not account.cash.is_finite():
        raise ProposerInputError(f"account cash must be a finite Decimal: {account.cash!r}")
    if as_of > now.astimezone(config.zone).date():
        raise ProposerInputError(f"as_of {as_of} is after today in {config.market_timezone}")
    _require_years(calendars[BASE_MARKET], as_of, as_of)
    days = _market_days(as_of, market_dates)
    run = store.get_run(run_id)
    if run.status is not RunStatus.RUNNING:
        raise ProposerInputError(f"run {run_id} has finished ({run.status.value})")
    return days


def _market_days(as_of: date, market_dates: Any) -> dict[str, date]:
    """Each market's date: London's is ``as_of``; another market's is its entry in
    ``market_dates``, or ``as_of`` when it has none (a run recorded before markets had
    their own dates, as the screen reads it). No market is read past ``as_of``."""
    if not isinstance(market_dates, Mapping):
        raise ProposerInputError("market_dates must be a mapping of market to date")
    for market, day in market_dates.items():
        if market not in MARKETS:
            raise ProposerInputError(f"market_dates: unknown market {market}")
        if not isinstance(day, date) or isinstance(day, datetime):
            raise ProposerInputError(f"the {market} date must be a date")
        if day > as_of:
            raise ProposerInputError(
                f"the {market} date {day} is after the run's as_of {as_of}: no market is "
                "read past it"
            )
        if market == BASE_MARKET and day != as_of:
            raise ProposerInputError(f"London's date is the run's as_of {as_of}, not {day}")
    return {m: as_of if m == BASE_MARKET else market_dates.get(m, as_of) for m in MARKETS}


def propose(
    store: Store,
    run_id: int,
    bars: Mapping[str, Sequence[Bar]],
    account: AccountState,
    limits: RiskLimits,
    config: ProposerConfig,
    calendars: Mapping[str, TradingCalendar],
    as_of: date,
    *,
    market_dates: Mapping[str, date],
    now: datetime,
) -> ProposerSummary:
    """Build, gate and log the run's proposals. Same inputs, same proposals, same order.

    ``calendars`` has each market's trading calendar (London's is required; a market
    without one has its entries skipped, never its exits); ``market_dates`` each other
    market's date (``as_of`` is London's, the run's)."""
    days = _check_inputs(
        store, run_id, bars, account, limits, config, calendars, as_of, market_dates, now
    )
    outcomes = [a for a in store.get_analyses(run_id) if a.kind == "outcome"]
    candidates = {a.id: store.get_candidate(a.candidate_id) for a in outcomes}
    market_of = {a.id: candidates[a.id].market for a in outcomes}
    held = {p.symbol: p for p in account.positions}
    skipped: list[Skip] = []
    warnings: list[str] = []  # run-level: shown with the run, not just per symbol

    def skip(analysis: Analysis, reason: SkipReason, detail: str) -> None:
        skipped.append(Skip(analysis.symbol, analysis.id, reason, detail, market_of[analysis.id]))

    needs_attention = tuple(a for a in outcomes if a.mode == "review" and a.outcome != "agreed")

    # Exits: every agreed sell, by symbol.
    planned: list[_Planned] = []
    sells = sorted(
        (a for a in outcomes if a.outcome == "agreed" and a.verdict == "sell"),
        key=lambda a: a.symbol,
    )
    for a in sells:
        position = held.get(a.symbol)
        if position is None:
            skip(a, SkipReason.NOT_HELD, f"{a.symbol} is not held: nothing to sell")
            continue
        # An exit takes its holding's market (0012); the store would refuse this one and
        # with it every proposal of the run, so it is skipped instead.
        in_snapshot, market = store.holding_market(a.symbol)
        review_market = store.get_candidate(a.candidate_id).market
        if in_snapshot and market != review_market:
            recorded = "no recorded market" if market is None else f"the {market} market"
            skip(
                a,
                SkipReason.HOLDING_MARKET_MISMATCH,
                f"{a.symbol} is held with {recorded}, but its review is in {review_market}: "
                "no exit proposed; a manual exit still works",
            )
            continue
        order = Order(
            symbol=a.symbol,
            side="sell",
            intent="exit",
            qty=position.qty,
            instrument="equity",
            currency=position.currency,
        )
        planned.append(_Planned(a, order, None))

    # Entries: filter, rank, then build in rank order up to the capacity.
    buys = sorted(
        (a for a in outcomes if a.outcome == "agreed" and a.verdict == "buy"),
        key=lambda a: a.symbol,
    )
    already = _proposed_today(store, account, config, now) if buys else frozenset()
    eligible: list[tuple[Analysis, Any]] = []
    traded = [a for a in buys if market_of[a.id] in config.entry_markets]
    # The one cut per market: nothing below sees a bar after its market's date.
    known, bar_errors = _cut_all(bars, {a.symbol: days[market_of[a.id]] for a in traded})
    for a in buys:
        if market_of[a.id] not in config.entry_markets:
            # Before slots are counted, so it uses none. Exits above are not affected.
            if market_of[a.id] is None:
                detail = "candidate predates markets (migration 0011); no market recorded"
            else:
                detail = f"entries in {market_of[a.id]} shares are switched off (entry_markets)"
            skip(a, SkipReason.MARKET_NOT_TRADED, detail)
        elif a.confidence < config.min_confidence:
            skip(
                a,
                SkipReason.LOW_CONFIDENCE,
                f"confidence {a.confidence} is below {config.min_confidence}",
            )
        elif a.symbol in held:
            skip(a, SkipReason.ALREADY_HELD, f"{a.symbol} is already held")
        elif a.symbol in already:
            skip(a, SkipReason.ALREADY_PROPOSED_TODAY, f"{a.symbol} already has an entry today")
        else:
            combined = candidates[a.id].scores.get("combined")
            eligible.append((a, combined))
    eligible.sort(key=lambda item: _rank_key(*item))

    room, binding = capacity(account, limits)
    # The gate's own figures (risk.fx), so sizing and the gate stay in step.
    equity = equity_for_risk(account, limits, now)
    convs, rate_problems = conversions(account.fx_rates, limits, now)
    exposure = foreign_exposure(account, limits, now)
    if account.cash < 0 or equity <= 0:
        # The gate blocks every entry on such an account, but no exit: selling is how
        # it is put right. So entries are skipped and the exits above still go ahead.
        detail = f"entries need positive cash and equity: cash {account.cash}, equity {equity}"
        for a, _ in eligible:
            skip(a, SkipReason.ACCOUNT_NOT_FUNDED, detail)
        eligible = []
    cash = account.cash
    entries = 0
    for a, _ in eligible:
        if entries >= room:
            skip(a, SkipReason.NO_SLOTS, f"no room for another entry: {binding}")
            continue
        if a.symbol in bar_errors:
            skip(a, SkipReason.BAD_BARS, bar_errors[a.symbol])
            continue
        if not known.get(a.symbol):
            day = days[market_of[a.id]]
            skip(a, SkipReason.NO_BARS, f"no bars on or before {day} for {a.symbol}")
            continue
        currency = candidates[a.id].currency
        foreign = currency != limits.base_currency
        pair = f"{limits.base_currency}{currency}"
        if currency not in convs:
            detail = rate_problems.get(currency) or f"no {pair} rate in the account"
            skip(a, SkipReason.FX_RATE_MISSING, detail)
            continue
        if foreign and exposure is None:
            detail = "foreign exposure cannot be measured: a foreign holding has no fresh rate"
            skip(a, SkipReason.FX_RATE_MISSING, detail)
            continue
        m = market_of[a.id]
        if not isinstance(calendars.get(m), TradingCalendar):
            detail = f"no calendar for market {m}: its entries cannot be priced"
            skip(a, SkipReason.CALENDAR_NOT_COVERED, detail)
            if detail not in warnings:
                warnings.append(detail)
            continue
        try:
            prices = price_entry(known[a.symbol], config, calendars[m], days[m], m)
        except _Skipped as exc:
            skip(a, exc.reason, exc.detail)
            continue
        except _CalendarNotCovered as exc:
            # Only this entry: exits and other entries go ahead. (London's list is also
            # checked for as_of up front, which refuses the run before anything is built.)
            skip(a, SkipReason.CALENDAR_NOT_COVERED, str(exc))
            if str(exc) not in warnings:
                warnings.append(str(exc))
            continue
        conv = convs[currency]
        qty = size_position(
            entry=prices.limit,
            stop=prices.stop,
            equity=equity,
            cash=cash,
            limits=limits,
            conversion=conv if foreign else None,
            foreign_exposure=exposure if foreign else None,
        )
        if qty == 0:
            skip(
                a,
                SkipReason.SIZE_ZERO,
                f"size_position gave 0 shares at limit {prices.limit}, stop {prices.stop}, "
                f"equity {equity}, cash left {cash}",
            )
            continue
        order = Order(
            symbol=a.symbol,
            side="buy",
            intent="entry",
            qty=qty,
            instrument="equity",
            currency=currency,
            entry_price=prices.limit,
            stop=prices.stop,
            target=prices.target,
        )
        planned.append(_Planned(a, order, prices))
        cash -= conv.paid_max(prices.limit) * qty  # as the gate debits it
        if foreign:
            exposure += conv.value_max(prices.limit) * qty
        entries += 1

    # The gate sees the whole batch at once; then everything is written together.
    verdicts = evaluate([p.order for p in planned], account, limits, now=now)
    config_hash = config.config_hash()
    proposals: list[Proposed] = []
    with store.transaction():
        for plan, verdict in zip(planned, verdicts, strict=True):
            details: dict[str, Any] = {"proposer_config_hash": config_hash}
            if plan.prices is not None:
                details.update(
                    reference_price=plan.prices.reference_price,
                    reference_date=plan.prices.reference_date,
                    atr=plan.prices.atr,
                )
            record = store.add_proposal(plan.analysis.id, plan.order, now, **details)
            store.add_risk_verdict(record.id, verdict)
            proposals.append(
                Proposed(
                    symbol=plan.order.symbol,
                    analysis_id=plan.analysis.id,
                    proposal_id=record.id,
                    order=plan.order,
                    prices=plan.prices,
                    confidence=plan.analysis.confidence,
                    verdict=verdict,
                    market=record.market,
                )
            )
        store.add_proposer_run(
            run_id,
            as_of=as_of,
            config_hash=config_hash,
            config=config.canonical(),
            result=_result(
                proposals, skipped, needs_attention, equity, account.cash, room, days, warnings
            ),
            created_at=now,
        )
    return ProposerSummary(
        run_id=run_id,
        as_of=as_of,
        config_hash=config_hash,
        proposals=tuple(proposals),
        skipped=tuple(skipped),
        needs_attention=needs_attention,
        warnings=tuple(warnings),
    )


def _result(
    proposals: list[Proposed],
    skipped: list[Skip],
    needs_attention: tuple[Analysis, ...],
    equity: Decimal,
    cash: Decimal,
    room: int,
    days: Mapping[str, date],
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "equity": equity,
        "cash": cash,
        "entry_capacity": room,
        "market_dates": {m: d.isoformat() for m, d in sorted(days.items())},
        "warnings": list(warnings),
        "proposals": [
            {
                "proposal_id": p.proposal_id,
                "symbol": p.symbol,
                "market": p.market,
                "intent": p.order.intent,
                "qty": p.order.qty,
                "decision": p.verdict.decision.value,
                "codes": [c.value for c in p.verdict.codes],
            }
            for p in proposals
        ],
        "skipped": [
            {
                "symbol": s.symbol,
                "market": s.market,
                "analysis_id": s.analysis_id,
                "reason": s.reason.value,
                "detail": s.detail,
            }
            for s in skipped
        ],
        "needs_attention": [
            {
                "symbol": a.symbol,
                "analysis_id": a.id,
                "outcome": a.outcome,
                "failure_reason": a.failure_reason,
            }
            for a in needs_attention
        ],
    }
