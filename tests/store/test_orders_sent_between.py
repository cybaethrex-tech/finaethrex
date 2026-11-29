"""orders_sent_between rebuilds the gate's placed orders from what was sent."""

import pytest

from finaethrex.store import StoreError
from tests.store.helpers import at, build_approved, exit_order, send, send_manual_exit


def test_nothing_sent_gives_nothing(store):
    build_approved(store)  # approved but never sent
    assert store.orders_sent_between(at(0), at(10_000)) == ()


def test_a_sent_order_comes_back_as_its_proposal_order(store):
    chain = build_approved(store)
    send(store, chain)  # sent at +411s
    assert store.orders_sent_between(at(0), at(10_000)) == (chain.proposal.order,)


def test_the_window_includes_start_and_excludes_end(store):
    chain = build_approved(store)
    send(store, chain)  # sent at +411s
    assert store.orders_sent_between(at(411), at(412)) == (chain.proposal.order,)
    assert store.orders_sent_between(at(400), at(411)) == ()
    assert store.orders_sent_between(at(412), at(500)) == ()


def test_orders_come_back_oldest_first(store):
    send_manual_exit(store, "AAPL", 100)  # sent at +3s
    chain = build_approved(store)
    send(store, chain)  # sent at +411s
    assert store.orders_sent_between(at(0), at(10_000)) == (
        exit_order("AAPL", 100),
        chain.proposal.order,
    )


def test_naive_bounds_are_refused(store):
    with pytest.raises(StoreError):
        store.orders_sent_between(at(0).replace(tzinfo=None), at(1))
