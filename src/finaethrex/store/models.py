"""Records read back from the store. Money is Decimal, timestamps are aware UTC."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from finaethrex.risk import Decision, Order, Position, Reason


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class OrderMode(StrEnum):
    PAPER = "paper"
    LIVE = "live"


class OrderStatus(StrEnum):
    ACKNOWLEDGED = "acknowledged"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Run:
    id: int
    started_at: datetime
    finished_at: datetime | None
    status: RunStatus


@dataclass(frozen=True)
class Candidate:
    id: int
    run_id: int
    symbol: str
    currency: str
    scores: Any
    created_at: datetime


@dataclass(frozen=True)
class Analysis:
    id: int
    run_id: int
    candidate_id: int
    symbol: str
    model: str
    prompt: str
    response: str
    verdict: str | None
    confidence: Decimal | None
    thesis: str | None
    invalidation: str | None
    created_at: datetime


@dataclass(frozen=True)
class Proposal:
    id: int
    run_id: int
    analysis_id: int
    order: Order
    order_hash: str
    created_at: datetime


@dataclass(frozen=True)
class RiskVerdictRecord:
    id: int
    proposal_id: int
    decision: Decision
    reasons: tuple[Reason, ...]
    derived_intent: str | None
    order_hash: str
    limits_hash: str
    account_hash: str
    created_at: datetime


@dataclass(frozen=True)
class Approval:
    id: int
    proposal_id: int
    risk_verdict_id: int
    decision: ApprovalDecision
    note: str | None
    created_at: datetime


@dataclass(frozen=True)
class OrderRecord:
    id: int
    proposal_id: int
    approval_id: int
    send_verdict_id: int
    client_order_id: str
    broker: str
    mode: OrderMode
    payload: Any
    sent_at: datetime


@dataclass(frozen=True)
class OrderEvent:
    id: int
    order_id: int
    status: OrderStatus
    detail: Any
    occurred_at: datetime


@dataclass(frozen=True)
class Fill:
    id: int
    order_id: int
    broker_fill_id: str
    qty: int
    price: Decimal
    fee: Decimal
    currency: str
    filled_at: datetime


@dataclass(frozen=True)
class AccountSnapshot:
    id: int
    run_id: int | None
    taken_at: datetime
    currency: str
    cash: Decimal
    equity: Decimal
    positions: tuple[Position, ...]


@dataclass(frozen=True)
class Trace:
    """The full decision chain behind one proposal.

    Links after the proposal are empty when the chain stopped early: a BLOCKed proposal
    has no approval, a rejected one has no order, an unfilled order has no fills.
    """

    candidate: Candidate
    analysis: Analysis
    proposal: Proposal
    risk_verdicts: tuple[RiskVerdictRecord, ...]
    approval: Approval | None
    order: OrderRecord | None
    order_events: tuple[OrderEvent, ...]
    fills: tuple[Fill, ...]
