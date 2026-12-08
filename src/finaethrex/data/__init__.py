"""Data: where the pipeline's market data comes from, cut at as_of.

``DataProvider`` is the contract; ``FileDataProvider`` reads a directory of CSV and JSON
files and is strict about it. ``packs`` builds the analyst's evidence packs from the
screener's stored scores and the provider's data. Typical use::

    provider = FileDataProvider("sample_data")
    universe = provider.universe(as_of)
    previous = store.latest_snapshot()  # the snapshot the positions come from
    markets, notes, issues = holding_markets(
        positions, provider, previous.markets if previous else {},
        corrections=store.market_corrections(), bought=store.bought_markets(),
    )
    subjects = build_subjects(
        store, run.id, provider, as_of, positions, markets=markets, clock=now
    )

Positions and cash do not come from here: they come from the account.
"""

from finaethrex.data.files import FileDataProvider, load_directory
from finaethrex.data.packs import (
    analysis_order,
    apply_holding_markets,
    build_pack,
    build_subjects,
    held_currencies,
    held_currency_mismatches,
    holding_markets,
    mark_to_market,
    marking_notes,
    own_markets,
    price_summary,
)
from finaethrex.data.provider import DataError, DataProvider

__all__ = [
    "apply_holding_markets",
    "analysis_order",
    "DataError",
    "DataProvider",
    "FileDataProvider",
    "build_pack",
    "build_subjects",
    "held_currencies",
    "held_currency_mismatches",
    "holding_markets",
    "load_directory",
    "mark_to_market",
    "own_markets",
    "marking_notes",
    "price_summary",
]
