"""Money in different currencies is never added together on the dashboard.

The account and every limit are in pounds; US shares (``.US``) are priced in dollars.
Without converting at an exchange rate, a figure that would add pounds and dollars only
totals the pounds, and when other currencies are present it is withheld with a plain
reason that shows each currency's figure on its own. Nothing here converts.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock, pages, queries, workspace
from finaethrex.api import format as fmt
from finaethrex.api.app import _money
from finaethrex.risk import ExchangeRate, Position
from finaethrex.store.models import Fill, FillLeg, FillSide
from tests.api.helpers import NOW, add_entry, login, make_client
from tests.api.test_home import empty_store
from tests.markets.helpers import markets_for

RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date())
HLDA = Position("HLDA", 300, Decimal("20.00"), "GBP")  # cost 18.00, stop 17.00
AAPL = Position("AAPL.US", 10, Decimal("200.00"), "USD")  # cost 190.00, stop 180.00
MIXED = "includes US dollar amounts: not added to pounds"


def client_for(store):
    client = make_client(store, FixedClock(NOW))
    login(client)
    return client


def snapshot(store, positions):
    # Both holdings count: the snapshot holds a fresh GBPUSD rate.
    return store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency="GBP",
        cash=Decimal(50000),
        equity=Decimal(57600),  # 50,000 + 6,000 + 2,000 / 1.25
        positions=positions,
        markets=markets_for(positions, us=("AAPL.US",)),
        fx_rates=(RATE,),
    )


def book(qty, cost, stop):
    return workspace._Book(lots=[workspace._Lot(qty, Decimal(cost))], stop=Decimal(stop))


def basis(*, usd: bool):
    books = {"HLDA": book(300, "18.00", "17.00")}
    closed = [workspace.ClosedTrade("OLDG", 10, Decimal("20"), NOW, "GBP")]
    if usd:
        books["AAPL.US"] = book(10, "190.00", "180.00")
        closed.append(workspace.ClosedTrade("MSFT.US", 5, Decimal("50"), NOW, "USD"))
    return workspace.CostBasis(True, books, tuple(closed))


@pytest.fixture
def mixed(monkeypatch):
    store = empty_store()
    snapshot(store, (HLDA, AAPL))
    monkeypatch.setattr(workspace, "cost_basis", lambda _store: basis(usd=True))
    return store


# cost basis: every closed trade keeps its currency ---------------------------------------------


def test_a_closed_trade_carries_the_currency_of_its_fills():
    from datetime import datetime as dt
    from types import SimpleNamespace as NS

    def fill(i, side, price, currency):
        at = dt(2026, 11, 20 + i, 15, 0, tzinfo=NOW.tzinfo)
        return Fill(i, i, f"b{i}", 10, Decimal(price), Decimal(0), currency, side, FillLeg.EXIT, at)

    traces = {
        1: [fill(1, FillSide.BUY, "5.00", "GBP"), fill(2, FillSide.SELL, "6.00", "GBP")],
        2: [fill(3, FillSide.BUY, "100.00", "USD"), fill(4, FillSide.SELL, "105.00", "USD")],
    }
    symbols = {1: "BOLT", 2: "MSFT.US"}

    class Store:
        conn = NS(execute=lambda *_: NS(fetchall=lambda: [(1,), (2,)]))

        def trace(self, pid):
            order = NS(symbol=symbols[pid], stop=None, target=None)
            return NS(fills=traces[pid], proposal=NS(order=order))

    closed = workspace.cost_basis(Store()).closed
    assert [(t.symbol, t.pnl, t.currency) for t in closed] == [
        ("BOLT", Decimal("10.00"), "GBP"),
        ("MSFT.US", Decimal("50.00"), "USD"),
    ]


# Home: Total profit or loss --------------------------------------------------------------------


def test_home_total_pnl_is_withheld_when_dollars_are_present(mixed):
    """£600 unrealised + £20 realised, and $100 unrealised + $50 realised: never £770."""
    with client_for(mixed) as client:
        text = client.get("/").text
    assert "£770.00" not in text
    assert MIXED in text
    assert "+£620.00 in pounds" in text and "+$150.00 in US dollars" in text


def test_home_total_pnl_adds_pounds_when_only_pounds_are_present(monkeypatch):
    store = empty_store()
    snapshot(store, (HLDA,))
    monkeypatch.setattr(workspace, "cost_basis", lambda _store: basis(usd=False))
    with client_for(store) as client:
        text = client.get("/").text
    assert "+£620.00" in text
    assert MIXED not in text


def test_home_total_pnl_counts_a_closed_dollar_trade_as_dollars(monkeypatch):
    """No dollar holding left, but a closed $50 gain: still not £50."""
    store = empty_store()
    snapshot(store, (HLDA,))
    closed = basis(usd=False)
    closed = workspace.CostBasis(
        True,
        closed.books,
        (*closed.closed, workspace.ClosedTrade("MSFT.US", 5, Decimal("50"), NOW, "USD")),
    )
    monkeypatch.setattr(workspace, "cost_basis", lambda _store: closed)
    with client_for(store) as client:
        text = client.get("/").text
    assert "£670.00" not in text
    assert "+£620.00 in pounds" in text and "+$50.00 in US dollars" in text


# Portfolio: If every stop were hit, and the allocation chart -----------------------------------


def test_portfolio_loss_at_the_stops_is_withheld_when_dollars_are_present(mixed):
    """£900 at HLDA's stop and $200 at AAPL.US's: never £1,100."""
    view = pages.portfolio(mixed, None)
    assert view.loss_at_stops is None and view.loss_pct is None
    assert MIXED in view.loss_reason
    assert "£900.00 in pounds" in view.loss_reason
    assert "$200.00 in US dollars" in view.loss_reason
    with client_for(mixed) as client:
        text = client.get("/portfolio").text
    assert "£1,100.00" not in text
    assert MIXED in text


def test_portfolio_allocation_adds_dollar_holdings_only_at_the_gates_rate(mixed):
    """The snapshot's fresh GBPUSD rate: AAPL.US's $2,000.00 is a slice in pounds at the
    gate's rate (tests/api/test_allocation_agrees.py), never $2,000.00 read as pounds."""
    with client_for(mixed) as client:
        text = client.get("/portfolio").text
    assert "£2,000.00" not in text
    assert "$2,000.00" in text
    assert "AAPL.US ($2,000.00) converted at GBPUSD 1.2500" in text


# Performance: average win and loss -------------------------------------------------------------


def test_performance_averages_are_withheld_when_dollar_trades_are_present(store, monkeypatch):
    trades = []
    for i in range(10):
        trades.append(workspace.ClosedTrade("XYZ", 10, Decimal(100 if i % 2 else -50), NOW, "GBP"))
        trades.append(
            workspace.ClosedTrade("ABC.US", 10, Decimal(300 if i % 2 else -10), NOW, "USD")
        )
    monkeypatch.setattr(
        workspace, "cost_basis", lambda _store: workspace.CostBasis(True, {}, tuple(trades))
    )
    stats = {s.label: s for s in pages.performance(store, None).stats}
    assert stats["Win rate"].value == "50.00%"  # a count: currencies do not matter
    win, loss = stats["Average win"], stats["Average loss"]
    assert win.value is None and loss.value is None
    assert "includes US dollar trades: not added to pounds" in win.reason
    assert "£100.00 in pounds" in win.reason and "$300.00 in US dollars" in win.reason
    assert f"{fmt.MINUS}£50.00 in pounds" in loss.reason
    assert f"{fmt.MINUS}$10.00 in US dollars" in loss.reason


# A proposal card: the loss at the stop as a share of equity -------------------------------------


def run_at(store, monkeypatch, pid):
    """The entry's run sized against £100,000, with a snapshot in pounds. add_entry has
    finished its run, so the run's own records are stood in for here."""
    run_id = store.trace(pid).proposal.run_id
    pounds = store.add_snapshot(
        taken_at=NOW - timedelta(minutes=9),
        currency="GBP",
        cash=Decimal(100000),
        equity=Decimal(100000),
        positions=(),
        markets={},
        fx_rates=(RATE,),
    )
    real = store.snapshot_for_run
    monkeypatch.setattr(store, "snapshot_for_run", lambda r: pounds if r == run_id else real(r))
    monkeypatch.setattr(
        queries, "run_equity", lambda _s, r: Decimal(100000) if r == run_id else None
    )


def test_a_dollar_entry_is_not_shown_as_a_share_of_pound_equity(store, monkeypatch):
    """AMZN.US risks $995 at its stop; the run's equity is £100,000. $995 is not 0.995%
    of it, and the equity is never printed with a dollar sign."""
    pid = add_entry(store, "AMZN.US", NOW - timedelta(minutes=10), currency="USD", market="US")
    run_at(store, monkeypatch, pid)
    view = queries.proposal_view(store, pid)
    assert view.loss_at_stop == Decimal("995.00")
    assert view.loss_pct is None
    assert view.equity_currency == "GBP"
    with client_for(store) as client:
        text = client.get(f"/proposals/{pid}").text
    assert "$100,000.00" not in text
    assert "$995.00" in text
    assert "not compared with pounds" in text


def test_a_pound_entry_still_shows_its_share_of_equity(store, monkeypatch):
    pid = add_entry(store, "ZETA", NOW - timedelta(minutes=10))
    run_at(store, monkeypatch, pid)
    view = queries.proposal_view(store, pid)
    assert view.loss_pct == Decimal("0.995")


# the money filters print the sign of the amount's own currency ---------------------------------


@pytest.mark.parametrize(
    ("currency", "expected"),
    [("GBP", "£1,234.50"), ("USD", "$1,234.50"), ("EUR", "€1,234.50"), ("CHF", "1,234.50 CHF")],
)
def test_both_money_filters_print_the_amounts_own_currency(currency, expected):
    assert fmt.money(Decimal("1234.5"), currency) == expected
    assert _money(Decimal("1234.5"), currency) == expected
    assert fmt.signed_money(Decimal("1234.5"), currency) == f"+{expected}"
