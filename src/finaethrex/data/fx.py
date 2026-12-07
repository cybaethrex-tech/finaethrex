"""Exchange rates: one daily series per currency pair, cut at as_of like prices.

A pair is written BASE then QUOTE, e.g. ``GBPUSD``, and its rate is how many units of
the quote currency one unit of the base buys: GBPUSD 1.27 means one pound buys 1.27
dollars. An amount in the quote currency is therefore worth ``amount / rate`` in the
base currency. :meth:`FxRate.to_base` is the one place that conversion is written.

A rate's age is counted in weekdays, Monday to Friday, with no holiday list: currencies
trade on UK and US exchange holidays, so neither exchange calendar fits. A rate older
than the limit is stale. A holding or entry that needs a stale or missing rate cannot be
valued, and is treated like a holding whose price is stale.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from finaethrex.data.provider import DataError

if TYPE_CHECKING:
    from finaethrex.data.provider import DataProvider

PAIR = re.compile(r"([A-Z]{3})([A-Z]{3})")
PENCE = "GBX"


@dataclass(frozen=True)
class RateRow:
    """One day's rate, as the data directory holds it."""

    date: date
    rate: Decimal


@dataclass(frozen=True)
class FxRate:
    """The rate for ``pair`` as known on some as_of: the latest on or before it, with
    its age in weekdays and whether that age is past the limit."""

    pair: str
    rate: Decimal
    date: date
    age: int
    stale: bool

    @property
    def base(self) -> str:
        return self.pair[:3]

    @property
    def quote(self) -> str:
        return self.pair[3:]

    def to_base(self, amount: Decimal) -> Decimal:
        """``amount`` in the quote currency, in the base currency: dollars to pounds."""
        return amount / self.rate


@dataclass(frozen=True)
class MissingRate:
    """No usable rate for ``pair`` on some as_of, and why."""

    pair: str
    reason: str


def check_pair(pair: object, where: str) -> tuple[str, str]:
    """(base, quote) of a pair such as GBPUSD. Raises DataError if it is not two
    different 3-letter codes, or names GBX (pence)."""
    match = PAIR.fullmatch(pair) if isinstance(pair, str) else None
    if match is None:
        raise DataError(f"{where}: a currency pair is two 3-letter codes, got {pair!r}")
    base, quote = match.groups()
    if PENCE in (base, quote):
        raise DataError(f"{where}: the pair {pair} names GBX (pence); rates are in pounds")
    if base == quote:
        raise DataError(f"{where}: the pair {pair} names the same currency twice")
    return base, quote


def weekdays_after(earlier: date, later: date) -> int:
    """Weekdays after ``earlier``, up to and including ``later``."""
    if later <= earlier:
        return 0
    full_weeks, extra = divmod((later - earlier).days, 7)
    count = full_weeks * 5
    for i in range(1, extra + 1):
        if (earlier + timedelta(days=i)).weekday() < 5:
            count += 1
    return count


def mark_rate(rows: Sequence[RateRow], pair: str, as_of: date, *, max_age: int) -> FxRate | None:
    """The latest rate on or before ``as_of``, marked stale when it is more than
    ``max_age`` weekdays old; None when there is none."""
    known = [r for r in rows if r.date <= as_of]
    if not known:
        return None
    last = max(known, key=lambda r: r.date)
    age = weekdays_after(last.date, as_of)
    return FxRate(pair, last.rate, last.date, age=age, stale=age > max_age)


def mark_rates(
    provider: DataProvider, base: str, currencies: Iterable[str], as_of: date, *, max_age: int
) -> dict[str, FxRate | MissingRate]:
    """For each currency other than ``base``, the rate from ``base`` to it as known on
    ``as_of`` (pair ``base + currency``), or a :class:`MissingRate` saying why there is
    none: no rate on or before as_of, or a rate file that could not be read."""
    out: dict[str, FxRate | MissingRate] = {}
    for currency in sorted(set(currencies) - {base}):
        pair = base + currency
        try:
            rate = mark_rate(provider.fx_rates(pair, as_of), pair, as_of, max_age=max_age)
        except DataError as exc:
            out[currency] = MissingRate(pair, str(exc))
            continue
        out[currency] = rate or MissingRate(pair, f"no {pair} rate on or before {as_of}")
    return out
