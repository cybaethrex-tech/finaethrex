"""The Largest position meter never goes blank because one foreign holding lacks a rate.

It shows the largest position among the holdings that can be valued, sized as the risk
gate's position-size check sizes one (the most it could be worth in pounds, the lots of
a symbol added up), with its over-limit flag, and names the holdings left out and why.
Only when no holding can be valued does it show "—" with the reason.
"""

import dataclasses
import re
from datetime import timedelta
from decimal import Decimal

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, workspace
from finaethrex.risk import ExchangeRate, Position
from tests.api import helpers
from tests.api.helpers import LIMITS, NOW, ZONE, login, make_client
from tests.api.test_home import empty_store
from tests.markets.helpers import markets_for

LIMIT_20 = dataclasses.replace(LIMITS, max_position_pct=Decimal(20))
EXPIRED = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=30))
EXPIRED_EUR = ExchangeRate("GBPEUR", Decimal("1.15"), NOW.date() - timedelta(days=30))

# 15,000 of pounds beside 35,000 cash: 30% of the 50,000 equity used for risk.
BARC = Position("BARC", 1000, Decimal("15.00"), "GBP", price_date=NOW.date())
AAPL = Position("AAPL.US", 10, Decimal("200.00"), "USD", price_date=NOW.date())
AAPL_2 = Position("AAPL.US", 5, Decimal("200.00"), "USD", price_date=NOW.date())
MSFT = Position("MSFT.US", 4, Decimal("400.00"), "USD", price_date=NOW.date())
SAP = Position("SAP.DE", 3, Decimal("180.00"), "EUR", price_date=NOW.date())


def store_with(positions, rates, cash=Decimal(35000)):
    store = empty_store()
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency="GBP",
        cash=cash,
        equity=cash,
        positions=positions,
        markets=markets_for(positions, us=("AAPL.US", "MSFT.US")),
        fx_rates=rates,
    )
    return store


def largest(store, limits=LIMIT_20):
    provider = SnapshotAccountProvider(store, ZONE)
    out = workspace.meters(store.latest_snapshot(), limits, provider, NOW)
    return {m.term: m for m in out}["largest_position"]


def test_a_measured_holding_over_the_limit_shows_though_a_dollar_rate_has_expired():
    m = largest(store_with((BARC, AAPL), (EXPIRED,)))
    assert m.used_text == "30.00%"
    assert m.over and m.ratio == Decimal("1.5")
    assert m.reason == (
        "Of the holdings that can be valued. AAPL.US (no fresh GBPUSD rate) is not sized."
    )


def test_when_no_holding_can_be_valued_the_meter_shows_a_dash_and_why():
    m = largest(store_with((AAPL, SAP), (EXPIRED, EXPIRED_EUR)))
    assert m.used_text == "—" and m.ratio is None and not m.over
    assert m.reason == (
        "Can't be measured: no holding can be valued. AAPL.US (no fresh GBPUSD rate) and "
        "SAP.DE (no fresh GBPEUR rate) are not sized."
    )


def test_a_symbol_held_in_two_lots_is_named_once():
    m = largest(store_with((BARC, AAPL, AAPL_2), (EXPIRED,)))
    assert m.reason.count("AAPL.US") == 1
    assert "AAPL.US (no fresh GBPUSD rate) is not sized" in m.reason


def test_several_holdings_left_out_for_one_reason_share_it_and_a_plural_verb():
    m = largest(store_with((BARC, AAPL, MSFT), (EXPIRED,)))
    assert m.reason.endswith("AAPL.US and MSFT.US (no fresh GBPUSD rate) are not sized.")


def test_with_every_holding_valued_the_meter_gives_no_reason():
    m = largest(store_with((BARC,), ()))
    assert m.used_text == "30.00%" and m.over and m.reason is None


def test_equity_not_above_zero_is_still_not_measured():
    m = largest(store_with((AAPL,), (EXPIRED,), cash=Decimal(-1000)))
    assert m.ratio is None and "not above zero" in m.reason


def test_home_flags_the_over_limit_holding_in_words_and_names_the_one_left_out(monkeypatch):
    store = store_with((BARC, AAPL), (EXPIRED,))
    monkeypatch.setattr(helpers, "LIMITS", LIMIT_20)
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        html = client.get("/").text
    meter = re.search(r'<div class="meter is-over">(?:(?!<div class="meter[ "]).)*', html, re.S)
    assert meter is not None, "the meter is marked over the limit"
    block = meter.group(0)
    assert "30.00%" in block and "over the limit" in block and "✕" in block
    assert "meter-bar" in block  # a bar, not a dash
    assert "AAPL.US (no fresh GBPUSD rate) is not sized" in block
