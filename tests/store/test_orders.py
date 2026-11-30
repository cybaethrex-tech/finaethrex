"""An order needs an approved PASS, a fresh PASS at send time, and at most one per approval."""

import sqlite3
from dataclasses import replace
from decimal import Decimal

import pytest

from finaethrex.store import Store, StoreError
from tests.store.helpers import at, build_approved, build_proposal, gate, send

SEND_VERDICT_ERROR = "send verdict must be a PASS for this proposal with a matching order_hash"


def raw_order(conn, chain, **changes):
    """Insert straight into orders, bypassing Store, to exercise the triggers alone."""
    values = {
        "proposal_id": chain.proposal.id,
        "approval_id": chain.approval.id,
        "send_verdict_id": chain.send_verdict.id,
        "client_order_id": "raw-1",
        "broker": "paper",
        "mode": "paper",
        "payload_json": "{}",
        "sent_at": "2026-11-23T09:06:51.000000+00:00",
    }
    values.update(changes)
    conn.execute(
        f"INSERT INTO orders ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )


def test_approved_order_with_fresh_send_verdict_is_recorded(store):
    chain = build_approved(store)
    order = send(store, chain)
    assert order.proposal_id == chain.proposal.id
    assert order.approval_id == chain.approval.id
    assert order.send_verdict_id == chain.send_verdict.id
    assert order.mode == "paper"


def test_the_verdict_seen_at_approval_can_be_the_send_verdict_if_still_fresh(store):
    chain = build_approved(store)
    order = store.add_order(
        chain.approval.id,
        chain.shown_verdict.id,
        client_order_id="c-1",
        broker="paper",
        mode="paper",
        payload={},
        sent_at=at(401),
    )
    assert order.send_verdict_id == chain.shown_verdict.id


# one order per approval ---------------------------------------------------------------


def test_second_order_for_the_same_approval_fails(store, conn):
    chain = build_approved(store)
    send(store, chain)
    with pytest.raises(StoreError, match="UNIQUE constraint failed: orders.approval_id"):
        send(store, chain, client_order_id="retry-after-crash", sent_at=at(470))
    assert conn.execute("SELECT count(*) FROM orders").fetchone() == (1,)


def test_second_order_fails_even_with_a_new_send_verdict(store):
    chain = build_approved(store)
    send(store, chain)
    chain.send_verdict = store.add_risk_verdict(
        chain.proposal.id, gate(chain.proposal.order, at(500))
    )
    with pytest.raises(StoreError, match="orders.approval_id"):
        send(store, chain, client_order_id="second", sent_at=at(501))


def test_client_order_id_is_unique(store):
    first = build_approved(store, "AAA")
    second = build_approved(store, "BBB")
    send(store, first, client_order_id="same")
    with pytest.raises(StoreError, match="orders.client_order_id"):
        send(store, second, client_order_id="same")


# approval guards ----------------------------------------------------------------------


def test_rejected_proposal_cannot_be_sent(store, conn):
    chain = build_proposal(store)
    verdict = store.add_risk_verdict(chain.proposal.id, gate(chain.proposal.order, at(190)))
    chain.approval = store.add_approval(verdict.id, "reject", at(200))
    chain.send_verdict = verdict
    with pytest.raises(StoreError, match="the proposal was not approved"):
        send(store, chain)
    with pytest.raises(sqlite3.IntegrityError, match="the proposal was not approved"):
        raw_order(conn, chain, sent_at="2026-11-23T09:03:30.000000+00:00")


def test_order_without_approval_fails(store, conn):
    chain = build_approved(store)
    with pytest.raises(StoreError, match="no row in approvals"):
        store.add_order(
            999,
            chain.send_verdict.id,
            client_order_id="x",
            broker="paper",
            mode="paper",
            payload={},
            sent_at=at(411),
        )
    with pytest.raises(sqlite3.IntegrityError, match="the proposal was not approved"):
        raw_order(conn, chain, approval_id=999)


def test_approval_from_another_proposal_fails(store, conn):
    this = build_approved(store, "AAA")
    other = build_approved(store, "BBB")
    with pytest.raises(sqlite3.IntegrityError, match="the proposal was not approved"):
        raw_order(conn, this, approval_id=other.approval.id)


def test_block_verdict_cannot_be_approved(store):
    chain = build_proposal(store)
    blocked = store.add_risk_verdict(
        chain.proposal.id, gate(chain.proposal.order, at(190), passing=False)
    )
    store.finish_run(chain.run.id, "succeeded", at(195))
    with pytest.raises(StoreError, match="only a PASS verdict can be approved"):
        store.add_approval(blocked.id, "approve", at(200))
    # Rejecting a BLOCK is fine: it records that the user saw it.
    assert store.add_approval(blocked.id, "reject", at(200)).decision == "reject"


def test_approved_verdict_must_be_pass_even_if_the_approval_guard_is_bypassed(store, conn):
    chain = build_proposal(store)
    blocked = store.add_risk_verdict(
        chain.proposal.id, gate(chain.proposal.order, at(190), passing=False)
    )
    store.finish_run(chain.run.id, "succeeded", at(195))
    conn.execute("DROP TRIGGER approvals_approve_needs_pass")
    chain.approval = store.add_approval(blocked.id, "approve", at(200))
    chain.send_verdict = store.add_risk_verdict(
        chain.proposal.id, gate(chain.proposal.order, at(210))
    )
    with pytest.raises(StoreError, match="the approved verdict is not a PASS"):
        send(store, chain)


def test_only_one_approval_per_proposal(store):
    chain = build_approved(store)
    with pytest.raises(StoreError, match="approvals.proposal_id"):
        store.add_approval(chain.send_verdict.id, "reject", at(420))


def test_approval_cannot_predate_the_verdict(store):
    chain = build_proposal(store)
    verdict = store.add_risk_verdict(chain.proposal.id, gate(chain.proposal.order, at(190)))
    store.finish_run(chain.run.id, "succeeded", at(195))
    with pytest.raises(StoreError, match="earlier than the verdict"):
        store.add_approval(verdict.id, "approve", at(189))


# send verdict guards ------------------------------------------------------------------


def test_send_verdict_must_be_pass(store, conn):
    chain = build_approved(store)
    chain.send_verdict = store.add_risk_verdict(
        chain.proposal.id, gate(chain.proposal.order, at(410), passing=False)
    )
    with pytest.raises(StoreError, match=SEND_VERDICT_ERROR):
        send(store, chain)
    with pytest.raises(sqlite3.IntegrityError, match=SEND_VERDICT_ERROR):
        raw_order(conn, chain)


def test_send_verdict_must_belong_to_the_same_proposal(store, conn):
    this = build_approved(store, "AAA")
    other = build_approved(store, "BBB")
    this.send_verdict = other.send_verdict
    with pytest.raises(StoreError, match=SEND_VERDICT_ERROR):
        send(store, this)
    with pytest.raises(sqlite3.IntegrityError, match=SEND_VERDICT_ERROR):
        raw_order(conn, this)


def test_send_verdict_must_exist(store, conn):
    chain = build_approved(store)
    with pytest.raises(sqlite3.IntegrityError, match=SEND_VERDICT_ERROR):
        raw_order(conn, chain, send_verdict_id=999)


def test_send_verdict_order_hash_must_match_the_proposal(store, conn):
    """Defence in depth: even if a mismatched verdict got into the table (here by dropping
    the guard on risk_verdicts), it cannot authorise a send."""
    chain = build_approved(store)
    conn.execute("DROP TRIGGER risk_verdicts_order_hash_matches")
    altered = replace(chain.proposal.order, qty=40)
    chain.send_verdict = store.add_risk_verdict(chain.proposal.id, gate(altered, at(410)))
    assert chain.send_verdict.order_hash != chain.proposal.order_hash
    with pytest.raises(StoreError, match=SEND_VERDICT_ERROR):
        send(store, chain)
    with pytest.raises(sqlite3.IntegrityError, match=SEND_VERDICT_ERROR):
        raw_order(conn, chain)


def test_verdict_for_a_different_order_is_refused_on_insert(store):
    chain = build_proposal(store)
    altered = replace(chain.proposal.order, qty=40)
    with pytest.raises(StoreError, match="order_hash does not match the proposal"):
        store.add_risk_verdict(chain.proposal.id, gate(altered, at(190)))


def test_order_cannot_be_sent_before_its_send_verdict(store):
    chain = build_approved(store)
    with pytest.raises(StoreError, match="earlier than the send verdict"):
        send(store, chain, sent_at=at(409))


def test_order_cannot_be_sent_before_the_approval(store):
    chain = build_approved(store)
    with pytest.raises(StoreError, match="earlier than the approval"):
        store.add_order(
            chain.approval.id,
            chain.shown_verdict.id,
            client_order_id="early",
            broker="paper",
            mode="paper",
            payload={},
            sent_at=at(399),
        )


# paper only ---------------------------------------------------------------------------


def test_live_orders_are_refused_by_default(store, conn):
    chain = build_approved(store)
    with pytest.raises(StoreError, match="paper trading only"):
        send(store, chain, mode="live")
    assert conn.execute("SELECT count(*) FROM orders").fetchone() == (0,)


def test_live_orders_need_allow_live(conn):
    store = Store(conn, allow_live=True)
    chain = build_approved(store)
    assert send(store, chain, mode="live").mode == "live"


def test_allow_live_must_be_exactly_true(conn):
    assert Store(conn, allow_live="yes").allow_live is False  # type: ignore[arg-type]


# events and fills ---------------------------------------------------------------------


def test_events_and_fills_cannot_predate_the_send(store):
    chain = build_approved(store)
    order = send(store, chain)
    with pytest.raises(StoreError, match="order_events: occurred_at is earlier"):
        store.add_order_event(order.id, "acknowledged", at(410))
    with pytest.raises(StoreError, match="fills: filled_at is earlier"):
        store.add_fill(
            order.id,
            broker_fill_id="f",
            qty=1,
            price=Decimal("1"),
            fee=Decimal("0"),
            currency="GBP",
            side="buy",
            leg="entry",
            filled_at=at(410),
        )


def test_unknown_event_status_is_refused(store):
    chain = build_approved(store)
    order = send(store, chain)
    with pytest.raises(StoreError, match="status must be one of"):
        store.add_order_event(order.id, "exploded", at(412))


def test_event_for_unknown_order_fails(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.add_order_event(999, "acknowledged", at(412))


def test_duplicate_broker_fill_is_refused(store):
    chain = build_approved(store)
    order = send(store, chain)
    fill = {
        "broker_fill_id": "PB-1",
        "qty": 10,
        "price": Decimal("100.05"),
        "fee": Decimal("0.50"),
        "currency": "GBP",
        "side": "buy",
        "leg": "entry",
        "filled_at": at(415),
    }
    store.add_fill(order.id, **fill)
    with pytest.raises(StoreError, match="fills.order_id, fills.broker_fill_id"):
        store.add_fill(order.id, **fill)
