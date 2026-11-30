"""How numbers and dates read: pounds with two decimals and separators, signed
percentages, a true minus sign, 27 Nov 2026, and a dash for a missing value."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.api import format as fmt

M = "−"


@pytest.mark.parametrize(
    ("value", "currency", "expected"),
    [
        (Decimal("1234567.891"), "GBP", "£1,234,567.89"),
        (Decimal("0"), "GBP", "£0.00"),
        (Decimal("-45.1"), "GBP", f"{M}£45.10"),
        (Decimal("-0.004"), "GBP", "£0.00"),  # rounds to zero: no sign
        ("12.5", "USD", "$12.50"),
        (Decimal("3"), "CHF", "3.00 CHF"),
        (None, "GBP", "—"),
        (Decimal("NaN"), "GBP", "—"),
        (True, "GBP", "—"),
    ],
)
def test_money(value, currency, expected):
    assert fmt.money(value, currency) == expected


def test_signed_money_always_has_a_sign():
    assert fmt.signed_money(Decimal("120")) == "+£120.00"
    assert fmt.signed_money(Decimal("-45.1")) == f"{M}£45.10"
    assert fmt.signed_money(Decimal("0")) == "+£0.00"
    assert fmt.signed_money(None) == "—"


def test_percentages():
    assert fmt.pct(Decimal("1.254")) == "1.25%"
    assert fmt.pct(Decimal("-0.4")) == f"{M}0.40%"
    assert fmt.signed_pct(Decimal("1.254")) == "+1.25%"
    assert fmt.signed_pct(Decimal("-0.4")) == f"{M}0.40%"
    assert fmt.signed_pct(Decimal("12345.6")) == "+12,345.60%"
    assert fmt.signed_pct(None) == "—"


def test_numbers_have_thousands_separators():
    assert fmt.number(1234567) == "1,234,567"
    assert fmt.number(Decimal("-1234.5"), 1) == f"{M}1,234.5"


def test_dates_and_timestamps():
    assert fmt.day(date(2026, 11, 27)) == "27 Nov 2026"
    assert fmt.day(date(2026, 1, 5)) == "5 Jan 2026"
    assert fmt.day(datetime(2026, 11, 27, 23, 30, tzinfo=UTC)) == "27 Nov 2026"
    assert fmt.stamp(datetime(2026, 11, 27, 14, 5, 9, tzinfo=UTC)) == "27 Nov 2026 14:05 UTC"
    assert fmt.day(None) == fmt.stamp(None) == "—"


def test_tone_is_only_a_colour_class_beside_the_sign():
    assert fmt.tone(Decimal("1")) == "pos"
    assert fmt.tone(Decimal("-1")) == "neg"
    assert fmt.tone(Decimal("0")) == fmt.tone(None) == ""
