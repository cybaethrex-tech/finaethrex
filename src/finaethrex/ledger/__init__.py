"""The outcome ledger: what a limit buy would have done (docs/design/outcome-ledger.md).

Pure: it imports nothing from the store, the risk module, the proposer, the broker, the
screener or the dashboard (tests/test_import_boundaries.py). Callers pass in plain
terms, bars, a calendar, rules and costs.
"""

from finaethrex.ledger.config import LedgerConfigError, load_rules, rules_hash
from finaethrex.ledger.models import (
    BarLike,
    BenchmarkPoint,
    BenchmarkWindow,
    CalendarLike,
    Costs,
    Ended,
    EntryAt,
    Rules,
    Terms,
    TradeResult,
    Unavailable,
)
from finaethrex.ledger.sim import benchmark_window, simulate

__all__ = [
    "BarLike",
    "BenchmarkPoint",
    "BenchmarkWindow",
    "CalendarLike",
    "Costs",
    "Ended",
    "EntryAt",
    "LedgerConfigError",
    "Rules",
    "Terms",
    "TradeResult",
    "Unavailable",
    "benchmark_window",
    "load_rules",
    "rules_hash",
    "simulate",
]
