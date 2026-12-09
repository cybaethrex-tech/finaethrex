"""The screener-only baseline (docs/design/outcome-ledger.md, decision K, PR L3b).

Every candidate the screener selected is followed through the same simulation as a
proposal, whatever the AI said, on a hypothetical entry: the proposer's own pricing rule
(``proposer.price_entry``) applied to the candidate's bars cut at its market's data date
for the run, with the pricing fields recorded for that run (never today's config). So
the outcomes view can ask whether the AI's buys do better than the screener's picks as
a whole, and better than the ones it said to avoid.

A proposal and its baseline twin go together (:func:`paired`): when either half is not
simulated, or their reference dates differ, both are dropped, each showing why.

Like ``build``, this reads the store through its existing methods and the data source;
nothing is written anywhere, and nothing here is read by the approve flow.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from finaethrex.ledger.build import (
    LedgerSetup,
    Outcome,
    data_end,
    earliest_fill,
    market_at_read_time,
)
from finaethrex.ledger.costs import trade_costs
from finaethrex.ledger.models import CONTEXT, Costs, Ended, Terms, TradeResult
from finaethrex.ledger.sim import simulate
from finaethrex.proposer.proposer import CalendarNotCovered, PricingSkipped, price_entry
from finaethrex.screener.config import canonical_hash
from finaethrex.store import StoreError

log = logging.getLogger(__name__)
HUNDRED = Decimal(100)
ONE = Decimal(1)


@dataclass(frozen=True)
class PricingFields:
    """The six fields of the recorded proposer config that ``price_entry`` reads. Passed
    to it in place of a ``ProposerConfig`` (duck typing; a test pins the set)."""

    atr_period: int
    max_reference_age_trading_days: int
    price_precision: int
    max_entry_slippage_pct: Decimal
    atr_multiple: Decimal
    reward_multiple: Decimal


PRICING_FIELDS = tuple(f.name for f in fields(PricingFields))
_INTS = {"atr_period", "max_reference_age_trading_days", "price_precision"}


@dataclass(frozen=True)
class BaselineEntry:
    run_id: int
    candidate_id: int
    symbol: str
    currency: str
    market: str | None
    reason: str | None = None  # why it was not simulated
    terms: Terms | None = None
    result: TradeResult | None = None
    costs: Costs | None = None
    evaluate_to: date | None = None
    proposal_id: int | None = None  # its twin: the entry proposal from this candidate


@dataclass(frozen=True)
class Paired:
    baseline: tuple[BaselineEntry, ...]
    proposals: dict[int, Outcome]


def pricing_fields(recorded: Any) -> PricingFields | str:
    """The pricing fields of a proposer run's recorded config, or why they cannot be
    used. Only these are decoded: an old config that is valid for its time prices."""
    try:
        if canonical_hash(recorded.config) != recorded.config_hash:
            return "the recorded proposer config does not hash to its recorded hash"
    except (TypeError, ValueError):
        return "the recorded proposer config could not be decoded"
    try:
        raw = recorded.config["fields"]
        values: dict[str, Any] = {}
        for name in PRICING_FIELDS:
            cell = raw[name]
            if name in _INTS:
                values[name] = int(cell["int"])
            else:
                values[name] = Decimal(cell["decimal"])
                if not values[name].is_finite():
                    raise ValueError(name)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return "the recorded proposer config could not be decoded"
    return PricingFields(**values)


def baseline_entries(
    setup: LedgerSetup, store: Any, data: Any, run_id: int, today: date
) -> tuple[BaselineEntry, ...]:
    """One entry for each candidate the screener selected in the run, in write order."""
    candidates = [c for c in store.get_candidates(run_id) if str(c.origin) == "screener"]
    twins = _twins(store, run_id)

    def skip(c: Any, market: str | None, reason: str) -> BaselineEntry:
        return BaselineEntry(
            run_id, c.id, c.symbol, c.currency, market, reason, proposal_id=twins.get(c.id)
        )

    run = store.get_run(run_id)
    whole_run: str | None = None
    recorded = None
    if run.finished_at is None:
        whole_run = "the run has not finished"
    else:
        try:
            recorded = store.get_proposer_run(run_id)
        except StoreError:
            whole_run = "no proposer record for the run"
    pricing: PricingFields | str = whole_run or pricing_fields(recorded)
    if isinstance(pricing, str):
        return tuple(skip(c, c.market, pricing) for c in candidates)
    pipeline = store.get_pipeline_run(run_id)

    out = []
    for c in candidates:
        market = c.market
        try:
            if market is None:
                market, why = market_at_read_time(store, data, c.symbol, c.currency)
                if market is None:
                    out.append(skip(c, None, why))
                    continue
            entry = _one(setup, data, c, market, run, recorded, pipeline, pricing, today)
        except Exception as exc:  # noqa: BLE001 - one entry's error is its reason
            log.exception("outcome ledger: baseline candidate #%s could not be simulated", c.id)
            entry = skip(c, market, f"could not be simulated ({type(exc).__name__}: {exc})")
        out.append(replace(entry, proposal_id=twins.get(c.id)))
    return tuple(out)


def _twins(store: Any, run_id: int) -> dict[int, int]:
    """candidate id -> the run's entry proposal from it."""
    found = {}
    for p in store.get_proposals(run_id):
        if p.analysis_id is None or str(p.order.intent) != "entry":
            continue
        found[store.get_analysis(p.analysis_id).candidate_id] = p.id
    return found


def _data_date(market: str, recorded: Any, pipeline: Any) -> date:
    """The market's data date for the run: the date the proposer recorded using for it
    (``result["market_dates"]``, the date ``price_entry`` ran at), else the pipeline's
    record, else the run's as_of, as the proposer falls back (``_market_days``)."""
    result = recorded.result if isinstance(recorded.result, Mapping) else {}
    used = result.get("market_dates")
    if isinstance(used, Mapping) and isinstance(used.get(market), str):
        try:
            return date.fromisoformat(used[market])
        except ValueError:
            pass
    if pipeline is not None and market in pipeline.market_dates:
        return pipeline.market_dates[market]
    return recorded.as_of


def _one(
    setup: LedgerSetup,
    data: Any,
    c: Any,
    market: str,
    run: Any,
    recorded: Any,
    pipeline: Any,
    pricing: PricingFields,
    today: date,
) -> BaselineEntry:
    def skip(reason: str) -> BaselineEntry:
        return BaselineEntry(run.id, c.id, c.symbol, c.currency, market, reason)

    calendar = setup.calendars.get(market)
    if calendar is None:
        return skip(f"no trading calendar for market {market}")
    as_of = _data_date(market, recorded, pipeline)
    seen = _last_close_seen(c)
    if seen is None:
        return skip("the candidate did not record the last close the screener saw")
    try:
        bars = data.bars([c.symbol], today).get(c.symbol, ())
    except (ValueError, KeyError) as exc:  # DataError is a ValueError
        return skip(str(exc))
    known = tuple(b for b in bars if b.date <= as_of)  # nothing after the data date
    if not known:
        return skip(f"no bars on or before its data date {as_of}")
    with localcontext(CONTEXT):
        moved = abs(known[-1].close / seen - ONE) * HUNDRED
    if moved > setup.rules.price_revision_pct:
        return skip(
            f"prices were revised since its run: the screener saw {seen}, the data now "
            f"has {known[-1].close} on {known[-1].date}"
        )
    try:
        prices = price_entry(known, pricing, calendar, as_of, market)  # type: ignore[arg-type]
    except PricingSkipped as exc:
        return skip(f"the proposer's pricing rule skips it: {exc.detail}")
    except CalendarNotCovered as exc:
        return skip(f"the trading calendar does not cover it: {exc}")
    try:
        terms = Terms(
            reference_date=prices.reference_date,
            reference_price=prices.reference_price,
            as_of=as_of,
            earliest_fill=earliest_fill(calendar, market, as_of, run.finished_at),
            limit=prices.limit,
            stop=prices.stop,
            target=prices.target,
        )
        costs, _notes = trade_costs(
            setup.costs,
            market=market,
            currency=c.currency,
            base_currency=setup.base_currency,
            fx_conversion_cost_pct=setup.fx_conversion_cost_pct,
        )
        evaluate_to = data_end(data, market, today)
    except (ValueError, KeyError) as exc:  # DataError is a ValueError
        return skip(str(exc))
    if evaluate_to is None:
        return skip(f"no {market} prices in the data")
    result = simulate(terms, bars, calendar, setup.rules, costs, evaluate_to)
    return BaselineEntry(
        run.id, c.id, c.symbol, c.currency, market, None, terms, result, costs, evaluate_to
    )


def _last_close_seen(c: Any) -> Decimal | None:
    """The last close the screener saw: stored as {"$decimal": "20.02"} (screener
    persist), or a plain number in older or hand-made rows."""
    try:
        raw = c.scores["raw"]["last_close"]
        if isinstance(raw, Mapping):
            raw = raw["$decimal"]
        if isinstance(raw, bool) or not isinstance(raw, str | int | float | Decimal):
            return None
        value = Decimal(str(raw))
    except (KeyError, TypeError, InvalidOperation):
        return None
    return value if value.is_finite() and value > 0 else None


def paired(entries: tuple[BaselineEntry, ...], outcomes: Mapping[int, Outcome]) -> Paired:
    """Pairs go together: a proposal and its baseline twin are both dropped when either
    is not simulated, or when their reference dates differ; each then says why."""
    kept = dict(outcomes)
    out = []
    for e in entries:
        pid = e.proposal_id
        if pid is None or pid not in outcomes:
            out.append(e)
            continue
        twin = outcomes[pid]
        own, theirs = _why_not(e.reason, e.result), _why_not(twin.reason, twin.result)
        if own is not None:
            kept[pid] = _drop_outcome(twin, f"its baseline twin was not simulated: {own}")
            out.append(_drop_entry(e, own))
        elif theirs is not None:
            out.append(_drop_entry(e, f"its proposal (#{pid}) was not simulated: {theirs}"))
        elif (why := _differs(e.terms, twin.terms, pid)) is not None:
            out.append(_drop_entry(e, why))
            kept[pid] = _drop_outcome(twin, why)
        else:
            out.append(e)
    return Paired(tuple(out), kept)


def _differs(ours: Terms, theirs: Terms | None, pid: int) -> str | None:
    """Why the two halves do not start from the same place: a different reference date,
    or a different first day the order could fill."""
    if theirs is None:
        return None
    if theirs.reference_date != ours.reference_date:
        return (
            f"the reference date differs: {ours.reference_date} in the baseline, "
            f"{theirs.reference_date} in proposal #{pid}"
        )
    if theirs.earliest_fill != ours.earliest_fill:
        return (
            f"the first day it could fill differs: {ours.earliest_fill} in the baseline, "
            f"{theirs.earliest_fill} in proposal #{pid}"
        )
    return None


def _why_not(reason: str | None, result: TradeResult | None) -> str | None:
    """Why one half was not simulated: its own reason, or the engine's when ``simulate``
    stopped on a data problem (revised prices, a missing bar), or None."""
    if reason is not None:
        return reason
    if result is None:
        return "it has no result"
    if result.ended is Ended.NOT_SIMULATED:
        return result.reason or "the engine did not simulate it"
    return None


def _drop_entry(e: BaselineEntry, reason: str) -> BaselineEntry:
    return replace(e, reason=reason, result=None)


def _drop_outcome(o: Outcome, reason: str) -> Outcome:
    return Outcome(o.currency, o.qty, reason=reason, terms=o.terms)


__all__ = [
    "PRICING_FIELDS",
    "BaselineEntry",
    "Paired",
    "PricingFields",
    "baseline_entries",
    "paired",
    "pricing_fields",
]
