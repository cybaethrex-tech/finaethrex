"""trace(proposal_id): candidate -> analysis -> proposal -> verdicts -> approval -> order
-> events -> fills, checked against the saved fixture."""

from datetime import UTC
from decimal import Decimal

import pytest

from finaethrex.risk import Decision, order_hash
from finaethrex.store import StoreError, trace
from tests.store.helpers import CHAIN, at, build_full, build_proposal, fixture_order, gate


def test_full_chain_matches_the_fixture(store, conn):
    chain = build_full(store)
    t = trace(conn, chain.proposal.id)

    assert t.candidate.symbol == CHAIN["candidate"]["symbol"]
    assert t.candidate.scores == CHAIN["candidate"]["scores"]
    assert t.candidate.run_id == chain.run.id

    a = CHAIN["analysis"]
    assert t.analysis.candidate_id == t.candidate.id
    assert (t.analysis.model, t.analysis.prompt, t.analysis.response) == (
        a["model"],
        a["prompt"],
        a["response"],
    )
    assert t.analysis.verdict == "buy"
    assert t.analysis.confidence == Decimal("0.72")
    assert t.analysis.thesis == a["thesis"]
    assert t.analysis.invalidation == a["invalidation"]

    assert t.proposal.analysis_id == t.analysis.id
    assert t.proposal.order == fixture_order()
    assert str(t.proposal.order.entry_price) == "100.00"
    assert order_hash(t.proposal.order) == t.proposal.order_hash

    shown, fresh = t.risk_verdicts
    assert shown.decision is fresh.decision is Decision.PASS
    assert shown.reasons == fresh.reasons == ()
    assert shown.order_hash == fresh.order_hash == t.proposal.order_hash
    assert (shown.created_at, fresh.created_at) == (at(190), at(410))

    assert t.approval.decision == "approve"
    assert t.approval.risk_verdict_id == shown.id
    assert t.approval.note == "ok"

    assert t.order.approval_id == t.approval.id
    assert t.order.send_verdict_id == fresh.id
    assert t.order.client_order_id == CHAIN["client_order_id"]
    assert t.order.payload["limit_price"] == Decimal("100.00")
    assert str(t.order.payload["limit_price"]) == "100.00"

    assert [e.status for e in t.order_events] == [e["status"] for e in CHAIN["events"]]
    assert t.order_events[0].detail == {"broker_order_id": "PB-1001"}

    expected = CHAIN["fills"]
    assert [f.broker_fill_id for f in t.fills] == [f["broker_fill_id"] for f in expected]
    assert [str(f.price) for f in t.fills] == [f["price"] for f in expected]
    assert [str(f.fee) for f in t.fills] == [f["fee"] for f in expected]
    assert sum(f.qty for f in t.fills) == CHAIN["order"]["qty"]


def test_all_timestamps_come_back_as_aware_utc(store, conn):
    t = trace(conn, build_full(store).proposal.id)
    stamps = [
        t.candidate.created_at,
        t.analysis.created_at,
        t.proposal.created_at,
        *(v.created_at for v in t.risk_verdicts),
        t.approval.created_at,
        t.order.sent_at,
        *(e.occurred_at for e in t.order_events),
        *(f.filled_at for f in t.fills),
    ]
    assert all(s.tzinfo is UTC for s in stamps)
    assert stamps[:5] == sorted(stamps[:5])


def test_blocked_proposal_stops_at_the_verdict(store, conn):
    chain = build_proposal(store)
    store.add_risk_verdict(chain.proposal.id, gate(chain.proposal.order, at(190), passing=False))
    t = trace(conn, chain.proposal.id)
    (verdict,) = t.risk_verdicts
    assert verdict.decision is Decision.BLOCK
    assert verdict.reasons  # every reason is kept, with its code
    assert all(r.detail for r in verdict.reasons)
    assert (t.approval, t.order, t.order_events, t.fills) == (None, None, (), ())


def test_rejected_proposal_stops_at_the_approval(store, conn):
    chain = build_proposal(store)
    verdict = store.add_risk_verdict(chain.proposal.id, gate(chain.proposal.order, at(190)))
    store.add_approval(verdict.id, "reject", at(250), note="too close to earnings")
    t = trace(conn, chain.proposal.id)
    assert t.approval.decision == "reject"
    assert t.approval.note == "too close to earnings"
    assert (t.order, t.order_events, t.fills) == (None, (), ())


def test_proposal_without_verdict(store, conn):
    chain = build_proposal(store)
    t = trace(conn, chain.proposal.id)
    assert t.risk_verdicts == ()
    assert t.approval is None


def test_trace_only_includes_its_own_proposal(store, conn):
    first = build_proposal(store)
    second = build_proposal(store, "QQQ", run=first.run)
    build_full(store, chain=first)
    t = trace(conn, second.proposal.id)
    assert t.candidate.symbol == "QQQ"
    assert (t.risk_verdicts, t.order, t.fills) == ((), None, ())


def test_unknown_proposal(conn):
    with pytest.raises(StoreError, match="no proposal with id 42"):
        trace(conn, 42)


def test_store_trace_is_the_same(store, conn):
    chain = build_full(store)
    assert store.trace(chain.proposal.id) == trace(conn, chain.proposal.id)


def test_trace_leaves_no_open_transaction(store, conn):
    store.trace(build_full(store).proposal.id)
    assert not conn.in_transaction
