"""Valuing an order in another currency in pounds (risk/fx.py).

GBPUSD is dollars per pound. The margin is the most the rate is assumed to move
against us before the trade is over; the conversion cost is the broker's charge on each
conversion. Every figure is taken in the direction that is safer for the account."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.risk import ExchangeRate
from finaethrex.risk.fx import Conversion, rate_age, weekdays_after

D = Decimal
USD = Conversion(rate=D("1.25"), margin=D("0.02"), cost=D("0.0025"))


def test_the_loss_at_the_stop_in_pounds_worked_by_hand():
    """Entry $100, stop $95, GBPUSD 1.25, margin 2%, conversion cost 0.25%.

    Pounds paid per share: 100 x 1.0025 / 1.25            = 100.25 / 1.25 = 80.20
    Pounds back at the stop, the pound up by the margin:
        95 x 0.9975 = 94.7625;  / 1.02 = 92.904412 (to 6 places);  / 1.25 = 74.323529
    Loss per share: 80.20 - 74.323529 = 5.876471 pounds (to 6 places).

    (The plan's first formula, $5 / (1.25 x 0.98), gave 4.081633: it left out that the
    whole position is in dollars, so it understated the loss.)"""
    loss = USD.loss_per_share(entry=D(100), stop=D(95))
    assert loss.quantize(D("0.000001")) == D("5.876471")
    assert loss == D("100.25") / D("1.25") - D("94.7625") / (D("1.25") * D("1.02"))


def test_the_most_a_purchase_could_cost():
    """The order fills after the rate was taken: the pound down by the margin, plus the
    cost. 100 x 1.0025 / (1.25 x 0.98) = 100.25 / 1.225 = 81.836735 pounds."""
    assert USD.paid_max(D(100)).quantize(D("0.000001")) == D("81.836735")


def test_the_most_a_holding_could_be_worth():
    """For the position cap and foreign exposure: 100 / (1.25 x 0.98) = 81.632653."""
    assert USD.value_max(D(100)).quantize(D("0.000001")) == D("81.632653")


def test_the_least_a_holding_would_fetch():
    """For equity: 100 x 0.9975 / (1.25 x 1.02) = 99.75 / 1.275 = 78.235294."""
    assert USD.value_min(D(100)).quantize(D("0.000001")) == D("78.235294")


def test_the_base_currency_converts_as_itself():
    same = Conversion.identity()
    assert same.loss_per_share(D(100), D(95)) == D(5)
    assert same.paid_max(D(100)) == same.value_max(D(100)) == same.value_min(D(100)) == D(100)


def test_every_figure_is_on_the_safe_side_of_the_plain_rate():
    plain = D(100) / D("1.25")
    assert USD.value_min(D(100)) < plain < USD.value_max(D(100)) < USD.paid_max(D(100))
    assert USD.loss_per_share(D(100), D(95)) > D(5) / D("1.25")


@pytest.mark.parametrize(
    ("earlier", "later", "n"),
    [
        (date(2026, 11, 27), date(2026, 11, 27), 0),
        (date(2026, 11, 27), date(2026, 11, 30), 1),  # Fri to Mon
        (date(2026, 11, 27), date(2026, 12, 3), 4),
        (date(2026, 12, 24), date(2026, 12, 29), 3),  # 25 and 28 Dec count: FX trades
        (date(2026, 11, 27), date(2026, 11, 20), 0),
    ],
)
def test_weekdays_after(earlier, later, n):
    assert weekdays_after(earlier, later) == n


def test_a_rate_is_aged_to_the_day_of_the_check_in_utc():
    rate = ExchangeRate("GBPUSD", D("1.25"), date(2026, 11, 27))
    assert rate_age(rate, datetime(2026, 12, 2, 9, 0, tzinfo=UTC)) == 3
    assert rate_age(rate, datetime(2026, 12, 3, 9, 0, tzinfo=UTC)) == 4
