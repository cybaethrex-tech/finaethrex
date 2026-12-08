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

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from finaethrex.analyst.models import FundamentalsSnapshot
from finaethrex.api import format as fmt
from finaethrex.api.charts import _weekdays_between
from finaethrex.api.listing import LISTINGS, Listing
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar

PERIODS = ("day", "week")
BARS_BACK = {"day": 1, "week": 5}  # the close the change is measured from
# The colour steps' edges, in %: a change of at least an edge (either way) takes the next
# step, so step 1 is under the first edge and step 4 starts at the last, the cap. The
# legend prints exactly these.
EDGES = {
    "day": (Decimal(1), Decimal("2.5"), Decimal(5)),
    "week": (Decimal(2), Decimal(5), Decimal(10)),
}
CAP_PCT = {p: e[-1] for p, e in EDGES.items()}  # the darkest colour from here on, only
MIN_SIDE = 4  # a tile narrower or shorter than this (2px once its gap is taken) is not drawn
GAP = 2  # between tiles, in drawing units: each tile gives up half on every side
LATE_WEEKDAYS = 3  # a map's last close may be this many weekdays before the run's date
WIDE, NARROW = 1100, 360  # the two drawings' widths: a wide screen's and a phone's
COMPACT = 4  # a map of fewer companies than this is a short strip, beside its like
# Label fitting. Widths are estimates, as a share of the font size per character: the
# system UI font in bold capitals (generous: W and M are wide), and the monospace.
SANS, MONO = 0.68, 0.61
PAD = 5  # kept clear inside a tile's edge, each side
MIN_FONT, PCT_RATIO, MIN_PCT = 10, 0.72, 9  # the change sits under the symbol, smaller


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


def change(
    bars: Sequence[Bar], end: date, period: str, calendar: TradingCalendar | None = None
) -> tuple[Decimal, date] | str:
    """(% change to the close on ``end``, the date of the close it is measured from), or
    why there is none. That close must be exactly 1 (a day) or 5 (a week) trading days
    before ``end`` on the market's ``calendar`` (weekdays less its listed holidays; with
    none, every weekday), so a missing close never stretches the period."""
    back = BARS_BACK[period]
    if not bars or bars[-1].date != end:
        return f"no close on {fmt.day(end)}"
    if len(bars) <= back:
        return "too few closes"
    base = bars[-1 - back]
    if (calendar or TradingCalendar()).count_after(base.date, end) != back:
        return "a close is missing in the period"
    if base.close <= 0:
        return "no usable close to measure from"
    return ((bars[-1].close / base.close - 1) * 100).quantize(Decimal("0.1")), base.date


def band(pct: Decimal, period: str) -> str:
    """The tile's colour class: heat-flat, or heat-up-1..4 / heat-down-1..4: one step
    more for each of ``EDGES`` the change reaches, so the legend's edges are exact."""
    if pct == 0:
        return "heat-flat"
    step = 1 + sum(abs(pct) >= edge for edge in EDGES[period])
    return f"heat-{'up' if pct > 0 else 'down'}-{step}"


def legend(period: str) -> tuple[tuple[str, str], ...]:
    """The scale under the maps, left to right: (colour class, the edge printed at its
    left: the change from which that step starts; for flat its own value, "0%"). Built
    from ``EDGES``, so the labels are exactly the bands' edges."""

    def text(e: Decimal) -> str:
        return format(e.normalize(), "f") + "%"

    e = EDGES[period]
    return (
        ("heat-down-4", ""),
        *((f"heat-down-{n}", "−" + text(e[n - 1])) for n in (3, 2, 1)),
        ("heat-flat", "0%"),
        ("heat-up-1", ""),
        *((f"heat-up-{n}", "+" + text(e[n - 2])) for n in (2, 3, 4)),
    )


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
    symbol: str  # its page's address and its accessible name
    text: str  # the label drawn on the tile: the symbol, less its market's suffix
    x: float
    y: float
    w: float
    h: float
    band: str
    pct: str  # "+1.2%"
    label: str  # the accessible name: symbol, name, market value, change
    size: int  # the label's font size; 0: no text fits
    pct_size: int  # the change's font size under it; 0: the symbol alone
    sym_y: float  # the labels' centre lines
    pct_y: float
    name: str  # the detail card shown on hover or focus (app.js): the company ("" unnamed),
    value: str  # its market value (the currency as compact_money shows it) and date,
    move: str  # and the period of its change ("over the last trading day to ...")
    published: date  # the day its market value (its size) was published


@dataclass(frozen=True)
class Layout:
    width: int
    height: int
    tiles: tuple[Tile, ...]
    too_small: tuple[str, ...] = ()  # symbols with no room at this size, named under it


@dataclass(frozen=True)
class Group:
    listing: Listing
    currency: str
    end: date
    wide: Layout
    narrow: Layout
    count: int  # the companies with a market value and a change
    rising: int = 0
    falling: int = 0
    unchanged: int = 0
    median: str = ""  # the middle change of the ``count``, signed: "+0.4%"

    @property
    def compact(self) -> bool:
        return self.count < COMPACT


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

    @property
    def legend(self) -> tuple[tuple[str, str], ...]:
        return legend(self.period)

    @property
    def rows(self) -> tuple[tuple[Group, ...], ...]:
        """The maps in order, with neighbouring compact ones of a market sharing a row."""
        out: list[list[Group]] = []
        for g in self.groups:
            last = out[-1][-1] if out else None
            if g.compact and last and last.compact and last.listing == g.listing:
                out[-1].append(g)
            else:
                out.append([g])
        return tuple(tuple(r) for r in out)

    def period_text(self, end: date) -> str:
        return period_text(self.period, end)

    @property
    def sizes_notes(self) -> tuple[tuple[str, str], ...]:
        """The line under the maps: what sizes the tiles, and the oldest market value
        among the tiles drawn, with its company: (text, the drawing's class). Once when
        the wide and the phone's drawings agree; else one each, shown with its drawing
        (a drawing with no tile has none). Empty without a tile."""
        wide = sizes_note([t for g in self.groups for t in g.wide.tiles])
        narrow = sizes_note([t for g in self.groups for t in g.narrow.tiles])
        if wide == narrow:
            return () if wide is None else ((wide, ""),)
        return tuple((n, cls) for n, cls in ((wide, "heat-wide"), (narrow, "heat-narrow")) if n)


NAMED = 3  # companies tied for the oldest market value named before "and N others"


def sizes_note(tiles: Sequence[Tile]) -> str | None:
    """ "Tile sizes use each company's latest published market value; the oldest is
    from 3 Dec 2024 (BRK.B.US)." None without a tile."""
    if not tiles:
        return None
    oldest = min(t.published for t in tiles)
    syms = sorted({t.symbol for t in tiles if t.published == oldest})
    if len(syms) > NAMED:
        more = len(syms) - NAMED
        who = f"{', '.join(syms[:NAMED])} and {more} other{'s' if more > 1 else ''}"
    elif len(syms) > 1:
        who = f"{', '.join(syms[:-1])} and {syms[-1]}"
    else:
        who = syms[0]
    verb = "is" if len(syms) == 1 else "are"
    return (
        "Tile sizes use each company's latest published market value; the oldest "
        f"{verb} from {fmt.day(oldest)} ({who})."
    )


def period_text(period: str, end: date) -> str:
    span = "the last trading day" if period == "day" else "the last 5 trading days"
    return f"Change over {span} to {fmt.day(end)}"


def shown(e: Entry) -> str:
    """The tile's label: a US symbol without ".US", which its map's heading says. The
    market is the data source's (``e.listing``), never read from the suffix."""
    short = e.symbol.removesuffix(".US") if e.listing.market == "US" else e.symbol
    return short or e.symbol


def _label(w: float, h: float, text: str, pct: str, top: int) -> tuple[int, int]:
    """(the label's font size, the change's under it): as big as the tile allows, up
    to ``top`` and in proportion to its shorter side; the symbol alone when both lines
    do not fit, (0, 0) when not even that does at ``MIN_FONT``. Widths are estimated
    per character (``SANS``, ``MONO``), with ``PAD`` kept clear each side."""
    inner_w, inner_h = w - 2 * PAD, h - 2 * PAD
    if inner_w <= 0 or inner_h <= 0 or not text:
        return 0, 0
    cap = min(top, max(MIN_FONT, min(w, h) * 0.3), inner_w / (len(text) * SANS))
    two = math.floor(
        min(cap, inner_w / (len(pct) * MONO * PCT_RATIO), inner_h / (1.25 + PCT_RATIO))
    )
    if two >= MIN_FONT and math.floor(two * PCT_RATIO) >= MIN_PCT:
        return two, math.floor(two * PCT_RATIO)
    one = math.floor(min(cap, inner_h / 1.1))
    return (one, 0) if one >= MIN_FONT else (0, 0)


def _fit(group: list, width: int, height: int) -> tuple[list, list, list[str]]:
    """(the companies drawn, their rectangles, the symbols too small to draw): the
    smallest tile is dropped, and the rest laid out again, until every side is at least
    ``MIN_SIDE``. The rest stay in proportion to each other."""
    dropped: list[str] = []
    while group:
        rects = squarify([float(e.cap[0]) for e, _ in group], width, height)
        if all(min(r.w, r.h) >= MIN_SIDE for r in rects):
            return group, rects, dropped
        dropped.append(group[-1][0].symbol)  # sorted biggest first: the smallest goes
        group = group[:-1]
    return group, [], dropped


def _layout(group: list, width: int, height: int, top: int, cur: str, period: str, end: date):
    group, rects, dropped = _fit(group, width, height)
    span = "the last trading day" if period == "day" else "the last 5 trading days"
    tiles = []
    for (e, (pct, base)), r in zip(group, rects, strict=True):
        text, value = pct_text(pct), compact_money(e.cap[0], cur)
        x, y = round(r.x + GAP / 2, 2), round(r.y + GAP / 2, 2)
        w, h = round(max(r.w - GAP, 0), 2), round(max(r.h - GAP, 0), 2)
        size, small = _label(w, h, shown(e), text, top)
        block = size + (size * 0.25 + small if small else 0)  # the lines' height together
        sym_y = round(y + h / 2 - block / 2 + size / 2, 2)
        move = "unchanged" if pct == 0 else f"{'up' if pct > 0 else 'down'} {fmt.pct(abs(pct), 1)}"
        label = (
            f"{e.symbol}{', ' + e.name if e.name else ''}: market value "
            f"{value} (published {fmt.day(e.cap[1])}), {move} since the close of {fmt.day(base)}"
        )
        tiles.append(Tile(e.symbol, shown(e), x, y, w, h, band(pct, period), text, label,
                          size, small, sym_y, round(sym_y + size * 0.75 + small / 2, 2),
                          e.name or "", f"{value} · published {fmt.day(e.cap[1])}",
                          f"over {span} to {fmt.day(end)}", e.cap[1]))  # fmt: skip
    return Layout(width, height, tuple(tiles), tuple(sorted(dropped)))


def _sizes(n: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """((wide width, height), (narrow width, height)): a phone's map is taller, and a
    map of a few companies a short strip half the width, to sit beside another."""
    if n < COMPACT:
        return (540, 92), (NARROW, 92)
    if n < 12:
        return (WIDE, 260), (NARROW, 340)
    return (WIDE, 520 if n >= 40 else 440), (NARROW, 760 if n >= 40 else 560)


def _summary(moves: Sequence[Decimal]) -> tuple[int, int, int, str]:
    """(rising, falling, unchanged, the median change: half up to 0.1, signed)."""
    middle = Decimal(statistics.median(moves)).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return (sum(m > 0 for m in moves), sum(m < 0 for m in moves), sum(m == 0 for m in moves),
            pct_text(middle))  # fmt: skip


def build(
    entries: Sequence[Entry],
    as_of: date | None,
    period: str,
    calendars: Mapping[str, TradingCalendar] | None = None,
) -> Heatmap:
    """The maps. ``calendars`` ("LSE", "US": the screener's holiday lists) let a period
    span a market holiday; without one, a holiday reads as a missing close."""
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
            moved = change(e.bars, end, period, (calendars or {}).get(key[0]))
            if isinstance(moved, str):
                leave(moved, e.symbol)
            else:
                drawn.append((e, moved))
        if not drawn:
            continue
        drawn.sort(key=lambda d: (-d[0].cap[0], d[0].symbol))
        (ww, wh), (nw, nh) = _sizes(len(drawn))
        cur = key[1]
        groups.append(
            Group(
                LISTINGS[key[0]],
                cur,
                end,
                _layout(drawn, ww, wh, 28, cur, period, end),
                _layout(drawn, nw, nh, 20, cur, period, end),
                len(drawn),
                *_summary([m[0] for _, m in drawn]),
            )
        )
    left = tuple((reason, tuple(sorted(syms))) for reason, syms in out.items())
    return Heatmap(period, tuple(groups), left)
