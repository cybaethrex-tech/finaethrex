"""Proposer: turn the analyst's agreed verdicts into sized orders, gate them, log them.

Pure Python: no LLM, no network, no system clock. Every price on an order (limit,
stop, target) is set here by rule and the quantity only by ``risk.size_position``.
Typical use::

    limits = load_limits("config/risk_limits.toml")
    config = load_config("config/proposer.toml", limits)
    calendars = {m: screener_config.calendar_for(m) for m in MARKETS}
    summary = propose(
        store, run.id, bars, account, limits, config, calendars, as_of,
        market_dates={"US": us_date}, now=now,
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
from finaethrex.proposer.proposer import capacity, price_entry, propose

__all__ = [
    "BadBars",
    "EntryPrices",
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
