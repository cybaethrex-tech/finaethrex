"""Screener: rank a universe of instruments on momentum, trend, quality and volatility.

Pure Python: no network, no LLM, no clock. Typical use::

    config = load_config("config/screener.toml")
    result = screen(universe, as_of, config)
    record_screen(store, run.id, result, now)

See ``models`` for the input types the data layer supplies and ``screen`` for the
method.
"""

from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.config import (
    Eligibility,
    MarketRules,
    Scoring,
    ScreenerConfig,
    ScreenerConfigError,
    Thresholds,
    Weights,
    load_config,
)
from finaethrex.screener.models import (
    COMPONENTS,
    Bar,
    Exclusion,
    ExclusionCode,
    Fundamentals,
    Instrument,
    MarketSummary,
    NotRankedReason,
    QualityMissing,
    RawValues,
    ScoredInstrument,
    ScreenResult,
    SelectedBy,
)
from finaethrex.screener.persist import candidate_scores, record_screen
from finaethrex.screener.screen import screen, thin_market_notes
from finaethrex.screener.validate import ScreenerInputError

__all__ = [
    "MarketRules",
    "Thresholds",
    "COMPONENTS",
    "Bar",
    "Eligibility",
    "Exclusion",
    "ExclusionCode",
    "Fundamentals",
    "Instrument",
    "MarketSummary",
    "NotRankedReason",
    "QualityMissing",
    "RawValues",
    "ScoredInstrument",
    "ScreenResult",
    "ScreenerConfig",
    "ScreenerConfigError",
    "ScreenerInputError",
    "Scoring",
    "SelectedBy",
    "TradingCalendar",
    "Weights",
    "candidate_scores",
    "load_config",
    "record_screen",
    "screen",
    "thin_market_notes",
]
