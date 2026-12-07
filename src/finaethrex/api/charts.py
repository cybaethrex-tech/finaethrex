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
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from finaethrex.api import format as fmt
from finaethrex.screener.models import Bar

W, H = 640, 260  # the viewBox; the SVG scales to its card
LEFT, RIGHT, TOP, BOTTOM = 78, 92, 14, 28
YEAR_BARS = 252
SHORT, LONG = 50, 200


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str


@dataclass(frozen=True)
class Series:
    points: str  # "x,y x,y ..." for a polyline
    cls: str  # the CSS class: its colour and dash pattern
    label: str  # written at the line's end, so colour never carries it alone
    end_y: float


@dataclass(frozen=True)
class Level:
    y: float
    cls: str
    label: str
    label_y: float | None = None


LABEL_GAP = 13  # px between level labels, so close levels stay readable


def spread_labels(levels: Sequence[Level]) -> tuple[Level, ...]:
    """Each level's line stays at its price; its label moves just enough that no two
    labels overlap."""
    placed: list[Level] = []
    last = None
    for lv in sorted(levels, key=lambda lv: lv.y):
        y = lv.y if last is None else max(lv.y, last + LABEL_GAP)
        placed.append(Level(lv.y, lv.cls, lv.label, round(y, 2)))
        last = y
    return tuple(placed)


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


def nice_step(span: float, target: int = 4) -> float:
    if span <= 0:
        return 1.0
    raw = span / target
    power = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * power:
            return m * power
    return 10 * power


def _axis(lo: float, hi: float) -> tuple[float, float, list[float]]:
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    step = nice_step(hi - lo)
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


def _month_ticks(days: Sequence[date], x) -> tuple[Tick, ...]:
    ticks, seen = [], None
    for i, d in enumerate(days):
        key = (d.year, d.month)
        if key != seen:
            seen = key
            if i > 0 and d.month % 3 == 1:  # Jan, Apr, Jul, Oct: room for the label
                ticks.append(Tick(x(i), f"{d:%b %Y}"))
    return tuple(ticks)


def price_chart(
    symbol: str,
    bars: Sequence[Bar],
    as_of: date,
    currency: str = "GBP",
    levels: Sequence[tuple[str, Decimal | None]] = (),
) -> Frame:
    """A year of daily closes to ``as_of``, the 50- and 200-day averages, and for a
    proposal labelled lines at its limit, stop and target."""
    title = f"{symbol}: daily close for the year to {fmt.day(as_of)}"
    bars = [b for b in bars if b.date <= as_of]
    if len(bars) < 2:
        return Frame(title, f"Not enough price history for {symbol} to draw a chart.", as_of,
                     notes=("Fewer than two daily prices on or before this date.",))  # fmt: skip
    closes = [b.close for b in bars]
    short = moving_average(closes, SHORT)
    long = moving_average(closes, LONG)
    window = slice(max(0, len(bars) - YEAR_BARS), len(bars))
    shown, cs, ss, ls = bars[window], closes[window], short[window], long[window]
    level_values = [(name, v) for name, v in levels if isinstance(v, Decimal)]
    values = [float(c) for c in cs] + [float(v) for v in ss + ls if v is not None]
    values += [float(v) for _, v in level_values]
    lo, hi, y_vals = _axis(min(values), max(values))
    step = y_vals[1] - y_vals[0] if len(y_vals) > 1 else 1
    y = _scale(lo, hi, TOP, H - BOTTOM)
    n = len(shown)

    def x(i: int) -> float:
        return round(LEFT + i * (W - RIGHT - LEFT) / max(1, n - 1), 2)

    def line(vals, cls, label):
        pts = [(x(i), y(float(v))) for i, v in enumerate(vals) if v is not None]
        if len(pts) < 2:
            return None
        return Series(" ".join(f"{a},{b}" for a, b in pts), cls, label, pts[-1][1])

    series = [line(cs, "line-close", "Close")]
    notes = []
    for vals, n_days, cls in ((ss, SHORT, "line-short"), (ls, LONG, "line-long")):
        drawn = line(vals, cls, f"{n_days}-day")
        if drawn is None:
            notes.append(f"No {n_days}-day average: fewer than {n_days} daily prices.")
        series.append(drawn)
    lvl = tuple(
        Level(y(float(v)), f"level-{name.lower()}", f"{name} {fmt.money(v, currency)}")
        for name, v in level_values
    )
    lvl = spread_labels(lvl)
    first, last = cs[0], cs[-1]
    change = (last / first - 1) * 100 if first else None
    parts = [
        f"{symbol} closed at {fmt.money(last, currency)} on {fmt.day(shown[-1].date)}",
        f"{fmt.signed_pct(change)} since {fmt.day(shown[0].date)}" if change is not None else "",
    ]
    if ss[-1] is not None:
        parts.append(f"50-day average {fmt.money(ss[-1], currency)}")
    if ls[-1] is not None:
        parts.append(f"200-day average {fmt.money(ls[-1], currency)}")
    for name, v in level_values:
        parts.append(f"{name.lower()} {fmt.money(v, currency)}")
    summary = ", ".join(p for p in parts if p) + "."
    return Frame(
        title=title,
        summary=summary,
        as_of=as_of,
        y_ticks=tuple(Tick(y(v), _money_tick(v, step, currency)) for v in y_vals),
        x_ticks=_month_ticks([b.date for b in shown], x),
        series=tuple(s for s in series if s is not None),
        levels=lvl,
        notes=tuple(notes),
        y_label=f"Price ({currency})",
    )


@dataclass(frozen=True)
class Point:
    when: datetime
    value: Decimal


def equity_curve(points: Sequence[Point], currency: str = "GBP", benchmark=None) -> Frame:
    """Equity used for risk at each account snapshot, oldest first."""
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
    t0 = points[0].when.timestamp()
    t1 = points[-1].when.timestamp()
    vals = [float(p.value) for p in points]
    lo, hi, y_vals = _axis(min(vals), max(vals))
    step = y_vals[1] - y_vals[0] if len(y_vals) > 1 else 1
    y = _scale(lo, hi, TOP, H - BOTTOM)

    def x(p: Point) -> float:
        span = (t1 - t0) or 1
        return round(LEFT + (p.when.timestamp() - t0) / span * (W - RIGHT - LEFT), 2)

    pts = " ".join(f"{x(p)},{y(float(p.value))}" for p in points)
    first, last = points[0].value, points[-1].value
    change = (last / first - 1) * 100 if first else None
    summary = (
        f"Equity used for risk went from {fmt.money(first, currency)} on "
        f"{fmt.day(points[0].when)} to {fmt.money(last, currency)} on "
        f"{fmt.day(points[-1].when)} ({fmt.signed_pct(change)}), over {len(points)} snapshots."
    )
    x_ticks = (
        Tick(x(points[0]), fmt.day(points[0].when)),
        Tick(x(points[-1]), fmt.day(points[-1].when)),
    )
    return Frame(
        title=title,
        summary=summary,
        as_of=points[-1].when.date(),
        y_ticks=tuple(Tick(y(v), _money_tick(v, step, currency)) for v in y_vals),
        x_ticks=x_ticks,
        series=(Series(pts, "line-close", "Equity", y(float(last))),),
        notes=tuple(notes),
        y_label=f"Equity ({currency})",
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
class Bars:
    title: str
    summary: str
    rows: tuple[Bar_, ...]
    notes: tuple[str, ...] = field(default_factory=tuple)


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


def score_bars(symbol: str, scored: dict) -> Bars:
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
            )
        )
    combined = scored.get("combined")
    summary = (
        f"{symbol} ranked {scored.get('rank')} with a combined score of "
        f"{'—' if combined is None else f'{float(combined):.2f}'}: "
        + ", ".join(f"{r.label.lower()} {r.value_text}" for r in rows)
        + " (0 is worst, 1 is best among this run's eligible stocks)."
    )
    return Bars(f"{symbol}: the screener's percentile scores", summary, tuple(rows))


def allocation(
    rows: Sequence[tuple[str, Decimal]], cash: Decimal, total: Decimal, currency: str = "GBP"
) -> Bars:
    """One bar per counted holding plus cash, as shares of the equity used for risk."""
    items = sorted(rows, key=lambda r: r[1], reverse=True) + [("Cash", cash)]
    out = []
    for label, value in items:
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
    return Bars("Allocation of the equity used for risk", summary, tuple(out))
