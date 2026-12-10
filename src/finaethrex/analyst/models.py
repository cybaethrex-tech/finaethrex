"""The analyst's types: what goes in (an evidence pack) and what comes out (a verdict).

The analyst decides only WHAT is worth owning. Nothing here has a field for quantity,
price, stop or target: sizing and limits belong to the risk module alone.

Money is Decimal and returns are floats, as in the screener. Timestamps are aware.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Mode(StrEnum):
    NEW = "new"  # a screened candidate: buy or avoid
    REVIEW = "review"  # a position already held: hold or sell


VERDICTS: dict[Mode, tuple[str, ...]] = {
    Mode.NEW: ("buy", "avoid"),
    Mode.REVIEW: ("hold", "sell"),
}


class EvidenceKind(StrEnum):
    NEWS = "news"
    FILING = "filing"
    EARNINGS = "earnings"


@dataclass(frozen=True)
class PriceSummary:
    last_date: date  # the date of the last close, on or before as_of
    last_close: Decimal
    high_52w: Decimal
    low_52w: Decimal
    change_1m: float | None  # fraction: 0.05 is +5%
    change_12m: float | None


@dataclass(frozen=True)
class FundamentalsSnapshot:
    """Figures as published on ``published_on`` (never the end of the period they cover)."""

    published_on: date
    period_end: date
    values: Mapping[str, Decimal | None]  # e.g. {"roe": Decimal("0.15")}
    debt_assumed_zero: bool = False  # debt_to_equity is 0 because no debt row was filed


@dataclass(frozen=True)
class EvidenceItem:
    """One piece of untrusted text: a news story, a filing or an earnings release."""

    id: str
    kind: EvidenceKind
    source: str
    published_at: datetime  # aware
    text: str


@dataclass(frozen=True)
class EvidencePack:
    """Everything the analyst may see about one symbol, as knowable on ``as_of``: the
    date of the symbol's own market (for a US share, the US date; the run's date stays
    on the run). Prices and amounts are in ``currency``.

    ``scores`` and ``raw_values`` come from the screener and may be empty for a held
    position the screener did not select.
    """

    symbol: str
    market: str  # "LSE" or "US" (finaethrex.markets), from the candidate row
    currency: str
    as_of: date
    scores: Mapping[str, float]
    raw_values: Mapping[str, Any]
    price: PriceSummary
    fundamentals: tuple[FundamentalsSnapshot, ...]
    evidence: tuple[EvidenceItem, ...]
    # The screener's rank within the market (1 is best) and how many shares of the
    # market were eligible; both None for a held position the screener did not rank.
    market_rank: int | None = None
    market_eligible: int | None = None


@dataclass(frozen=True)
class Verdict:
    """One validated answer. There is deliberately no field for size, price or stop."""

    verdict: str
    confidence: Decimal  # 0..1
    thesis: str
    invalidation: str
    key_risks: tuple[str, ...]
    evidence_ids: tuple[str, ...]


class Outcome(StrEnum):
    AGREED = "agreed"  # both calls valid and the same verdict
    DISAGREED = "disagreed"  # both valid, different verdicts: no verdict
    FAILED = "failed"  # at least one call produced no valid answer: no verdict
    INVALID_PACK = "invalid_pack"  # the pack was rejected before any call
    BUDGET_EXHAUSTED = "budget_exhausted"  # a run cap stopped the run before this symbol


class FailureReason(StrEnum):
    """Why a call or a symbol produced no verdict. Stored in ``analyses.failure_reason``."""

    # the answer, rejected by the parser
    UNPARSEABLE = "unparseable"
    TRADE_FIELD = "trade_field"
    UNKNOWN_FIELD = "unknown_field"
    MISSING_FIELD = "missing_field"
    WRONG_TYPE = "wrong_type"
    VERDICT_NOT_ALLOWED = "verdict_not_allowed"
    CONFIDENCE_OUT_OF_RANGE = "confidence_out_of_range"
    EMPTY_TEXT = "empty_text"
    THESIS_TOO_LONG = "thesis_too_long"
    TEXT_TOO_LONG = "text_too_long"
    TOO_MANY_ITEMS = "too_many_items"
    NO_EVIDENCE_IDS = "no_evidence_ids"
    DUPLICATE_EVIDENCE_ID = "duplicate_evidence_id"
    UNKNOWN_EVIDENCE_ID = "unknown_evidence_id"
    # the response, before parsing
    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    EMPTY_RESPONSE = "empty_response"
    # the call itself
    TIMEOUT = "timeout"
    TRANSPORT_ERROR = "transport_error"
    API_ERROR = "api_error"
    # the symbol (outcome rows)
    DISAGREEMENT = "disagreement"
    CALL_FAILED = "call_failed"
    INVALID_PACK = "invalid_pack"
    MAX_SYMBOLS_PER_RUN = "max_symbols_per_run"
    MAX_TOKENS_PER_RUN = "max_tokens_per_run"


@dataclass(frozen=True)
class Subject:
    """One symbol to analyse: its candidate row in the store, the mode and its pack."""

    candidate_id: int
    mode: Mode
    pack: EvidencePack


@dataclass(frozen=True)
class SymbolResult:
    symbol: str
    candidate_id: int
    mode: Mode
    outcome: Outcome
    verdict: Verdict | None  # set exactly when the outcome is AGREED
    reason: FailureReason | None  # set exactly when it is not
    analysis_id: int  # the outcome row in ``analyses``; a proposal must reference it

    @property
    def needs_attention(self) -> bool:
        """A held position without an agreed verdict goes to a human: never hold or sell."""
        return self.mode is Mode.REVIEW and self.outcome is not Outcome.AGREED


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
        )

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
        )


@dataclass(frozen=True)
class RunSummary:
    run_id: int
    results: tuple[SymbolResult, ...]  # in the order the subjects were given
    symbols_called: int  # subjects that reached the LLM
    calls: int  # call attempts, retries included
    usage: Usage
    estimated_cost: Decimal
    cost_currency: str
    stopped_by: FailureReason | None  # MAX_SYMBOLS_PER_RUN or MAX_TOKENS_PER_RUN
    cost_capped: bool = False  # the max_cost cap, not the token cap, stopped the run

    @property
    def agreed(self) -> tuple[SymbolResult, ...]:
        return tuple(r for r in self.results if r.outcome is Outcome.AGREED)

    @property
    def buys(self) -> tuple[SymbolResult, ...]:
        return tuple(r for r in self.agreed if r.verdict.verdict == "buy")

    @property
    def sells(self) -> tuple[SymbolResult, ...]:
        return tuple(r for r in self.agreed if r.verdict.verdict == "sell")

    @property
    def needs_attention(self) -> tuple[SymbolResult, ...]:
        return tuple(r for r in self.results if r.needs_attention)
