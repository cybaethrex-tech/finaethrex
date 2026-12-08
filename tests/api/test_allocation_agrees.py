"""The Allocation card values every holding exactly as the holdings card does.

Both take each holding's pound value from the risk gate's own functions (through
api/holdings.py): a dollar holding is added to pounds at the gate's rate, shown with its
date and margin, and one the gate cannot value (no fresh rate, a stale price) stays out
of the chart with its reason. So the Allocation total is always the holdings card's
"Equity used for risk", and so is the Largest position meter's measure.
"""

import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import AccountUnavailable, SnapshotAccountProvider
from finaethrex.api import FixedClock, create_app, holdings, pages, workspace
from finaethrex.api import format as fmt
from finaethrex.api.holdings import measure
from finaethrex.risk import ExchangeRate, Position, equity_for_risk
from finaethrex.risk.fx import conversions
from tests.api.helpers import BASE, LIMITS, NOW, PAPER, TOKEN, ZONE, login, make_client
from tests.api.test_holdings_breakdown import (
    AAPL,
    AZN,
    HSBA,
    OLD_RATE,
    RATE,
    Universe,
    account,
    page,
    text,
    where,
)
from tests.api.test_home import empty_store

STALE = Position("HSBA", 300, Decimal("12.50"), "GBP", stale=True, price_date=date(2026, 11, 2))
NOT_ADDED = "not added to pounds"

CASES = {
    "pounds only": ((AZN, HSBA), ()),
    "pounds and dollars, fresh rate": ((AZN, AAPL), (RATE,)),
    "dollars, no rate": ((AZN, AAPL), ()),
    "dollars, stale rate": ((AZN, AAPL), (OLD_RATE,)),
    "a stale price": ((AZN, STALE, AAPL), (RATE,)),
}


def both(positions, rates):
    b = measure(account(*positions, rates=rates), LIMITS, where, NOW)
    return b, holdings.allocation(b)


def slices(alloc) -> dict[str, str]:
    return {s.label: s.value_text for s in alloc.donut.slices}


@pytest.mark.parametrize("positions, rates", CASES.values(), ids=CASES.keys())
def test_the_allocation_total_is_the_holdings_cards_equity_used_for_risk(positions, rates):
    b, alloc = both(positions, rates)
    assert alloc.donut is not None
    assert alloc.donut.centre_value == fmt.money(b.equity, "GBP")
    # the slices (holdings and cash) add up to the whole: nothing left over or added
    assert sum(h.counted for h in b.held) + b.cash.counted == b.equity
    assert {s.label for s in alloc.donut.slices} == {h.symbol for h in b.held} | {"Cash"}


@pytest.mark.parametrize("positions, rates", CASES.values(), ids=CASES.keys())
def test_each_slice_is_the_holdings_cards_counted_value(positions, rates):
    b, alloc = both(positions, rates)
    shown = slices(alloc)
    for h in b.held:
        assert shown[h.symbol] == fmt.money(h.counted, "GBP")
    # and each holding's counted value is the one in the holdings card's lines
    for row in b.by_currency:
        for line in row.lines:
            mine = [h for h in b.held if h.symbol in line.symbols]
            assert sum(h.counted for h in mine) == line.counted
    assert {h.symbol for h in b.held}.isdisjoint(n.symbol for n in b.not_counted)


def test_a_dollar_holding_is_a_slice_at_the_gates_rate_with_the_rate_shown():
    b, alloc = both((AZN, AAPL), (RATE,))
    assert slices(alloc)["AAPL.US"] == "£1,564.71"  # $2,000 at 1.25 less margin and cost
    notes = " ".join(alloc.notes)
    assert "AAPL.US ($2,000.00) converted at GBPUSD 1.2500 on" in notes
    assert "less 2% margin" in notes
    assert NOT_ADDED not in notes


@pytest.mark.parametrize("rates", [(), (OLD_RATE,)], ids=["no rate", "stale rate"])
def test_without_a_fresh_rate_the_dollar_holding_stays_out_with_its_reason(rates):
    b, alloc = both((AZN, AAPL), rates)
    assert "AAPL.US" not in slices(alloc)
    notes = " ".join(alloc.notes)
    assert "Not in the chart: AAPL.US, held in US dollars" in notes
    assert NOT_ADDED in notes
    assert "converted at" not in notes


def test_a_stale_price_stays_out_with_its_reason_but_is_not_a_rate_problem():
    b, alloc = both((AZN, STALE), ())
    assert "HSBA" not in slices(alloc)
    notes = " ".join(alloc.notes)
    assert "Not in the chart: HSBA" in notes and "stale price" in notes
    assert NOT_ADDED not in notes


# the page ------------------------------------------------------------------------------------


def allocation_card(shown_page: str) -> str:
    return shown_page[shown_page.index("Allocation of the equity used for risk") :].split(
        "Holdings by country and currency"
    )[0]


def equity_used(shown_page: str) -> str:
    return re.search(r"Equity used for risk (£[\d,]+\.\d\d) 100\.00%", shown_page).group(1)


@pytest.mark.parametrize("positions, rates", CASES.values(), ids=CASES.keys())
def test_on_the_page_the_two_cards_show_the_same_total(positions, rates):
    shown = page("/portfolio", positions, rates)
    total = equity_used(shown)
    assert f"{total} equity used for risk" in allocation_card(shown)


def test_on_the_page_a_dollar_slice_shows_pounds_and_its_rate():
    card = allocation_card(page("/portfolio", (AZN, AAPL), (RATE,)))
    assert "AAPL.US £1,564.71" in card
    assert "converted at GBPUSD 1.2500 on" in card
    assert NOT_ADDED not in card


def test_on_the_page_the_note_is_there_only_when_the_gate_cannot_value_it():
    card = allocation_card(page("/portfolio", (AZN, AAPL)))
    assert "Not in the chart: AAPL.US, held in US dollars" in card and NOT_ADDED in card
    assert "AAPL.US £" not in card


def test_without_an_account_state_there_is_no_allocation_chart():
    store = empty_store()
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        shown = text(client.get("/portfolio").text)
    assert "Allocation of the equity used for risk" not in shown


# the meters ----------------------------------------------------------------------------------


def snapshot_store(positions, rates, cash=Decimal(50000), equity=Decimal(50000)):
    store = empty_store()
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency="GBP",
        cash=cash,
        equity=equity,
        positions=positions,
        fx_rates=rates,
    )
    return store


def meters_of(store, account_provider=None):
    provider = account_provider or SnapshotAccountProvider(store, ZONE)
    return {m.term: m for m in workspace.meters(store.latest_snapshot(), LIMITS, provider, NOW)}


BIG = Position("AAPL.US", 100, Decimal("200.00"), "USD", price_date=NOW.date())


def test_the_largest_position_meter_is_the_gates_position_size_measure():
    """The gate's position-size check (risk/gate.py) values a holding at the most it
    could be worth in pounds, conv.value_max(price) * qty, against the equity used for
    risk; the meter shows the same figure for a dollar holding."""
    store = snapshot_store((AZN, BIG), (RATE,))
    state = account(AZN, BIG, rates=(RATE,))
    convs, _ = conversions(state.fx_rates, LIMITS, NOW)
    gate = convs["USD"].value_max(BIG.last_price) * BIG.qty / equity_for_risk(state, LIMITS, NOW)
    meter = meters_of(store)["largest_position"]
    assert meter.used_text == f"{gate * 100:.2f}%"


def test_every_meter_is_a_share_of_the_same_equity_as_the_cards():
    """The snapshot was taken with a fresh rate, which has expired by now: the dollar
    holding no longer counts, so the equity used for risk is lower than the snapshot's.
    The meters, the holdings card and the Allocation chart all take the one measure."""
    old = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=30))
    store = snapshot_store((AZN, BIG), (old,), equity=Decimal(70000))  # its own figure
    b = measure(account(AZN, BIG, rates=(old,)), LIMITS, where, NOW)
    assert b.equity == 50000 + 2900  # AAPL.US is not counted now
    m = meters_of(store)
    assert m["cash_buffer"].used_text == f"{Decimal(50000) / b.equity * 100:.2f}%"
    # the gate cannot size the dollar holding without a fresh rate: not measured
    assert m["largest_position"].ratio is None
    assert "AAPL.US has no fresh rate" in m["largest_position"].reason
    assert holdings.allocation(b).donut.centre_value == fmt.money(b.equity, "GBP")


def test_without_positive_equity_the_meters_say_so_rather_than_show_a_share():
    """The snapshot's own equity is positive, but the equity used for risk now is not
    (cash below zero and the dollar holding's rate has expired)."""
    old = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=30))
    store = snapshot_store((BIG,), (old,), cash=Decimal(-1000), equity=Decimal(15000))
    m = meters_of(store)
    for term in ("cash_buffer", "largest_position"):
        assert m[term].ratio is None and m[term].reason, term
        assert "%" not in m[term].used_text, term


# when the account cannot be read now --------------------------------------------------------


class Unreadable:
    def account_state(self, now):
        raise AccountUnavailable("the broker is not answering")

    def describe(self):
        return "Account state: unavailable."


def unreadable_page(path, positions, rates):
    store = snapshot_store(positions, rates)
    app = create_app(store, limits=LIMITS, mode=PAPER, account=Unreadable(),
                     clock=FixedClock(NOW), token=TOKEN, data=Universe())  # fmt: skip
    with TestClient(app, base_url=BASE, headers={"Origin": BASE}) as client:
        login(client)
        return text(client.get(path).text)


@pytest.mark.parametrize("positions, rates", CASES.values(), ids=CASES.keys())
def test_from_the_snapshot_the_two_cards_still_show_the_same_total(positions, rates):
    shown = unreadable_page("/portfolio", positions, rates)
    total = equity_used(shown)
    card = allocation_card(shown)
    assert f"{total} equity used for risk" in card
    assert "valued from the snapshot taken" in card
    assert "because the account could not be read now" in card


def test_from_the_snapshot_the_breakdown_and_meters_agree():
    store = snapshot_store((AZN, BIG), (RATE,))
    snap = store.latest_snapshot()
    b = holdings.breakdown(Unreadable(), LIMITS, where, NOW, snap)
    assert b is not None and b.from_snapshot == snap.taken_at
    assert b.equity == measure(account(AZN, BIG, rates=(RATE,)), LIMITS, where, NOW).equity
    m = meters_of(store, Unreadable())
    assert m["cash_buffer"].used_text == f"{Decimal(50000) / b.equity * 100:.2f}%"
    assert m["new_trades_week"].ratio is None  # not known from a snapshot
    shown = unreadable_page("/", (AZN, BIG), (RATE,))
    assert "valued from the snapshot taken" in shown


def test_portfolio_without_a_breakdown_given_values_the_snapshot_itself():
    store = snapshot_store((AZN, AAPL), (RATE,))
    view = pages.portfolio(store, None, limits=LIMITS, now=NOW)
    b = measure(account(AZN, AAPL, rates=(RATE,)), LIMITS, where, NOW)
    assert view.allocation.donut.centre_value == fmt.money(b.equity, "GBP")


def test_a_rate_reason_is_said_once():
    old = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=30))
    _, alloc = both((AZN, AAPL), (old,))
    note = next(n for n in alloc.notes if "AAPL.US" in n)
    assert "((" not in note and "))" not in note
    assert note.count("no fresh rate") + note.count("fresh exchange rate") == 1
