"""The proposer's output: what it proposed with each verdict, what it skipped and why,
and the held positions that need a human."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from finaethrex.proposer.pricing import EntryPrices
from finaethrex.risk import Decision, Order, Verdict
from finaethrex.store import Analysis


class ProposerInputError(ValueError):
    """The inputs cannot be used: nothing was proposed or written."""


class SkipReason(StrEnum):
    # an agreed buy that is not proposed
    LOW_CONFIDENCE = "low_confidence"
    ALREADY_HELD = "already_held"
    ALREADY_PROPOSED_TODAY = "already_proposed_today"
    NO_SLOTS = "no_slots"
    NO_BARS = "no_bars"
    BAD_BARS = "bad_bars"
    INSUFFICIENT_BARS = "insufficient_bars"
    STALE_PRICE = "stale_price"
    ZERO_ATR = "zero_atr"
    STOP_NOT_POSITIVE = "stop_not_positive"
    SIZE_ZERO = "size_zero"
    ACCOUNT_NOT_FUNDED = "account_not_funded"  # negative cash, or equity at or below zero
    FX_RATE_MISSING = "fx_rate_missing"  # another currency with no fresh rate in the account
    MARKET_NOT_TRADED = "market_not_traded"  # its market is not in the config's entry_markets
    CALENDAR_NOT_COVERED = "calendar_not_covered"  # its market's holiday list lacks a year
    # an agreed sell that is not proposed
    NOT_HELD = "not_held"
    # the holding's stored market is not its review's (none recorded): exit it by hand
    HOLDING_MARKET_MISMATCH = "holding_market_mismatch"


@dataclass(frozen=True)
class Skip:
    symbol: str
    analysis_id: int
    reason: SkipReason
    detail: str
    market: str | None = None  # the analysis's candidate's (None only for an unknown one)


@dataclass(frozen=True)
class Proposed:
    """One order written to the store with the gate's verdict. A BLOCK stops here."""

    symbol: str
    analysis_id: int
    proposal_id: int
    order: Order
    prices: EntryPrices | None  # None for an exit
    confidence: Decimal
    verdict: Verdict
    market: str | None = None  # as the store recorded it on the proposal

    @property
    def passed(self) -> bool:
        return self.verdict.decision is Decision.PASS


@dataclass(frozen=True)
class ProposerSummary:
    run_id: int
    as_of: date
    config_hash: str
    proposals: tuple[Proposed, ...]  # exits first, then entries in rank order
    skipped: tuple[Skip, ...]
    needs_attention: tuple[Analysis, ...]  # held positions without an agreed verdict
    warnings: tuple[str, ...] = ()  # run-level problems, e.g. a market's stale holidays

    @property
    def passed(self) -> tuple[Proposed, ...]:
        return tuple(p for p in self.proposals if p.passed)

    @property
    def blocked(self) -> tuple[Proposed, ...]:
        return tuple(p for p in self.proposals if not p.passed)
