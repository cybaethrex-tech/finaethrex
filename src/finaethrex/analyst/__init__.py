"""Analyst: an LLM's research verdict on each screened candidate and each held position.

The analyst decides WHAT is worth owning: "buy" or "avoid" for a candidate, "hold" or
"sell" for a held position. It never decides how much, at what price, or where a stop
goes; its answer has no field for any of them. Typical use::

    config = load_config("config/analyst.toml")
    client = AnthropicClient(config.model)
    summary = run_analyst(store, run.id, subjects, client, config, clock=now)

Each subject gets two independent calls; a verdict counts only if both agree. Anything
else fails closed: no buy, and a held position goes to a human (``needs_attention``).
See ``analyst`` for the method, ``prompt`` for how untrusted evidence is fenced, and
``schema`` for what an answer may contain.
"""

from finaethrex.analyst.analyst import (
    AnalystError,
    estimated_cost,
    held_candidate,
    run_analyst,
    worst_case_cost,
    worst_case_tokens,
)
from finaethrex.analyst.config import AnalystConfig, AnalystConfigError, load_config
from finaethrex.analyst.llm import LLMClient, LLMError, LLMResponse, Request, TransportError
from finaethrex.analyst.models import (
    VERDICTS,
    EvidenceItem,
    EvidenceKind,
    EvidencePack,
    FailureReason,
    FundamentalsSnapshot,
    Mode,
    Outcome,
    PriceSummary,
    RunSummary,
    Subject,
    SymbolResult,
    Usage,
    Verdict,
)
from finaethrex.analyst.prompt import build_request
from finaethrex.analyst.schema import Rejected, parse_answer
from finaethrex.analyst.validate import PackError, check_pack

__all__ = [
    "VERDICTS",
    "AnalystConfig",
    "AnalystConfigError",
    "AnalystError",
    "EvidenceItem",
    "EvidenceKind",
    "EvidencePack",
    "FailureReason",
    "FundamentalsSnapshot",
    "LLMClient",
    "LLMError",
    "LLMResponse",
    "Mode",
    "Outcome",
    "PackError",
    "PriceSummary",
    "Rejected",
    "Request",
    "RunSummary",
    "Subject",
    "SymbolResult",
    "TransportError",
    "Usage",
    "Verdict",
    "build_request",
    "check_pack",
    "estimated_cost",
    "held_candidate",
    "load_config",
    "parse_answer",
    "run_analyst",
    "worst_case_cost",
    "worst_case_tokens",
]
