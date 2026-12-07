"""Valuing what is held or traded in another currency in the base currency.

A rate is how many units of the quote currency one unit of the base buys (GBPUSD 1.25:
one pound buys $1.25), so an amount in the quote currency is worth ``amount / rate`` in
the base. Every conversion here leans the safe way for the account, with ``margin`` the
most the rate is assumed to move against it and ``cost`` the broker's charge on each
conversion:

* :meth:`Conversion.loss_per_share`: the pounds paid for a share, less the pounds got
  back at the stop with the pound up by the margin. Both conversions are charged.
* :meth:`Conversion.paid_max`: the most a purchase could cost, the order filling after
  the rate was taken: the pound down by the margin, plus the cost. For cash checks.
* :meth:`Conversion.value_max`: the most a holding could be worth, the pound down by the
  margin. For the position cap and foreign exposure.
* :meth:`Conversion.value_min`: the least a holding would fetch, the pound up by the
  margin, less the cost. For the equity used for risk.

In the base currency each of these is the amount itself.

A rate is judged by its age at the time of the check, in weekdays (currencies trade on
exchange holidays): older than ``max_rate_age_weekdays`` and it has expired; dated after
the day of the check and it is unusable. Nothing in a
currency without a fresh rate can be valued: such a holding counts as zero, like a stale
price, and an entry in it is blocked. Exits never need a rate.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.risk.config import CURRENCY_RE, PENCE_CURRENCY, RiskLimits
from finaethrex.risk.models import AccountState, ExchangeRate, Position

ONE = Decimal(1)
HUNDRED = Decimal(100)
PAIR_RE = re.compile(r"[A-Z]{6}")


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


def rate_age(rate: ExchangeRate, now: datetime) -> int:
    """Weekdays from the rate's date to the UTC day of ``now``."""
    return weekdays_after(rate.date, now.astimezone(UTC).date())


@dataclass(frozen=True)
class Conversion:
    rate: Decimal
    margin: Decimal  # a fraction: 0.02 for 2%
    cost: Decimal  # a fraction: 0.0025 for 0.25%
    source: ExchangeRate | None = None  # the rate it was built from; None in the base

    @classmethod
    def identity(cls) -> Conversion:
        return cls(ONE, Decimal(0), Decimal(0))

    @classmethod
    def at(cls, rate: ExchangeRate, limits: RiskLimits) -> Conversion:
        return cls(
            rate.rate,
            limits.fx_rate_margin_pct / HUNDRED,
            limits.fx_conversion_cost_pct / HUNDRED,
            source=rate,
        )

    def loss_per_share(self, entry: Decimal, stop: Decimal) -> Decimal:
        paid = entry * (ONE + self.cost) / self.rate
        back = stop * (ONE - self.cost) / (self.rate * (ONE + self.margin))
        return paid - back

    def paid_max(self, amount: Decimal) -> Decimal:
        return amount * (ONE + self.cost) / (self.rate * (ONE - self.margin))

    def value_max(self, amount: Decimal) -> Decimal:
        return amount / (self.rate * (ONE - self.margin))

    def value_min(self, amount: Decimal) -> Decimal:
        return amount * (ONE - self.cost) / (self.rate * (ONE + self.margin))


def risk_per_share(conv: Conversion, entry: Decimal, stop: Decimal) -> Decimal:
    """The loss at the stop per share in the base currency, as the gate and sizing take
    it: :meth:`Conversion.loss_per_share` for a long with its stop below entry; otherwise
    (a short, which the gate blocks anyway) the most the distance could be worth."""
    if stop < entry:
        return conv.loss_per_share(entry, stop)
    return conv.value_max(abs(entry - stop))


def _problem(item: Any, base: str) -> tuple[str | None, str | None]:
    """(quote currency, what is wrong) for one rate; (None, None) when it is about
    another base or cannot be read at all, so it says nothing about any currency."""
    if not isinstance(item, ExchangeRate) or not isinstance(item.pair, str):
        return None, None
    if not PAIR_RE.fullmatch(item.pair) or item.pair[:3] != base:
        return None, None
    quote = item.pair[3:]
    if quote in (base, PENCE_CURRENCY) or not CURRENCY_RE.fullmatch(quote):
        return None, None
    rate = item.rate
    if not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0:
        return quote, f"the {item.pair} rate {rate!r} is not a positive number"
    if isinstance(item.date, datetime) or not isinstance(item.date, date):
        return quote, f"the {item.pair} rate has no date"
    return quote, None


def conversions(
    rates: Iterable[Any], limits: RiskLimits, now: datetime
) -> tuple[dict[str, Conversion], dict[str, str]]:
    """(a conversion for each currency with a fresh rate, the base included; why there
    is none, for each currency whose rate is unusable or has expired). Never raises:
    a bad rate only stops what needs it, so it can never block an exit."""
    base = limits.base_currency
    found: dict[str, list[ExchangeRate]] = {}
    problems: dict[str, str] = {}
    try:
        items = list(rates) if isinstance(rates, (tuple, list)) else []
    except Exception:
        items = []
    for item in items:
        quote, problem = _problem(item, base)
        if quote is None:
            continue
        if problem is not None:
            problems[quote] = problem
        else:
            found.setdefault(quote, []).append(item)
    out = {base: Conversion.identity()}
    today = now.astimezone(UTC).date()
    for quote, items_for in found.items():
        if quote in problems:
            continue
        if len(items_for) > 1:
            problems[quote] = f"the account holds {len(items_for)} {base}{quote} rates"
            continue
        rate = items_for[0]
        if rate.date > today:  # its age would come out as 0, and look fresh
            problems[quote] = (
                f"the {rate.pair} rate of {rate.date} is dated after {today}, the day of the "
                "check: a rate from the future cannot be used"
            )
            continue
        age = rate_age(rate, now)
        if age > limits.max_rate_age_weekdays:
            problems[quote] = (
                f"the {rate.pair} rate of {rate.date} is {age} weekdays old on {today}, "
                f"more than {limits.max_rate_age_weekdays}: the rate has expired; a fresh "
                "run or a data refresh is needed"
            )
            continue
        out[quote] = Conversion.at(rate, limits)
    return out, problems


def holdings_value(positions: Iterable[Position], convs: dict[str, Conversion]) -> Decimal:
    """What the holdings count for in equity: the least each would fetch in the base
    currency. A stale holding, or one in a currency without a fresh rate, counts zero."""
    return sum(
        (
            convs[p.currency].value_min(p.last_price) * p.qty
            for p in positions
            if not p.stale and p.currency in convs
        ),
        Decimal(0),
    )


def exposure(
    positions: Iterable[Position], convs: dict[str, Conversion], base: str
) -> tuple[Decimal, list[str]]:
    """(the most the holdings in other currencies could be worth, stale ones at their
    last price; those that cannot be valued for want of a fresh rate)."""
    total, unknown = Decimal(0), []
    for p in positions:
        if p.currency == base:
            continue
        if p.currency not in convs:
            unknown.append(f"position {p.symbol} in {p.currency}")
            continue
        total += convs[p.currency].value_max(p.last_price) * p.qty
    return total, unknown


def equity_for_risk(account: AccountState, limits: RiskLimits, now: datetime) -> Decimal:
    """The equity every % limit is taken of, as the gate measures it: cash plus the
    holdings at the least they would fetch. Sizing, the snapshot and the gate all use it."""
    convs, _ = conversions(account.fx_rates, limits, now)
    return account.cash + holdings_value(account.positions, convs)


def foreign_exposure(account: AccountState, limits: RiskLimits, now: datetime) -> Decimal | None:
    """The account's foreign exposure as the gate measures it; None when a foreign
    holding has no fresh rate, so it cannot be measured and foreign entries are blocked."""
    convs, _ = conversions(account.fx_rates, limits, now)
    total, unknown = exposure(account.positions, convs, limits.base_currency)
    return None if unknown else total
