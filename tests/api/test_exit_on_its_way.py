"""One rule for "an exit of this holding is on its way", everywhere a manual exit is
offered (Home, every Needs attention item) and on the server (POST /attention/exit).

On its way: it can still be approved (it has a risk verdict, is not decided, and is not
expired), or it is approved and its order is not yet sent, or its order was sent and is
not finished (not filled in full, not rejected, not cancelled). Anything else, including
an exit with no verdict at all, leaves the holding free to be exited by hand again.
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.queries import exit_anchor
from finaethrex.risk import Order, Position
from tests.api.helpers import login, make_client, post
from tests.api.test_skipped_sells import (
    REVIEW_AT,
    approve_and_send,
    exit_form_on_attention,
    items_for,
    next_run,
    scenario,  # noqa: F401  (the fixture)
    skip_a_mismatched_sell,
    snapshot,
)
from tests.proposer.helpers import NOW, account, position

LATER = REVIEW_AT + timedelta(hours=1)


def card(page: str, symbol: str) -> str:
    found = re.search(rf'<article [^>]*id="{exit_anchor(symbol)}".*?</article>', page, re.S)
    assert found is not None, f"no card for {symbol}"
    return found[0]


def manual_exit(store, symbol: str):
    """Through the real form: logged, gated, waiting for a decision."""
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        resp = post(client, "/attention/exit", {"symbol": symbol, "reason": "Out."}, follow=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/proposals/")
    return store.trace(int(resp.headers["location"].split("/")[2].split("?")[0]))


def refused(store, symbol: str) -> bool:
    """True when the server refuses a second manual exit of ``symbol``."""
    before = store.conn.execute("SELECT count(*) FROM proposals").fetchone()[0]
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        post(client, "/attention/exit", {"symbol": symbol, "reason": "Again."}, follow=False)
    return store.conn.execute("SELECT count(*) FROM proposals").fetchone()[0] == before


def no_form_anywhere(store, symbol: str) -> None:
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        home = client.get("/").text
        page = client.get("/attention").text
    assert f"/attention#{exit_anchor(symbol)}" not in home
    assert f'name="symbol" value="{symbol}"' not in page


# --- an exit with no verdict is not on its way -------------------------------------


def test_an_exit_with_no_verdict_does_not_hide_the_form(scenario):  # noqa: F811
    """Logged, but never gated (a crash between the two): it cannot be approved, so
    the holding is offered its form again, on Home and on Needs attention."""
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    order = Order("OLDCO", "sell", "exit", 25, "equity", "GBP")
    store.add_exit_proposal(order, REVIEW_AT, source="manual", reason="Out.")
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        ((_, href, _),) = items_for(client, "OLDCO")
        exit_form_on_attention(client, href, "OLDCO")
    assert not refused(store, "OLDCO")


# --- a sent, unfinished exit hides every form and is refused on the server ---------


def hold_and_send(scenario, symbol: str = "XYZ"):  # noqa: F811
    store = scenario.store
    t = manual_exit(store, symbol)
    return approve_and_send(store, t)


def test_a_sent_unfinished_exit_of_a_skipped_sell_is_refused_on_the_server(scenario):  # noqa: F811
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    hold_and_send(scenario, "OLDCO")
    no_form_anywhere(store, "OLDCO")
    assert refused(store, "OLDCO")


def test_a_sent_unfinished_exit_hides_the_form_when_the_next_run_failed(scenario):  # noqa: F811
    store = scenario.store
    xyz = position("XYZ", 40, "12.00")
    snapshot(scenario, xyz, markets={"XYZ": "LSE"})
    scenario.account = account(positions=(xyz,))
    scenario.propose()
    store.finish_run(scenario.run.id, "succeeded", NOW)
    hold_and_send(scenario)
    next_run(scenario, status="failed", propose=False)  # every holding is listed now
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        page = client.get("/attention").text
    assert "sent" in card(page, "XYZ")
    no_form_anywhere(store, "XYZ")
    assert refused(store, "XYZ")


@pytest.mark.parametrize("kind", ["market", "currency"])
def test_a_sent_unfinished_exit_hides_the_form_of_a_holding_with_an_issue(scenario, kind):  # noqa: F811
    """A market issue, or a holding the data source prices in another currency (left
    unpriced): each has its own Needs attention card, and neither offers a second exit."""
    store = scenario.store
    xyz = (
        Position("XYZ", 40, Decimal("12.00"), "GBP", stale=True)
        if kind == "currency"
        else position("XYZ", 40, "12.00")
    )
    snapshot(scenario, xyz, markets={"XYZ": "LSE"})
    store.add_holding_market_issue(
        scenario.run.id, "XYZ", f"XYZ has a {kind} issue noted by the run", NOW, kind=kind
    )
    scenario.account = account(positions=(xyz,))
    scenario.propose()
    store.finish_run(scenario.run.id, "succeeded", NOW)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        assert 'name="symbol" value="XYZ"' in client.get("/attention").text  # listed
    hold_and_send(scenario)
    no_form_anywhere(store, "XYZ")
    assert refused(store, "XYZ")


# --- a finished or failed exit shows the form again --------------------------------


@pytest.mark.parametrize("status", ["filled", "rejected", "cancelled"])
def test_a_finished_or_failed_order_shows_the_form_again(scenario, status):  # noqa: F811
    """The order ended at the broker (the snapshot still holds the shares: the account
    of record decides what is held), so the holding can be exited by hand again."""
    store = scenario.store
    xyz = position("XYZ", 40, "12.00")
    snapshot(scenario, xyz, markets={"XYZ": "LSE"})
    scenario.account = account(positions=(xyz,))
    scenario.propose()
    store.finish_run(scenario.run.id, "succeeded", NOW)
    order = hold_and_send(scenario)
    store.add_order_event(order.id, status, REVIEW_AT + timedelta(minutes=3))
    next_run(scenario, status="failed", propose=False)
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        assert 'name="symbol" value="XYZ"' in card(client.get("/attention").text, "XYZ")
    assert not refused(store, "XYZ")


def test_an_expired_ai_exit_shows_the_form_again(scenario):  # noqa: F811
    from tests.api.test_skipped_sells import propose_a_passed_sell

    store = scenario.store
    propose_a_passed_sell(scenario)
    next_run(scenario)
    with make_client(store, FixedClock(LATER)) as client:
        login(client)
        ((_, href, _),) = items_for(client, "AAPL.US")
        exit_form_on_attention(client, href, "AAPL.US")
    assert not refused(store, "AAPL.US")
