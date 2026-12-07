"""The sign-in page's picture: a candlestick chart, a perspective grid and coin symbols.

Decoration only, with no axis, labels or values: the sign-in page is public and shows no
figures, so nothing here comes from the store or the data source. The coin symbols are
stroked paths, not text, so no currency sign is ever page text.

The chart is a fixed seeded series, the same every time, built to look like a real
market rather than noise: volatility that clusters (a GARCH(1,1)-like variance that
follows the last shock and drifts between calm and active spells), and a story in four
phases: a range, a breakout, a pullback that holds above the range, then higher highs.
Each bar opens close to the last close, its wicks scale with its own volatility (mostly
short, a few long rejection wicks), and some bars are doji. Drawn for a crisp result:
a 10px step, 7px bodies and a 1px wick on whole pixels.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import cache

WIDTH, HEIGHT = 748, 420  # about the chart's rendered size at 1440px wide
COUNT = 72
STEP, BODY, LEFT = 10, 7, 4  # px: bar pitch, body width, first body's left edge
TOP = 40  # headroom above the highest high
PRICE_BOTTOM = 330  # the lowest low sits here; the volume band starts below
VOLUME_TOP = HEIGHT - round(HEIGHT * 0.15)  # the volume histogram: the bottom 15%
EMA = 20
TICKING = 3  # the last candles that tick gently
SEED = 1118  # picked so the story reads well (see tests/api/test_brand_login.py)
RANGE_END, BREAKOUT_END, PULLBACK_END = 24, 32, 44


@dataclass(frozen=True)
class Candle:
    x: int  # the body's left edge
    wick_x: int  # the 1px wick's left edge, centred on the body
    top: int  # the body
    height: int
    high: int  # the wick's ends
    low: int
    up: bool
    volume_top: int  # the volume bar, from here to HEIGHT
    tick: int  # 0, or 1..TICKING for the last candles


@dataclass(frozen=True)
class MarketArt:
    width: int
    height: int
    candles: tuple[Candle, ...]
    ma_path: str  # the moving average (EMA), a smooth curve
    area_path: str  # the soft fill under it
    last_y: int  # the last close, for the dashed marker line
    last_x: float  # where its marker dot sits
    gridlines: tuple[int, ...]
    horizon: tuple[tuple[float, float, float, float], ...]  # perspective grid lines
    symbols: dict[str, tuple[str, ...]]  # the coins' symbols, as stroked paths


def series(seed: int = SEED) -> list[tuple[float, float, float, float, float]]:
    """(open, high, low, close, volume) for COUNT bars."""
    rng = random.Random(seed)
    price, level, var, last_shock = 100.0, 100.0, 0.35**2, 0.0
    rows = []
    for i in range(COUNT):
        if i < RANGE_END:  # a range: pulled back to its level
            drift, calm = 0.2 * (level - price), 0.42
        elif i < BREAKOUT_END:  # the breakout, on rising volatility
            drift, calm = 0.42, 0.7
        elif i < PULLBACK_END:  # a pullback that holds
            drift, calm = -0.2, 0.55
        else:  # higher highs
            drift, calm = 0.17, 0.55
        var = 0.12 * calm**2 + 0.18 * last_shock**2 + 0.70 * var
        sigma = math.sqrt(var)
        shock = max(-2.2, min(2.2, rng.gauss(0, 1)))  # no bar dwarfs the rest
        move = drift + sigma * shock
        if rng.random() < 0.05:  # a doji
            move = rng.gauss(0, 0.06)
        open_ = price + rng.gauss(0, 0.08 * sigma)  # small gaps only
        close = open_ + move
        upper = abs(rng.gauss(0, 0.45 * sigma))
        lower = abs(rng.gauss(0, 0.45 * sigma))
        if rng.random() < 0.07:  # now and then a long rejection wick
            if rng.random() < 0.5:
                upper += sigma * rng.uniform(1.1, 1.8)
            else:
                lower += sigma * rng.uniform(1.1, 1.8)
        volume = (0.5 + abs(shock) * 0.6) * (sigma / 0.35) * rng.uniform(0.8, 1.2)
        rows.append((open_, max(open_, close) + upper, min(open_, close) - lower, close, volume))
        last_shock = move - drift
        price = close
    return rows


@cache
def market_art() -> MarketArt:
    rows = series()
    lo = min(r[2] for r in rows)
    hi = max(r[1] for r in rows)
    top_volume = max(r[4] for r in rows)

    def y(v: float) -> float:
        return TOP + (hi - v) / (hi - lo) * (PRICE_BOTTOM - TOP)

    candles = []
    for i, (open_, high, low, close, volume) in enumerate(rows):
        x = LEFT + i * STEP
        top = round(y(max(open_, close)))
        bottom = max(round(y(min(open_, close))), top + 1)  # at least 1px
        candles.append(
            Candle(
                x=x,
                wick_x=x + BODY // 2,
                top=top,
                height=bottom - top,
                high=round(y(high)),
                low=round(y(low)),
                up=close >= open_,
                volume_top=HEIGHT - max(2, round(volume / top_volume * (HEIGHT - VOLUME_TOP))),
                tick=max(0, i - (COUNT - TICKING) + 1),
            )
        )
    ema, alpha = [], 2 / (EMA + 1)
    for _, _, _, close, _ in rows:
        ema.append(close if not ema else alpha * close + (1 - alpha) * ema[-1])
    points = [(LEFT + i * STEP + BODY / 2, y(v)) for i, v in enumerate(ema)]
    ma_path = _smooth(points)
    floor = VOLUME_TOP - 8
    area_path = f"{ma_path} L{points[-1][0]} {floor} L{points[0][0]} {floor} Z"
    gridlines = tuple(round(TOP + k * (PRICE_BOTTOM - TOP) / 4) + 0 for k in range(5))
    return MarketArt(
        width=WIDTH,
        height=HEIGHT,
        candles=tuple(candles),
        ma_path=ma_path,
        area_path=area_path,
        last_y=round(y(rows[-1][3])),
        last_x=LEFT + COUNT * STEP + 8,
        gridlines=gridlines,
        horizon=_horizon(),
        symbols=COIN_SYMBOLS,
    )


def _smooth(points: list[tuple[float, float]]) -> str:
    """A Catmull-Rom curve through the points, as cubic Beziers."""
    out = [f"M{points[0][0]:.1f} {points[0][1]:.1f}"]
    for i in range(len(points) - 1):
        p0 = points[max(i - 1, 0)]
        p1, p2 = points[i], points[i + 1]
        p3 = points[min(i + 2, len(points) - 1)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        out.append(f"C{c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}")
    return " ".join(out)


def _horizon() -> tuple[tuple[float, float, float, float], ...]:
    """A floor grid receding to a horizon at the top of a 1000 x 300 frame."""
    w, h, mid = 1000, 300, 500
    lines = []
    for k in range(1, 9):  # across: closer together towards the horizon
        gy = round(h * (k / 8) ** 2, 1)
        lines.append((0.0, gy, float(w), gy))
    for k in range(-12, 13):  # into the distance: meeting at the vanishing point
        lines.append((round(mid + k * 18, 1), 0.0, round(mid + k * 150, 1), float(h)))
    return tuple(lines)


# The coins' symbols, stroked in a 100 x 100 frame centred on 50, 50.
COIN_SYMBOLS = {
    "dollar": (
        "M61 37c-2.5-4-6.5-6-11.5-6-6.5 0-11 3.4-11 8.6 0 11.8 23 6.6 23 18.6 "
        "0 5.6-5 9.8-12.4 9.8-6.2 0-10.6-2.8-12.6-7.4",
        "M50 24v52",
    ),
    "pound": (
        "M62 36c-1.6-4.6-5.4-7.4-10.4-7.4-6.6 0-10.8 4.4-10.8 10.8v11.6"
        "c0 8.2-2.2 13.4-6.6 17.4h26.4",
        "M35 51h18",
    ),
    "euro": (
        "M64 35c-3.4-3.6-7.6-5.4-12.4-5.4-10.6 0-17.6 8.8-17.6 20.4s7 20.4 17.6 20.4"
        "c4.8 0 9-1.8 12.4-5.4",
        "M29 45h24",
        "M29 55h22",
    ),
    "yen": ("M36 28l14 20 14-20", "M50 48v25", "M38 53h24", "M38 62h24"),
}
