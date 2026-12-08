"""Holdings by country and by currency, and the foreign-exposure limit beside them.

Every pound figure is the risk gate's own (risk.equity_for_risk, risk.foreign_exposure):
pounds and dollars are only added at the gate's rate, shown with its date and margin; a
holding the gate cannot value is "not counted", never given a guessed value.
"""

import html
import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.holdings import measure
from finaethrex.api.listing import LISTINGS, UNKNOWN
from finaethrex.risk import (
    AccountState,
    ExchangeRate,
    Position,
    equity_for_risk,
    foreign_exposure,
)
from finaethrex.screener.models import Instrument
from tests.api.helpers import LIMITS, NOW, login, make_client
from tests.api.test_home import empty_store
from tests.markets.helpers import markets_for

AZN = Position("AZN", 20, Decimal("145.00"), "GBP", price_date=NOW.date())
HSBA = Position("HSBA", 300, Decimal("12.50"), "GBP", price_date=NOW.date())
AAPL = Position("AAPL.US", 10, Decimal("200.00"), "USD", price_date=NOW.date())
SHEL_USD = Position("SHEL", 40, Decimal("70.00"), "USD", price_date=NOW.date())  # UK, in USD
MYST = Position("MYST", 100, Decimal("3.00"), "GBP", price_date=NOW.date())  # not listed
RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=1))
OLD_RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=30))
MARKETS = {"AZN": "LSE", "HSBA": "LSE", "SHEL": "LSE", "AAPL.US": "US"}
CASH = Decimal(50000)


def where(symbol):
    return LISTINGS.get(MARKETS.get(symbol, ""), UNKNOWN)


def account(*positions, rates=()):
    return AccountState(
        cash=CASH,
        positions=positions,
        start_of_day_equity=CASH,
        pnl_today=Decimal(0),
        fx_rates=rates,
    )


def run(*positions, rates=(), limits=LIMITS):
    state = account(*positions, rates=rates)
    return state, measure(state, limits, where, NOW)


def text(page: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def total_share(b, rows):
    return sum((r.share for r in rows), Decimal(0)) + b.cash.share


# the breakdown -------------------------------------------------------------------------------


def test_a_pounds_only_portfolio_is_all_united_kingdom_and_pounds_with_no_conversion():
    state, b = run(AZN, HSBA)
    assert b.equity == equity_for_risk(state, LIMITS, NOW) == CASH + 2900 + 3750
    assert [r.key for r in b.by_currency] == ["GBP"]
    assert [r.key for r in b.by_country] == ["uk"]
    (line,) = b.by_country[0].lines
    assert line.currency == "GBP" and line.rate is None and line.value == line.counted == 6650
    assert line.symbols == ("AZN", "HSBA")
    assert b.rates == () and b.not_counted == ()
    assert b.by_currency[0].share == b.by_country[0].share == Decimal(6650) / b.equity * 100
    assert b.exposure.amount == 0 and b.exposure.pct == 0


def test_dollars_are_shown_in_dollars_and_in_pounds_at_the_gates_rate():
    state, b = run(AZN, AAPL, rates=(RATE,))
    usd = next(r for r in b.by_currency if r.key == "USD")
    (line,) = usd.lines
    assert line.value == Decimal(2000)  # in dollars, at the last price
    # The least it would fetch: the pound up by the 2% margin, less the 0.25% cost.
    assert line.counted == Decimal(2000) * Decimal("0.9975") / (Decimal("1.25") * Decimal("1.02"))
    assert b.equity == equity_for_risk(state, LIMITS, NOW) == CASH + 2900 + line.counted
    assert line.rate.text == (
        f"at GBPUSD 1.2500 on {RATE.date.day} {RATE.date:%b %Y}, less 2% margin and 0.25% "
        "conversion cost"
    )
    assert b.rates == (line.rate,)


def test_the_exposure_is_the_gates_foreign_exposure_against_the_limit():
    state, b = run(AZN, AAPL, rates=(RATE,))
    assert b.exposure.amount == foreign_exposure(state, LIMITS, NOW)
    assert b.exposure.amount == Decimal(2000) / (Decimal("1.25") * Decimal("0.98"))
    assert b.exposure.limit == b.equity * LIMITS.max_foreign_exposure_pct / 100
    assert b.exposure.pct == b.exposure.amount / b.equity * 100
    assert not b.exposure.over and b.exposure.unmeasured == ()


def test_the_limit_comes_from_the_risk_limits():
    tight = replace(LIMITS, max_foreign_exposure_pct=Decimal("1.5"))
    _, b = run(AZN, AAPL, rates=(RATE,), limits=tight)
    assert b.exposure.limit_pct == Decimal("1.5")
    assert b.exposure.limit == b.equity * Decimal("1.5") / 100
    assert b.exposure.over  # about £1,633 of £798


@pytest.mark.parametrize(
    ("rates", "why"),
    [((), "no GBPUSD rate in the snapshot"), ((OLD_RATE,), "the rate has expired")],
)
def test_without_a_fresh_rate_dollars_are_not_counted_and_exposure_is_unknown(rates, why):
    state, b = run(AZN, AAPL, rates=rates)
    assert [r.key for r in b.by_currency] == ["GBP"]  # no guessed pound value for dollars
    assert b.equity == equity_for_risk(state, LIMITS, NOW) == CASH + 2900
    (n,) = b.not_counted
    assert (n.symbol, n.currency, n.value, n.country) == ("AAPL.US", "USD", 2000, "United States")
    assert why in n.reason
    assert foreign_exposure(state, LIMITS, NOW) is None
    assert b.exposure.amount is None and b.exposure.unmeasured == ("AAPL.US",)
    assert b.rates == ()


def test_a_stale_holding_is_not_counted_with_its_reason():
    stale = replace(HSBA, stale=True, price_date=date(2026, 11, 2))
    unpriced = replace(AZN, stale=True, price_date=None)
    _, b = run(stale, unpriced)
    reasons = {n.symbol: (n.value, n.reason) for n in b.not_counted}
    assert reasons == {
        "HSBA": (Decimal(3750), "stale price: last priced 2 Nov 2026"),
        "AZN": (None, "no price"),
    }
    assert b.by_currency == () and b.equity == CASH


def test_a_symbol_the_data_source_does_not_list_is_unknown():
    _, b = run(AZN, MYST)
    assert [(r.key, r.label) for r in b.by_country] == [
        ("uk", "United Kingdom"),
        ("unknown", "unknown"),
    ]


def test_a_uk_share_priced_in_dollars_stays_in_dollars_within_the_uk_row():
    _, b = run(AZN, SHEL_USD, rates=(RATE,))
    (uk,) = b.by_country
    assert [(ln.currency, ln.value) for ln in uk.lines] == [("GBP", 2900), ("USD", 2800)]
    assert uk.lines[0].rate is None and uk.lines[1].rate.pair == "GBPUSD"
    assert uk.counted == uk.lines[0].counted + uk.lines[1].counted


def test_cash_is_its_own_segment_and_the_shares_add_up_to_everything_counted():
    _, b = run(AZN, HSBA, AAPL, SHEL_USD, MYST, rates=(RATE,))
    assert b.cash.share == CASH / b.equity * 100
    for rows in (b.by_currency, b.by_country):
        assert abs(total_share(b, rows) - 100) < Decimal("1e-20")
        segments = b.segments(rows)
        assert segments[-1][0].series == "series-cash"
        assert abs(segments[-1][1] + segments[-1][0].width - 100) < 0.01


# the pages ------------------------------------------------------------------------------------


class Universe:
    def universe(self, as_of, *, market_dates=None):
        return tuple(
            Instrument(symbol=s, currency="GBP", bars=(), market=m) for s, m in MARKETS.items()
        )


def page(path, positions, rates=()):
    store = empty_store()
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=positions,
        markets=markets_for(positions, us=("AAPL.US",)),
        fx_rates=rates,
    )
    with make_client(store, FixedClock(NOW), data=Universe()) as client:
        login(client)
        return text(client.get(path).text)


@pytest.mark.parametrize("path", ["/", "/portfolio"])
def test_both_pages_show_the_breakdown_and_the_limit(path):
    shown = page(path, (AZN, AAPL), (RATE,))
    assert "Holdings by country and currency" in shown
    # £54,464.71 equity: £50,000 cash, £2,900 of AZN and $2,000 of AAPL.US at the rate
    assert "United Kingdom 5.32% United States 2.87% Cash 91.80%" in shown
    assert "Pounds 5.32% US dollars 2.87% Cash 91.80%" in shown
    exposure = "Foreign exposure £1,632.65 of £16,339.41 limit (3.00% of equity, limit 30.00%)"
    assert exposure in shown
    assert "within the limit" in shown
    assert "at GBPUSD 1.2500 on" in shown and "less 2% margin" in shown


def test_portfolio_tables_show_dollars_in_dollars_beside_the_pound_figure():
    shown = page("/portfolio", (AZN, AAPL), (RATE,))
    assert "US dollars (USD) AAPL.US $2,000.00 £1,564.71 at GBPUSD 1.2500" in shown
    assert "Equity used for risk £54,464.71 100.00%" in shown


@pytest.mark.parametrize("path", ["/", "/portfolio"])
def test_without_a_rate_the_pages_say_the_exposure_cannot_be_measured(path):
    shown = page(path, (AZN, AAPL))
    assert (
        "Can't be measured: AAPL.US has no fresh rate, so new foreign entries are blocked" in shown
    )
    assert "£1,564" not in shown and "£1,632" not in shown  # no pound figure for dollars


def test_portfolio_lists_a_holding_without_a_rate_as_not_counted():
    shown = page("/portfolio", (AZN, AAPL))
    assert "US dollars (USD) AAPL.US $2,000.00 not counted no GBPUSD rate in the snapshot" in shown


def test_without_a_snapshot_there_is_no_breakdown():
    store = empty_store()
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        assert "Holdings by country and currency" not in client.get("/portfolio").text
