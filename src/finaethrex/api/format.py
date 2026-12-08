"""How numbers and dates read on every page. Jinja filters; each takes None as missing.

* Money: two decimals, thousands separators, the currency sign: £12,345.67.
* Signed money (profit or loss): always a sign, +£120.00 or −£45.10.
* Percentages: two decimals; signed ones always carry the sign: +1.25%, −0.40%.
* Negatives use the minus sign U+2212, not a hyphen.
* Dates: 27 Nov 2026. Timestamps: 27 Nov 2026 14:05 UTC.

A missing value renders as an em dash. Templates pair it with the reason (``missing``
in ``_ui.html``): a bare dash is never the whole story.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

MINUS = "−"
MISSING = "—"
CURRENCY_SIGNS = {"GBP": "£", "USD": "$", "EUR": "€"}


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value)) if not isinstance(value, Decimal) else value
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _grouped(amount: Decimal, places: int) -> str:
    return f"{abs(amount):,.{places}f}"


def _is_negative(amount: Decimal, places: int) -> bool:
    """Negative once rounded: -0.004 at two places shows as 0.00, unsigned."""
    return amount.quantize(Decimal(1).scaleb(-places)) < 0


def money(value: Any, currency: str | None = "GBP") -> str:
    amount = _decimal(value)
    if amount is None:
        return MISSING
    sign = CURRENCY_SIGNS.get(currency or "", "")
    body = _grouped(amount, 2)
    prefix = MINUS if _is_negative(amount, 2) else ""
    return f"{prefix}{sign}{body}" if sign else f"{prefix}{body} {currency or ''}".rstrip()


def signed_money(value: Any, currency: str | None = "GBP") -> str:
    amount = _decimal(value)
    if amount is None:
        return MISSING
    text = money(amount, currency)
    return text if text.startswith(MINUS) else f"+{text}"


def pct(value: Any, places: int = 2) -> str:
    amount = _decimal(value)
    if amount is None:
        return MISSING
    prefix = MINUS if _is_negative(amount, places) else ""
    return f"{prefix}{_grouped(amount, places)}%"


def signed_pct(value: Any, places: int = 2) -> str:
    text = pct(value, places)
    if text == MISSING or text.startswith(MINUS):
        return text
    return f"+{text}"


def number(value: Any, places: int = 0) -> str:
    amount = _decimal(value)
    if amount is None:
        return MISSING
    prefix = MINUS if _is_negative(amount, places) else ""
    return f"{prefix}{_grouped(amount, places)}"


def day(value: date | datetime | None) -> str:
    if value is None:
        return MISSING
    if isinstance(value, datetime):
        value = value.astimezone(UTC).date()
    return f"{value.day} {value:%b %Y}"


def stamp(value: datetime | None) -> str:
    if value is None:
        return MISSING
    value = value.astimezone(UTC)
    return f"{value.day} {value:%b %Y %H:%M} UTC"


def tone(value: Any) -> str:
    """'pos', 'neg' or '' for a profit or loss: the colour class beside its sign."""
    amount = _decimal(value)
    if amount is None or amount == 0:
        return ""
    return "pos" if amount > 0 else "neg"


def score_band(value: Any) -> str:
    """A percentile score's colour band: 'band-low' below 1/3, 'band-high' from 2/3,
    'band-mid' between, '' when there is none. The number is always written beside it."""
    if value is None:
        return ""
    v = float(value)
    return "band-low" if v < 1 / 3 else "band-high" if v >= 2 / 3 else "band-mid"


FILTERS = {
    "money": money,
    "signed_money": signed_money,
    "pct": pct,
    "signed_pct": signed_pct,
    "number": number,
    "day": day,
    "stamp": stamp,
    "tone": tone,
    "score_band": score_band,
}
