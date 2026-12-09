"""Proposer: turn the analyst's agreed verdicts into sized orders, gate them, log them.

Pure Python: no LLM, no network, no system clock. Every price on an order (limit,
stop, target) is set here by rule and the quantity only by ``risk.size_position``.
Typical use::

    from finaethrex.markets import MARKETS
    from finaethrex.pipeline.weekly import market_dates

    limits = load_limits("config/risk_limits.toml")
    config = load_config("config/proposer.toml", limits)
    calendars = {m: screener_config.calendar_for(m) for m in MARKETS}
    # Each other market's date for the run, as the pipeline works it out and stores it
    # with the run (pipeline_runs.market_dates_json); London's date is as_of itself.
    dates = market_dates(as_of, configs, now, kept=None)  # e.g. {"US": date(2026, 11, 25)}
    summary = propose(
        store, run.id, bars, account, limits, config, calendars, as_of,
        market_dates=dates, now=now,
    )

See ``proposer`` for the method, ``bars`` for the exact ATR, and ``pricing`` for the
rounding rules.
"""

from finaethrex.proposer.bars import BadBars, average_true_range, cut, true_range
from finaethrex.proposer.config import ProposerConfig, ProposerConfigError, load_config
from finaethrex.proposer.models import (
    Proposed,
    ProposerInputError,
    ProposerSummary,
    Skip,
    SkipReason,
)
from finaethrex.proposer.pricing import EntryPrices, limit_price, stop_price, target_price
from finaethrex.proposer.proposer import (
    CalendarNotCovered,
    PricingSkipped,
    capacity,
    price_entry,
    propose,
)

__all__ = [
    "BadBars",
    "CalendarNotCovered",
    "EntryPrices",
    "PricingSkipped",
    "Proposed",
    "ProposerConfig",
    "ProposerConfigError",
    "ProposerInputError",
    "ProposerSummary",
    "Skip",
    "SkipReason",
    "average_true_range",
    "capacity",
    "cut",
    "limit_price",
    "load_config",
    "price_entry",
    "propose",
    "stop_price",
    "target_price",
    "true_range",
]
