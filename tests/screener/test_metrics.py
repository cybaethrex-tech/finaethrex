"""Raw measurements checked against values worked out by hand."""

import math
from decimal import Decimal

import pytest

from finaethrex.screener import metrics
from tests.screener.helpers import series


def d(values):
    return [Decimal(v) for v in values]


def test_momentum_skips_the_most_recent_bars():
    closes = d(range(1, 11))  # 1..10
    # lookback 10, skip 2: close[-3] / close[-10] - 1 = 8 / 1 - 1
    assert metrics.momentum_return(closes, 10, 2) == 7.0
    # skip 0 uses the last close: 10 / 1 - 1
    assert metrics.momentum_return(closes, 10, 0) == 9.0
    # lookback 5: close[-3] / close[-5] - 1 = 8 / 6 - 1
    assert metrics.momentum_return(closes, 5, 2) == pytest.approx(1 / 3)


def test_momentum_ignores_moves_inside_the_skipped_month():
    base = d([100] * 230 + [150] * 22)  # 252 closes; close[-22] is the first 150
    crash = base[:-21] + d([1] * 21)  # then a crash in the last month
    assert metrics.momentum_return(base, 252, 21) == 0.5
    assert metrics.momentum_return(crash, 252, 21) == 0.5


def test_sma_is_exact_decimal():
    closes = d(["1.01", "1.02", "1.04", "9.99"])
    assert metrics.sma(closes, 3) == Decimal("4.016666666666666666666666667")
    assert metrics.sma(closes, 2) == Decimal("5.515")
    assert isinstance(metrics.sma(closes, 2), Decimal)


def test_realised_volatility_by_hand():
    closes = d(["100", "110", "99", "108.9"])  # +10%, -10%, +10%
    r = [math.log(1.1), math.log(0.9), math.log(1.1)]
    mean = sum(r) / 3
    sample_sd = math.sqrt(sum((x - mean) ** 2 for x in r) / 2)
    expected = sample_sd * math.sqrt(252)
    assert metrics.realised_volatility(closes, 3) == pytest.approx(expected, rel=1e-12)
    # only the last `window` returns count
    assert metrics.realised_volatility(d(["1"]) + closes, 3) == pytest.approx(expected)


def test_flat_prices_have_zero_volatility():
    assert metrics.realised_volatility(d(["5"] * 61), 60) == 0.0


def test_median_traded_value():
    bars = series(d(["2", "2", "2", "2"]))
    bars = tuple(b.__class__(b.date, b.open, b.high, b.low, b.close, v)
                 for b, v in zip(bars, [10, 30, 20, 1000], strict=True))  # fmt: skip
    # last 3 bars: 2*30, 2*20, 2*1000 -> median 60
    assert metrics.median_traded_value(bars, 3) == Decimal(60)
    # even window: last 4 -> 20, 40, 60, 2000 -> (40 + 60) / 2
    assert metrics.median_traded_value(bars, 4) == Decimal(50)
    assert isinstance(metrics.median_traded_value(bars, 4), Decimal)


def test_ratio_minus_one():
    assert metrics.ratio_minus_one(Decimal("110"), Decimal("100")) == pytest.approx(0.1)
    assert metrics.ratio_minus_one(Decimal("90"), Decimal("100")) == pytest.approx(-0.1)
