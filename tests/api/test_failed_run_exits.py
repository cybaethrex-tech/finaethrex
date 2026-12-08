"""A held position can always be exited by hand while a run is open or after it failed,
even when that run holds an AI exit for it that cannot be approved now."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from finaethrex.risk import Order, evaluate
from finaethrex.store import ApprovalDecision
from tests.api.helpers import LIMITS, NOW, post, proposal_id
from tests.markets.helpers import markets_for


def held_qty(store, symbol: str) -> int:
    return next(p.qty for p in store.latest_snapshot().positions if p.symbol == symbol)


def stuck_ai_exit(store, symbol: str, *, fail: bool = True) -> int:
    """A run that proposed an AI exit of ``symbol`` and then failed at ``finish``, or
    (``fail=False``) is still open."""
    run = store.start_run(NOW - timedelta(minutes=10))
    c = store.add_candidate(
        run.id, symbol, "GBP", {"combined": 0.5}, NOW - timedelta(minutes=9), market="LSE"
    )
    a = store.add_analysis(
        c.id,
        model="claude-opus-5-5",
        prompt="{}",
        response="{}",
        verdict="sell",
        confidence=Decimal("0.8"),
        thesis="Time to leave.",
        invalidation="It recovers.",
        created_at=NOW - timedelta(minutes=8),
        mode="review",
        kind="outcome",
        prompt_hash="ab" * 32,
        outcome="agreed",
        key_risks=["Market"],
        evidence_ids=["n1"],
    )
    order = Order(
        symbol=symbol,
        side="sell",
        intent="exit",
        qty=held_qty(store, symbol),
        instrument="equity",
        currency="GBP",
    )
    p = store.add_proposal(a.id, order, NOW - timedelta(minutes=7))
    from finaethrex.account import SnapshotAccountProvider
    from tests.api.helpers import ZONE

    account = SnapshotAccountProvider(store, ZONE).account_state(NOW)
    (verdict,) = evaluate([order], account, LIMITS, now=NOW - timedelta(minutes=6))
    store.add_risk_verdict(p.id, verdict)
    if fail:
        store.fail_run(run.id, step="finish", error="boom", at=NOW - timedelta(minutes=5))
    return p.id


def test_a_stuck_ai_exit_does_not_stop_a_manual_exit(client, store):
    stuck = stuck_ai_exit(store, "HLDB")
    blocked = post(client, f"/proposals/{stuck}/approve")
    assert "did not succeed" in blocked.text

    form = post(client, "/attention/exit", {"symbol": "HLDB", "reason": "Out."}, follow=False)
    assert form.status_code == 303
    pid = proposal_id(store, "HLDB")
    assert pid != stuck
    response = post(client, f"/proposals/{pid}/approve")
    assert "Approved." in response.text
    assert store.trace(pid).approval.decision is ApprovalDecision.APPROVE


def test_needs_attention_offers_every_held_position_after_a_failed_run(client, store):
    stuck_ai_exit(store, "HLDB")
    page = client.get("/attention").text
    # HLDA still has an approvable exit from the earlier, successful run.
    assert f'href="/proposals/{proposal_id(store, "HLDA")}">proposal #' in page
    for symbol in ("HLDB", "HLDC", "HLDD"):
        assert f'name="symbol" value="{symbol}"' in page, symbol
    assert "did not succeed" in page


def test_needs_attention_does_not_list_every_position_after_a_successful_run(client, store):
    page = client.get("/attention").text
    assert 'name="symbol" value="HLDD"' not in page


def manual_exit(client, store, symbol: str) -> int:
    form = post(client, "/attention/exit", {"symbol": symbol, "reason": "Out."}, follow=False)
    assert form.status_code == 303
    assert "exit_pending" not in form.headers["location"]
    return proposal_id(store, symbol)


def test_a_manual_exit_is_allowed_while_a_run_with_an_ai_exit_is_open(client, store):
    stuck = stuck_ai_exit(store, "HLDB", fail=False)
    assert "still running" in post(client, f"/proposals/{stuck}/approve").text
    pid = manual_exit(client, store, "HLDB")
    assert pid != stuck
    assert "Approved." in post(client, f"/proposals/{pid}/approve").text


def test_an_approvable_exit_still_blocks_a_second_manual_exit(client, store):
    """HLDA's AI exit comes from a run that succeeded, so it is approvable right now."""
    response = post(client, "/attention/exit", {"symbol": "HLDA", "reason": "Out."}, follow=False)
    assert "exit_pending" in response.headers["location"]


def test_two_exits_after_the_open_run_succeeds_and_only_one_can_be_sent(client, store):
    ai = stuck_ai_exit(store, "HLDB", fail=False)
    manual = manual_exit(client, store, "HLDB")
    run_id = store.trace(ai).proposal.run_id
    store.finish_run(run_id, "succeeded", NOW - timedelta(minutes=1))

    for this, other in ((ai, manual), (manual, ai)):
        card = client.get(f"/proposals/{this}").text
        assert "Only one can be sent" in card, this
        assert f'href="/proposals/{other}"' in card, this

    assert "Approved." in post(client, f"/proposals/{ai}/approve").text
    second = post(client, f"/proposals/{manual}/approve")
    assert "still blocks this exit" in second.text
    assert store.trace(manual).approval is None
    reasons = store.trace(manual).risk_verdicts[-1].reasons
    assert [r.code.value for r in reasons] == ["ALREADY_EXITING"]
    assert "is an entry" not in second.text


def test_needs_attention_says_still_running_while_the_run_is_open(client, store):
    stuck_ai_exit(store, "HLDB", fail=False)
    page = client.get("/attention").text
    assert "is still running, so nothing from it can be approved yet" in page
    assert "did not succeed, so nothing" not in page
    assert 'name="symbol" value="HLDD"' in page  # a manual exit is still offered


def test_an_exit_that_cannot_be_approved_gets_no_only_one_note(client, store):
    stuck = stuck_ai_exit(store, "HLDB")  # failed run
    manual = manual_exit(client, store, "HLDB")
    for pid in (stuck, manual):
        assert "Only one can be sent" not in client.get(f"/proposals/{pid}").text, pid


def test_a_proposal_from_a_run_still_running_says_so_not_that_it_failed(client, store):
    """An open run may yet succeed: rejecting now would throw away an approvable order."""
    pid = stuck_ai_exit(store, "HLDB", fail=False)
    card = client.get(f"/proposals/{pid}").text
    assert "did not succeed" not in card
    assert "still running" in card
    refused = post(client, f"/proposals/{pid}/approve")
    assert "still running" in refused.text and "did not succeed" not in refused.text
    assert store.trace(pid).approval is None


def test_a_proposal_from_a_failed_run_still_says_it_did_not_succeed(client, store):
    pid = stuck_ai_exit(store, "HLDB")
    assert "did not succeed" in client.get(f"/proposals/{pid}").text
    assert "did not succeed" in post(client, f"/proposals/{pid}/approve").text


def test_stale_flags_come_from_the_newest_runs_snapshot_when_it_failed(client, store):
    """Run 2 snapshots the account with HLDD's price newly stale, then fails. Needs
    attention flags HLDD from that snapshot, not from run 1's older one."""
    from dataclasses import replace
    from datetime import date

    from finaethrex.risk import Position

    latest = store.latest_snapshot()
    run = store.start_run(NOW - timedelta(minutes=10))
    positions = tuple(
        replace(p, stale=True, price_date=date(2026, 11, 13), price_age=9)
        if p.symbol == "HLDD"
        else p
        for p in latest.positions
    )
    assert all(isinstance(p, Position) for p in positions)
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=9),
        currency=latest.currency,
        cash=latest.cash,
        equity=latest.equity,
        positions=positions,
        markets=markets_for(positions),
        run_id=run.id,
    )
    store.fail_run(run.id, step="proposer", error="boom", at=NOW - timedelta(minutes=5))

    page = client.get("/attention").text
    assert "stale price" in page
    assert "is 9 trading days old" in page  # the reason built from run 2's snapshot


def test_stale_flags_come_from_the_most_recent_snapshot_whichever_run_wrote_it(client, store):
    """Run 2 snapshots HLDD as stale and fails; run 3 is open and has taken no snapshot.
    The flags come from run 2's snapshot, the most recent one, and the page says so."""
    from dataclasses import replace
    from datetime import date

    latest = store.latest_snapshot()
    run2 = store.start_run(NOW - timedelta(minutes=20))
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=19),
        currency=latest.currency,
        cash=latest.cash,
        equity=latest.equity,
        positions=tuple(
            replace(p, stale=True, price_date=date(2026, 11, 13), price_age=9)
            if p.symbol == "HLDD"
            else p
            for p in latest.positions
        ),
        markets=latest.markets,
        run_id=run2.id,
    )
    store.fail_run(run2.id, step="proposer", error="boom", at=NOW - timedelta(minutes=15))
    store.start_run(NOW - timedelta(minutes=5))  # run 3: open, no snapshot yet

    page = client.get("/attention").text
    assert "is 9 trading days old" in page
    assert f"Flagged in run #{run2.id}&#39;s snapshot" in page
