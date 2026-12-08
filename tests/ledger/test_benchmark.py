"""The plain benchmark interface L2's reader plugs into."""

from datetime import date
from decimal import Decimal

from finaethrex.ledger import BenchmarkPoint, benchmark_return

SERIES = [
    BenchmarkPoint(date(2026, 12, 3), Decimal("200")),
    BenchmarkPoint(date(2026, 12, 4), Decimal("202")),
    BenchmarkPoint(date(2026, 12, 7), Decimal("204")),
    BenchmarkPoint(date(2026, 12, 8), Decimal("212.1")),
]


def test_from_the_close_before_the_entry_to_the_close_on_the_exit():
    window = benchmark_return(SERIES, date(2026, 12, 7), date(2026, 12, 8))
    assert (window.start_date, window.end_date) == (date(2026, 12, 4), date(2026, 12, 8))
    assert window.change == Decimal("212.1") / Decimal("202") - 1


def test_a_same_day_trade_spans_one_session():
    window = benchmark_return(SERIES, date(2026, 12, 7), date(2026, 12, 7))
    assert window.change == Decimal("204") / Decimal("202") - 1


def test_a_missing_point_gives_nothing_rather_than_an_estimate():
    assert benchmark_return(SERIES, date(2026, 12, 3), date(2026, 12, 8)) is None  # no start
    assert benchmark_return(SERIES, date(2026, 12, 7), date(2026, 12, 9)) is None  # no end
    assert benchmark_return([], date(2026, 12, 7), date(2026, 12, 8)) is None
    assert benchmark_return(SERIES, date(2026, 12, 8), date(2026, 12, 7)) is None


def test_the_order_of_the_series_does_not_matter():
    assert benchmark_return(SERIES[::-1], date(2026, 12, 7), date(2026, 12, 8)) == (
        benchmark_return(SERIES, date(2026, 12, 7), date(2026, 12, 8))
    )
