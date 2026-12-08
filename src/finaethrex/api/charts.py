"""Chart geometry for server-rendered SVG. No chart library, no script.

Each function takes data from the store or the data provider and returns plain
dataclasses: points, ticks, labels, a title that says what the chart shows, and a
one-sentence summary for screen readers. ``_charts.html`` draws them; autoescaping
covers every label. Bars come from the data provider, cut at the run's as_of by the
provider itself, so nothing after that day can appear.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from finaethrex.api import format as fmt
from finaethrex.api.screen_text import rank_phrase
from finaethrex.screener.models import Bar

W, H = 640, 260  # the viewBox; the SVG scales to its card
LEFT, RIGHT, TOP, BOTTOM = 78, 92, 14, 28
YEAR_BARS = 252
SHORT, LONG = 50, 200
# The price chart: a year of daily candles, and for a narrow screen (switched by a CSS
# media query, no script) the last three months in a smaller frame, so each candle
# stays a few pixels wide on a phone. The viewBox is about the width the chart is drawn
# at, so its text stays near its CSS size: PRICE_W on the symbol page, CARD_W in a
# proposal's card beside the analyst's case.
PRICE_W, CARD_W, PRICE_LEFT, PRICE_ASPECT = 960, 640, 70, 0.42
NARROW_W, NARROW_H, NARROW_LEFT, NARROW_RIGHT, NARROW_BARS = 330, 290, 58, 82, 63
VOLUME_SHARE = 0.18  # the volume histogram: the bottom 18% of the plot
VOLUME_GAP = 6  # px between the lowest price and the volume band
BODY_SHARE = 0.7  # how much of each day's slot a candle's body fills
LABEL_SPACE = 6  # px between two time-axis labels
MONO_W = 6.7  # the width of one character of the 11px axis font, in viewBox units


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str
    anchor: str = "middle"  # the label's text-anchor


@dataclass(frozen=True)
class Series:
    points: str  # "x,y x,y ..." for a polyline
    cls: str  # the CSS class: its colour and dash pattern
    label: str  # named in the legend, so colour never carries it alone
    end_y: float
    d: str = ""  # a smooth path instead of the polyline, when set


@dataclass(frozen=True)
class Level:
    y: float
    cls: str
    label: str
    label_y: float | None = None
    tag_w: float = 0.0  # the last-close tag: the width of its box; 0 for a plain label


LABEL_GAP = 13  # px between level labels, so close levels stay readable
TAG_GAP = 18  # px from the last-close tag (a 16px box) to the label beside it


def _gap(a: Level, b: Level) -> float:
    return TAG_GAP if a.tag_w or b.tag_w else LABEL_GAP


def spread_labels(
    levels: Sequence[Level], lowest: float | None = None, highest: float | None = None
) -> tuple[Level, ...]:
    """Each level's line stays at its price; its label moves just enough that no two
    labels overlap. With ``lowest``, no label sits below it (the top of the volume
    band): the bottom labels are pushed back up, keeping their gaps. With ``highest``,
    none sits above it either; when they cannot all fit, the gaps shrink evenly."""
    placed: list[Level] = []
    for lv in sorted(levels, key=lambda lv: lv.y):
        y = lv.y if not placed else max(lv.y, placed[-1].label_y + _gap(placed[-1], lv))
        placed.append(replace(lv, label_y=round(y, 2)))
    if lowest is not None:
        cap = lowest
        for i in range(len(placed) - 1, -1, -1):
            if i < len(placed) - 1:
                cap = placed[i + 1].label_y - _gap(placed[i], placed[i + 1])
            if placed[i].label_y > cap:
                placed[i] = replace(placed[i], label_y=round(cap, 2))
    if highest is not None and placed and placed[0].label_y < highest:
        need = sum(_gap(a, b) for a, b in zip(placed, placed[1:], strict=False))
        room = (lowest if lowest is not None else math.inf) - highest
        scale = min(1.0, room / need) if need else 1.0
        prev = None
        for i, lv in enumerate(placed):
            y = highest if prev is None else prev.label_y + _gap(prev, lv) * scale
            y = min(max(lv.label_y, y), room + highest)  # rounding never pushes past lowest
            prev = placed[i] = replace(lv, label_y=round(y, 2))
    return tuple(placed)


@dataclass(frozen=True)
class Candle:
    x: float  # the body's left edge
    width: float
    top: float  # the body, at least 1px tall so a doji still shows
    height: float
    wick_x: float  # the 1px wick, centred on the body
    high: float
    low: float
    up: bool  # closed at or above its open


@dataclass(frozen=True)
class VolumeBar:
    x: float
    width: float
    y: float
    height: float
    cls: str  # "up" or "down" like its candle; "plain" when the day has no open


@dataclass(frozen=True)
class Key:
    """A legend entry: a swatch and the words for it."""

    kind: str  # "up", "down", "volume", "last", or a line's CSS class
    label: str


@dataclass(frozen=True)
class Frame:
    title: str
    summary: str
    as_of: date | None
    width: int = W
    height: int = H
    left: int = LEFT
    right: int = W - RIGHT
    top: int = TOP
    bottom: int = H - BOTTOM
    y_ticks: tuple[Tick, ...] = ()
    x_ticks: tuple[Tick, ...] = ()
    series: tuple[Series, ...] = ()
    levels: tuple[Level, ...] = ()
    notes: tuple[str, ...] = ()
    y_label: str = ""
    candles: tuple[Candle, ...] = ()
    volume: tuple[VolumeBar, ...] = ()
    legend: tuple[Key, ...] = ()
    area: str = ""  # a path closed down to the axis, filled with a fading gradient
    dots: tuple[tuple[float, float], ...] = ()  # each recorded value, when there are few
    narrow: Frame | None = None  # the same chart for a narrow screen
    narrow_note: str = ""  # what the narrow chart leaves out


def nice_step(span: float, target: int = 4) -> float:
    if span <= 0:
        return 1.0
    raw = span / target
    power = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * power:
            return m * power
    return 10 * power


def _axis(lo: float, hi: float, target: int = 4) -> tuple[float, float, list[float]]:
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    step = nice_step(hi - lo, target)
    start = math.floor(lo / step) * step
    end = math.ceil(hi / step) * step
    ticks = []
    v = start
    while v <= end + step / 1000:
        ticks.append(round(v, 10))
        v += step
    return start, end, ticks


def _money_tick(value: float, step: float, currency: str) -> str:
    places = 0 if step >= 1 else 2
    sign = fmt.CURRENCY_SIGNS.get(currency, "")
    body = f"{abs(value):,.{places}f}"
    return f"{fmt.MINUS if value < 0 else ''}{sign}{body}"


def _scale(lo: float, hi: float, top: float, bottom: float):
    def y(v: float) -> float:
        return round(bottom - (v - lo) / (hi - lo) * (bottom - top), 2)

    return y


def moving_average(closes: Sequence[Decimal], n: int) -> list[Decimal | None]:
    out: list[Decimal | None] = []
    total = Decimal(0)
    for i, c in enumerate(closes):
        total += c
        if i >= n:
            total -= closes[i - n]
        out.append(total / n if i >= n - 1 else None)
    return out


def _month_ticks(
    days: Sequence[date], x, every: int, short: bool, left: float, edge: float
) -> tuple[Tick, ...]:
    """A tick at each month's first day shown; with ``every=3`` only Jan, Apr, Jul and
    Oct. ``short`` writes the year only on the first label and where it changes. A
    label that would touch the one before it, or reach past the plot's left edge or
    ``edge`` on the right, is left out."""
    ticks: list[Tick] = []
    seen, year, end = None, None, left
    for i, d in enumerate(days):
        key = (d.year, d.month)
        if key == seen:
            continue
        seen = key
        if i == 0 or (d.month - 1) % every:
            continue
        label = f"{d:%b}" if short and d.year == year else f"{d:%b %Y}"
        half = len(label) * MONO_W / 2
        pos = x(i)
        if pos - half >= end + LABEL_SPACE and pos + half <= edge:
            ticks.append(Tick(pos, label))
            end, year = pos + half, d.year
    return tuple(ticks)


def smooth(points: Sequence[tuple[float, float]]) -> str:
    """A Catmull-Rom curve through the points, as cubic Beziers: it passes through every
    point, so it smooths the drawing, not the values."""
    out = [f"M{points[0][0]},{points[0][1]}"]
    for i in range(len(points) - 1):
        p0, p1 = points[max(i - 1, 0)], points[i]
        p2, p3 = points[i + 1], points[min(i + 2, len(points) - 1)]
        c1 = (round(p1[0] + (p2[0] - p0[0]) / 6, 2), round(p1[1] + (p2[1] - p0[1]) / 6, 2))
        c2 = (round(p2[0] - (p3[0] - p1[0]) / 6, 2), round(p2[1] - (p3[1] - p1[1]) / 6, 2))
        out.append(f"C{c1[0]},{c1[1]} {c2[0]},{c2[1]} {p2[0]},{p2[1]}")
    return " ".join(out)


def has_ohlc(bar: Bar) -> bool:
    """True when the bar has a usable open, high and low around its close. A bar
    without them is drawn as a close line, never as an invented candle."""
    prices = (bar.open, bar.high, bar.low, bar.close)
    if not all(isinstance(v, Decimal) and v.is_finite() and v > 0 for v in prices):
        return False
    return bar.low <= min(bar.open, bar.close) and bar.high >= max(bar.open, bar.close)


def _volume(bar: Bar) -> int:
    return bar.volume if isinstance(bar.volume, int) and bar.volume > 0 else 0


def _price_frame(
    shown: Sequence[Bar],
    ss: Sequence[Decimal | None],
    ls: Sequence[Decimal | None],
    level_values: Sequence[tuple[str, Decimal]],
    currency: str,
    width: int,
    height: int,
    left: int,
    margin: int,
    every: int,
) -> Frame:
    """One drawing of the price chart: candles, volume, the averages and the levels.
    The right margin is at least ``margin`` and wide enough for the longest label."""
    top, bottom = TOP, height - BOTTOM
    tag = fmt.money(shown[-1].close, currency)
    texts = [f"{name} {fmt.money(v, currency)}" for name, v in level_values]
    need = max([len(t) * MONO_W + 6 for t in texts] + [len(tag) * MONO_W + 10])
    right = width - max(margin, math.ceil(need))
    ohlc = [has_ohlc(b) for b in shown]
    top_volume = max((_volume(b) for b in shown), default=0)
    band = round((bottom - top) * VOLUME_SHARE) if top_volume else 0
    price_bottom = bottom - band - (VOLUME_GAP if band else 0)
    values = []
    for b, ok in zip(shown, ohlc, strict=True):
        values += [float(b.high), float(b.low)] if ok else [float(b.close)]
    values += [float(v) for v in [*ss, *ls] if v is not None]
    values += [float(v) for _, v in level_values]
    lo, hi, y_vals = _axis(min(values), max(values), 6)
    step = y_vals[1] - y_vals[0] if len(y_vals) > 1 else 1
    y = _scale(lo, hi, top, price_bottom)
    y_ticks = tuple(Tick(y(v), _money_tick(v, step, currency)) for v in y_vals)
    # room for the longest price label beside the rotated axis title
    left = max(left, math.ceil(26 + MONO_W * max(len(t.label) for t in y_ticks)))
    n = len(shown)
    slot = (right - left) / n
    body = max(1.0, round(slot * BODY_SHARE, 2))

    def x(i: int) -> float:  # the centre of day i's slot
        return round(left + (i + 0.5) * slot, 2)

    candles, volume = [], []
    for i, (b, ok) in enumerate(zip(shown, ohlc, strict=True)):
        if ok:
            body_top = y(float(max(b.open, b.close)))
            candles.append(
                Candle(
                    x=round(x(i) - body / 2, 2),
                    width=body,
                    top=body_top,
                    height=max(1.0, round(y(float(min(b.open, b.close))) - body_top, 2)),
                    wick_x=x(i),
                    high=y(float(b.high)),
                    low=y(float(b.low)),
                    up=b.close >= b.open,
                )
            )
        if _volume(b):
            h = max(1.0, round(_volume(b) / top_volume * band, 2))
            cls = ("up" if b.close >= b.open else "down") if ok else "plain"
            volume.append(VolumeBar(round(x(i) - body / 2, 2), body, bottom - h, h, cls))

    series = []
    # Days without an open, high or low: their closes joined by a line, from the day
    # before the gap to the day after, so the line meets the candles either side.
    i = 0
    while i < n:
        if ohlc[i]:
            i += 1
            continue
        j = i
        while j < n and not ohlc[j]:
            j += 1
        idx = range(max(0, i - 1), min(n, j + 1))
        pts = [(x(k), y(float(shown[k].close))) for k in idx]
        if len(pts) == 1:  # one lone day: a short close mark across its slot
            (cx, cy), half = pts[0], body / 2
            pts = [(round(cx - half, 2), cy), (round(cx + half, 2), cy)]
        line = " ".join(f"{a},{b}" for a, b in pts)
        series.append(Series(line, "line-close", "Close", pts[-1][1]))
        i = j
    for vals, n_days, cls in ((ss, SHORT, "line-short"), (ls, LONG, "line-long")):
        pts = [(x(k), y(float(v))) for k, v in enumerate(vals) if v is not None]
        if len(pts) >= 2:
            series.append(Series("", cls, f"{n_days}-day average", pts[-1][1], smooth(pts)))

    last = shown[-1].close
    lvl = [
        Level(y(float(v)), f"level-{name.lower()}", text)
        for (name, v), text in zip(level_values, texts, strict=True)
    ]
    lvl.append(Level(y(float(last)), "level-last", tag, tag_w=round(len(tag) * MONO_W + 8, 1)))
    legend = []
    if candles:
        legend += [Key("up", "Up day (closed at or above its open)"), Key("down", "Down day")]
    if any(s.cls == "line-close" for s in series):
        legend.append(Key("line-close", "Close (days with no open, high or low)"))
    legend += [Key(s.cls, s.label) for s in series if s.cls != "line-close"]
    if volume:
        legend.append(Key("volume", "Volume (relative, no scale)"))
    legend.append(Key("last", "Last close"))
    return Frame(
        title="",
        summary="",
        as_of=None,
        width=width,
        height=height,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        y_ticks=y_ticks,
        x_ticks=_month_ticks([b.date for b in shown], x, every, every == 1, left, width),
        series=tuple(series),
        levels=spread_labels(lvl, price_bottom - 8, top + 8),
        y_label=f"Price ({currency})",
        candles=tuple(candles),
        volume=tuple(volume),
        legend=tuple(legend),
    )


def price_chart(
    symbol: str,
    bars: Sequence[Bar],
    as_of: date,
    currency: str = "GBP",
    levels: Sequence[tuple[str, Decimal | None]] = (),
    width: int = PRICE_W,
) -> Frame:
    """A year of daily candles to ``as_of`` with volume, the 50- and 200-day averages of
    the close, and for a proposal labelled lines at its limit, stop and target."""
    title = f"{symbol}: daily prices for the year to {fmt.day(as_of)}"
    bars = [b for b in bars if b.date <= as_of]
    if len(bars) < 2:
        return Frame(title, f"Not enough price history for {symbol} to draw a chart.", as_of,
                     notes=("Fewer than two daily prices on or before this date.",))  # fmt: skip
    closes = [b.close for b in bars]
    short = moving_average(closes, SHORT)
    long = moving_average(closes, LONG)
    level_values = [(name, v) for name, v in levels if isinstance(v, Decimal)]

    def drawing(count: int, width: int, height: int, left: int, margin: int, every: int):
        k = max(0, len(bars) - count)
        return _price_frame(bars[k:], short[k:], long[k:], level_values, currency,
                            width, height, left, margin, every)  # fmt: skip

    every = 3 if len(bars) > 130 else 1  # quarters for a year; months for a short history
    wide = drawing(YEAR_BARS, width, round(width * PRICE_ASPECT), PRICE_LEFT, RIGHT, every)
    narrow = drawing(NARROW_BARS, NARROW_W, NARROW_H, NARROW_LEFT, NARROW_RIGHT, 1)
    shown = bars[max(0, len(bars) - YEAR_BARS) :]
    ss, ls = short[-1], long[-1]
    notes = [
        f"No {n_days}-day average: fewer than {n_days} daily prices."
        for n_days, last in ((SHORT, ss), (LONG, ls))
        if last is None
    ]
    if not all(has_ohlc(b) for b in shown):
        notes.append("Days with no open, high or low are drawn as a close line, not a candle.")
    first, last = shown[0].close, shown[-1].close
    change = (last / first - 1) * 100 if first else None
    parts = [
        f"{symbol} closed at {fmt.money(last, currency)} on {fmt.day(shown[-1].date)}",
        f"{fmt.signed_pct(change)} since {fmt.day(shown[0].date)}" if change is not None else "",
    ]
    if ss is not None:
        parts.append(f"50-day average {fmt.money(ss, currency)}")
    if ls is not None:
        parts.append(f"200-day average {fmt.money(ls, currency)}")
    for name, v in level_values:
        parts.append(f"{name.lower()} {fmt.money(v, currency)}")
    summary = ", ".join(p for p in parts if p) + "."
    narrow_count = min(len(bars), NARROW_BARS)
    return replace(
        wide,
        title=title,
        summary=summary,
        as_of=as_of,
        notes=tuple(notes),
        narrow=narrow,
        narrow_note=(
            f"On a narrow screen: the last {narrow_count} trading days."
            if narrow_count < len(shown)
            else ""
        ),
    )


@dataclass(frozen=True)
class Point:
    when: datetime
    value: Decimal


DOTS_UP_TO = 40  # a dot on each snapshot while there are few, so the gaps show


def equity_curve(
    points: Sequence[Point], currency: str = "GBP", benchmark: Sequence[Point] | None = None
) -> Frame:
    """Equity used for risk at each account snapshot, oldest first, with the area under
    it filled; a benchmark, when one is given, as a second line in the legend."""
    title = "Equity used for risk at each account snapshot"
    notes = ["No benchmark: the data source does not supply one."] if benchmark is None else []
    if len(points) < 2:
        only = (
            f"One snapshot so far: {fmt.money(points[0].value, currency)} on "
            f"{fmt.stamp(points[0].when)}. A curve needs two."
            if points
            else "No account snapshot is recorded yet."
        )
        return Frame(title, only, None, notes=tuple(notes))
    bench = [p for p in benchmark or () if points[0].when <= p.when <= points[-1].when]
    first, last = points[0].value, points[-1].value
    change = (last / first - 1) * 100 if first else None
    summary = (
        f"Equity used for risk went from {fmt.money(first, currency)} on "
        f"{fmt.day(points[0].when)} to {fmt.money(last, currency)} on "
        f"{fmt.day(points[-1].when)} ({fmt.signed_pct(change)}), over {len(points)} snapshots."
    )
    wide = _equity_drawing(points, bench, currency, W, H)
    return replace(
        wide,
        title=title,
        summary=summary,
        as_of=points[-1].when.date(),
        notes=tuple(notes),
        narrow=_equity_drawing(points, bench, currency, NARROW_W, EQUITY_NARROW_H),
    )


EQUITY_RIGHT = 16  # no labels at the line's end: the legend names it
EQUITY_NARROW_H = 230


def _equity_drawing(
    points: Sequence[Point], bench: Sequence[Point], currency: str, width: int, height: int
) -> Frame:
    t0 = points[0].when.timestamp()
    t1 = points[-1].when.timestamp()
    bottom, right = height - BOTTOM, width - EQUITY_RIGHT
    vals = [float(p.value) for p in [*points, *bench]]
    lo, hi = min(vals), max(vals)
    if hi - lo < abs(hi) * 0.001:  # flat: a band of 1% each way, not pennies
        pad = max(abs(hi) * 0.01, 1.0)
        lo, hi = lo - pad, hi + pad
    lo, hi, y_vals = _axis(lo, hi)
    step = y_vals[1] - y_vals[0] if len(y_vals) > 1 else 1
    y = _scale(lo, hi, TOP, bottom)
    y_ticks = tuple(Tick(y(v), _money_tick(v, step, currency)) for v in y_vals)
    # room for the longest price label beside the rotated axis title
    left = max(LEFT, round(26 + MONO_W * max(len(t.label) for t in y_ticks)))

    def x(p: Point) -> float:
        span = (t1 - t0) or 1
        return round(left + (p.when.timestamp() - t0) / span * (right - left), 2)

    xy = [(x(p), y(float(p.value))) for p in points]
    pts = " ".join(f"{a},{b}" for a, b in xy)
    area = f"M{pts.replace(' ', ' L')} L{xy[-1][0]},{bottom} L{xy[0][0]},{bottom} Z"
    series = [Series(pts, "line-equity", "Equity used for risk", xy[-1][1])]
    if len(bench) >= 2:
        b_pts = " ".join(f"{x(p)},{y(float(p.value))}" for p in bench)
        series.append(Series(b_pts, "line-bench", "Benchmark", y(float(bench[-1].value))))
    same_day = points[0].when.date() == points[-1].when.date()
    when = fmt.stamp if same_day else fmt.day  # two snapshots on one day: their times
    # the first label starts at the axis, the last ends at the plot's edge; when the two
    # would touch, only the first is written
    first, last = when(points[0].when), when(points[-1].when)
    room = (len(first) + len(last)) * MONO_W + 12 <= right - left
    x_ticks = (Tick(x(points[0]), first, "start"),)
    if room and last != first:
        x_ticks += (Tick(x(points[-1]), last, "end"),)
    return Frame(
        title="",
        summary="",
        as_of=None,
        width=width,
        height=height,
        left=left,
        right=right,
        bottom=bottom,
        y_ticks=y_ticks,
        x_ticks=x_ticks,
        series=tuple(series),
        y_label=f"Equity ({currency})",
        legend=tuple(Key(s.cls, s.label) for s in series),
        area=area,
        dots=tuple(xy) if len(points) <= DOTS_UP_TO else (),
    )


SPARK_W, SPARK_H, SPARK_PAD = 100, 28, 2  # the sparkline's viewBox; it has no axis


@dataclass(frozen=True)
class Spark:
    points: str  # the line, "x,y x,y ..."
    area: str  # the line closed down to the baseline, for a faint fill under it
    count: int  # how many recorded values it joins


def sparkline(points: Sequence[Point]) -> Spark | None:
    """A small trend line through recorded values, oldest first, placed by time. No
    numbers and no axis: the tile beside it carries the figure. Fewer than two values
    draw nothing, so a line is never invented from one."""
    if len(points) < 2:
        return None
    t0, t1 = points[0].when.timestamp(), points[-1].when.timestamp()
    vals = [float(p.value) for p in points]
    lo, hi = min(vals), max(vals)

    def x(p: Point) -> float:
        return round((p.when.timestamp() - t0) / ((t1 - t0) or 1) * SPARK_W, 2)

    def y(v: float) -> float:
        if hi == lo:
            return SPARK_H / 2
        return round(SPARK_H - SPARK_PAD - (v - lo) / (hi - lo) * (SPARK_H - 2 * SPARK_PAD), 2)

    line = " ".join(f"{x(p)},{y(v)}" for p, v in zip(points, vals, strict=True))
    area = f"{line} {x(points[-1])},{SPARK_H} 0,{SPARK_H}"
    return Spark(line, area, len(points))


TREND_BARS = 63  # about three months of trading days: a table row's trend window
TREND_LATE_WEEKDAYS = 5  # the newest close may be this many weekdays before the run's as_of
MONTH_BARS = 21  # trading days in a month, for a window's words


def trend_span_days(window: int) -> int:
    """How many calendar days before as_of the oldest of ``window`` closes may be: five
    weekdays in seven, and 12 days for holidays and a late last close (63 closes: 100,
    as before; 21 closes: 41)."""
    return window * 7 // 5 + 12


def window_text(window: int) -> str:
    """ "3 months (63 trading days)", "1 month (21 trading days)", "10 trading days"."""
    if window % MONTH_BARS:
        return f"{window} trading days"
    months = window // MONTH_BARS
    return f"{months} month{'' if months == 1 else 's'} ({window} trading days)"


def _weekdays_between(start: date, end: date) -> int:
    """Weekdays after ``start`` up to and including ``end``."""
    return sum(1 for i in range(1, (end - start).days + 1) if (start + timedelta(i)).weekday() < 5)


@dataclass(frozen=True)
class Trend:
    """A table row's price trend: the newest ``TREND_BARS`` daily closes as a sparkline,
    and the change from the first of them to the last, for its colour and its words."""

    spark: Spark
    change_pct: Decimal  # rounded to one place
    direction: str  # "up", "down" or "flat", from the rounded change
    window: int = TREND_BARS  # the closes it joins

    @property
    def text(self) -> str:
        """The words for the line: "up 4.2% over 3 months (63 trading days)"."""
        span = f"over {window_text(self.window)}"
        if self.direction == "flat":
            return f"flat {span}"
        return f"{self.direction} {fmt.pct(abs(self.change_pct), 1)} {span}"


def close_trend(bars: Sequence[Bar], as_of: date | None, window: int = TREND_BARS) -> Trend | None:
    """The trend of the newest ``window`` closes (bars oldest first, already cut at the
    run's as_of by the provider). Nothing is drawn, so the words "over 3 months" (for 63
    closes; 21 read "over 1 month") up to the run are never wrong, when: there are fewer
    closes; the last is more than ``TREND_LATE_WEEKDAYS`` weekdays before as_of; the first
    is more than :func:`trend_span_days` days before it (closes missing in between); or
    the first close is not above zero."""
    recent = list(bars)[-window:]
    if as_of is None or window < 2 or len(recent) < window or recent[0].close <= 0:
        return None
    if _weekdays_between(recent[-1].date, as_of) > TREND_LATE_WEEKDAYS:
        return None
    if (as_of - recent[0].date).days > trend_span_days(window):
        return None
    points = [Point(datetime.combine(b.date, datetime.min.time()), b.close) for b in recent]
    spark = sparkline(points)
    if spark is None:
        return None
    first, last = recent[0].close, recent[-1].close
    change = ((last / first - 1) * 100).quantize(Decimal("0.1"))
    direction = "up" if change > 0 else "down" if change < 0 else "flat"
    return Trend(spark, change, direction, window)


@dataclass(frozen=True)
class Bar_:
    label: str
    width: float  # 0..100
    value_text: str
    sub_text: str = ""
    cls: str = ""


@dataclass(frozen=True)
class Slice:
    label: str
    value_text: str
    share_text: str
    angle: float  # degrees of the ring: the share of the equity, times 3.6
    d: str  # the ring segment's path; empty for a nothing-sized share
    cls: str  # its colour


@dataclass(frozen=True)
class Donut:
    slices: tuple[Slice, ...]
    centre_value: str  # the whole the shares are of
    centre_label: str


@dataclass(frozen=True)
class Bars:
    title: str
    summary: str
    rows: tuple[Bar_, ...]
    notes: tuple[str, ...] = field(default_factory=tuple)
    donut: Donut | None = None


COMPONENTS = ("momentum", "trend", "quality", "volatility")


def _raw_text(name: str, raw: dict, quality_missing: str | None) -> str:
    def pct(v):
        return "—" if v is None else fmt.signed_pct(Decimal(str(v)) * 100)

    if name == "momentum":
        return f"return from 12 months to 1 month ago {pct(raw.get('momentum_return'))}"
    if name == "trend":
        met = raw.get("trend_conditions_met")
        return f"{'—' if met is None else met} of 2 trend conditions met"
    if name == "quality":
        if quality_missing:
            return f"no data ({quality_missing.replace('_', ' ')}): neutral 0.5"
        roe, de = raw.get("roe"), raw.get("debt_to_equity")
        roe_text = "—" if roe is None else fmt.pct(Decimal(str(roe)) * 100)
        de_text = "—" if de is None else fmt.number(Decimal(str(de)), 2)
        if de is not None and raw.get("debt_assumed_zero") is True:
            de_text += " (assumed: no debt row in the filing)"
        return f"return on equity {roe_text}, debt to equity {de_text}"
    if name == "volatility":
        v = raw.get("realised_volatility")
        return f"annualised volatility {'—' if v is None else fmt.pct(Decimal(str(v)) * 100)}"
    return ""


def score_bars(symbol: str, scored: dict, min_per_market: int | None = None) -> Bars:
    """The screener's four percentile scores for one symbol, each with its raw value."""
    components = scored.get("components") or {}
    raw = scored.get("raw") or {}
    rows = []
    for name in COMPONENTS:
        value = components.get(name)
        width = 0.0 if value is None else max(0.0, min(100.0, float(value) * 100))
        rows.append(
            Bar_(
                name.capitalize(),
                round(width, 2),
                "—" if value is None else f"{float(value):.2f}",
                _raw_text(name, raw, scored.get("quality_missing_reason")),
                fmt.score_band(value),
            )
        )
    combined = scored.get("combined")
    summary = (
        f"{rank_phrase(symbol, scored, min_per_market)}, with a combined score of "
        f"{'—' if combined is None else f'{float(combined):.2f}'}: "
        + ", ".join(f"{r.label.lower()} {r.value_text}" for r in rows)
        + " (0 is worst, 1 is best among this run's eligible stocks"
        + (" in its market)." if "market_rank" in scored else ").")
    )
    return Bars(f"{symbol}: the screener's percentile scores", summary, tuple(rows))


DONUT_R, DONUT_IN = 92, 60  # the ring's outer and inner radius, in a 200 x 200 frame
SLICE_COLOURS = 5  # slice-0 .. slice-4 take the accents in turn; cash is slice-cash


def _ring(start: float, end: float) -> str:
    """One segment of the ring, clockwise from ``start`` to ``end`` degrees (0 is twelve
    o'clock). Neighbours share their end and start angle, so they meet exactly."""
    end = min(end, start + 359.99)  # a whole ring would start and end on the same point
    sweep = end - start

    def at(r: float, deg: float) -> str:
        rad = math.radians(deg - 90)
        return f"{round(100 + r * math.cos(rad), 2)},{round(100 + r * math.sin(rad), 2)}"

    big = int(sweep > 180)
    return (
        f"M{at(DONUT_R, start)} A{DONUT_R},{DONUT_R} 0 {big} 1 {at(DONUT_R, end)} "
        f"L{at(DONUT_IN, end)} A{DONUT_IN},{DONUT_IN} 0 {big} 0 {at(DONUT_IN, start)} Z"
    )


def allocation(
    rows: Sequence[tuple[str, Decimal]], cash: Decimal, total: Decimal, currency: str = "GBP"
) -> Bars:
    """One bar per counted holding plus cash, as shares of the equity used for risk, and
    the same shares as a donut. Holdings not charted leave the ring short of whole."""
    items = sorted(rows, key=lambda r: r[1], reverse=True) + [("Cash", cash)]
    out, slices, done = [], [], Decimal(0)  # done: the share of the whole drawn so far
    whole = sum((v for _, v in items), Decimal(0)) == total
    for i, (label, value) in enumerate(items):
        share = value / total * 100 if total else Decimal(0)
        out.append(
            Bar_(
                label,
                round(float(max(Decimal(0), min(Decimal(100), share))), 2),
                fmt.money(value, currency),
                fmt.pct(share),
                "is-cash" if label == "Cash" else "",
            )
        )
        # Angles from the exact running share, rounded only where drawn, so the slices
        # meet end to end; when the items are the whole, the last closes at 360.
        start = float(done * Decimal("3.6"))
        done += max(share, Decimal(0))
        last = i == len(items) - 1
        end = 360.0 if last and whole else float(done * Decimal("3.6"))
        cls = "slice-cash" if label == "Cash" else f"slice-{i % SLICE_COLOURS}"
        slices.append(
            Slice(
                label,
                fmt.money(value, currency),
                fmt.pct(share),
                float(share * Decimal("3.6")),
                _ring(start, end) if end > start else "",
                cls,
            )  # fmt: skip
        )
    # A negative value (cash below zero) has no slice a ring could show truthfully, and
    # the rest would add to more than the whole: keep the bars only. The check is on the
    # exact shares, not on rounded angles.
    ring_ok = total > 0 and all(v >= 0 for _, v in items) and done <= 100
    largest = max(rows, key=lambda r: r[1], default=None)
    summary = (
        f"Of {fmt.money(total, currency)} equity used for risk, cash is "
        f"{fmt.pct(cash / total * 100 if total else 0)}"
        + (
            f" and the largest holding, {largest[0]}, is "
            f"{fmt.pct(largest[1] / total * 100 if total else 0)}."
            if largest
            else "; nothing is held."
        )
    )
    donut = (
        Donut(tuple(slices), fmt.money(total, currency), "equity used for risk")
        if ring_ok
        else None
    )
    return Bars("Allocation of the equity used for risk", summary, tuple(out), donut=donut)
