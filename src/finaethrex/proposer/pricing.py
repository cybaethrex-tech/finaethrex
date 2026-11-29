"""Entry prices, set by rule and rounded in the cautious direction.

* limit  = reference * (1 + max_entry_slippage_pct / 100), rounded UP: the most we
  are willing to pay. It is the order's entry_price, so the gate measures risk from it.
* stop   = limit - atr_multiple * ATR, rounded DOWN (from the rounded limit).
* target = limit + reward_multiple * (limit - stop), rounded DOWN (from the rounded
  limit and stop).

Rounding up the limit and down the stop makes the risk per share no smaller than the
rule says; rounding down the target makes the reward no larger. If rounding the target
down takes reward:risk below the risk limits' minimum, the gate blocks the order: the
proposer never moves a price to make an order pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

HUNDRED = Decimal(100)


@dataclass(frozen=True)
class EntryPrices:
    reference_price: Decimal
    reference_date: date
    atr: Decimal
    limit: Decimal
    stop: Decimal
    target: Decimal


def quantum(precision: int) -> Decimal:
    return Decimal(1).scaleb(-precision)


def plain(value: Decimal) -> Decimal:
    """``value`` without a positive exponent (1E+1 -> 10), so the store holds it exactly."""
    return value.quantize(Decimal(1)) if value.as_tuple().exponent > 0 else value


def limit_price(reference: Decimal, slippage_pct: Decimal, precision: int) -> Decimal:
    raw = reference * (1 + slippage_pct / HUNDRED)
    return raw.quantize(quantum(precision), rounding=ROUND_CEILING)


def stop_price(limit: Decimal, atr: Decimal, atr_multiple: Decimal, precision: int) -> Decimal:
    return (limit - atr_multiple * atr).quantize(quantum(precision), rounding=ROUND_FLOOR)


def target_price(
    limit: Decimal, stop: Decimal, reward_multiple: Decimal, precision: int
) -> Decimal:
    raw = limit + reward_multiple * (limit - stop)
    return raw.quantize(quantum(precision), rounding=ROUND_FLOOR)
