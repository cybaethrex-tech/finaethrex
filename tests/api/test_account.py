"""SnapshotAccountProvider: the latest snapshot, plus orders sent today and this week."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from finaethrex.account import AccountUnavailable, SnapshotAccountProvider, day_window, week_window
from finaethrex.risk import Position
from finaethrex.store import Store, connect, migrate
from tests.api.helpers import ZONE
from tests.markets.helpers import markets_for
from tests.store.helpers import build_approved, send


@pytest.fixture
def store():
    conn = connect(":memory:")
    migrate(conn, datetime(2026, 11, 1, tzinfo=UTC))
    yield Store(conn)
    conn.close()


def test_no_snapshot_means_no_account(store):
    provider = SnapshotAccountProvider(store, ZONE)
    with pytest.raises(AccountUnavailable):
        provider.account_state(datetime(2026, 11, 23, 12, tzinfo=UTC))
    assert "approvals are refused" in provider.describe()


def test_the_state_comes_from_the_latest_snapshot(store):
    pos = (Position("AAA", 10, Decimal("5.00"), "GBP"),)
    for cash, hour in (("1000", 8), ("2000", 9)):
        store.add_snapshot(
            taken_at=datetime(2026, 11, 23, hour, tzinfo=UTC),
            currency="GBP",
            cash=Decimal(cash),
            equity=Decimal(cash) + 50,
            positions=pos,
            markets=markets_for(pos),
        )
    state = SnapshotAccountProvider(store, ZONE).account_state(
        datetime(2026, 11, 23, 12, tzinfo=UTC)
    )
    assert state.cash == Decimal("2000")
    assert state.start_of_day_equity == Decimal("2050")
    assert state.pnl_today == 0
    assert state.positions == pos


def test_placed_orders_come_from_the_sent_orders(store):
    store.add_snapshot(
        taken_at=datetime(2026, 11, 23, 8, tzinfo=UTC),
        currency="GBP",
        cash=Decimal("100000"),
        equity=Decimal("100000"),
        positions=(),
        markets={},
    )
    chain = build_approved(store)  # store helpers run on Monday 2026-11-23 from 09:00
    send(store, chain)  # sent 09:06:51 on Monday
    provider = SnapshotAccountProvider(store, ZONE)
    monday = provider.account_state(datetime(2026, 11, 23, 15, tzinfo=UTC))
    assert monday.placed_today == (chain.proposal.order,)
    assert monday.placed_this_week == (chain.proposal.order,)
    friday = provider.account_state(datetime(2026, 11, 27, 15, tzinfo=UTC))
    assert friday.placed_today == ()
    assert friday.placed_this_week == (chain.proposal.order,)
    next_monday = provider.account_state(datetime(2026, 11, 30, 9, tzinfo=UTC))
    assert next_monday.placed_this_week == ()


def test_the_windows_follow_the_market_timezone():
    # 23:30 UTC on Sunday 29 March 2026 is already Monday 00:30 in London (BST).
    now = datetime(2026, 3, 29, 23, 30, tzinfo=UTC)
    start, end = day_window(now, ZONE)
    assert (start, end) == (
        datetime(2026, 3, 29, 23, tzinfo=UTC),
        datetime(2026, 3, 30, 23, tzinfo=UTC),
    )
    week_start, _ = week_window(now, ZONE)
    assert week_start == datetime(2026, 3, 29, 23, tzinfo=UTC)
