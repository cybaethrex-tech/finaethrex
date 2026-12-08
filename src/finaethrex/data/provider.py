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
from typing import TYPE_CHECKING, Protocol

from finaethrex.analyst.models import EvidenceItem, FundamentalsSnapshot
from finaethrex.screener.models import Bar, Instrument

if TYPE_CHECKING:  # data.fx imports DataError from here
    from finaethrex.data.fx import RateRow


class DataError(ValueError):
    """The data source is invalid: nothing is returned from it."""


class UnknownSymbol(DataError):
    """The data source does not list the symbol. Any other DataError is a failure of
    the source itself, never a sign that a symbol is simply not listed."""


class DataProvider(Protocol):
    def universe(
        self, as_of: date, *, market_dates: Mapping[str, date] | None = None
    ) -> tuple[Instrument, ...]:
        """Every instrument, with its bars and fundamentals known on ``as_of``, or on its
        market's date in ``market_dates`` (never after ``as_of``) when one is given."""
        ...

    def name(self, symbol: str) -> str:
        """The company's name, for display. Raises UnknownSymbol if unknown."""
        ...

    def currency(self, symbol: str) -> str:
        """The ISO currency the source prices ``symbol`` in. Raises UnknownSymbol if
        unknown."""
        ...

    def market(self, symbol: str) -> str:
        """The market the source lists ``symbol`` in ("LSE" or "US"). Raises UnknownSymbol
        if unknown, and DataError for any other failure. This is the only way code outside
        the data layer learns a symbol's market: nothing works it out from the symbol."""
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

    def fx_rates(self, pair: str, as_of: date) -> tuple[RateRow, ...]:
        """Daily rates for a pair such as GBPUSD dated on or before ``as_of``, oldest
        first; empty when the source has none. Raises DataError for a malformed pair."""
        ...
