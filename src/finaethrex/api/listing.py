"""Where each symbol is listed, for display: a flag, the country and the exchange.

The market comes only from the market field the data layer stores on each instrument
(:attr:`Instrument.market`, read from the data directory's manifest). Nothing here works
a market out from a symbol or its suffix: a symbol the data source does not list, or a
dashboard without a data source, is "unknown".

We store "US" for both NYSE and Nasdaq, so a US share is never given one exchange.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from finaethrex.api.clock import Clock

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Listing:
    market: str | None  # the stored market code, None when unknown
    flag: str | None  # the flag drawn for it (_flags.html), None when unknown
    country: str
    short: str  # the country's short code, for tables
    exchange: str | None

    @property
    def known(self) -> bool:
        return self.market is not None

    @property
    def text(self) -> str:
        """The full label: "Listed in United Kingdom · London Stock Exchange"."""
        if self.exchange is None:
            return "Listed in: unknown"
        return f"Listed in {self.country} · {self.exchange}"


#: The one table of display text per stored market (finaethrex.markets.MARKETS).
LISTINGS: dict[str, Listing] = {
    "LSE": Listing("LSE", "gb", "United Kingdom", "UK", "London Stock Exchange"),
    "US": Listing("US", "us", "United States", "US", "US exchange (NYSE or Nasdaq)"),
}

UNKNOWN = Listing(None, None, "unknown", "unknown", None)


class Listings:
    """symbol -> :class:`Listing`, from the data source's universe.

    The map of markets is read once per data directory (the dashboard's data source
    replaces its ``current`` provider when the files change) and per day, so a page with
    many symbols costs one dictionary lookup each. A failure reads as unknown for the
    rest of that request only: :meth:`retry`, at the start of the next, reads again."""

    def __init__(self, source: Callable[[], Any], clock: Clock) -> None:
        self._source = source
        self._clock = clock
        self._cache: tuple[Any, date, Mapping[str, str]] | None = None
        self._failed = False  # the last read failed: kept only until retry()

    @property
    def failed(self) -> bool:
        """The universe read failed in this request: every symbol reads as unknown
        because the source could not be read, not because it lists none of them."""
        return self._failed

    def retry(self) -> None:
        """Called at the start of each request: after a failed read, read again."""
        if self._failed:
            self._cache, self._failed = None, False

    def markets(self) -> Mapping[str, str]:
        source = self._source()
        if source is None:
            return {}
        key = getattr(source, "current", source)
        today = self._clock.now().date()
        cached = self._cache
        if cached is not None and cached[0] is key and cached[1] == today:
            return cached[2]
        try:
            found = {i.symbol: i.market for i in source.universe(today)}
        except Exception as exc:  # a display aid: never stop a page
            # Kept for this request only (retry() clears it), so one brief failure
            # never shows "unknown" all day and a broken source is not re-read per row.
            logger.warning("listing lookup failed: %s", type(exc).__name__)
            found, self._failed = {}, True
        self._cache = (key, today, found)  # holds key, so its identity is not reused
        return found

    def __call__(self, symbol: str) -> Listing:
        return LISTINGS.get(self.markets().get(symbol, ""), UNKNOWN)
