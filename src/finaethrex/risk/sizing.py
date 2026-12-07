"""Position sizing. Only this module decides how many shares an entry may have."""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal

from finaethrex.risk.config import RiskLimits
from finaethrex.risk.fx import Conversion, risk_per_share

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
    conversion: Conversion | None = None,
    foreign_exposure: Decimal | None = None,
) -> int:
    """Shares for a new entry, or 0 if none fit.

    The most shares whose loss at the stop fits ``max_loss_per_trade_pct`` of equity,
    reduced to fit the position cap (counting ``held_qty`` already held), the cash
    buffer and, for an entry in another currency, the foreign exposure cap.
    ``entry``, ``stop`` and ``last_price`` are in the share's own currency; ``equity``
    and ``cash`` in the base currency. ``conversion`` values the share's currency in the
    base (risk.fx), the base itself when None; ``foreign_exposure`` is the account's
    foreign exposure as risk.fx measures it, and must be given for an entry in another
    currency. Each limit is checked with the gate's own arithmetic, so the result passes
    the gate's loss, position, margin, cash-buffer and exposure checks for the same
    inputs.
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
    conv = conversion or Conversion.identity()
    foreign = conversion is not None and conversion.source is not None
    if foreign and foreign_exposure is None:
        raise ValueError("an entry in another currency needs the account's foreign exposure")

    def most(limit: Decimal, per_share: Decimal, fits) -> int:
        n = max(0, _floor(limit / per_share))
        while n > 0 and not fits(n):  # the gate's rounding decides, not the division's
            n -= 1
        return n

    max_loss = equity * limits.max_loss_per_trade_pct / HUNDRED
    loss = risk_per_share(conv, entry, stop)
    by_risk = most(max_loss, loss, lambda n: not loss * n > max_loss)

    ref_price = max(entry, last_price) if last_price is not None else entry
    max_position = equity * limits.max_position_pct / HUNDRED
    unit = conv.value_max(ref_price)
    by_position = most(max_position, unit, lambda n: not unit * n > max_position) - held_qty
    while by_position > 0 and unit * (held_qty + by_position) > max_position:
        by_position -= 1

    buffer = equity * limits.min_cash_buffer_pct / HUNDRED
    paid = conv.paid_max(entry)
    by_cash = most(cash - buffer, paid, lambda n: not (paid * n > cash or cash - paid * n < buffer))

    qty = min(by_risk, by_position, by_cash)
    if foreign:
        exposure_limit = equity * limits.max_foreign_exposure_pct / HUNDRED
        per = conv.value_max(entry)
        by_exposure = most(
            exposure_limit - foreign_exposure,
            per,
            lambda n: not foreign_exposure + per * n > exposure_limit,
        )
        qty = min(qty, by_exposure)
    return max(0, qty)
