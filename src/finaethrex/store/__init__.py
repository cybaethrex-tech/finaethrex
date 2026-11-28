"""Store: the append-only decision log, on SQLite through the standard library.

Typical use::

    conn = connect("finaethrex.db")
    migrate(conn, now)
    store = Store(conn)
"""

from finaethrex.store.codec import CodecError
from finaethrex.store.db import Migration, MigrationError, connect, load_migrations, migrate
from finaethrex.store.models import (
    AccountSnapshot,
    Analysis,
    Approval,
    ApprovalDecision,
    Candidate,
    Fill,
    OrderEvent,
    OrderMode,
    OrderRecord,
    OrderStatus,
    Proposal,
    RiskVerdictRecord,
    Run,
    RunStatus,
    Trace,
)
from finaethrex.store.store import Store, StoreError, trace

__all__ = [
    "AccountSnapshot",
    "Analysis",
    "Approval",
    "ApprovalDecision",
    "Candidate",
    "CodecError",
    "Fill",
    "Migration",
    "MigrationError",
    "OrderEvent",
    "OrderMode",
    "OrderRecord",
    "OrderStatus",
    "Proposal",
    "RiskVerdictRecord",
    "Run",
    "RunStatus",
    "Store",
    "StoreError",
    "Trace",
    "connect",
    "load_migrations",
    "migrate",
    "trace",
]
