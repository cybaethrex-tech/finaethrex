"""The sign-in page's chart: one quiet line over a few gridlines.

Decoration only. The line is a fixed seeded random walk, the same every time, drawn as
an SVG path with no axis, labels or values: the sign-in page is public and shows no
figures, so nothing here comes from the store or the data source.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from functools import cache

WIDTH, HEIGHT = 640, 240
COUNT = 48
PAD = 16  # space above the highest point and below the lowest
BANDS = 4  # the gridlines split the frame into this many bands


@dataclass(frozen=True)
class MarketArt:
    width: int
    height: int
    line_path: str
    gridlines: tuple[float, ...]


@cache
def market_art() -> MarketArt:
    rng = random.Random(2026)
    value, values = 100.0, []
    for i in range(COUNT):
        values.append(value)
        drift = -0.2 if i < COUNT * 0.3 else 0.35  # a dip, then a climb
        value += rng.gauss(drift, 0.8)
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    step = WIDTH / (COUNT - 1)
    points = [
        (round(i * step, 1), round(PAD + (hi - v) / span * (HEIGHT - 2 * PAD), 1))
        for i, v in enumerate(values)
    ]
    line_path = "M" + " L".join(f"{x} {y}" for x, y in points)
    gridlines = tuple(round(k * HEIGHT / BANDS, 1) for k in range(1, BANDS))
    return MarketArt(width=WIDTH, height=HEIGHT, line_path=line_path, gridlines=gridlines)
