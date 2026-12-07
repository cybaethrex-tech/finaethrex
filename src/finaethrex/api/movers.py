"""Home's top movers: the companies whose price rose and fell most over the last trading
day or week, among the latest successful run's universe and the symbols held.

Every figure comes from the data source's daily closes. The change is
:func:`heatmap.change`, with its rules: measured on each market's own trading calendar
to its newest close, exactly one (a day) or five (a week) trading days back, so a
missing close never stretches the period. A company without such a change is not
listed, and the panel says how many were measured. A percentage has no unit, so
companies are ranked by it across markets; prices stay in their own currencies and are
never compared or added.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from finaethrex.api import charts, heatmap
from finaethrex.api import format as fmt
from finaethrex.api.charts import _weekdays_between
from finaethrex.api.listing import LISTINGS, Listing
from finaethrex.screener.calendar import TradingCalendar

TOP = 5  # rows each way
SPARK_BARS = 21  # a row's line: about a month of closes


@dataclass(frozen=True)
class Mover:
    symbol: str
    name: str | None
    currency: str
    close: Decimal  # the newest close, in ``currency``
    pct: Decimal  # rounded to one place
    base: date  # the close the change is measured from
    trend: charts.Trend | None

    @property
    def direction(self) -> str:
        return "up" if self.pct > 0 else "down"

    @property
    def text(self) -> str:
        """The change in words: "up 5.8% since the close of 26 Nov 2026"."""
        return (
            f"{self.direction} {fmt.pct(abs(self.pct), 1)} since the close of {fmt.day(self.base)}"
        )


@dataclass(frozen=True)
class Movers:
    period: str
    up: tuple[Mover, ...] = ()
    down: tuple[Mover, ...] = ()
    measured: int = 0  # companies with a change, flat ones included
    asked: int = 0  # companies looked at
    ends: tuple[tuple[Listing, date], ...] = ()  # each measured market's newest close
    problem: str | None = None

    @property
    def period_text(self) -> str:
        """ "Change over the last trading day to 4 Dec 2026"; per market when their
        newest closes differ."""
        if not self.ends:
            return ""
        if len({end for _, end in self.ends}) == 1:
            return heatmap.period_text(self.period, self.ends[0][1])
        span = "the last trading day" if self.period == "day" else "the last 5 trading days"
        each = ", ".join(f"{listing.country} to {fmt.day(end)}" for listing, end in self.ends)
        return f"Change over {span}: {each}"


def build(
    entries: Sequence[heatmap.Entry],
    today: date,
    period: str,
    calendars: Mapping[str, TradingCalendar] | None = None,
    top: int = TOP,
) -> Movers:
    """The ``top`` biggest rises and falls. A market whose newest close is more than
    ``heatmap.LATE_WEEKDAYS`` weekdays before ``today`` is not measured. Ties are
    broken by symbol, so the order never depends on how the entries came."""
    period = period if period in heatmap.PERIODS else "day"
    by_market: dict[str, list[heatmap.Entry]] = {}
    for e in entries:
        if e.listing.known and e.currency is not None:
            by_market.setdefault(e.listing.market, []).append(e)
    found: list[Mover] = []
    ends = []
    for market in [m for m in LISTINGS if m in by_market]:
        members = by_market[market]
        end = max((e.bars[-1].date for e in members if e.bars), default=None)
        if end is None or _weekdays_between(end, today) > heatmap.LATE_WEEKDAYS:
            continue
        calendar = (calendars or {}).get(market)
        measured = 0
        for e in members:
            moved = heatmap.change(e.bars, end, period, calendar)
            if isinstance(moved, str):
                continue
            measured += 1
            pct, base = moved
            trend = charts.close_trend(e.bars, today, SPARK_BARS)
            found.append(Mover(e.symbol, e.name, e.currency, e.bars[-1].close, pct, base, trend))
        if measured:
            ends.append((LISTINGS[market], end))
    up = sorted((m for m in found if m.pct > 0), key=lambda m: (-m.pct, m.symbol))
    down = sorted((m for m in found if m.pct < 0), key=lambda m: (m.pct, m.symbol))
    return Movers(period, tuple(up[:top]), tuple(down[:top]), len(found), len(entries), tuple(ends))
