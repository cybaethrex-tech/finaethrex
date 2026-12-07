"""The markets: which symbols, currency, calendar zone and data date each one has."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from finaethrex.markets import MARKETS, MarketError, check_listing, market_date
from finaethrex.screener.calendar import TradingCalendar

UTC = ZoneInfo("UTC")


def test_two_markets_with_their_currency_and_zone():
    assert set(MARKETS) == {"LSE", "US"}
    assert MARKETS["LSE"].currency == "GBP" and MARKETS["US"].currency == "USD"
    assert MARKETS["LSE"].zone == ZoneInfo("Europe/London")
    assert MARKETS["US"].zone == ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    "symbol, market, currency",
    [
        ("BA", "LSE", "GBP"),
        ("BT.A", "LSE", "GBP"),
        ("BA.US", "US", "USD"),
        ("BRK.B.US", "US", "USD"),
    ],
)
def test_good_listings(symbol, market, currency):
    check_listing(symbol, market, currency, "x")


def test_a_london_line_may_be_quoted_in_dollars():
    check_listing("CPG", "LSE", "USD", "x")


@pytest.mark.parametrize(
    "symbol, market, currency, message",
    [
        ("BA", "US", "USD", "BA is a US symbol, so it must end in .US"),
        ("BA.US", "LSE", "GBP", "BA.US ends in .US, so its market must be US, not LSE"),
        ("BA.US", "US", "GBP", "US shares are priced in USD, not GBP"),
        ("VOD", "XETRA", "EUR", "market 'XETRA' must be one of LSE, US"),
        ("VOD", None, "GBP", "market None must be one of LSE, US"),
    ],
)
def test_bad_listings(symbol, market, currency, message):
    with pytest.raises(MarketError, match="^x: " + message.replace(".", r"\.")):
        check_listing(symbol, market, currency, "x")


NYSE = TradingCalendar([date(2026, 11, 26)])  # Thanksgiving
LSE = TradingCalendar([date(2026, 8, 31)])  # August bank holiday


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def test_the_us_date_is_the_last_us_session_on_or_before_the_run_date():
    # Run on a UK Tuesday morning for Monday: Monday's US session closed at 21:00 UK.
    assert market_date("US", date(2026, 12, 7), NYSE, at("2026-12-08T07:00")) == date(2026, 12, 7)


def test_a_us_holiday_falls_back_to_the_session_before():
    assert market_date("US", date(2026, 11, 26), NYSE, at("2026-11-27T07:00")) == date(2026, 11, 25)


def test_never_after_the_run_date_even_when_the_uk_was_closed():
    # UK bank holiday Monday 31 Aug: the run for Friday 28 Aug, made on Tuesday, keeps the
    # US at Friday too, so no market is ever cut later than the run's date.
    assert market_date("US", date(2026, 8, 28), NYSE, at("2026-09-01T07:00")) == date(2026, 8, 28)


def test_a_session_not_finished_in_new_york_is_never_used():
    # 17:00 UK on Monday, after the London close: New York is still trading Monday.
    assert market_date("US", date(2026, 12, 7), NYSE, at("2026-12-07T17:00")) == date(2026, 12, 4)
    # 22:00 UK: closed, but still Monday in New York; the rule waits for New York's day.
    assert market_date("US", date(2026, 12, 7), NYSE, at("2026-12-07T22:00")) == date(2026, 12, 4)


def test_the_lse_date_is_the_run_date():
    assert market_date("LSE", date(2026, 12, 7), LSE, at("2026-12-08T07:00")) == date(2026, 12, 7)
