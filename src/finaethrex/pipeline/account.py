"""The account the pipeline runs against, until the broker supplies a live one.

The latest stored snapshot, as the dashboard reads it. Before the first snapshot there
is none, so the first run starts from ``starting_cash`` and no positions; once a
snapshot exists, ``starting_cash`` is never used again.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from finaethrex.api.account import (
    AccountUnavailable,
    SnapshotAccountProvider,
    day_window,
    week_window,
)
from finaethrex.risk import AccountState
from finaethrex.store import Store


class PipelineAccount:
    def __init__(self, store: Store, zone: ZoneInfo, starting_cash: Decimal | None) -> None:
        if starting_cash is not None and (
            not isinstance(starting_cash, Decimal)
            or not starting_cash.is_finite()
            or starting_cash <= 0
        ):
            raise ValueError("starting cash must be a positive Decimal")
        self.store = store
        self.zone = zone
        self.starting_cash = starting_cash
        self.snapshots = SnapshotAccountProvider(store, zone)

    def account_state(self, now: datetime) -> AccountState:
        try:
            return self.snapshots.account_state(now)
        except AccountUnavailable:
            if self.starting_cash is None:
                raise AccountUnavailable(
                    "no account snapshot has been recorded and no starting cash was given"
                ) from None
        day_start, day_end = day_window(now, self.zone)
        week_start, week_end = week_window(now, self.zone)
        return AccountState(
            cash=self.starting_cash,
            positions=(),
            start_of_day_equity=self.starting_cash,
            pnl_today=Decimal(0),
            placed_today=self.store.orders_sent_between(day_start, day_end),
            placed_this_week=self.store.orders_sent_between(week_start, week_end),
        )

    def describe(self) -> str:
        if self.store.latest_snapshot() is None:
            return f"No snapshot yet: starting cash {self.starting_cash}, no positions."
        return self.snapshots.describe()
