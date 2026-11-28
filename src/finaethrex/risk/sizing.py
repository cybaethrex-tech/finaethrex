"""Position sizing. Only this module decides how many shares an entry may have."""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal

from finaethrex.risk.config import RiskLimits

HUNDRED = Decimal(100)


def _floor(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def _require_positive(name: str, value: object) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a positive finite Decimal, got {value}")
    return value


def size_position(
    *,
    entry: Decimal,
    stop: Decimal,
    equity: Decimal,
    cash: Decimal,
    limits: RiskLimits,
    held_qty: int = 0,
    last_price: Decimal | None = None,
) -> int:
    """Shares for a new entry, or 0 if none fit.

    shares = floor(equity * max_loss_per_trade_pct / 100 / |entry - stop|), then reduced
    to fit the position cap (counting ``held_qty`` already held) and the cash buffer.
    The result passes the gate's loss, position, margin and cash-buffer checks for the
    same inputs.
    """
    _require_positive("entry", entry)
    _require_positive("stop", stop)
    _require_positive("equity", equity)
    if not isinstance(cash, Decimal) or not cash.is_finite() or cash < 0:
        raise ValueError(f"cash must be a non-negative finite Decimal, got {cash!r}")
    if not isinstance(held_qty, int) or isinstance(held_qty, bool) or held_qty < 0:
        raise ValueError(f"held_qty must be a non-negative integer, got {held_qty!r}")
    if entry == stop:
        raise ValueError("entry equals stop: risk per share is zero")

    by_risk = _floor(equity * limits.max_loss_per_trade_pct / HUNDRED / abs(entry - stop))
    ref_price = max(entry, last_price) if last_price is not None else entry
    by_position = _floor(equity * limits.max_position_pct / HUNDRED / ref_price) - held_qty
    available_cash = cash - equity * limits.min_cash_buffer_pct / HUNDRED
    by_cash = _floor(available_cash / entry)
    return max(0, min(by_risk, by_position, by_cash))
