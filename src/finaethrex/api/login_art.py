"""The login page's market panel: a candlestick chart, a moving average and a ticker.

Decoration only, drawn from fixed invented numbers (a seeded random walk), the same
every time. The login page is public, so nothing here comes from the store or the data
source, and the page labels the figures as illustrative.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from functools import cache

WIDTH, HEIGHT = 640, 300
COUNT = 40
PAD_TOP, PAD_BOTTOM = 24, 28
MA_PERIOD = 7


@dataclass(frozen=True)
class Candle:
    x: float  # left edge of the body
    width: float
    wick_x: float
    top: float  # the high, as a y in the frame (smaller is higher)
    body_top: float
    body_bottom: float
    bottom: float  # the low
    kind: str  # "up" or "down"

    @property
    def body_height(self) -> float:
        return max(self.body_bottom - self.body_top, 1.0)


@dataclass(frozen=True)
class Quote:
    name: str
    price: str
    change: str
    direction: str  # "up" or "down"


@dataclass(frozen=True)
class MarketArt:
    width: int
    height: int
    candles: tuple[Candle, ...]
    ma_path: str
    area_path: str
    last_x: float
    last_y: float
    gridlines: tuple[float, ...]
    quotes: tuple[Quote, ...]


QUOTES = (
    Quote("FTSE 100", "8,312.4", "+0.42%", "up"),
    Quote("S&P 500", "6,104.8", "+0.21%", "up"),
    Quote("GBP/USD", "1.2703", "-0.08%", "down"),
    Quote("NASDAQ 100", "21,480.2", "+0.36%", "up"),
    Quote("EUR/GBP", "0.8541", "+0.05%", "up"),
    Quote("Gold", "2,412.6", "-0.12%", "down"),
    Quote("USD/JPY", "151.32", "+0.09%", "up"),
    Quote("Brent", "78.41", "-0.30%", "down"),
)


@cache
def market_art() -> MarketArt:
    rng = random.Random(20261207)
    price, bars = 100.0, []
    for i in range(COUNT):
        drift = 0.35 if i > COUNT * 0.3 else -0.1  # a dip, then a climb
        close = price + rng.gauss(drift, 1.6)
        high = max(price, close) + abs(rng.gauss(0, 0.9))
        low = min(price, close) - abs(rng.gauss(0, 0.9))
        bars.append((price, close, high, low))
        price = close
    lo = min(b[3] for b in bars)
    hi = max(b[2] for b in bars)

    def y(value: float) -> float:
        span = HEIGHT - PAD_TOP - PAD_BOTTOM
        return round(PAD_TOP + (hi - value) / (hi - lo) * span, 1)

    step = WIDTH / COUNT
    body = step * 0.58
    candles = []
    for i, (o, c, h, low) in enumerate(bars):
        x = i * step + (step - body) / 2
        candles.append(
            Candle(
                x=round(x, 1),
                width=round(body, 1),
                wick_x=round(i * step + step / 2, 1),
                top=y(h),
                body_top=y(max(o, c)),
                body_bottom=y(min(o, c)),
                bottom=y(low),
                kind="up" if c >= o else "down",
            )
        )
    closes = [b[1] for b in bars]
    points = []
    for i in range(MA_PERIOD - 1, COUNT):
        mean = sum(closes[i - MA_PERIOD + 1 : i + 1]) / MA_PERIOD
        points.append((round(i * step + step / 2, 1), y(mean)))
    ma_path = "M" + " L".join(f"{px} {py}" for px, py in points)
    area_path = f"{ma_path} L{points[-1][0]} {HEIGHT} L{points[0][0]} {HEIGHT} Z"
    gridlines = tuple(round(PAD_TOP + k * (HEIGHT - PAD_TOP - PAD_BOTTOM) / 4, 1) for k in range(5))
    return MarketArt(
        width=WIDTH,
        height=HEIGHT,
        candles=tuple(candles),
        ma_path=ma_path,
        area_path=area_path,
        last_x=points[-1][0],
        last_y=points[-1][1],
        gridlines=gridlines,
        quotes=QUOTES,
    )
