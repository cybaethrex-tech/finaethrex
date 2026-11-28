"""Data types for the risk gate.

Field types on ``Order`` are deliberately loose (``Any``): orders arrive from other
modules and the gate must be able to represent, hash and reject malformed input
rather than crash on it. All validation happens in the gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from finaethrex.risk.hashing import limits_hash, order_hash


@dataclass(frozen=True)
class Order:
    """A proposed or placed order.

    ``intent`` is the declared intent ("entry" or "exit"). The gate does not trust it:
    it derives the real intent from side and holdings and blocks on disagreement.
    """

    symbol: Any
    side: Any
    intent: Any
    qty: Any
    instrument: Any
    entry_price: Any = None
    stop: Any = None
    target: Any = None


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: int
    last_price: Decimal


@dataclass(frozen=True)
class AccountState:
    """Account snapshot the gate checks against.

    ``placed_this_week`` must include today's orders as well; ``placed_today`` is the
    subset placed today.
    """

    cash: Decimal
    positions: tuple[Position, ...]
    start_of_day_equity: Decimal
    pnl_today: Decimal
    placed_today: tuple[Order, ...] = ()
    placed_this_week: tuple[Order, ...] = ()


class Decision(StrEnum):
    PASS = "PASS"
    BLOCK = "BLOCK"


class Code(StrEnum):
    MALFORMED = "MALFORMED"
    NO_STOP = "NO_STOP"
    STOP_WRONG_SIDE = "STOP_WRONG_SIDE"
    LOSS_PER_TRADE = "LOSS_PER_TRADE"
    REWARD_RISK = "REWARD_RISK"
    POSITION_SIZE = "POSITION_SIZE"
    OPEN_POSITIONS = "OPEN_POSITIONS"
    CASH_BUFFER = "CASH_BUFFER"
    WEEKLY_TRADES = "WEEKLY_TRADES"
    DAILY_LOSS = "DAILY_LOSS"
    DUPLICATE = "DUPLICATE"
    SHORT_DISABLED = "SHORT_DISABLED"
    MARGIN_DISABLED = "MARGIN_DISABLED"
    OPTIONS_DISABLED = "OPTIONS_DISABLED"
    OPTIONS_UNSUPPORTED = "OPTIONS_UNSUPPORTED"
    INVALID_ACCOUNT = "INVALID_ACCOUNT"
    INVALID_LIMITS = "INVALID_LIMITS"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True)
class Reason:
    code: Code
    detail: str


@dataclass(frozen=True)
class Verdict:
    """The gate's decision on one order.

    The verdict is bound to the exact order and limits it was made for through their
    hashes. Use :meth:`permits` before sending an order: any change to the order or the
    limits makes it return False.
    """

    index: int
    decision: Decision
    reasons: tuple[Reason, ...]
    order_hash: str
    limits_hash: str
    derived_intent: str | None

    @property
    def passed(self) -> bool:
        return self.decision is Decision.PASS

    @property
    def codes(self) -> tuple[Code, ...]:
        return tuple(r.code for r in self.reasons)

    def matches(self, order: Any, limits: Any) -> bool:
        """True only if ``order`` and ``limits`` are exactly what was checked."""
        try:
            return order_hash(order) == self.order_hash and limits_hash(limits) == self.limits_hash
        except Exception:
            return False

    def permits(self, order: Any, limits: Any) -> bool:
        """True only for a PASS verdict on this exact order under these exact limits."""
        return self.passed and not self.reasons and self.matches(order, limits)
