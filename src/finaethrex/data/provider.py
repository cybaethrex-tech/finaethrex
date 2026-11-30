"""The data layer's contract: what the pipeline asks a data source for.

A :class:`DataProvider` answers every question as of a date. Nothing it returns is dated
after ``as_of``: the provider makes that cut itself, once, so the screener, the pack
builder and the proposer never see data that was not yet knowable.

Positions and cash do not come from here: they come from the account (an
``AccountProvider``), which the broker will supply later.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import Protocol

from finaethrex.analyst.models import EvidenceItem, FundamentalsSnapshot
from finaethrex.screener.models import Bar, Instrument


class DataError(ValueError):
    """The data source is invalid: nothing is returned from it."""


class DataProvider(Protocol):
    def universe(self, as_of: date) -> tuple[Instrument, ...]:
        """Every instrument, with its bars and fundamentals known on ``as_of``."""
        ...

    def name(self, symbol: str) -> str:
        """The company's name, for display. Raises DataError if unknown."""
        ...

    def currency(self, symbol: str) -> str:
        """The ISO currency the source prices ``symbol`` in. Raises DataError if unknown."""
        ...

    def bars(self, symbols: Iterable[str], as_of: date) -> Mapping[str, tuple[Bar, ...]]:
        """Daily bars on or before ``as_of`` for each symbol, as the proposer takes them."""
        ...

    def fundamentals(self, symbol: str, as_of: date) -> tuple[FundamentalsSnapshot, ...]:
        """Fundamentals snapshots published on or before ``as_of``, oldest first."""
        ...

    def evidence(self, symbol: str, as_of: date) -> tuple[EvidenceItem, ...]:
        """Evidence items published on or before ``as_of`` (UTC day), oldest first."""
        ...
