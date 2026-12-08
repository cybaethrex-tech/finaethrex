"""A held position whose AI verdict is sell but that got no exit proposal is listed
under Action needed on Home, with the plain-English reason and a link to the manual
exit form for that holding on Needs attention.

The runs here are built with the real proposer (tests/proposer/helpers.py), so each
skip is the one it records in proposer_runs.result_json. Offline, in memory.
"""

from __future__ import annotations

import html
import re
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.reasons import RISK, SKIP
from finaethrex.proposer import SkipReason
from finaethrex.risk import ExchangeRate, Position
from finaethrex.store import ProposalSource, Store, connect, migrate
from tests.api.helpers import login, make_client, post
from tests.proposer.helpers import NOW, Scenario, account, position

AAPL = Position("AAPL.US", 10, Decimal("190.00"), "USD")
REVIEW_AT = NOW + timedelta(minutes=30)
RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=1))  # fresh
ITEM_RE = re.compile(r'<li class="action action-(\w+)">\s*<a href="([^"]+)">(.*?)</li>', re.S)


@pytest.fixture
def scenario():
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, NOW - timedelta(days=1))
    store = Store(conn)
    yield Scenario(store, store.start_run(NOW - timedelta(hours=3)))
    conn.close()


def snapshot(scenario, *positions: Position, markets: dict, run: bool = True):
    return scenario.store.add_snapshot(
        taken_at=NOW - timedelta(hours=1) + timedelta(minutes=0 if run else 45),
        currency="GBP",
        cash=Decimal("100000"),
        equity=Decimal("100000"),
        positions=positions,
        markets=markets,
        run_id=scenario.run.id if run else None,
        fx_rates=(RATE,),
    )


def finish(scenario):
    scenario.store.finish_run(scenario.run.id, "succeeded", NOW)


def action_items(client) -> list[tuple[str, str, str]]:
    """(kind, href, text) of each Action needed item on Home, tags stripped."""
    page = client.get("/").text
    return [
        (kind, href, html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()))
        for kind, href, body in ITEM_RE.findall(page)
    ]


def items_for(client, symbol: str) -> list[tuple[str, str, str]]:
    return [i for i in action_items(client) if symbol in i[2]]


def exit_form_on_attention(client, href: str, symbol: str) -> str:
    """The Needs attention card the Home item links to, holding the exit form."""
    path, _, anchor = href.partition("#")
    assert path == "/attention" and anchor, href
    page = client.get(path).text
    card = re.search(rf'<article [^>]*id="{re.escape(anchor)}".*?</article>', page, re.S)
    assert card is not None, f"no card #{anchor} on Needs attention"
    form = re.search(r'<form method="post" action="/attention/exit".*?</form>', card[0], re.S)
    assert form is not None, "the card has no manual exit form"
    assert f'name="symbol" value="{symbol}"' in form[0]
    return form[0]


def exit_through_the_form(client, store, symbol: str):
    resp = post(client, "/attention/exit", {"symbol": symbol, "reason": "Sell."}, follow=False)
    assert resp.status_code == 303, resp.headers.get("location")
    pid = int(resp.headers["location"].split("/")[2].split("?")[0])
    return store.trace(pid).proposal


def test_a_sell_skipped_for_a_holding_market_mismatch_is_listed_with_its_exit_form(scenario):
    """(1) Held with no recorded market, reviewed in LSE: the proposer skips the exit
    (the store would refuse it). Home lists it once, with the reason, linking to its
    manual exit form, which exits it with the holding's own market (none) and currency."""
    store = scenario.store
    oldco = Position("OLDCO", 25, Decimal("4.00"), "GBP")
    snapshot(scenario, oldco, markets={"OLDCO": None})
    scenario.review("OLDCO", market="LSE")
    scenario.account = account(positions=(oldco,))
    summary = scenario.propose()
    assert [s.reason for s in summary.skipped] == [SkipReason.HOLDING_MARKET_MISMATCH]
    assert summary.proposals == ()
    finish(scenario)

    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        (item,) = items_for(client, "OLDCO")  # one item, not also "no recorded market"
        kind, href, text = item
        assert kind == "attention"
        assert "OLDCO" in text and "no exit was proposed" in text
        assert SKIP["holding_market_mismatch"] in text
        assert text.count("by hand") == 1  # said once, not after every sentence
        assert "held with no recorded market, but its review is in LSE" in text  # detail
        form = exit_form_on_attention(client, href, "OLDCO")
        assert "Propose manual exit of all 25" in form
        p = exit_through_the_form(client, store, "OLDCO")
        # Once an exit is waiting, the item says so and points at it.
        ((_, href, text),) = items_for(client, "OLDCO")
        assert href == f"/proposals/{p.id}"
        assert f"Exit proposal #{p.id} passed the risk gate and is waiting for your" in text
        assert "Exit it by hand" not in text
    assert p.source is ProposalSource.MANUAL
    assert (p.order.symbol, p.order.intent, p.order.qty) == ("OLDCO", "exit", 25)
    assert (p.market, p.order.currency) == (None, "GBP")  # the holding's, not the review's


def test_a_sell_skipped_because_the_proposers_account_read_lacked_it_is_listed(scenario):
    """(2) not_held: the proposer re-reads the account, and that read did not list the
    holding the run's snapshot has. It is still held, so it is listed with its form."""
    store = scenario.store
    xyz = position("XYZ", 40, "12.00")
    snapshot(scenario, xyz, markets={"XYZ": "LSE"})
    scenario.review("XYZ")
    scenario.account = account(positions=())  # the proposer's own read missed it
    summary = scenario.propose()
    assert [s.reason for s in summary.skipped] == [SkipReason.NOT_HELD]
    finish(scenario)

    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((kind, href, text),) = items_for(client, "XYZ")
        assert kind == "attention" and "no exit was proposed" in text
        assert SKIP["not_held"] in text
        assert "Propose manual exit of all 40" in exit_form_on_attention(client, href, "XYZ")
        p = exit_through_the_form(client, store, "XYZ")
    assert (p.market, p.order.currency, p.order.qty) == ("LSE", "GBP", 40)


def test_a_sell_skipped_for_a_reason_with_no_text_yet_is_still_listed(scenario):
    """Any skip of a sell verdict counts, also one recorded under a code this version
    has no sentence for: it is listed with the honest fallback and the recorded detail."""
    store = scenario.store
    xyz = position("XYZ", 40, "12.00")
    snapshot(scenario, xyz, markets={"XYZ": "LSE"})
    analysis = scenario.review("XYZ")
    store.add_proposer_run(
        scenario.run.id,
        as_of=scenario.as_of,
        config_hash="ab" * 32,
        config={},
        result={
            "proposals": [],
            "needs_attention": [],
            "skipped": [
                {
                    "symbol": "XYZ",
                    "market": "LSE",
                    "analysis_id": analysis.id,
                    "reason": "a_future_reason",
                    "detail": "a detail from the proposer",
                }
            ],
        },
        created_at=NOW,
    )
    finish(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((_, href, text),) = items_for(client, "XYZ")
        assert "Recorded as a_future_reason" in text and "a detail from the proposer" in text
        exit_form_on_attention(client, href, "XYZ")


def test_a_sell_that_was_proposed_is_not_listed(scenario):
    """(3) The review is in the holding's own market: the exit is proposed."""
    store = scenario.store
    snapshot(scenario, AAPL, markets={"AAPL.US": "US"})
    scenario.review("AAPL.US", currency="USD", market="US")
    scenario.account = account(positions=(AAPL,))
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAPL.US"] and summary.skipped == ()
    finish(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        items = action_items(client)
        page = client.get("/attention").text
    assert not [i for i in items if "AAPL.US" in i[2]]
    assert not [i for i in items if "no exit was proposed" in i[2]]
    assert 'value="AAPL.US"' not in page


def test_a_skipped_sell_of_a_holding_sold_since_is_not_listed(scenario):
    """(4) The sell was skipped, then the holding was sold: the latest snapshot does
    not hold it, so there is nothing to exit."""
    store = scenario.store
    oldco, other = position("OLDCO", 25), position("ZZZ", 5)
    snapshot(scenario, oldco, other, markets={"OLDCO": None, "ZZZ": "LSE"})
    scenario.review("OLDCO", market="LSE")
    scenario.account = account(positions=(oldco, other))
    summary = scenario.propose()
    assert [s.reason for s in summary.skipped] == [SkipReason.HOLDING_MARKET_MISMATCH]
    finish(scenario)
    snapshot(scenario, other, markets={"ZZZ": "LSE"}, run=False)  # OLDCO sold
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        items = action_items(client)
        page = client.get("/attention").text
    assert not [i for i in items if "OLDCO" in i[2]]
    assert 'value="OLDCO"' not in page


def test_a_held_review_skipped_before_the_analyst_offers_the_exit_form(scenario):
    """on_skip in build_subjects: a holding screened in another market is not reviewed,
    and the run notes it (holding_market_issues). Home lists it, and the page it links
    to has the manual exit form for it."""
    store = scenario.store
    snapshot(scenario, AAPL, markets={"AAPL.US": "US"})
    detail = (
        "AAPL.US was screened in LSE but is held in US, so it was not reviewed this run; "
        "it can still be exited by hand"
    )
    store.add_holding_market_issue(scenario.run.id, "AAPL.US", detail, NOW)
    scenario.account = account(positions=(AAPL,))
    scenario.propose()
    finish(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((kind, href, text),) = items_for(client, "AAPL.US")
        assert kind == "attention" and detail in text
        form = exit_form_on_attention(client, href, "AAPL.US")
        assert "Propose manual exit of all 10" in form
        p = exit_through_the_form(client, store, "AAPL.US")
    assert (p.market, p.order.currency) == ("US", "USD")


def next_run(scenario, *, status: str = "succeeded", propose: bool = True) -> Scenario:
    """A later run that does not review the holding: it fails early, or succeeds."""
    store = scenario.store
    later = Scenario(store, store.start_run(NOW + timedelta(minutes=5)), now=NOW)
    if propose:
        later.account = scenario.account
        later.propose()
    store.finish_run(later.run.id, status, NOW + timedelta(minutes=10))
    return later


def skip_a_mismatched_sell(scenario) -> None:
    oldco = Position("OLDCO", 25, Decimal("4.00"), "GBP")
    snapshot(scenario, oldco, markets={"OLDCO": None})
    scenario.review("OLDCO", market="LSE")
    scenario.account = account(positions=(oldco,))
    assert [s.reason for s in scenario.propose().skipped] == [SkipReason.HOLDING_MARKET_MISMATCH]
    finish(scenario)


@pytest.mark.parametrize(
    ("status", "propose"), [("failed", False), ("succeeded", True)], ids=["fails", "succeeds"]
)
def test_a_skipped_sell_stays_listed_after_a_later_run_that_did_not_review_it(
    scenario, status, propose
):
    """Run N skips the sell; run N+1 fails, or succeeds without reviewing the holding.
    The sell is still the holding's latest AI verdict, so it stays listed with its
    reason and form."""
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    later = next_run(scenario, status=status, propose=propose)
    assert later.run.id > scenario.run.id
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((_, href, text),) = items_for(client, "OLDCO")
        assert "no exit was proposed" in text and SKIP["holding_market_mismatch"] in text
        exit_form_on_attention(client, href, "OLDCO")


def test_a_newer_review_that_is_not_a_sell_supersedes_the_skipped_one(scenario):
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    later = Scenario(store, store.start_run(NOW + timedelta(minutes=5)), now=NOW)
    later.review("OLDCO", verdict="hold", market="LSE")
    later.account = scenario.account
    later.propose()
    store.finish_run(later.run.id, "succeeded", NOW + timedelta(minutes=10))
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        assert not [i for i in action_items(client) if "no exit was proposed" in i[2]]


def test_an_ai_exit_the_risk_gate_blocked_is_listed_with_the_gates_reason(scenario):
    """The exit was proposed and recorded, but the gate blocked it (a pence-quoted line:
    CURRENCY_UNSUPPORTED). It is listed with the gate's reason in plain English, and
    points at the blocked exit waiting for a decision."""
    store = scenario.store
    pence = Position("PNCE", 300, Decimal("150"), "GBX")
    snapshot(scenario, pence, markets={"PNCE": "LSE"})
    scenario.review("PNCE", currency="GBX", market="LSE")
    scenario.account = account(positions=(pence,))
    summary = scenario.propose()
    (proposed,) = summary.proposals
    assert not proposed.passed and summary.skipped == ()
    finish(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((kind, href, text),) = items_for(client, "PNCE")
    assert kind == "attention"
    assert "The risk gate blocked its exit." in text and RISK["CURRENCY_UNSUPPORTED"] in text
    assert href == f"/proposals/{proposed.proposal_id}"


def test_the_link_and_the_card_share_one_safe_anchor():
    from finaethrex.api.queries import exit_anchor

    assert exit_anchor("AAPL.US") == "exit-AAPL_00002eUS"
    assert exit_anchor("A-B") != exit_anchor("A.B")
    assert all(c.isalnum() or c in "-_" for c in exit_anchor('X"<y> &.L'))
    assert exit_anchor("A\u00e9") != exit_anchor("A_e9")  # fixed-width escapes
    assert exit_anchor("A.2") != exit_anchor("A_2e2")


def test_a_sell_from_a_run_that_failed_before_its_proposer_is_listed(scenario):
    """Run N+1 reviews the holding again, says sell, then fails before the proposer:
    its sell is the latest verdict, listed with what happened to it."""
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    later = Scenario(store, store.start_run(NOW + timedelta(minutes=5)), now=NOW)
    later.review("OLDCO", market="LSE")
    store.finish_run(later.run.id, "failed", NOW + timedelta(minutes=10))
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((_, href, text),) = items_for(client, "OLDCO")
        assert f"Run #{later.run.id} ended before the proposer built its exit." in text
        exit_form_on_attention(client, href, "OLDCO")


def propose_a_passed_sell(scenario):
    """AAPL.US held and reviewed in US: the exit is proposed and passes the gate."""
    snapshot(scenario, AAPL, markets={"AAPL.US": "US"})
    scenario.review("AAPL.US", currency="USD", market="US")
    scenario.account = account(positions=(AAPL,))
    (proposed,) = scenario.propose().proposals
    assert proposed.passed
    finish(scenario)
    return scenario.store.trace(proposed.proposal_id)


def approve_and_send(store, t, *, at=REVIEW_AT):
    verdict = t.risk_verdicts[-1]
    approval = store.add_approval(verdict.id, "approve", at + timedelta(minutes=1))
    return store.add_order(
        approval.id,
        verdict.id,
        client_order_id=f"test-{t.proposal.id}",
        broker="paper",
        mode="paper",
        payload={"symbol": t.proposal.order.symbol, "side": "sell", "qty": t.proposal.order.qty},
        sent_at=at + timedelta(minutes=2),
    )


def listed_with_the_form(store, symbol: str, *words: str) -> None:
    with make_client(store, FixedClock(REVIEW_AT + timedelta(hours=1))) as client:
        login(client)
        ((_, href, text),) = items_for(client, symbol)
        for w in words:
            assert w in text, text
        exit_form_on_attention(client, href, symbol)


def test_a_passed_ai_exit_that_expired_lists_the_sell_again(scenario):
    t = propose_a_passed_sell(scenario)
    next_run(scenario)  # a newer run succeeds without reviewing AAPL.US
    listed_with_the_form(
        scenario.store, "AAPL.US", f"proposal #{t.proposal.id}", "can no longer be approved"
    )


def test_a_passed_ai_exit_the_owner_rejected_lists_the_sell_again(scenario):
    t = propose_a_passed_sell(scenario)
    scenario.store.add_approval(t.risk_verdicts[-1].id, "reject", REVIEW_AT, note="not now")
    listed_with_the_form(scenario.store, "AAPL.US", "was rejected by you")


@pytest.mark.parametrize("status", ["rejected", "cancelled"])
def test_a_passed_ai_exit_whose_order_the_broker_ended_lists_the_sell_again(scenario, status):
    store = scenario.store
    t = propose_a_passed_sell(scenario)
    order = approve_and_send(store, t)
    store.add_order_event(order.id, status, REVIEW_AT + timedelta(minutes=3))
    word = "rejected by the broker" if status == "rejected" else "cancelled at the broker"
    listed_with_the_form(store, "AAPL.US", word)


def test_a_passed_ai_exit_that_was_sent_is_not_listed(scenario):
    store = scenario.store
    approve_and_send(store, propose_a_passed_sell(scenario))
    with make_client(store, FixedClock(REVIEW_AT + timedelta(hours=1))) as client:
        login(client)
        assert not items_for(client, "AAPL.US")


def test_a_manual_exit_sent_and_not_filled_replaces_the_form(scenario):
    """The sell was skipped; the owner exited by hand, approved it, and it was sent.
    Until it fills, Home says so and points at it, and no form is offered: a second
    exit would sell the holding twice."""
    store = scenario.store
    skip_a_mismatched_sell(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        manual = exit_through_the_form(client, store, "OLDCO")
    approve_and_send(store, store.trace(manual.id))
    with make_client(store, FixedClock(REVIEW_AT + timedelta(hours=1))) as client:
        login(client)
        ((_, href, text),) = items_for(client, "OLDCO")
        page = client.get("/attention").text
    assert href == f"/proposals/{manual.id}"
    assert "exit sent, awaiting its fill" in text and "Exit it by hand" not in text
    card = re.search(rf'<article [^>]*id="{exit_anchor_of("OLDCO")}".*?</article>', page, re.S)
    assert card is not None and "/attention/exit" not in card[0]
    assert "was sent to the broker and is awaiting its fill" in card[0]


def test_a_blocked_ai_exit_is_badged_and_worded_as_blocked(scenario):
    store = scenario.store
    pence = Position("PNCE", 300, Decimal("150"), "GBX")
    snapshot(scenario, pence, markets={"PNCE": "LSE"})
    scenario.review("PNCE", currency="GBX", market="LSE")
    scenario.account = account(positions=(pence,))
    scenario.propose()
    finish(scenario)
    with make_client(store, FixedClock(REVIEW_AT)) as client:
        login(client)
        ((_, _, text),) = items_for(client, "PNCE")
        page = client.get("/attention").text
    assert "exit blocked by the risk gate" in text and "Re-check or reject" in text
    assert text.count("blocked its exit") == 1
    assert "exit blocked" in page


def exit_anchor_of(symbol: str) -> str:
    from finaethrex.api.queries import exit_anchor

    return exit_anchor(symbol)
