"""The risk gate: PASS or BLOCK for each proposed order, with every reason.

Rules:

* Fail closed. Anything unrecognised, invalid or unexpected is BLOCK, never PASS.
* Entry vs exit is derived from side and current holdings: a sell of an equity for
  no more than the held quantity is an exit; everything else is an entry. A declared
  intent that disagrees is malformed.
* Orders are checked in sequence as if each passed order had filled. Exits reduce
  positions in the running account but their proceeds are not credited, and the
  position slot they free is not reused, because neither is real until the exit fills.
* Exits that only reduce an existing position skip every limit check, and pass in any
  currency as long as it matches the position's currency. Entries must be in the base
  currency, and are all blocked while the account holds anything in another currency.
* Negative cash, or equity or start-of-day equity at or below zero, blocks every entry
  and no exit: selling is how such an account is put right. A structurally invalid
  account (a duplicate or malformed position, a malformed placed order) blocks every
  order, exits included, because what is held cannot be trusted.
* GBX (pence) is rejected everywhere: prices must be converted to pounds first.
* Shorting, margin and options are blocked even when enabled: none has a risk model yet.
* Every verdict is bound to the order, limits, account and the caller-supplied time.
* The gate never edits an order and never changes a limit.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from finaethrex.risk.config import CURRENCY_RE, PENCE_CURRENCY, PENCE_MESSAGE, RiskLimits
from finaethrex.risk.hashing import account_hash, canonical, limits_hash, order_hash
from finaethrex.risk.models import (
    AccountState,
    Code,
    Decision,
    Order,
    Position,
    Reason,
    Verdict,
)

logger = logging.getLogger(__name__)

SIDES = frozenset({"buy", "sell"})
INTENTS = frozenset({"entry", "exit"})
INSTRUMENTS = frozenset({"equity", "option"})
SYMBOL_RE = re.compile(r"[A-Z][A-Z0-9.\-]{0,14}")
ORDER_FIELDS = frozenset(f.name for f in fields(Order))
REQUIRED_ORDER_FIELDS = frozenset({"symbol", "side", "intent", "qty", "instrument", "currency"})
HUNDRED = Decimal(100)


class _Malformed(Exception):
    pass


class _InvalidAccount(Exception):
    pass


@dataclass(frozen=True)
class _Parsed:
    symbol: str
    side: str
    intent: str
    qty: int
    instrument: str
    currency: str
    entry_price: Decimal | None
    stop: Decimal | None
    target: Decimal | None


@dataclass
class _Running:
    """The account as it would be if every passed order in the batch had filled."""

    equity: Decimal  # base-currency holdings, fixed at batch start; base for every % limit
    cash: Decimal  # debited by passed entries, never credited by exits
    positions: dict[str, int]  # signed quantity
    held_at_start: dict[str, int]  # positions before any order in the batch
    prices: dict[str, Decimal]
    currencies: dict[str, str]  # position symbol -> currency
    foreign: list[str]  # non-base positions/placed orders; while present, entries block
    slots: set[str]  # symbols occupying an open-position slot
    entries_this_week: int
    daily_budget: Decimal
    daily_used: Decimal
    entry_keys: set[tuple[str, str]] = field(default_factory=set)
    # Negative cash or equity at or below zero: every entry is blocked, but no exit,
    # because selling is how such an account is put right. Structural problems (a
    # duplicate or malformed position, a malformed placed order) raise _InvalidAccount
    # instead and block everything: the gate cannot trust what is held.
    money_problems: list[str] = field(default_factory=list)
    # Shares that passed exits in the batch will sell. They are still held until those
    # exits fill, so entries are sized as if they were not sold.
    exiting: dict[str, int] = field(default_factory=dict)


def _to_decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise _Malformed(f"{name} must be Decimal, int or str, not {type(value).__name__}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation as exc:
            raise _Malformed(f"{name} is not a number: {value!r}") from exc
    else:
        raise _Malformed(f"{name} has unsupported type {type(value).__name__}")
    if not result.is_finite():
        raise _Malformed(f"{name} must be finite, got {value!r}")
    return result


def _price(name: str, value: Any) -> Decimal | None:
    if value is None:
        return None
    result = _to_decimal(name, value)
    if result <= 0:
        raise _Malformed(f"{name} must be positive, got {result}")
    return result


def _parse_order(raw: Any) -> _Parsed:
    if isinstance(raw, Order):
        data = {name: getattr(raw, name) for name in ORDER_FIELDS}
    elif isinstance(raw, Mapping):
        unknown = sorted(str(k) for k in set(raw) - ORDER_FIELDS)
        missing = sorted(REQUIRED_ORDER_FIELDS - set(raw))
        if unknown:
            raise _Malformed(f"unknown fields: {', '.join(unknown)}")
        if missing:
            raise _Malformed(f"missing fields: {', '.join(missing)}")
        data = {name: raw.get(name) for name in ORDER_FIELDS}
    else:
        raise _Malformed(f"not an order: {type(raw).__name__}")

    symbol = data["symbol"]
    if not isinstance(symbol, str) or not SYMBOL_RE.fullmatch(symbol):
        raise _Malformed(f"invalid symbol {symbol!r}")
    for name, allowed in (("side", SIDES), ("intent", INTENTS), ("instrument", INSTRUMENTS)):
        if not isinstance(data[name], str) or data[name] not in allowed:
            raise _Malformed(f"unrecognised {name} {data[name]!r}")
    currency = data["currency"]
    if not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency):
        raise _Malformed(f"invalid currency {currency!r}")
    qty = data["qty"]
    if not isinstance(qty, int) or isinstance(qty, bool):
        raise _Malformed(f"qty must be an integer, got {type(qty).__name__}")
    if qty <= 0:
        raise _Malformed(f"qty must be positive, got {qty}")
    return _Parsed(
        symbol=symbol,
        side=data["side"],
        intent=data["intent"],
        qty=qty,
        instrument=data["instrument"],
        currency=currency,
        entry_price=_price("entry_price", data["entry_price"]),
        stop=_price("stop", data["stop"]),
        target=_price("target", data["target"]),
    )


def _placed_entry_risk(order: _Parsed) -> Decimal:
    if order.entry_price is None or order.stop is None:
        raise _InvalidAccount(f"placed entry {order.symbol} has no entry_price or stop")
    return abs(order.entry_price - order.stop) * order.qty


def _init_running(account: Any, limits: RiskLimits) -> _Running:
    if not isinstance(account, AccountState):
        raise _InvalidAccount(f"not an AccountState: {type(account).__name__}")
    try:
        cash = _to_decimal("cash", account.cash)
        sod_equity = _to_decimal("start_of_day_equity", account.start_of_day_equity)
        pnl_today = _to_decimal("pnl_today", account.pnl_today)
    except _Malformed as exc:
        raise _InvalidAccount(str(exc)) from exc
    # Money problems block entries only (see _Running.money_problems).
    money_problems: list[str] = []
    if cash < 0:
        money_problems.append(f"cash is negative: {cash}")
    if sod_equity <= 0:
        money_problems.append(f"start_of_day_equity is not positive: {sod_equity}")

    base = limits.base_currency
    positions: dict[str, int] = {}
    prices: dict[str, Decimal] = {}
    currencies: dict[str, str] = {}
    foreign: list[str] = []
    stale: set[str] = set()
    for pos in account.positions:
        if not isinstance(pos, Position):
            raise _InvalidAccount(f"not a Position: {type(pos).__name__}")
        if not isinstance(pos.symbol, str) or not SYMBOL_RE.fullmatch(pos.symbol):
            raise _InvalidAccount(f"invalid position symbol {pos.symbol!r}")
        if pos.symbol in positions:
            raise _InvalidAccount(f"duplicate position {pos.symbol}")
        if not isinstance(pos.qty, int) or isinstance(pos.qty, bool) or pos.qty <= 0:
            raise _InvalidAccount(f"position {pos.symbol} qty must be a positive integer")
        try:
            price = _price(f"{pos.symbol} last_price", pos.last_price)
        except _Malformed as exc:
            raise _InvalidAccount(str(exc)) from exc
        if price is None:
            raise _InvalidAccount(f"position {pos.symbol} has no last_price")
        if not isinstance(pos.currency, str) or not CURRENCY_RE.fullmatch(pos.currency):
            raise _InvalidAccount(f"position {pos.symbol} has invalid currency {pos.currency!r}")
        if not isinstance(pos.stale, bool):
            raise _InvalidAccount(f"position {pos.symbol} stale must be a bool")
        positions[pos.symbol] = pos.qty
        prices[pos.symbol] = price
        currencies[pos.symbol] = pos.currency
        if pos.stale:
            stale.add(pos.symbol)
        if pos.currency != base:
            foreign.append(f"position {pos.symbol} in {pos.currency}")

    def parse_placed(orders: Iterable[Any], label: str) -> list[_Parsed]:
        try:
            return [_parse_order(o) for o in orders]
        except _Malformed as exc:
            raise _InvalidAccount(f"{label} has a malformed order: {exc}") from exc

    today = parse_placed(account.placed_today, "placed_today")
    week = parse_placed(account.placed_this_week, "placed_this_week")
    for order in today + week:
        if order.currency != base:
            foreign.append(f"placed order {order.symbol} in {order.currency}")
    today_entries = [o for o in today if o.intent == "entry" and o.currency == base]

    # Equity counts only base-currency holdings. With foreign holdings present it is
    # incomplete, but then every entry is blocked and exits do not use it. A stale
    # holding counts as zero: its last price may be far from what it would fetch, so
    # leaving it out sizes new positions smaller, never larger.
    equity = cash + sum(
        (prices[s] * q for s, q in positions.items() if currencies[s] == base and s not in stale),
        Decimal(0),
    )
    if equity <= 0 and not foreign:
        money_problems.append(f"equity is not positive: {equity}")

    return _Running(
        equity=equity,
        cash=cash,
        positions=positions,
        held_at_start=dict(positions),
        prices=prices,
        currencies=currencies,
        foreign=sorted(set(foreign)),
        slots=set(positions),
        entries_this_week=sum(1 for o in week if o.intent == "entry"),
        daily_budget=sod_equity * limits.max_daily_loss_pct / HUNDRED,
        daily_used=max(Decimal(0), -pnl_today)
        + sum((_placed_entry_risk(o) for o in today_entries), Decimal(0)),
        entry_keys={(o.symbol, o.side) for o in today_entries},
        money_problems=money_problems,
    )


_Apply = Callable[[], None]


def _derive_intent(order: _Parsed, run: _Running) -> str:
    held = run.positions.get(order.symbol, 0)
    if order.side == "sell" and order.instrument == "equity" and 0 < order.qty <= held:
        return "exit"
    return "entry"


def _already_exiting(order: _Parsed, run: _Running, derived: str) -> Reason | None:
    """A declared exit that would have been one at the start of the batch, but exits
    ahead of it (approved, not yet sent) already sell those shares. Said plainly rather
    than as MALFORMED: the order is fine, the shares are spoken for."""
    if order.intent != "exit" or derived != "entry":
        return None
    start = run.held_at_start.get(order.symbol, 0)
    left = run.positions.get(order.symbol, 0)
    if not (order.side == "sell" and order.instrument == "equity" and 0 < order.qty <= start):
        return None
    return Reason(
        Code.ALREADY_EXITING,
        f"exits ahead of this one (approved, not yet sent) already sell {start - left} of "
        f"the {start} {order.symbol} held ({left} left): this exit of {order.qty} would "
        "sell shares that are no longer held",
    )


def _check_exit(order: _Parsed, run: _Running) -> tuple[list[Reason], _Apply]:
    def apply() -> None:
        # Position shrinks; cash is not credited and the slot is not freed until filled.
        run.positions[order.symbol] -= order.qty
        run.exiting[order.symbol] = run.exiting.get(order.symbol, 0) + order.qty

    return [], apply


def _check_entry(order: _Parsed, run: _Running, limits: RiskLimits) -> tuple[list[Reason], _Apply]:
    if order.entry_price is None:
        raise _Malformed("entry has no entry_price")
    reasons: list[Reason] = []
    entry = order.entry_price
    qty = order.qty
    short = order.side == "sell"

    if short:
        if limits.allow_short:
            reasons.append(Reason(Code.SHORT_UNSUPPORTED, "short selling risk is not modelled"))
        else:
            reasons.append(Reason(Code.SHORT_DISABLED, "short selling is disabled"))
    if order.instrument == "option":
        if limits.allow_options:
            reasons.append(Reason(Code.OPTIONS_UNSUPPORTED, "option risk is not modelled"))
        else:
            reasons.append(Reason(Code.OPTIONS_DISABLED, "options are disabled"))

    trade_risk: Decimal | None = None
    if order.stop is None:
        reasons.append(Reason(Code.NO_STOP, "entry has no stop"))
    elif (not short and order.stop >= entry) or (short and order.stop <= entry):
        where = "below" if not short else "above"
        reasons.append(
            Reason(Code.STOP_WRONG_SIDE, f"stop {order.stop} must be {where} entry {entry}")
        )
    else:
        risk_per_share = abs(entry - order.stop)
        trade_risk = risk_per_share * qty
        max_loss = run.equity * limits.max_loss_per_trade_pct / HUNDRED
        if trade_risk > max_loss:
            reasons.append(
                Reason(Code.LOSS_PER_TRADE, f"loss at stop {trade_risk} exceeds {max_loss}")
            )
        if order.target is None:
            reasons.append(Reason(Code.REWARD_RISK, "entry has no target"))
        else:
            reward = (entry - order.target) if short else (order.target - entry)
            ratio = reward / risk_per_share
            if ratio < limits.min_reward_risk:
                reasons.append(
                    Reason(
                        Code.REWARD_RISK,
                        f"reward:risk {ratio:.4f} below {limits.min_reward_risk}",
                    )
                )

    held = run.positions.get(order.symbol, 0)
    new_qty = held - qty if short else held + qty
    ref_price = max(entry, run.prices.get(order.symbol, entry))
    # Sized against what is held until the exits ahead fill, not after.
    still_held = held + run.exiting.get(order.symbol, 0)
    sized_qty = still_held - qty if short else still_held + qty
    position_value = max(abs(new_qty), abs(sized_qty)) * ref_price
    max_position = run.equity * limits.max_position_pct / HUNDRED
    if position_value > max_position:
        reasons.append(
            Reason(Code.POSITION_SIZE, f"position value {position_value} exceeds {max_position}")
        )

    if order.symbol not in run.slots and len(run.slots) + 1 > limits.max_open_positions:
        reasons.append(
            Reason(
                Code.OPEN_POSITIONS,
                f"would open position {len(run.slots) + 1} of max {limits.max_open_positions}",
            )
        )

    cost = qty * entry
    if cost > run.cash:
        if limits.allow_margin:
            reasons.append(
                Reason(
                    Code.MARGIN_UNSUPPORTED,
                    f"cost {cost} exceeds cash {run.cash}; margin risk is not modelled",
                )
            )
        else:
            reasons.append(Reason(Code.MARGIN_DISABLED, f"cost {cost} exceeds cash {run.cash}"))
    buffer = run.equity * limits.min_cash_buffer_pct / HUNDRED
    if run.cash - cost < buffer:
        reasons.append(
            Reason(Code.CASH_BUFFER, f"cash after {run.cash - cost} below buffer {buffer}")
        )

    if run.entries_this_week + 1 > limits.max_new_trades_per_week:
        reasons.append(
            Reason(
                Code.WEEKLY_TRADES,
                f"would be entry {run.entries_this_week + 1} this week, "
                f"max {limits.max_new_trades_per_week}",
            )
        )

    if trade_risk is not None and run.daily_used + trade_risk > run.daily_budget:
        reasons.append(
            Reason(
                Code.DAILY_LOSS,
                f"today's loss plus open risk {run.daily_used + trade_risk} "
                f"exceeds {run.daily_budget}",
            )
        )

    if (order.symbol, order.side) in run.entry_keys:
        reasons.append(
            Reason(Code.DUPLICATE, f"{order.side} entry for {order.symbol} already placed")
        )

    def apply() -> None:
        if trade_risk is None:  # unreachable for a passed order; fail closed anyway
            raise RuntimeError("cannot apply an entry without a computed risk")
        run.cash -= cost
        run.positions[order.symbol] = new_qty
        run.prices[order.symbol] = ref_price
        run.slots.add(order.symbol)
        run.entries_this_week += 1
        run.daily_used += trade_risk
        run.entry_keys.add((order.symbol, order.side))

    return reasons, apply


def _check(raw: Any, run: _Running, limits: RiskLimits) -> tuple[list[Reason], str | None, _Apply]:
    """Check one order without mutating ``run``; return reasons and how to apply it."""
    try:
        order = _parse_order(raw)
        derived = _derive_intent(order, run)
        exiting = _already_exiting(order, run, derived)
        if exiting is not None:
            return [exiting], None, lambda: None
        if order.intent != derived:
            raise _Malformed(
                f"declared intent {order.intent!r} but a {order.side} of {order.qty} "
                f"with {run.positions.get(order.symbol, 0)} held is an {derived}"
            )
        if order.currency == PENCE_CURRENCY:
            return [Reason(Code.CURRENCY_UNSUPPORTED, PENCE_MESSAGE)], derived, lambda: None
        if derived == "exit":
            held_currency = run.currencies[order.symbol]
            if order.currency != held_currency:
                raise _Malformed(
                    f"exit currency {order.currency} does not match the {held_currency} "
                    f"position in {order.symbol}"
                )
            reasons, apply = _check_exit(order, run)
        else:
            base = limits.base_currency
            if order.currency != base:
                detail = f"entry currency {order.currency} is not the base currency {base}"
                return [Reason(Code.CURRENCY_UNSUPPORTED, detail)], derived, lambda: None
            if run.money_problems:
                detail = f"entries are blocked: {'; '.join(run.money_problems)}"
                return [Reason(Code.INVALID_ACCOUNT, detail)], derived, lambda: None
            if run.foreign:
                detail = (
                    f"entries are blocked while the account holds non-{base} items "
                    f"({'; '.join(run.foreign)}) until FX conversion is supported"
                )
                return [Reason(Code.CURRENCY_UNSUPPORTED, detail)], derived, lambda: None
            reasons, apply = _check_entry(order, run, limits)
    except _Malformed as exc:
        return [Reason(Code.MALFORMED, str(exc))], None, lambda: None
    return reasons, derived, apply


def _safe_hash(fn: Callable[[Any], str], value: Any) -> str:
    try:
        return fn(value)
    except Exception as exc:  # an unhashable input still gets a BLOCK verdict
        return f"unhashable:{type(exc).__name__}"


def _log(verdict: Verdict, raw: Any) -> None:
    try:
        order_repr = canonical(raw)
    except Exception:
        order_repr = f"<unrepresentable {type(raw).__name__}>"
    logger.info(
        "risk verdict %s",
        json.dumps(
            {
                "index": verdict.index,
                "decision": verdict.decision.value,
                "derived_intent": verdict.derived_intent,
                "reasons": [{"code": r.code.value, "detail": r.detail} for r in verdict.reasons],
                "order_hash": verdict.order_hash,
                "limits_hash": verdict.limits_hash,
                "account_hash": verdict.account_hash,
                "created_at": verdict.created_at.isoformat(),
                "order": order_repr,
            },
            default=str,
        ),
    )


def evaluate(
    orders: Iterable[Any], account: AccountState, limits: RiskLimits, *, now: datetime
) -> list[Verdict]:
    """Return one verdict per order, in order. Never mutates its inputs.

    ``now`` is the caller's clock (a timezone-aware datetime) and becomes each verdict's
    ``created_at``. The gate never reads the system clock.
    """
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise TypeError("now must be a timezone-aware datetime")
    orders = list(orders)
    l_hash = _safe_hash(limits_hash, limits)
    a_hash = _safe_hash(account_hash, account)

    setup_errors: list[Reason] = []
    run: _Running | None = None
    if not isinstance(limits, RiskLimits):
        setup_errors.append(Reason(Code.INVALID_LIMITS, f"not RiskLimits: {type(limits).__name__}"))
    else:
        # Re-validate: a frozen dataclass can still be forced with object.__setattr__.
        problems = limits.validate()
        if problems:
            setup_errors.append(Reason(Code.INVALID_LIMITS, "; ".join(problems)))
    if not setup_errors:
        try:
            run = _init_running(account, limits)
        except _InvalidAccount as exc:
            setup_errors.append(Reason(Code.INVALID_ACCOUNT, str(exc)))
        except Exception as exc:
            setup_errors.append(Reason(Code.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"))

    verdicts: list[Verdict] = []
    for index, raw in enumerate(orders):
        o_hash = _safe_hash(order_hash, raw)
        derived: str | None = None
        if setup_errors or run is None:
            reasons = list(setup_errors)
        else:
            try:
                reasons, derived, apply = _check(raw, run, limits)
            except Exception as exc:
                reasons = [Reason(Code.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")]
            else:
                if not reasons:
                    try:
                        apply()
                    except Exception as exc:
                        # The running account may be half-updated: block this order and
                        # every later one rather than check against a corrupt state.
                        failure = Reason(Code.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
                        reasons = [failure]
                        setup_errors.append(failure)
        verdict = Verdict(
            index=index,
            decision=Decision.BLOCK if reasons else Decision.PASS,
            reasons=tuple(reasons),
            order_hash=o_hash,
            limits_hash=l_hash,
            account_hash=a_hash,
            created_at=now,
            derived_intent=derived,
        )
        _log(verdict, raw)
        verdicts.append(verdict)
    return verdicts
