"""True range and ATR against hand-computed values, the as_of cut, and rounding."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.proposer import (
    BadBars,
    average_true_range,
    cut,
    limit_price,
    price_entry,
    stop_price,
    target_price,
    true_range,
)
from finaethrex.proposer.bars import check_read
from finaethrex.proposer.pricing import plain
from tests.proposer.helpers import AS_OF, ATR_BY_HAND, CALENDAR, CONFIG, bar, flat, hand_bars

D = Decimal

# ATR by hand -------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["atr3", "atr14"])
def test_true_ranges_match_the_hand_computed_values(case):
    bars = hand_bars(case)
    ranges = [true_range(b, prev.close) for prev, b in zip(bars, bars[1:], strict=False)]
    assert ranges == [D(t) for t in ATR_BY_HAND[case]["true_ranges"]]
    assert sum(ranges, D(0)) == D(ATR_BY_HAND[case]["sum"])


@pytest.mark.parametrize("case", ["atr3", "atr14"])
def test_atr_matches_the_hand_computed_value(case):
    period = ATR_BY_HAND[case]["period"]
    assert average_true_range(hand_bars(case), period) == D(ATR_BY_HAND[case]["atr"])


def test_each_term_of_the_true_range_can_win():
    prev_close = D("10.00")
    assert true_range(bar(AS_OF, "10.20", high="10.50", low="9.90"), prev_close) == D("0.60")
    assert true_range(bar(AS_OF, "11.20", high="11.30", low="11.00"), prev_close) == D("1.30")
    assert true_range(bar(AS_OF, "8.80", high="9.00", low="8.70"), prev_close) == D("1.30")


def test_atr_uses_only_the_last_period_plus_one_bars():
    bars = hand_bars("atr14")
    wild_history = (bar(date(2026, 11, 6), "50.00", high="90.00", low="1.00"),)
    assert average_true_range(wild_history + bars, 14) == D(ATR_BY_HAND["atr14"]["atr"])


def test_atr_needs_period_plus_one_bars():
    with pytest.raises(ValueError, match="needs 15 bars, got 14"):
        average_true_range(hand_bars("atr14")[1:], 14)


def test_a_flat_series_has_atr_of_twice_the_spread():
    assert average_true_range(flat("10.00", spread="0.25"), 14) == D("0.5")


def test_the_hand_case_prices_as_worked_out():
    prices = price_entry(hand_bars("atr14"), CONFIG, CALENDAR, AS_OF)
    expected = ATR_BY_HAND["atr14"]["prices"]
    assert prices.reference_price == D(expected["reference"])
    assert prices.reference_date == AS_OF
    assert prices.atr == D(ATR_BY_HAND["atr14"]["atr"])
    assert (prices.limit, prices.stop, prices.target) == (
        D(expected["limit"]),
        D(expected["stop"]),
        D(expected["target"]),
    )


# the cut -----------------------------------------------------------------------------


def test_cut_drops_bars_after_as_of():
    bars = flat(count=5) + (bar(date(2026, 11, 30), "99.00"),)
    assert cut(bars, AS_OF) == flat(count=5)


def test_cut_does_not_check_bars_after_as_of_beyond_their_dates():
    nonsense = replace(bar(date(2026, 11, 30), "1.00"), close=D("-5"), volume=-1)
    assert cut(flat(count=5) + (nonsense,), AS_OF) == flat(count=5)


@pytest.mark.parametrize(
    ("bars", "match"),
    [
        ("not bars", "sequence of Bar"),
        ([object()], "not a Bar"),
        (lambda b: (b[1], b[0], *b[2:]), "out of order"),
        (lambda b: (b[0], b[0], *b[1:]), "duplicated"),
    ],
)
def test_cut_rejects_malformed_bars(bars, match):
    value = bars(flat(count=5)) if callable(bars) else bars
    with pytest.raises(BadBars, match=match):
        cut(value, AS_OF)


@pytest.mark.parametrize(
    ("bad", "match"),
    [
        (bar(date(2026, 11, 28), "10.00"), "non-trading day"),  # a Saturday
        (bar(AS_OF, "0"), "positive"),
        (replace(bar(AS_OF, "10.00"), high=D("9.00")), "outside low-high"),
    ],
)
def test_bars_that_are_read_are_checked(bad, match):
    with pytest.raises(BadBars, match=match):
        check_read((bad,), CALENDAR)


# rounding, always cautious ----------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "pct", "expected"),
    [
        ("10.00", "0.5", "10.05"),  # exact: no rounding
        ("9.99", "0.5", "10.04"),  # 10.03995 rounds UP, not to nearest
        ("10.01", "0.5", "10.07"),  # 10.06005 rounds UP
        ("10.00", "0", "10.00"),
    ],
)
def test_the_limit_rounds_up(reference, pct, expected):
    assert limit_price(D(reference), D(pct), 2) == D(expected)


@pytest.mark.parametrize(
    ("limit", "atr", "expected"),
    [
        ("10.05", "0.5", "9.05"),  # exact
        ("10.05", "0.4357", "9.17"),  # 9.1786 rounds DOWN, not to nearest
        ("10.05", "0.4301", "9.18"),  # 9.1898 rounds DOWN
    ],
)
def test_the_stop_rounds_down(limit, atr, expected):
    assert stop_price(D(limit), D(atr), D(2), 2) == D(expected)


@pytest.mark.parametrize(
    ("limit", "stop", "multiple", "expected"),
    [
        ("10.05", "9.05", "2", "12.05"),  # exact
        ("10.05", "9.18", "1.5", "11.35"),  # 11.355 rounds DOWN
        ("10.05", "9.17", "1.5", "11.37"),  # 11.37 exact
        ("10.05", "9.19", "1.75", "11.55"),  # 11.555 rounds DOWN
    ],
)
def test_the_target_rounds_down(limit, stop, multiple, expected):
    assert target_price(D(limit), D(stop), D(multiple), 2) == D(expected)


def test_precision_is_from_the_config():
    assert limit_price(D("9.99"), D("0.5"), 0) == D("11")
    assert limit_price(D("9.99"), D("0.5"), 3) == D("10.040")
    assert stop_price(D("10.040"), D("0.4357"), D(2), 3) == D("9.168")
    assert target_price(D("10.040"), D("9.168"), D("1.5"), 3) == D("11.348")


def test_values_are_plain_for_the_store():
    assert str(plain(D("1E+1"))) == "10"
    assert str(plain(D("0.5"))) == "0.5"


def test_prices_and_stops_come_from_the_traded_prices_not_the_adjusted_close():
    bars = hand_bars("atr14")
    adjusted = tuple(replace(b, adj_close=b.close * D("0.9")) for b in bars)
    assert price_entry(adjusted, CONFIG, CALENDAR, AS_OF) == price_entry(
        bars, CONFIG, CALENDAR, AS_OF
    )
