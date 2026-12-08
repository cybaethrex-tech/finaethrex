"""A holding already through its stop adds no further loss to "If every stop were hit",
and a symbol whose recorded trades are all closed keeps no stop or target."""

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS

from finaethrex.api import FixedClock, pages, workspace
from finaethrex.risk import Position
from finaethrex.store.models import Fill, FillLeg, FillSide
from tests.api.helpers import NOW, login, make_client
from tests.api.test_home import empty_store
from tests.markets.helpers import markets_for

BELOW = Position("HLDA", 300, Decimal("16.00"), "GBP")  # stop 17.00: already through it
ABOVE = Position("BETA", 100, Decimal("20.00"), "GBP")  # stop 18.00: £200 to lose


def book(qty, cost, stop):
    return workspace._Book(lots=[workspace._Lot(qty, Decimal(cost))], stop=Decimal(stop))


def held(monkeypatch, positions, books):
    store = empty_store()
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency="GBP",
        cash=Decimal(50000),
        equity=Decimal(50000) + sum(p.last_price * p.qty for p in positions),
        positions=positions,
        markets=markets_for(positions),
    )
    monkeypatch.setattr(
        workspace, "cost_basis", lambda _store: workspace.CostBasis(True, books, ())
    )
    return store


def test_a_holding_below_its_stop_adds_no_loss_and_never_a_gain(monkeypatch):
    """Before: (16 - 17) * 300 = -£300 cancelled BETA's real £200, showing a gain."""
    store = held(
        monkeypatch,
        (BELOW, ABOVE),
        {"HLDA": book(300, "18.00", "17.00"), "BETA": book(100, "19.00", "18.00")},
    )
    view = pages.portfolio(store, None)
    assert view.loss_at_stops == Decimal("200.00")
    rows = {r.symbol: r for r in view.rows}
    assert rows["HLDA"].loss_if_stopped == Decimal(0) and rows["HLDA"].through_stop
    assert rows["BETA"].loss_if_stopped == Decimal("200.00") and not rows["BETA"].through_stop
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        text = client.get("/portfolio").text
    card = text[text.index('id="stops"') :]
    card = card[: card.index("</section>")]
    assert "HLDA is already at or below its stop" in card
    assert "£200.00" in card  # shown as the loss
    assert "£100.00" not in card  # the old figure: £200 lost minus £300 "gained" at HLDA's stop


def test_every_holding_below_its_stop_gives_zero_not_a_gain(monkeypatch):
    store = held(monkeypatch, (BELOW,), {"HLDA": book(300, "18.00", "17.00")})
    view = pages.portfolio(store, None)
    assert view.loss_at_stops == Decimal(0)


def _fill(i, side, qty, price):
    at = datetime(2026, 11, 20 + i, 15, 0, tzinfo=NOW.tzinfo)
    return Fill(i, i, f"b{i}", qty, Decimal(price), Decimal(0), "GBP", side, FillLeg.EXIT, at)


def _basis(traces, orders):
    class Store:
        conn = NS(execute=lambda *_: NS(fetchall=lambda: [(p,) for p in traces]))

        def trace(self, pid):
            return NS(fills=traces[pid], proposal=NS(order=orders[pid]))

    return workspace.cost_basis(Store())


def test_a_fully_closed_book_keeps_no_stop_or_target():
    order = NS(symbol="BOLT", stop=Decimal("4.50"), target=Decimal("7.00"))
    sold = _basis(
        {1: [_fill(1, FillSide.BUY, 10, "5.00"), _fill(2, FillSide.SELL, 10, "6.00")]},
        {1: order},
    )
    assert sold.books["BOLT"].stop is None and sold.books["BOLT"].target is None


def test_a_partly_closed_book_keeps_its_stop_and_a_new_entry_sets_it_again():
    first = NS(symbol="BOLT", stop=Decimal("4.50"), target=Decimal("7.00"))
    again = NS(symbol="BOLT", stop=Decimal("5.50"), target=Decimal("8.00"))
    part = _basis(
        {1: [_fill(1, FillSide.BUY, 10, "5.00"), _fill(2, FillSide.SELL, 4, "6.00")]},
        {1: first},
    )
    assert part.books["BOLT"].stop == Decimal("4.50")
    reopened = _basis(
        {
            1: [_fill(1, FillSide.BUY, 10, "5.00"), _fill(2, FillSide.SELL, 10, "6.00")],
            2: [_fill(3, FillSide.BUY, 5, "6.50")],
        },
        {1: first, 2: again},
    )
    assert reopened.books["BOLT"].stop == Decimal("5.50")
    assert reopened.books["BOLT"].target == Decimal("8.00")


def test_a_holding_whose_recorded_trades_are_all_closed_says_so(monkeypatch):
    """The snapshot still holds BOLT (bought outside the platform), but every recorded
    trade in it is closed: no stale stop, and never "No fills recorded"."""
    closed_book = workspace._Book(lots=[], realised=Decimal(10))
    store = held(
        monkeypatch, (Position("BOLT", 10, Decimal("6.00"), "GBP"),), {"BOLT": closed_book}
    )
    (row,) = workspace.position_rows(store, store.latest_snapshot(), None)
    assert row.stop is None and row.target is None
    assert row.cost_reason == "Every recorded trade in BOLT is closed, but 10 shares are held."
    assert "No fills recorded" not in (row.levels_reason or "")
