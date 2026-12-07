"""Data types for the risk gate.

Field types on ``Order`` are deliberately loose (``Any``): orders arrive from other
modules and the gate must be able to represent, hash and reject malformed input
rather than crash on it. All validation happens in the gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from finaethrex.risk.hashing import account_hash, limits_hash, order_hash


@dataclass(frozen=True)
class Order:
    """A proposed or placed order.

    ``intent`` is the declared intent ("entry" or "exit"). The gate does not trust it:
    it derives the real intent from side and holdings and blocks on disagreement.
    ``currency`` is an ISO code such as "GBP"; prices are in that currency's main unit.
    """

    symbol: Any
    side: Any
    intent: Any
    qty: Any
    instrument: Any
    currency: Any
    entry_price: Any = None
    stop: Any = None
    target: Any = None


@dataclass(frozen=True)
class Position:
    """A held position at its last known price.

    ``stale`` marks a price older than the screener's staleness limit (a suspended
    stock, say). The gate and sizing count a stale position as zero in equity, so new
    positions are sized smaller, not larger; it still uses a slot and can be exited.
    ``price_date`` and ``price_age`` (trading days from that date to the as_of it was
    marked at) say how old the price is. All three are left at their defaults when
    the price's age is not known."""

    symbol: str
    qty: int
    last_price: Decimal
    currency: str
    stale: bool = False
    price_date: date | None = None
    price_age: int | None = None


@dataclass(frozen=True)
class ExchangeRate:
    """How many units of the quote currency one unit of the base buys, on ``date``:
    ``ExchangeRate("GBPUSD", Decimal("1.25"), day)`` means one pound buys $1.25. The gate
    judges its age at the time of each check (see risk.fx)."""

    pair: str
    rate: Decimal
    date: date


@dataclass(frozen=True)
class AccountState:
    """Account snapshot the gate checks against.

    ``placed_this_week`` must include today's orders as well; ``placed_today`` is the
    subset placed today. ``cash``, ``start_of_day_equity`` and ``pnl_today`` are in the
    limits' base currency.
    """

    cash: Decimal
    positions: tuple[Position, ...]
    start_of_day_equity: Decimal
    pnl_today: Decimal
    placed_today: tuple[Order, ...] = ()
    placed_this_week: tuple[Order, ...] = ()
    # Rates from the base currency to each other currency held or traded, as taken by
    # the run. Part of the account, so a verdict's account hash is bound to them.
    fx_rates: tuple[ExchangeRate, ...] = ()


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
    ALREADY_EXITING = "ALREADY_EXITING"  # exits ahead in the batch already sell these shares
    SHORT_DISABLED = "SHORT_DISABLED"
    SHORT_UNSUPPORTED = "SHORT_UNSUPPORTED"
    MARGIN_DISABLED = "MARGIN_DISABLED"
    MARGIN_UNSUPPORTED = "MARGIN_UNSUPPORTED"
    OPTIONS_DISABLED = "OPTIONS_DISABLED"
    OPTIONS_UNSUPPORTED = "OPTIONS_UNSUPPORTED"
    CURRENCY_UNSUPPORTED = "CURRENCY_UNSUPPORTED"
    FX_RATE_MISSING = "FX_RATE_MISSING"  # no fresh rate to value an entry in pounds
    FOREIGN_EXPOSURE = "FOREIGN_EXPOSURE"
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

    The verdict is bound to the exact order, limits and account state it was made for,
    through their hashes, and to the time it was made. Use :meth:`permits` immediately
    before sending an order: it fails if any of those changed or the verdict is older
    than ``verdict_max_age_seconds``.
    """

    index: int
    decision: Decision
    reasons: tuple[Reason, ...]
    order_hash: str
    limits_hash: str
    account_hash: str
    created_at: datetime
    derived_intent: str | None
    fx_rate: ExchangeRate | None = None  # the rate an entry in another currency was valued at

    @property
    def passed(self) -> bool:
        return self.decision is Decision.PASS

    @property
    def codes(self) -> tuple[Code, ...]:
        return tuple(r.code for r in self.reasons)

    def matches(self, order: Any, limits: Any, account: Any) -> bool:
        """True only if ``order``, ``limits`` and ``account`` are exactly what was checked."""
        try:
            return (
                order_hash(order) == self.order_hash
                and limits_hash(limits) == self.limits_hash
                and account_hash(account) == self.account_hash
            )
        except Exception:
            return False

    def is_fresh(self, limits: Any, now: Any) -> bool:
        """True if ``now`` is no earlier than creation and within the max age."""
        try:
            if not isinstance(now, datetime) or now.utcoffset() is None:
                return False
            max_age = timedelta(seconds=limits.verdict_max_age_seconds)
            return timedelta(0) <= now - self.created_at <= max_age
        except Exception:
            return False

    def permits(self, order: Any, limits: Any, account: Any, now: datetime) -> bool:
        """True only for a fresh PASS verdict on this exact order, limits and account.

        ``now`` is supplied by the caller (a timezone-aware datetime); the risk module
        never reads the system clock.
        """
        return (
            self.passed
            and not self.reasons
            and self.matches(order, limits, account)
            and self.is_fresh(limits, now)
        )
