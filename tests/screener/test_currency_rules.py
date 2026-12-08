"""Currency rules per market (PR 4.6; design: docs/design/screening-per-market.md,
section 6): each market screens only the currencies its config table lists, and reads
its price and liquidity thresholds in the line's own currency."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.screener import ExclusionCode, Instrument, screen
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.config import MarketRules, Thresholds
from tests.screener.helpers import AS_OF, config, flat_bar, series, universe


def us_series(close: str, volume: int, count: int = 300) -> tuple:
    """Flat bars on US trading days ending at as_of (Thanksgiving is closed)."""
    cal = TradingCalendar(config().us_holidays)
    days, day = [], AS_OF
    while len(days) < count:
        if cal.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return tuple(flat_bar(d, close, volume) for d in reversed(days))


def us(symbol: str, close: str = "100", volume: int = 50_000, currency: str = "USD"):
    return Instrument(f"{symbol}.US", currency, us_series(close, volume), market="US")


def london(symbol: str, close: str = "10", volume: int = 200_000, currency: str = "GBP"):
    return Instrument(symbol, currency, series([Decimal(close)] * 300, volume=volume), market="LSE")


def outcome(*instruments, cfg=None):
    result = screen((*universe(), *instruments), AS_OF, cfg or config())
    scored = {s.symbol for s in result.scored}
    excluded = {e.symbol: e for e in result.excluded}
    return scored, excluded


def test_a_us_share_in_dollars_above_both_thresholds_is_eligible():
    # $100 x 50,000 shares = $5,000,000 a day, above $1,000,000; price above $5.
    scored, excluded = outcome(us("ABOVE"))
    assert "ABOVE.US" in scored and "ABOVE.US" not in excluded


def test_a_us_share_exactly_on_both_thresholds_is_eligible():
    scored, _ = outcome(us("EDGE", close="5.00", volume=200_000))  # $5 x 200,000 = $1m
    assert "EDGE.US" in scored


def test_a_us_share_below_five_dollars_is_excluded_for_its_price():
    # $4 x 1,000,000 = $4m a day: liquid, but under the $5 minimum (decision 2).
    _, excluded = outcome(us("FOUR", close="4.00", volume=1_000_000))
    e = excluded["FOUR.US"]
    assert e.code is ExclusionCode.PRICE and e.market == "US"
    assert e.detail == "last close 4.00 is below the minimum 5.00 USD"
    assert e.value == Decimal("4.00")


def test_a_us_share_below_a_million_dollars_a_day_is_excluded_for_liquidity():
    # $10 x 90,000 = $900,000: above London's 500,000 but below the US's 1,000,000.
    _, excluded = outcome(us("THIN", close="10", volume=90_000))
    e = excluded["THIN.US"]
    assert e.code is ExclusionCode.LIQUIDITY
    assert e.detail == ("median 60-bar traded value 900000 is below the minimum 1000000 USD")


def test_london_thresholds_are_unchanged_and_in_pounds():
    # A 50p share passes London's 10p minimum, and 900,000 a day passes its 500,000.
    scored, excluded = outcome(
        london("FIFTYP", close="0.50", volume=2_000_000),
        london("NINEK", close="10", volume=90_000),
    )
    assert {"FIFTYP", "NINEK"} <= scored
    _, excluded = outcome(london("NINEP", close="0.09", volume=20_000_000))
    assert excluded["NINEP"].code is ExclusionCode.PRICE
    assert excluded["NINEP"].detail == "last close 0.09 is below the minimum 0.10 GBP"
    _, excluded = outcome(london("HALFM", close="10", volume=49_999))
    assert excluded["HALFM"].code is ExclusionCode.LIQUIDITY


def test_a_us_share_in_pounds_is_excluded_for_its_currency():
    _, excluded = outcome(us("POUND", currency="GBP"))
    e = excluded["POUND.US"]
    assert e.code is ExclusionCode.CURRENCY and e.value == "GBP" and e.market == "US"
    assert e.detail == "a US line priced in GBP: US lines are screened only in USD"


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_london_lines_in_dollars_or_euros_stay_excluded(currency):
    """Decision 1: CPG and IHG (USD) and MTLN (EUR) in the last real run."""
    _, excluded = outcome(london("FORX", currency=currency))
    e = excluded["FORX"]
    assert e.code is ExclusionCode.CURRENCY and e.value == currency and e.market == "LSE"
    assert e.detail == f"a LSE line priced in {currency}: LSE lines are screened only in GBP"


def test_pence_are_excluded_with_their_own_detail():
    _, excluded = outcome(london("PNC", close="850", currency="GBX"))
    e = excluded["PNC"]
    assert e.code is ExclusionCode.CURRENCY
    assert e.detail == "GBX (pence) is not screened: prices must be in pounds"


def test_adding_a_london_dollar_table_lets_those_lines_in_with_no_code_change():
    base = config()
    lse = MarketRules(
        {**base.markets["LSE"].thresholds, "USD": Thresholds(Decimal("1"), Decimal(1_000_000))}
    )
    cfg = config(markets={**base.markets, "LSE": lse})
    scored, excluded = outcome(
        london("FORX", currency="USD"), london("EURO", currency="EUR"), cfg=cfg
    )
    assert "FORX" in scored  # $10 x 200,000 = $2m: above the LSE dollar table's $1m
    assert excluded["EURO"].code is ExclusionCode.CURRENCY  # euros are still not listed
    assert excluded["EURO"].detail == (
        "a LSE line priced in EUR: LSE lines are screened only in GBP, USD"
    )
    # and the dollar table's own thresholds apply to it
    _, excluded = outcome(london("FORX", close="0.90", volume=10_000_000, currency="USD"), cfg=cfg)
    assert excluded["FORX"].detail == "last close 0.90 is below the minimum 1 USD"


def test_a_us_share_is_ranked_within_the_us_once_the_market_is_not_thin():
    shares = [us(f"U{i:02d}", close=str(20 + i), volume=100_000) for i in range(10)]
    result = screen((*universe(), *shares), AS_OF, config())
    us_rows = [s for s in result.scored if s.market == "US"]
    assert len(us_rows) == 10
    assert sorted(s.market_rank for s in us_rows) == list(range(1, 11))
    assert result.markets["US"].eligible == 10
    assert result.markets["US"].thin is False
    assert result.markets["US"].selected >= config().min_per_market
    assert {s.symbol for s in result.selected} >= {s.symbol for s in us_rows if s.market_rank <= 2}


def test_the_us_date_is_used_for_a_us_share():
    # A sanity check that the thresholds read the US share's bars up to the US date.
    us_date = date(2026, 11, 25)
    inst = Instrument("WED.US", "USD", us_series("100", 50_000)[:-1], market="US")
    assert inst.bars[-1].date == us_date
    result = screen((*universe(), inst), date(2026, 11, 26), config(), market_dates={"US": us_date})
    assert "WED.US" in {s.symbol for s in result.scored}


def test_reading_thresholds_for_an_unscreened_currency_is_a_clear_error():
    from finaethrex.screener import ScreenerInputError
    from finaethrex.screener.filters import FilterInput

    x = FilterInput(
        "EUR", us_series("10", 1), AS_OF, config(), TradingCalendar(config().lse_holidays), "LSE"
    )
    with pytest.raises(ScreenerInputError, match="LSE is not screened in EUR"):
        x.thresholds  # noqa: B018
