import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from finaethrex.risk import AccountState, Order, Position, RiskLimits, evaluate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "risk"
PRICE_FIELDS = ("entry_price", "stop", "target")
NOW = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)  # fixed clock: tests never read system time


def _order(data: dict) -> Order:
    values = dict(data)
    for name in PRICE_FIELDS:
        if values.get(name) is not None:
            values[name] = Decimal(values[name])
    return Order(**values)


def load_account(name: str) -> AccountState:
    data = json.loads((FIXTURES / name).read_text())
    return AccountState(
        cash=Decimal(data["cash"]),
        positions=tuple(
            Position(p["symbol"], p["qty"], Decimal(p["last_price"]), p["currency"])
            for p in data["positions"]
        ),
        start_of_day_equity=Decimal(data["start_of_day_equity"]),
        pnl_today=Decimal(data["pnl_today"]),
        placed_today=tuple(_order(o) for o in data["placed_today"]),
        placed_this_week=tuple(_order(o) for o in data["placed_this_week"]),
    )


def entry(
    symbol: str = "XYZ",
    qty: int = 50,
    entry_price: str | None = "100",
    stop: str | None = "80",
    target: str | None = "140",
    side: str = "buy",
    instrument: str = "equity",
    intent: str = "entry",
    currency: str = "GBP",
) -> Order:
    """Default: risk 20/share x 50 = 1000 (the 1% limit), cost 5000, reward:risk 2."""

    def dec(v: str | None) -> Decimal | None:
        return None if v is None else Decimal(v)

    return Order(
        symbol=symbol,
        side=side,
        intent=intent,
        qty=qty,
        instrument=instrument,
        currency=currency,
        entry_price=dec(entry_price),
        stop=dec(stop),
        target=dec(target),
    )


def exit_order(symbol: str, qty: int, currency: str = "GBP") -> Order:
    return Order(
        symbol=symbol, side="sell", intent="exit", qty=qty, instrument="equity", currency=currency
    )


def run_gate(orders, account: AccountState, limits: RiskLimits, now: datetime = NOW):
    return evaluate(orders, account, limits, now=now)
