"""Holdings by currency and by country, and the foreign-exposure limit (display only).

Every pound figure here is the risk gate's own: the account state comes from the same
provider the gate is given, the equity from :func:`finaethrex.risk.equity_for_risk`,
each holding's value in pounds from :func:`finaethrex.risk.fx.holdings_value` (the least
it would fetch: the pound up by the rate margin, less the conversion cost), and the
foreign exposure from :func:`finaethrex.risk.foreign_exposure`. Nothing here converts a
currency itself, and nothing in another currency is ever added to pounds without the
gate's rate, which is shown, with its date and margin, beside every converted figure.

A holding the gate cannot value (a stale or missing price, or no fresh rate) is listed
as not counted, with the reason: never given a guessed value. Countries come from the
data source's listings (api/listing.py); a symbol it does not list is "unknown".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from finaethrex.account import AccountProvider, AccountUnavailable
from finaethrex.api import charts
from finaethrex.api import format as fmt
from finaethrex.api.listing import Listing
from finaethrex.risk import AccountState, Position, RiskLimits, equity_for_risk, foreign_exposure
from finaethrex.risk.fx import Conversion, conversions, holdings_value
from finaethrex.store import AccountSnapshot

HUNDRED = Decimal(100)
SERIES = ("series-1", "series-2", "series-3", "series-4")  # app.css: the palette's series
CURRENCY_NAMES = {"GBP": "Pounds", "USD": "US dollars", "EUR": "Euros"}


def _pct_text(value: Decimal) -> str:
    return f"{value.normalize():f}%"


@dataclass(frozen=True)
class RateUsed:
    """The rate a currency was valued at, as the gate takes it."""

    pair: str
    rate: Decimal
    date: date
    margin_pct: Decimal
    cost_pct: Decimal

    @property
    def text(self) -> str:
        """ "at GBPUSD 1.2966 on 4 Dec 2026, less 2% margin and 0.25% conversion cost"."""
        return (
            f"at {self.pair} {fmt.number(self.rate, 4)} on {fmt.day(self.date)}, less "
            f"{_pct_text(self.margin_pct)} margin and {_pct_text(self.cost_pct)} conversion cost"
        )


def _rate_used(conv: Conversion, limits: RiskLimits) -> RateUsed | None:
    if conv.source is None:  # the base currency: no conversion
        return None
    return RateUsed(
        conv.source.pair,
        conv.source.rate,
        conv.source.date,
        limits.fx_rate_margin_pct,
        limits.fx_conversion_cost_pct,
    )


@dataclass(frozen=True)
class Line:
    """The counted holdings in one currency within a row."""

    currency: str
    value: Decimal  # in its own currency, at the last prices
    counted: Decimal  # in the base currency, as the equity used for risk counts it
    rate: RateUsed | None  # the rate it was converted at; None in the base currency
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class Row:
    """One currency, one country, or cash: its counted value and its share of equity."""

    key: str
    label: str
    flag: str | None  # a flag for a country row (_flags.html)
    lines: tuple[Line, ...]
    counted: Decimal  # base currency
    share: Decimal | None  # % of the equity used for risk; None when equity is not positive
    series: str  # the colour class of its segment

    @property
    def width(self) -> float:
        """Its segment's width in a 0-100 bar."""
        return 0.0 if self.share is None else float(max(Decimal(0), min(HUNDRED, self.share)))


@dataclass(frozen=True)
class Held:
    """One counted holding: its value in its own currency and as the gate counts it."""

    symbol: str
    currency: str
    value: Decimal  # in its own currency, at the last price
    counted: Decimal  # in the base currency: risk.fx.holdings_value of this holding alone
    rate: RateUsed | None  # None in the base currency


@dataclass(frozen=True)
class NotCounted:
    symbol: str
    currency: str
    value: Decimal | None  # in its own currency at the last price; None without a price
    country: str
    reason: str

    @property
    def currency_name(self) -> str:
        return CURRENCY_NAMES.get(self.currency, self.currency)


@dataclass(frozen=True)
class Exposure:
    """The foreign exposure against its limit, as the gate checks an entry in another
    currency. ``amount`` is None when a foreign holding has no fresh rate."""

    amount: Decimal | None
    limit: Decimal | None  # None when equity is not positive
    pct: Decimal | None  # of the equity used for risk
    limit_pct: Decimal
    unmeasured: tuple[str, ...]  # foreign holdings without a fresh rate

    @property
    def ratio(self) -> Decimal | None:
        if self.amount is None or self.limit is None:
            return None
        if not self.limit:
            return Decimal(1) if self.amount > 0 else Decimal(0)
        return self.amount / self.limit

    @property
    def over(self) -> bool:
        return self.ratio is not None and self.amount > self.limit

    @property
    def bar(self) -> float:
        return 0.0 if self.ratio is None else float(min(Decimal(1), self.ratio) * HUNDRED)


@dataclass(frozen=True)
class Largest:
    """The largest position as the gate's position-size check measures one: at the most
    it could be worth in the base currency (``Conversion.value_max`` of its last price,
    times its quantity), as a % of the equity used for risk. A holding in a currency
    with no fresh rate cannot be measured, and is named instead."""

    pct: Decimal | None  # None when the equity is not positive
    symbol: str | None  # None when nothing measurable is held
    unmeasured: tuple[str, ...]


@dataclass(frozen=True)
class Breakdown:
    base: str
    equity: Decimal  # the equity used for risk, as the gate measures it now
    measured_at: datetime
    cash: Row
    by_currency: tuple[Row, ...]
    by_country: tuple[Row, ...]
    not_counted: tuple[NotCounted, ...]
    exposure: Exposure
    rates: tuple[RateUsed, ...]
    held: tuple[Held, ...] = ()  # each counted holding, in the order of the account
    largest: Largest | None = None  # the largest position, as the gate sizes one
    state: AccountState | None = None  # the account state measured
    # When the account could not be read now: the snapshot's time, whose state this is.
    from_snapshot: datetime | None = None

    def share_of(self, amount: Decimal) -> Decimal | None:
        return amount / self.equity * HUNDRED if self.equity > 0 else None

    def segments(self, rows: tuple[Row, ...]) -> list[tuple[Row, float]]:
        """(row, x) for each segment of a stacked bar, cash last."""
        out, x = [], 0.0
        for row in (*rows, self.cash):
            if row.width > 0:
                out.append((row, round(x, 3)))
                x += row.width
        return out

    def summary(self, rows: tuple[Row, ...], what: str) -> str:
        """The bar in words, for screen readers."""
        parts = [f"{r.label} {fmt.pct(r.share)}" for r in (*rows, self.cash)]
        return (
            f"Equity used for risk by {what}, {fmt.money(self.equity, self.base)}: "
            + ", ".join(parts)
            + "."
        )


def breakdown(
    account: AccountProvider,
    limits: RiskLimits,
    listing: Callable[[str], Listing],
    now: datetime,
    snapshot: AccountSnapshot | None = None,
) -> Breakdown | None:
    """The breakdown of the account the gate would check an order against at ``now``.
    When the account cannot be read now, the latest ``snapshot``'s state, measured the
    same way and marked as such; None when there is neither."""
    try:
        return measure(account.account_state(now), limits, listing, now)
    except AccountUnavailable:
        if snapshot is None:
            return None
        return measure(snapshot_state(snapshot), limits, listing, now, snapshot.taken_at)


def snapshot_state(snapshot: AccountSnapshot) -> AccountState:
    """A snapshot's cash, holdings and rates as an account state; nothing placed since
    is known from it, and its equity stands for the start of the day's."""
    return AccountState(
        cash=snapshot.cash,
        positions=snapshot.positions,
        start_of_day_equity=snapshot.equity,
        pnl_today=Decimal(0),
        fx_rates=snapshot.fx_rates,
    )


def _not_counted_reason(p: Position, convs: dict[str, Conversion], problems, base: str) -> str:
    if p.currency not in convs:
        why = problems.get(p.currency)
        return f"no fresh rate ({why})" if why else f"no {base}{p.currency} rate in the snapshot"
    if p.price_date is None:
        return "no price"
    return f"stale price: last priced {fmt.day(p.price_date)}"


def measure(
    state: AccountState,
    limits: RiskLimits,
    listing: Callable[[str], Listing],
    now: datetime,
    from_snapshot: datetime | None = None,
) -> Breakdown:
    base = limits.base_currency
    convs, problems = conversions(state.fx_rates, limits, now)
    equity = equity_for_risk(state, limits, now)

    def share(amount: Decimal) -> Decimal | None:
        return amount / equity * HUNDRED if equity > 0 else None

    counted: list[tuple[Position, Listing, Decimal]] = []
    left_out: list[NotCounted] = []
    for p in state.positions:
        where = listing(p.symbol)
        value = holdings_value([p], convs)  # the gate's own figure: zero if it can't value it
        if p.stale or p.currency not in convs:
            left_out.append(
                NotCounted(
                    p.symbol,
                    p.currency,
                    None if p.price_date is None and p.stale else p.last_price * p.qty,
                    where.country,
                    _not_counted_reason(p, convs, problems, base),
                )
            )
        else:
            counted.append((p, where, value))

    def lines(items: list[tuple[Position, Listing, Decimal]]) -> tuple[Line, ...]:
        currencies = sorted({p.currency for p, _, _ in items}, key=lambda c: (c != base, c))
        out = []
        for c in currencies:
            mine = [(p, v) for p, _, v in items if p.currency == c]
            out.append(
                Line(
                    c,
                    sum((p.last_price * p.qty for p, _ in mine), Decimal(0)),
                    sum((v for _, v in mine), Decimal(0)),
                    _rate_used(convs[c], limits),
                    tuple(sorted(p.symbol for p, _ in mine)),
                )
            )
        return tuple(out)

    def row(i: int, key: str, label: str, flag: str | None, items) -> Row:
        ls = lines(items)
        total = sum((ln.counted for ln in ls), Decimal(0))
        return Row(key, label, flag, ls, total, share(total), SERIES[i % len(SERIES)])

    currencies = sorted({p.currency for p, _, _ in counted}, key=lambda c: (c != base, c))
    by_currency = tuple(
        row(i, c, CURRENCY_NAMES.get(c, c), None, [t for t in counted if t[0].currency == c])
        for i, c in enumerate(currencies)
    )
    # Countries in a fixed order (the known listings first), each with its currencies.
    places: dict[str, Listing] = {}
    for _, where, _ in counted:
        places.setdefault(where.country, where)
    order = sorted(places.values(), key=lambda w: (not w.known, w.country))
    by_country = tuple(
        row(
            i,
            w.short.lower() if w.known else "unknown",
            w.country,
            w.flag,
            [t for t in counted if t[1].country == w.country],
        )
        for i, w in enumerate(order)
    )
    cash = Row("cash", "Cash", None, (), state.cash, share(state.cash), "series-cash")

    amount = foreign_exposure(state, limits, now)
    unmeasured = tuple(
        p.symbol for p in state.positions if p.currency != base and p.currency not in convs
    )
    limit = equity * limits.max_foreign_exposure_pct / HUNDRED if equity > 0 else None
    exposure = Exposure(
        amount,
        limit,
        None if amount is None else share(amount),
        limits.max_foreign_exposure_pct,
        unmeasured,
    )
    rates = tuple(r for c in sorted(convs) if (r := _rate_used(convs[c], limits)) is not None)
    held = tuple(
        Held(p.symbol, p.currency, p.last_price * p.qty, v, _rate_used(convs[p.currency], limits))
        for p, _, v in counted
    )
    sized = {
        p.symbol: convs[p.currency].value_max(p.last_price) * p.qty
        for p in state.positions
        if p.currency in convs
    }
    top = max(sorted(sized), key=lambda sym: sized[sym], default=None)
    largest = Largest(
        None if equity <= 0 else (sized[top] if top else Decimal(0)) / equity * HUNDRED,
        top,
        tuple(p.symbol for p in state.positions if p.currency not in convs),
    )
    return Breakdown(
        base, equity, now, cash, by_currency, by_country, tuple(left_out), exposure, rates,
        held, largest, state, from_snapshot,
    )  # fmt: skip


def snapshot_note(b: Breakdown) -> str:
    return (
        f"Holdings valued from the snapshot taken {fmt.stamp(b.from_snapshot)}, because the "
        "account could not be read now."
    )


def allocation(b: Breakdown) -> charts.Bars:
    """The Allocation card: each counted holding at the value this breakdown counts it
    at (the gate's own), plus cash, as shares of the same equity used for risk, so its
    total is the holdings card's. A converted slice is noted with the rate; a holding
    the gate cannot value stays out of the chart, with the reason."""
    notes = [
        f"{h.symbol} ({fmt.money(h.value, h.currency)}) converted {h.rate.text}, as the risk "
        f"gate values {h.currency} holdings."
        for h in b.held
        if h.rate is not None
    ]
    base_name = CURRENCY_NAMES.get(b.base, b.base).lower()
    for n in b.not_counted:
        held_in = "" if n.currency == b.base else f", held in {n.currency_name}"
        # the gate has no fresh rate for it: the only case pounds are not added
        why = (
            f"not added to {base_name}: {n.reason}"
            if n.symbol in b.exposure.unmeasured
            else n.reason
        )
        notes.append(
            f"Not in the chart: {n.symbol}{held_in}: {why}, so it counts as zero in the equity "
            "used for risk."
        )
    if b.from_snapshot is not None:
        notes.append(snapshot_note(b))
    chart = charts.allocation(
        [(h.symbol, h.counted) for h in b.held], b.cash.counted, b.equity, b.base
    )
    return replace(chart, notes=tuple(notes))
