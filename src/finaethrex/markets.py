"""The markets the platform reads: London (LSE) and the US exchanges (NYSE, Nasdaq).

A market is stored as its own field wherever a symbol is (set once, by the data layer);
nothing works the market out from a symbol. The ``.US`` suffix on US symbols keeps them
apart from London ones with the same ticker (BA is BAE Systems in London, Boeing as
``BA.US``), and :func:`check_listing` only checks that the two agree.

Each market has its own holiday calendar and its own data date. The run's date is the
London one; a US share is read as of :func:`market_date`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:  # the screener's package imports the store, which imports this
    from finaethrex.screener.calendar import TradingCalendar

BASE_MARKET = "LSE"
US_SUFFIX = ".US"


class MarketError(ValueError):
    """A symbol, market and currency that do not belong together."""


@dataclass(frozen=True)
class Market:
    code: str
    currency: str  # what its shares are usually priced in
    zone: ZoneInfo  # where its trading day is counted
    suffix: str  # what its symbols end in ("" for London)
    currency_required: bool  # False: some London lines are quoted in dollars


# The store's markets table (migration 0011) holds the same codes, suffixes and required
# currencies for its triggers; tests/store/test_markets.py checks that the two agree.
MARKETS: dict[str, Market] = {
    "LSE": Market("LSE", "GBP", ZoneInfo("Europe/London"), "", currency_required=False),
    "US": Market("US", "USD", ZoneInfo("America/New_York"), US_SUFFIX, currency_required=True),
}


def check_listing(symbol: str, market: Any, currency: str, where: str) -> None:
    """Raise MarketError unless ``market`` is known, the symbol's suffix agrees with it,
    and, for a US share, the currency is USD. (A London line may be quoted in another
    currency; the screener's currency filter decides what is screened.)"""
    if not isinstance(market, str) or market not in MARKETS:
        raise MarketError(f"{where}: market {market!r} must be one of {', '.join(MARKETS)}")
    m = MARKETS[market]
    us_symbol = symbol.endswith(US_SUFFIX)
    if market == "US" and not us_symbol:
        raise MarketError(f"{where}: {symbol} is a US symbol, so it must end in {US_SUFFIX}")
    if market != "US" and us_symbol:
        raise MarketError(
            f"{where}: {symbol} ends in {US_SUFFIX}, so its market must be US, not {market}"
        )
    if m.currency_required and currency != m.currency:
        raise MarketError(f"{where}: {market} shares are priced in {m.currency}, not {currency}")


def market_date(market: str, run_as_of: date, calendar: TradingCalendar, now: datetime) -> date:
    """The data date for ``market`` in a run for ``run_as_of``.

    London's is the run's date itself. Another market's is its last session on or before
    the run's date (never later, so no market is read past the run's date) and before
    today in that market's own zone (never a session still trading there)."""
    if market == BASE_MARKET:
        return run_as_of
    today = now.astimezone(MARKETS[market].zone).date()
    return calendar.window_start(min(run_as_of, today - timedelta(days=1)), 1)
