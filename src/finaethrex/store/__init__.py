"""Store: the append-only decision log, on SQLite through the standard library.

Typical use::

    conn = connect("finaethrex.db")
    migrate(conn, now)
    store = Store(conn)
"""

from finaethrex.store.codec import CodecError
from finaethrex.store.db import (
    ConnectionSetupError,
    Migration,
    MigrationError,
    connect,
    load_migrations,
    migrate,
)
from finaethrex.store.models import (
    AccountSnapshot,
    Analysis,
    AnalystRun,
    Approval,
    ApprovalDecision,
    Candidate,
    Fill,
    FillLeg,
    FillSide,
    MarketCorrection,
    OrderEvent,
    OrderMode,
    OrderRecord,
    OrderStatus,
    PipelineRun,
    Proposal,
    ProposalSource,
    ProposerRun,
    RiskVerdictRecord,
    Run,
    RunFailure,
    RunStatus,
    ScreenRun,
    SignIn,
    SignInResult,
    Trace,
)
from finaethrex.store.store import Store, StoreError, trace

__all__ = [
    "SignIn",
    "SignInResult",
    "AccountSnapshot",
    "Analysis",
    "AnalystRun",
    "Approval",
    "ApprovalDecision",
    "Candidate",
    "CodecError",
    "ConnectionSetupError",
    "Fill",
    "MarketCorrection",
    "FillLeg",
    "FillSide",
    "Migration",
    "MigrationError",
    "OrderEvent",
    "OrderMode",
    "OrderRecord",
    "OrderStatus",
    "PipelineRun",
    "Proposal",
    "ProposalSource",
    "ProposerRun",
    "RiskVerdictRecord",
    "Run",
    "RunFailure",
    "RunStatus",
    "ScreenRun",
    "Store",
    "StoreError",
    "Trace",
    "connect",
    "load_migrations",
    "migrate",
    "trace",
]
