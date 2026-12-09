"""Records read back from the store. Money is Decimal, timestamps are aware UTC."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from finaethrex.risk import Decision, ExchangeRate, Order, Position, Reason


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class SignInResult(StrEnum):
    """How a sign-in attempt ended (0014), and the invite steps (0015)."""

    SIGNED_IN = "signed_in"
    REFUSED = "refused"  # a wrong username, password or code
    ACCOUNT_LOCKED = "account_locked"  # too many failures for this account
    # 0015: invites and self-setup.
    INVITED = "invited"  # finaethrex-accounts invite made a pending account
    SETUP_STARTED = "setup_started"  # a temporary password worked: setup page only
    SETUP_COMPLETED = "setup_completed"  # password and key chosen; awaits the owner
    SETUP_REFUSED = "setup_refused"  # a setup attempt failed (a wrong code, say)


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ProposalSource(StrEnum):
    ANALYSIS = "analysis"  # from an AI analysis in a run; entry or exit
    RULE = "rule"  # from a rule, e.g. a stop or invalidation; exit only
    MANUAL = "manual"  # from the user; exit only


class FillSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class FillLeg(StrEnum):
    ENTRY = "entry"
    STOP = "stop"
    TARGET = "target"
    EXIT = "exit"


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
class PipelineRun:
    """How the weekly pipeline started a run: as_of, which analyst ("live" or "stub"),
    the data directory, and whether --rerun was passed."""

    id: int
    run_id: int
    as_of: date
    analyst: str
    data_dir: str
    rerun: bool
    created_at: datetime
    # The date each market other than London was read as of; empty for a run recorded
    # before markets, which read London only. Not hashed: compare runs by id.
    market_dates: dict[str, date] = field(default_factory=dict, hash=False)

    @property
    def stub(self) -> bool:
        return self.analyst == "stub"


@dataclass(frozen=True)
class RunFailure:
    """Why a run failed: the step that raised (or "abandoned") and the error."""

    id: int
    run_id: int
    step: str
    error: str
    created_at: datetime


@dataclass(frozen=True)
class Candidate:
    """A symbol considered in a run: selected by the screener, or already held (origin
    "held") and added so the analyst can review it."""

    id: int
    run_id: int
    symbol: str
    currency: str
    scores: Any
    created_at: datetime
    origin: str = "screener"
    # "LSE" or "US", as the data layer listed the symbol (migration 0011). None only for
    # a row written before that migration: old rows are not backfilled.
    market: str | None = None


@dataclass(frozen=True)
class ScreenRun:
    """The screener's full result for a run: exclusions, scores, as_of and config hash."""

    id: int
    run_id: int
    as_of: date
    config_hash: str
    result: Any
    created_at: datetime


@dataclass(frozen=True)
class Analysis:
    """One analyses row. ``kind`` is "call" (one LLM call attempt, with the full prompt
    and response) or "outcome" (the symbol's result); None for rows written before the
    analyst logged calls (migration 0004), which have every later field None too."""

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
    mode: str | None = None
    kind: str | None = None
    call_index: int | None = None
    attempt: int | None = None
    prompt_hash: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    stop_reason: str | None = None
    request_id: str | None = None
    failure_reason: str | None = None
    outcome: str | None = None
    key_risks: tuple[str, ...] | None = None
    evidence_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class AnalystRun:
    """The analyst's totals for a run: tokens, estimated cost and the config used."""

    id: int
    run_id: int
    model: str
    config_hash: str
    config: Any
    subjects: int
    symbols_called: int
    calls: int
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    total_tokens: int
    estimated_cost: Decimal
    cost_currency: str
    stopped_by: str | None
    created_at: datetime


@dataclass(frozen=True)
class Proposal:
    """A sized order. ``analysis_id`` is set exactly when ``source`` is ANALYSIS; RULE
    and MANUAL proposals are exits with a ``reason``, and may have no run.

    The proposer's details (migration 0005) say where its prices came from: the
    reference price and date, the ATR, and the proposer config's hash. An entry has all
    four; an exit only the hash; anything not built by the proposer has none."""

    id: int
    run_id: int | None
    analysis_id: int | None
    source: ProposalSource
    reason: str | None
    order: Order
    order_hash: str
    created_at: datetime
    reference_price: Decimal | None = None
    reference_date: date | None = None
    atr: Decimal | None = None
    proposer_config_hash: str | None = None
    # "LSE" or "US" (migration 0011). A proposal from an analysis carries its candidate's,
    # copied by the store. None for a row written before 0011, and for now for an exit
    # that did not come from an analysis (the holding's market fills it from PR 4.1b).
    market: str | None = None


@dataclass(frozen=True)
class ProposerRun:
    """The proposer's record of a run: as_of, the config used and what it decided."""

    id: int
    run_id: int
    as_of: date
    config_hash: str
    config: Any
    result: Any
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
    fx_rate: ExchangeRate | None = None  # the rate an entry in another currency was valued at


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
    side: FillSide
    leg: FillLeg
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
    fx_rates: tuple[ExchangeRate, ...] = ()  # the rates the run took, as of its as_of
    # Each held symbol's market, stamped once by the data layer (migration 0012). None
    # for a holding in a snapshot written before 0012, or one whose market was never
    # stamped because the data source does not list it. Position has no market field,
    # so the gate and the account hash do not see it.
    # Not hashed (a dict is not hashable), still compared: hash() works as before.
    markets: dict[str, str | None] = field(default_factory=dict, hash=False)

    def without_market(self) -> tuple[str, ...]:
        """The held symbols with no recorded market, for Home's Action needed."""
        return tuple(p.symbol for p in self.positions if self.markets.get(p.symbol) is None)


@dataclass(frozen=True)
class MarketCorrection:
    """A change to a holding's stored market, made by hand with a reason (0012)."""

    id: int
    symbol: str
    currency: str  # the holding's, which the new market must fit
    old_market: str | None  # as the latest snapshot stored it when corrected
    new_market: str
    reason: str
    who: str
    corrected_at: datetime


@dataclass(frozen=True)
class Trace:
    """The full decision chain behind one proposal.

    ``candidate`` and ``analysis`` are None for a RULE or MANUAL exit. Links after the
    proposal are empty when the chain stopped early: a BLOCKed proposal has no approval,
    a rejected one has no order, an unfilled order has no fills.
    """

    candidate: Candidate | None
    analysis: Analysis | None
    proposal: Proposal
    risk_verdicts: tuple[RiskVerdictRecord, ...]
    approval: Approval | None
    order: OrderRecord | None
    order_events: tuple[OrderEvent, ...]
    fills: tuple[Fill, ...]


@dataclass(frozen=True)
class SignIn:
    """One sign-in attempt (0014). ``username`` only when it names an account."""

    id: int
    at: datetime
    username: str | None
    result: SignInResult
