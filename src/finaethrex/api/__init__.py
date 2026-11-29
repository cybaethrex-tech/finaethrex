"""The review dashboard: a local FastAPI app with server-rendered pages.

One user reviews the weekly run and approves or rejects each proposal. Approving
re-runs the risk gate and records a decision; it never sends an order. Start it with
``finaethrex-dashboard`` (see ``main``); build it in code with :func:`create_app`.
"""

from finaethrex.api.account import (
    AccountProvider,
    AccountUnavailable,
    SnapshotAccountProvider,
)
from finaethrex.api.app import create_app
from finaethrex.api.clock import Clock, FixedClock, SystemClock
from finaethrex.api.security import DashboardConfigError, check_bind

__all__ = [
    "AccountProvider",
    "AccountUnavailable",
    "Clock",
    "DashboardConfigError",
    "FixedClock",
    "SnapshotAccountProvider",
    "SystemClock",
    "check_bind",
    "create_app",
]
