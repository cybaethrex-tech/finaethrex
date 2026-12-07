"""Where the account state for the risk gate comes from.

The dashboard asks an :class:`AccountProvider` for the state at the moment of a
decision, and the pipeline at each step of a run. It lives outside both, so the
pipeline does not import the web stack. :class:`SnapshotAccountProvider` reads the
latest stored account snapshot; the broker module will supply a live provider later.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from finaethrex.risk import AccountState
from finaethrex.store import AccountSnapshot, Store


class AccountUnavailable(Exception):
    """There is no account state to check an order against."""


class AccountProvider(Protocol):
    def account_state(self, now: datetime) -> AccountState:
        """The account as it stands at ``now``. Raises AccountUnavailable if unknown."""
        ...

    def describe(self) -> str:
        """One line for the page: where the state comes from and how old it is."""
        ...


def day_window(now: datetime, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """The market day containing ``now``, as UTC [start, end)."""
    day = now.astimezone(zone).date()
    start = datetime.combine(day, time(0), zone)
    end = datetime.combine(day + timedelta(days=1), time(0), zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def week_window(now: datetime, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """The market week (Monday 00:00 to the next Monday 00:00) containing ``now``."""
    day = now.astimezone(zone).date()
    monday = day - timedelta(days=day.weekday())
    start = datetime.combine(monday, time(0), zone)
    end = datetime.combine(monday + timedelta(days=7), time(0), zone)
    return start.astimezone(UTC), end.astimezone(UTC)


class SnapshotAccountProvider:
    """Account state from the latest snapshot in the store.

    A snapshot holds cash, equity and positions. The rest of what the gate needs:

    * ``start_of_day_equity`` is the snapshot's equity.
    * ``pnl_today`` is 0: a snapshot cannot know today's P&L. The page says so.
    * ``placed_today`` and ``placed_this_week`` are the orders sent in the market day
      and week containing ``now`` (``Store.orders_sent_between``).
    """

    def __init__(self, store: Store, zone: ZoneInfo) -> None:
        self.store = store
        self.zone = zone

    def snapshot(self) -> AccountSnapshot | None:
        return self.store.latest_snapshot()

    def account_state(self, now: datetime) -> AccountState:
        snap = self.snapshot()
        if snap is None:
            raise AccountUnavailable("no account snapshot has been recorded")
        day_start, day_end = day_window(now, self.zone)
        week_start, week_end = week_window(now, self.zone)
        return AccountState(
            cash=snap.cash,
            positions=snap.positions,
            start_of_day_equity=snap.equity,
            pnl_today=Decimal(0),
            placed_today=self.store.orders_sent_between(day_start, day_end),
            placed_this_week=self.store.orders_sent_between(week_start, week_end),
            fx_rates=snap.fx_rates,  # the run's rates; the gate ages them to ``now``
        )

    def describe(self) -> str:
        snap = self.snapshot()
        if snap is None:
            return "No account snapshot recorded: approvals are refused."
        taken = snap.taken_at.strftime("%Y-%m-%d %H:%M UTC")
        return (
            f"Account state: the snapshot taken {taken}. Today's P&L is not known from a "
            "snapshot and is taken as 0."
        )
