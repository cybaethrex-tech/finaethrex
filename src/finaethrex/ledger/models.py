"""The ledger engine's types (docs/design/outcome-ledger.md).

Plain, frozen values with no behaviour beyond checking themselves. The engine reads bars
and a calendar through the two small protocols below, so it never imports the screener,
the store or the risk module: the screener's ``Bar`` and ``TradingCalendar`` fit them
as they are, and so would a paid provider's.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from enum import StrEnum
from typing import Protocol

MAX_COST_PCT = Decimal(10)  # a leg costing more than 10% is a typo, not a cost
# A non-zero number's decimal exponent must be within this, and it may carry at most this
# many significant digits, so every sum, product and quotient the engine makes stays far
# inside exact Decimal arithmetic.
MAX_EXPONENT = 12
MAX_DIGITS = 15
# The engine's own Decimal context: results never depend on the caller's.
CONTEXT = Context(
    prec=28,
    rounding=ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    traps=[InvalidOperation, DivisionByZero, Overflow],
)


class BarLike(Protocol):
    """One daily bar of traded prices, adjusted for splits only, as the importer stores
    them. Nothing else on a bar (such as the dividend-adjusted close) is ever read."""

    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


class CalendarLike(Protocol):
    def is_trading_day(self, day: date) -> bool: ...


def _significant_digits(value: Decimal) -> int:
    digits = value.as_tuple().digits
    while len(digits) > 1 and digits[-1] == 0:
        digits = digits[:-1]
    return len(digits)


def in_range(value: object) -> bool:
    """A finite Decimal of a sane size: zero, or between 1e-12 and 1e13 in size, with at
    most 15 significant digits. Needs no Decimal context."""
    return (
        isinstance(value, Decimal)
        and value.is_finite()
        and (
            value.is_zero()
            or (abs(value.adjusted()) <= MAX_EXPONENT and _significant_digits(value) <= MAX_DIGITS)
        )
    )


def _decimal(value: object, name: str) -> Decimal:
    if not in_range(value):
        raise ValueError(f"{name} must be a finite Decimal of a sane size, got {value!r}")
    return value


def _day(value: object, name: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{name} must be a date (not a datetime), got {value!r}")
    return value


@dataclass(frozen=True)
class Terms:
    """A limit buy with its stop and target, as set by the proposer's rules from the
    close of ``reference_date`` (``reference_price``). ``as_of`` is the run's date in the
    trade's market. ``earliest_fill`` is the first day whose session opened after the run
    was made (worked out by the caller from the run's time and the market's hours). A
    session can fill only if it is after both dates and on or after ``earliest_fill``.
    The ledger never sets or changes the levels."""

    reference_date: date
    reference_price: Decimal
    as_of: date
    earliest_fill: date
    limit: Decimal
    stop: Decimal
    target: Decimal

    def __post_init__(self) -> None:
        reference_date = _day(self.reference_date, "reference_date")
        if _day(self.as_of, "as_of") < reference_date:
            raise ValueError(f"as_of {self.as_of} is before reference_date {reference_date}")
        if _day(self.earliest_fill, "earliest_fill") <= self.as_of:
            raise ValueError(
                f"earliest_fill {self.earliest_fill} must be after as_of {self.as_of}: the "
                "run is made after the close it reads"
            )
        if _decimal(self.reference_price, "reference_price") <= 0:
            raise ValueError(f"reference_price must be positive, got {self.reference_price}")
        stop = _decimal(self.stop, "stop")
        limit = _decimal(self.limit, "limit")
        target = _decimal(self.target, "target")
        if not 0 < stop < limit < target:
            raise ValueError(f"need 0 < stop < limit < target, got {stop}, {limit}, {target}")

    @property
    def start(self) -> date:
        """The day after which the order can first fill."""
        return self.earliest_fill - timedelta(days=1)

    @property
    def risk(self) -> Decimal:
        """The planned risk per share: one R."""
        return self.limit - self.stop


@dataclass(frozen=True)
class Rules:
    """How long the limit order lives, how long a trade is held, and how far the stored
    close on the reference date may now differ from the reference price before the
    prices count as revised (a likely split)."""

    entry_window_sessions: int
    max_holding_sessions: int
    price_revision_pct: Decimal

    def __post_init__(self) -> None:
        for name in ("entry_window_sessions", "max_holding_sessions"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{name} must be a whole number of at least 1, got {value!r}")
        pct = _decimal(self.price_revision_pct, "price_revision_pct")
        if not 0 < pct < 100:
            raise ValueError(f"price_revision_pct must be between 0 and 100, got {pct}")


@dataclass(frozen=True)
class Costs:
    """Estimated costs per leg, in percent of the amount traded. Worked out by the caller
    (stamp duty, spread, currency conversion); the engine only applies them."""

    buy_pct: Decimal
    sell_pct: Decimal

    def __post_init__(self) -> None:
        for name in ("buy_pct", "sell_pct"):
            value = _decimal(getattr(self, name), name)
            if not 0 <= value <= MAX_COST_PCT:
                raise ValueError(f"{name} must be between 0 and {MAX_COST_PCT}, got {value}")


class EntryAt(StrEnum):
    OPEN = "open"  # the open was below the limit and above the stop
    LIMIT = "limit"  # the day traded through the limit


class Ended(StrEnum):
    TARGET = "target"  # traded through the target: exit at the target
    TARGET_GAP = "target_gap"  # opened above the target: exit at the open
    STOP = "stop"  # touched the stop: exit at the stop
    STOP_GAP = "stop_gap"  # opened at or below the stop: exit at the open
    TIME_LIMIT = "time_limit"  # held for the most sessions: exit at that close
    OPEN = "open"  # filled, not resolved when the data ends: marked at the last close
    PENDING = "pending"  # the entry window is still running when the data ends
    CANCELLED = "cancelled"  # opened at or below the stop before any fill
    NOT_FILLED = "not_filled"  # the window ended without a fill
    NOT_SIMULATED = "not_simulated"  # a data problem: see the reason


@dataclass(frozen=True)
class TradeResult:
    """What a limit order with these terms would have done. Prices are in the trade's own
    currency. The figures after estimated costs come first, as they are shown."""

    ended: Ended
    reason: str | None = None  # why it was not simulated
    last_date: date | None = None  # the last bar read
    fill_day: int | None = None  # 1 = the first session of the entry window
    entry_date: date | None = None
    entry_price: Decimal | None = None
    entry_at: EntryAt | None = None
    exit_date: date | None = None
    exit_price: Decimal | None = None
    mark_date: date | None = None  # an open trade's last close
    mark_price: Decimal | None = None
    ambiguous: bool = False  # the exit bar went through both the stop and the target
    return_after_costs: Decimal | None = None
    return_before_costs: Decimal | None = None
    r_after_costs: Decimal | None = None
    r_before_costs: Decimal | None = None

    @property
    def exit_at_open(self) -> bool:
        return self.ended in (Ended.STOP_GAP, Ended.TARGET_GAP)


@dataclass(frozen=True)
class BenchmarkPoint:
    """One day's total-return level of a benchmark (a tracker's adjusted or accumulating
    price, or a cash index), in the benchmark's own currency."""

    date: date
    level: Decimal


@dataclass(frozen=True)
class BenchmarkWindow:
    """A benchmark's return between two of its points, with the points it used.
    ``change`` is worked out once, in the engine's own Decimal context."""

    start_date: date
    start_level: Decimal
    end_date: date
    end_level: Decimal
    change: Decimal

    @classmethod
    def between(cls, start: date, start_level: Decimal, end: date, end_level: Decimal):
        with localcontext(CONTEXT):
            change = end_level / start_level - 1
        return cls(start, start_level, end, end_level, change)


@dataclass(frozen=True)
class Unavailable:
    """No benchmark figure for a trade, and why: never an estimate."""

    reason: str
