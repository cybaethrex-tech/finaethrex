"""Approve, reject and manual exits, end to end through the store's trace()."""

from datetime import timedelta
from decimal import Decimal

from finaethrex.risk import Code, Decision, Position
from finaethrex.store import ApprovalDecision, ProposalSource
from tests.api.helpers import NOW, add_entry, add_snapshot, post, proposal_id


def orders_count(store):
    return store.conn.execute("SELECT count(*) FROM orders").fetchone()[0]


def test_approve_on_a_pass_reruns_the_gate_and_records_the_approval(client, store):
    pid = proposal_id(store, "ACME")
    response = post(client, f"/proposals/{pid}/approve", {"note": "Looks right."})
    assert response.status_code == 200
    assert "Approved. The fresh risk check passed" in response.text
    t = store.trace(pid)
    assert [v.decision for v in t.risk_verdicts] == [Decision.PASS, Decision.PASS]
    fresh = t.risk_verdicts[-1]
    assert fresh.created_at == NOW  # the injected clock, not the run's time
    assert t.approval.decision is ApprovalDecision.APPROVE
    assert t.approval.risk_verdict_id == fresh.id  # approves the fresh verdict
    assert t.approval.note == "Looks right."
    assert t.approval.created_at == NOW
    assert orders_count(store) == 0  # approving never sends


def test_approve_is_refused_when_the_fresh_verdict_is_a_block(client, store):
    pid = proposal_id(store, "ACME")
    # The account has changed since the run: almost no cash left.
    snap = store.latest_snapshot()
    add_snapshot(store, "1000", snap.positions, NOW - timedelta(minutes=1))
    response = post(client, f"/proposals/{pid}/approve")
    assert "Not approved. The risk gate re-checked this order" in response.text
    t = store.trace(pid)
    assert t.approval is None
    assert [v.decision for v in t.risk_verdicts] == [Decision.PASS, Decision.BLOCK]
    assert Code.CASH_BUFFER in [r.code for r in t.risk_verdicts[-1].reasons]
    for r in t.risk_verdicts[-1].reasons:
        assert f"<code>{r.code.value}</code>" in response.text
    # Once blocked, it can no longer be approved, but it can be rejected.
    again = post(client, f"/proposals/{pid}/approve")
    assert "A blocked entry can be rejected but never approved" in again.text
    assert len(store.trace(pid).risk_verdicts) == 2
    post(client, f"/proposals/{pid}/reject")
    assert store.trace(pid).approval.decision is ApprovalDecision.REJECT


def test_approve_is_refused_on_a_blocked_proposal(client, store):
    pid = proposal_id(store, "BOLT")
    before = store.conn.total_changes
    response = post(client, f"/proposals/{pid}/approve")
    assert "A blocked entry can be rejected but never approved" in response.text
    assert store.trace(pid).approval is None
    assert store.conn.total_changes == before  # no fresh verdict, nothing at all


def test_a_blocked_proposal_can_be_rejected(client, store):
    pid = proposal_id(store, "BOLT")
    response = post(client, f"/proposals/{pid}/reject", {"note": "Agreed, too risky."})
    assert "Rejected. Your decision is recorded." in response.text
    t = store.trace(pid)
    assert t.approval.decision is ApprovalDecision.REJECT
    assert t.approval.risk_verdict_id == t.risk_verdicts[-1].id
    assert len(t.risk_verdicts) == 1  # rejecting does not re-run the gate


def test_reject(client, store):
    pid = proposal_id(store, "ACME")
    post(client, f"/proposals/{pid}/reject", {"note": "  Not this week.  "})
    t = store.trace(pid)
    assert t.approval.decision is ApprovalDecision.REJECT
    assert t.approval.note == "Not this week."
    assert len(t.risk_verdicts) == 1


def test_a_second_decision_is_refused_with_a_clear_message(client, store):
    pid = proposal_id(store, "ACME")
    post(client, f"/proposals/{pid}/approve")
    approval = store.trace(pid).approval
    before = store.conn.total_changes
    for action in ("approve", "reject"):
        response = post(client, f"/proposals/{pid}/{action}")
        assert "already has a decision" in response.text
    assert store.conn.total_changes == before
    assert store.trace(pid).approval == approval


def test_approved_but_unsent_entries_count_before_a_new_approval(client, store):
    # Equity 100000 with 35000 cash: one entry of ~10000 leaves 25000 (over the 20%
    # buffer), two leave ~15000 (under it).
    add_snapshot(
        store,
        "35000",
        (Position("BIGP", 6500, Decimal("10.00"), "GBP"),),
        NOW - timedelta(minutes=1),
    )
    post(client, f"/proposals/{proposal_id(store, 'ACME')}/approve")
    assert store.trace(proposal_id(store, "ACME")).approval is not None
    # A newer run, after ACME's approval: ACME stays approved and unsent, and counts.
    second = add_entry(store, "NEWB", NOW)
    post(client, f"/proposals/{second}/approve")
    t = store.trace(second)
    assert t.approval is None
    assert [r.code for r in t.risk_verdicts[-1].reasons] == [Code.CASH_BUFFER]


def test_a_rejected_entry_does_not_count(client, store):
    second = add_entry(store, "NEWB", NOW)
    add_snapshot(
        store,
        "35000",
        (Position("BIGP", 6500, Decimal("10.00"), "GBP"),),
        NOW - timedelta(minutes=1),
    )
    post(client, f"/proposals/{proposal_id(store, 'ACME')}/reject")
    post(client, f"/proposals/{second}/approve")
    assert store.trace(second).approval.decision is ApprovalDecision.APPROVE


def test_approve_without_an_account_snapshot_records_nothing(client, store, monkeypatch):
    monkeypatch.setattr(store, "latest_snapshot", lambda: None)
    pid = proposal_id(store, "ACME")
    before = store.conn.total_changes
    response = post(client, f"/proposals/{pid}/approve")
    assert "No account state is available" in response.text
    assert store.conn.total_changes == before


def test_a_note_with_control_characters_is_refused(client, store):
    pid = proposal_id(store, "ACME")
    response = post(client, f"/proposals/{pid}/approve", {"note": "ok\x00"})
    assert "The note or reason was refused" in response.text
    assert store.trace(pid).approval is None


def test_manual_exit_end_to_end(client, store):
    form = post(
        client,
        "/attention/exit",
        {"symbol": "HLDB", "reason": "Review failed twice.", "qty": "999999"},
        follow=False,
    )
    assert form.status_code == 303
    pid = int(form.headers["location"].split("/")[2].split("?")[0])
    page = client.get(form.headers["location"]).text
    assert "Manual exit proposed and checked by the risk gate" in page

    t = store.trace(pid)
    p = t.proposal
    assert p.source is ProposalSource.MANUAL
    assert p.reason == "Review failed twice."
    assert p.run_id is None and t.analysis is None and t.candidate is None
    # Quantity and currency come from the account snapshot, never from the form.
    assert (p.order.symbol, p.order.side, p.order.intent, p.order.qty) == (
        "HLDB",
        "sell",
        "exit",
        100,
    )
    assert [v.decision for v in t.risk_verdicts] == [Decision.PASS]
    assert t.approval is None

    post(client, f"/proposals/{pid}/approve")
    t = store.trace(pid)
    assert [v.decision for v in t.risk_verdicts] == [Decision.PASS, Decision.PASS]
    assert t.approval.decision is ApprovalDecision.APPROVE
    assert t.approval.risk_verdict_id == t.risk_verdicts[-1].id
    assert t.order is None
    trace_page = client.get(f"/proposals/{pid}/trace").text
    assert "None: a manual exit has no candidate." in trace_page
    assert "Review failed twice." in trace_page


def test_a_manual_exit_needs_a_reason(client, store):
    before = store.conn.total_changes
    for reason in ("", "   "):
        response = post(client, "/attention/exit", {"symbol": "HLDB", "reason": reason})
        assert "A manual exit needs a reason." in response.text
    assert store.conn.total_changes == before


def test_a_manual_exit_needs_a_held_symbol(client, store):
    before = store.conn.total_changes
    for symbol in ("ACME", "<x>", ""):
        response = post(client, "/attention/exit", {"symbol": symbol, "reason": "Out."})
        assert "not held" in response.text
    assert store.conn.total_changes == before


def test_a_second_manual_exit_waits_for_the_first(client, store):
    first = post(client, "/attention/exit", {"symbol": "HLDC", "reason": "Out."}, follow=False)
    pid = int(first.headers["location"].split("/")[2].split("?")[0])
    second = post(client, "/attention/exit", {"symbol": "HLDC", "reason": "Again."})
    assert "An exit for this symbol is already on its way" in second.text
    assert proposal_id(store, "HLDC") == pid
    assert "is waiting for your decision" in client.get("/attention").text
    post(client, f"/proposals/{pid}/reject")
    third = post(client, "/attention/exit", {"symbol": "HLDC", "reason": "Now."}, follow=False)
    assert third.status_code == 303 and proposal_id(store, "HLDC") != pid


def test_the_run_exit_blocks_a_manual_exit_of_the_same_symbol(client, store):
    response = post(client, "/attention/exit", {"symbol": "HLDA", "reason": "Out."}, follow=False)
    assert response.headers["location"].startswith(f"/proposals/{proposal_id(store, 'HLDA')}?")


# blocked exits can be checked again ----------------------------------------------------


def invalid_snapshot(store, at):
    """A duplicate position: the gate cannot trust what is held, so it refuses the whole
    account (INVALID_ACCOUNT), exits included. (Negative cash would block entries only.)"""
    positions = store.latest_snapshot().positions
    return add_snapshot(store, "87100", (*positions, positions[0]), at)


def valid_snapshot(store, at):
    unique = {p.symbol: p for p in store.latest_snapshot().positions}  # drop the duplicate
    return add_snapshot(store, "87100", tuple(unique.values()), at)


def test_an_exit_blocked_by_an_invalid_snapshot_is_approvable_once_it_is_valid(
    client, store, clock
):
    invalid_snapshot(store, NOW - timedelta(minutes=2))
    made = post(client, "/attention/exit", {"symbol": "HLDB", "reason": "Out."}, follow=False)
    pid = int(made.headers["location"].split("/")[2].split("?")[0])
    t = store.trace(pid)
    assert [v.decision for v in t.risk_verdicts] == [Decision.BLOCK]
    assert [r.code for r in t.risk_verdicts[0].reasons] == [Code.INVALID_ACCOUNT]

    card = client.get(f"/proposals/{pid}").text
    assert f'formaction="/proposals/{pid}/approve" class="btn btn-recheck"' in card
    assert "<span>Check again and approve</span></button>" in card
    assert "A blocked exit can be re-checked" in card
    assert "If the check passes, the exit is approved." in card

    # Still invalid: checked again, still blocked, nothing approved; it stays re-checkable.
    clock.set(NOW + timedelta(minutes=1))
    still = post(client, f"/proposals/{pid}/approve")
    assert "the risk gate still blocks this exit" in still.text
    assert "<span>Check again and approve</span></button>" in still.text
    t = store.trace(pid)
    assert t.approval is None
    assert [v.decision for v in t.risk_verdicts] == [Decision.BLOCK, Decision.BLOCK]

    # The snapshot is valid again: the same action now approves on a fresh PASS.
    valid_snapshot(store, NOW + timedelta(minutes=2))
    clock.set(NOW + timedelta(minutes=3))
    done = post(client, f"/proposals/{pid}/approve")
    assert "Approved. The fresh risk check passed" in done.text
    t = store.trace(pid)
    assert [v.decision for v in t.risk_verdicts] == [Decision.BLOCK, Decision.BLOCK, Decision.PASS]
    assert t.approval.decision is ApprovalDecision.APPROVE
    assert t.approval.risk_verdict_id == t.risk_verdicts[-1].id
    assert t.order is None  # approving never sends


def test_a_run_exit_blocked_on_approve_can_be_checked_again(client, store, clock):
    pid = proposal_id(store, "HLDA")  # the analyst's exit, PASS in the run
    invalid_snapshot(store, NOW - timedelta(minutes=1))
    post(client, f"/proposals/{pid}/approve")
    assert store.trace(pid).approval is None
    valid_snapshot(store, NOW + timedelta(minutes=1))
    clock.set(NOW + timedelta(minutes=2))
    post(client, f"/proposals/{pid}/approve")
    assert store.trace(pid).approval.decision is ApprovalDecision.APPROVE


def test_a_blocked_entry_still_cannot_be_approved_when_the_account_is_valid(client, store, clock):
    pid = proposal_id(store, "ACME")
    invalid_snapshot(store, NOW - timedelta(minutes=1))
    post(client, f"/proposals/{pid}/approve")  # fresh BLOCK on the invalid account
    assert [v.decision for v in store.trace(pid).risk_verdicts] == [Decision.PASS, Decision.BLOCK]

    valid_snapshot(store, NOW + timedelta(minutes=1))
    clock.set(NOW + timedelta(minutes=2))
    before = store.conn.total_changes
    refused = post(client, f"/proposals/{pid}/approve")
    assert "A blocked entry can be rejected but never approved" in refused.text
    assert store.conn.total_changes == before  # not even re-checked
    assert store.trace(pid).approval is None
    card = client.get(f"/proposals/{pid}").text
    assert "Check again and approve" not in card
    assert "If the check passes, the exit is approved." not in card
    assert f'formaction="/proposals/{pid}/approve"' not in card


def test_a_passing_exit_keeps_the_plain_approve_button(client, store):
    pid = proposal_id(store, "HLDA")  # an exit with a PASS verdict
    card = client.get(f"/proposals/{pid}").text
    assert "<span>Approve</span></button>" in card
    assert "Check again and approve" not in card
    assert "records your decision only on a PASS" in card


def test_a_manual_exit_is_approvable_while_a_failed_run_and_an_open_run_exist(client, store):
    """An AI sell stuck in a failed run must never stop the user exiting by hand."""
    failed = store.start_run(NOW - timedelta(minutes=10))
    store.fail_run(failed.id, step="proposer", error="boom", at=NOW - timedelta(minutes=9))
    store.start_run(NOW - timedelta(minutes=8))  # and another still open
    form = post(client, "/attention/exit", {"symbol": "HLDB", "reason": "Out."}, follow=False)
    pid = int(form.headers["location"].split("/")[2].split("?")[0])
    response = post(client, f"/proposals/{pid}/approve")
    assert "Approved." in response.text
    assert store.trace(pid).approval.decision is ApprovalDecision.APPROVE
