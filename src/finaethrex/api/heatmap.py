"""The Research page's market heatmap: one tile per company, its area its market value,
its colour its price change over the last trading day or week.

Every figure comes from the data source: the market value from the company's latest
published fundamentals on or before the run's data date, the change from its daily
closes, already cut at that date by the provider. Currencies are never mixed: each map
holds one market's companies in one currency, so a tile is only sized against tiles in
the same currency. A company without a market value or a usable change is left out and
named, never given a size. The layout is a squarified treemap (Bruls, Huizing and van
Wijk), computed here; ``_charts.html`` draws it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from finaethrex.analyst.models import FundamentalsSnapshot
from finaethrex.api import format as fmt
from finaethrex.api.charts import _weekdays_between
from finaethrex.api.listing import LISTINGS, Listing
from finaethrex.screener.models import Bar

PERIODS = ("day", "week")
BARS_BACK = {"day": 1, "week": 5}  # the close the change is measured from
SPAN_DAYS = {"day": 5, "week": 10}  # at most this many calendar days back (gaps: none)
CAP_PCT = {"day": Decimal(5), "week": Decimal(10)}  # the strongest colour from here on
LATE_WEEKDAYS = 3  # a map's last close may be this many weekdays before the run's date
BANDS = 4  # colour steps each way from flat
WIDE, NARROW = 1100, 360  # the two drawings' widths: a wide screen's and a phone's
CHAR = 0.62  # a character's width as a share of the font size (bold sans, upper case)


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def _worst(row: Sequence[float], side: float) -> float:
    s = sum(row)
    return max(max(side * side * a / (s * s), s * s / (side * side * a)) for a in row)


def squarify(values: Sequence[float], width: float, height: float) -> list[Rect]:
    """Rectangles filling ``width`` x ``height``, one per value in the order given, each
    with an area in proportion to its value. Values must be above zero. The biggest go
    first, top left; each row is laid along the shorter side, and a tile joins the row
    while that keeps the row's worst aspect ratio from getting worse."""
    if not values:
        return []
    if any(v <= 0 for v in values):
        raise ValueError("squarify needs values above zero")
    order = sorted(range(len(values)), key=lambda i: -values[i])
    scale = width * height / sum(values)
    areas = [values[i] * scale for i in order]
    placed: list[Rect] = []
    x, y, w, h = 0.0, 0.0, float(width), float(height)
    row: list[float] = []

    def lay(row: list[float]) -> None:
        nonlocal x, y, w, h
        s = sum(row)
        if w >= h:  # a column down the left
            cw = s / h
            yy = y
            for a in row:
                placed.append(Rect(x, yy, cw, a / cw))
                yy += a / cw
            x, w = x + cw, w - cw
        else:  # a row across the top
            rh = s / w
            xx = x
            for a in row:
                placed.append(Rect(xx, y, a / rh, rh))
                xx += a / rh
            y, h = y + rh, h - rh

    for a in areas:
        side = min(w, h)
        if row and _worst([*row, a], side) > _worst(row, side):
            lay(row)
            row = []
        row.append(a)
    lay(row)
    out: list[Rect | None] = [None] * len(values)
    for i, r in zip(order, placed, strict=True):
        out[i] = r
    return [r for r in out if r is not None]


def compact_money(value: Decimal, currency: str) -> str:
    """A market value in few characters: £7.7bn, $3.21tn, £412m."""
    sign = fmt.CURRENCY_SIGNS.get(currency, "")
    for size, unit in (
        (Decimal(10) ** 12, "tn"),
        (Decimal(10) ** 9, "bn"),
        (Decimal(10) ** 6, "m"),
    ):
        if value >= size:
            n = value / size
            body = f"{n:,.2f}" if n < 10 else f"{n:,.1f}" if n < 100 else f"{n:,.0f}"
            return f"{sign}{body}{unit}" if sign else f"{body}{unit} {currency}"
    return fmt.money(value, currency)


def latest_cap(snapshots: Sequence[FundamentalsSnapshot] | None) -> tuple[Decimal, date] | None:
    """The newest published market value above zero, and the day it was published."""
    for f in reversed(snapshots or ()):
        cap = f.values.get("market_cap")
        if isinstance(cap, Decimal) and cap > 0:
            return cap, f.published_on
    return None


def change(bars: Sequence[Bar], end: date, period: str) -> tuple[Decimal, date] | None:
    """(% change to the close on ``end``, the close it is measured from's date), or None
    when the last close is not on ``end``, there are too few closes, the earlier close
    is more than ``SPAN_DAYS`` before (closes missing between), or it is not above zero."""
    back = BARS_BACK[period]
    if len(bars) <= back or bars[-1].date != end:
        return None
    base = bars[-1 - back]
    if (end - base.date).days > SPAN_DAYS[period] or base.close <= 0:
        return None
    return ((bars[-1].close / base.close - 1) * 100).quantize(Decimal("0.1")), base.date


def band(pct: Decimal, period: str) -> str:
    """The tile's colour class: heat-flat, or heat-up-1..4 / heat-down-1..4 by size."""
    if pct == 0:
        return "heat-flat"
    step = min(
        BANDS, max(1, int((abs(pct) / CAP_PCT[period] * BANDS).to_integral_value("ROUND_CEILING")))
    )
    return f"heat-{'up' if pct > 0 else 'down'}-{step}"


def pct_text(pct: Decimal) -> str:
    """Always signed: +1.2%, −0.4%, ±0.0%."""
    return "±0.0%" if pct == 0 else fmt.signed_pct(pct, 1)


@dataclass(frozen=True)
class Entry:
    """One company the page shows: what the data source says about it."""

    symbol: str
    name: str | None
    listing: Listing
    currency: str | None
    bars: Sequence[Bar]
    cap: tuple[Decimal, date] | None


@dataclass(frozen=True)
class Tile:
    symbol: str
    x: float
    y: float
    w: float
    h: float
    band: str
    pct: str  # "+1.2%"
    label: str  # the accessible name: symbol, name, market value, change
    size: int  # the symbol's font size; 0: no text fits
    two_lines: bool  # the change fits under the symbol


@dataclass(frozen=True)
class Layout:
    width: int
    height: int
    tiles: tuple[Tile, ...]


@dataclass(frozen=True)
class Group:
    listing: Listing
    currency: str
    end: date
    wide: Layout
    narrow: Layout

    @property
    def count(self) -> int:
        return len(self.wide.tiles)


@dataclass(frozen=True)
class Heatmap:
    period: str
    groups: tuple[Group, ...]
    left_out: tuple[tuple[str, tuple[str, ...]], ...]  # (reason, symbols)
    problem: str | None = None

    @property
    def cap(self) -> int:
        """The change at which the colour is strongest, in % (5 for a day, 10 a week)."""
        return int(CAP_PCT[self.period])

    def period_text(self, end: date) -> str:
        return period_text(self.period, end)


def period_text(period: str, end: date) -> str:
    span = "the last trading day" if period == "day" else "the last 5 trading days"
    return f"Change over {span} to {fmt.day(end)}"


def _label(w: float, h: float, symbol: str, pct: str, sizes: Sequence[int]) -> tuple[int, bool]:
    """The biggest font at which the symbol and the change both fit, else the biggest at
    which the symbol alone does; (0, False) when nothing fits. Widths are estimated at
    ``CHAR`` of the font size per character, with 4px each side to spare."""
    fits = [s for s in sizes if len(symbol) * s * CHAR + 8 <= w and s + 6 <= h]
    for size in fits:
        small = round(size * 0.8)
        if len(pct) * small * CHAR + 8 <= w and size + small * 1.3 + 8 <= h:
            return size, True
    return (fits[0], False) if fits else (0, False)


def _layout(group: list, width: int, height: int, sizes: Sequence[int], cur: str, period: str):
    rects = squarify([float(e.cap[0]) for e, _ in group], width, height)
    tiles = []
    for (e, (pct, base)), r in zip(group, rects, strict=True):
        text = pct_text(pct)
        size, both = _label(r.w - 1, r.h - 1, e.symbol, text, sizes)
        move = "unchanged" if pct == 0 else f"{'up' if pct > 0 else 'down'} {fmt.pct(abs(pct), 1)}"
        label = (
            f"{e.symbol}{', ' + e.name if e.name else ''}: market value "
            f"{compact_money(e.cap[0], cur)} (published {fmt.day(e.cap[1])}), {move} "
            f"since the close of {fmt.day(base)}"
        )
        # a 1px gap: each tile gives up half a pixel on every side
        tiles.append(Tile(e.symbol, round(r.x + 0.5, 2), round(r.y + 0.5, 2),
                          round(max(r.w - 1, 0), 2), round(max(r.h - 1, 0), 2),
                          band(pct, period), text, label, size, both))  # fmt: skip
    return Layout(width, height, tuple(tiles))


def _heights(n: int) -> tuple[int, int]:
    """(wide, narrow) heights: a few tiles get a short map, many a tall one."""
    return (460, 560) if n >= 12 else (260, 320) if n >= 4 else (100, 120)


def build(entries: Sequence[Entry], as_of: date | None, period: str) -> Heatmap:
    period = period if period in PERIODS else "day"
    out: dict[str, list[str]] = {}

    def leave(reason: str, symbol: str) -> None:
        out.setdefault(reason, []).append(symbol)

    if as_of is None:
        return Heatmap(period, (), (), "No run has recorded a data date to cut prices at.")
    by_key: dict[tuple[str, str], list[Entry]] = {}
    for e in entries:
        if not e.listing.known or e.currency is None:
            leave("not listed by the data source", e.symbol)
        elif e.cap is None:
            leave("no market value", e.symbol)
        else:
            by_key.setdefault((e.listing.market, e.currency), []).append(e)
    markets = list(LISTINGS)
    keys = sorted(by_key, key=lambda k: (markets.index(k[0]), -len(by_key[k]), k[1]))
    groups = []
    for key in keys:
        members = by_key[key]
        end = max((e.bars[-1].date for e in members if e.bars), default=None)
        if end is None or _weekdays_between(end, as_of) > LATE_WEEKDAYS:
            for e in members:
                leave("no recent closes", e.symbol)
            continue
        drawn = []
        for e in members:
            moved = change(e.bars, end, period)
            if moved is None:
                missing = (
                    f"no close on {fmt.day(end)} or the one before it"
                    if period == "day"
                    else f"no closes for the 5 trading days to {fmt.day(end)}"
                )
                leave(missing, e.symbol)
            else:
                drawn.append((e, moved))
        if not drawn:
            continue
        drawn.sort(key=lambda d: (-d[0].cap[0], d[0].symbol))
        wide_h, narrow_h = _heights(len(drawn))
        cur = key[1]
        groups.append(
            Group(
                LISTINGS[key[0]],
                cur,
                end,
                _layout(drawn, WIDE, wide_h, (30, 22, 16, 12), cur, period),
                _layout(drawn, NARROW, narrow_h, (18, 14, 11), cur, period),
            )
        )
    left = tuple((reason, tuple(sorted(syms))) for reason, syms in out.items())
    return Heatmap(period, tuple(groups), left)
