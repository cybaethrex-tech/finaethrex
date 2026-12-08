"""Screener inputs and outputs.

Inputs
------
The data layer supplies a universe: a sequence of :class:`Instrument`. Each has a
symbol, a currency, its daily bars and the history of its fundamentals.

* **Bars** are daily, adjusted for splits, with a dividend-adjusted close beside the
  traded one (see :class:`Bar`), and prices in the main currency unit (pounds, never
  pence). Prices are ``Decimal``; volume is an ``int`` (shares). Bars should be in
  date order, one per trading day; the screener checks this and excludes an
  instrument whose bars are not (reason ``bad_data``).
* **Fundamentals** are point-in-time snapshots, each stamped with ``published_on``:
  the date the figures became public, *not* the period they describe. A company's
  results for the year to 31 December that are published on 12 March are not known
  until 12 March, so their ``published_on`` is 12 March. The screener uses the latest
  snapshot published on or before its ``as_of`` date and ignores later ones; stamping
  a snapshot with its period end instead would leak results nobody had yet.

Bars and fundamentals dated after ``as_of`` may be present: the screener ignores them.

Outputs
-------
:class:`ScreenResult`: every eligible instrument with its rank, combined score,
component scores and the raw values behind them, and every excluded instrument with
the reason. ``ScreenResult.to_dict()`` is the JSON-safe form written to the store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any


@dataclass(frozen=True)
class Bar:
    """One daily bar in the main currency unit, as Decimal.

    ``open``, ``high``, ``low`` and ``close`` are the prices that traded, adjusted for
    splits only: what an order could have been filled at. Entries, stops, targets, ATR,
    position values, traded value, charts and the screener's trend use them.

    ``adj_close`` is the close adjusted for splits and dividends. Use it only for the
    screener's returns (momentum and volatility): a later dividend rescales every earlier
    adjusted price by the same factor, so a return between two days on or before as_of
    never changes, but a level, or an average of levels, would.

    ``volume`` is in shares, adjusted for splits."""

    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    adj_close: Decimal
    volume: int


@dataclass(frozen=True)
class Fundamentals:
    """A point-in-time snapshot of fundamentals.

    ``published_on`` is the date the figures were made public (e.g. the results
    announcement), never the end of the period they cover.

    ``roe`` is return on equity as a fraction (0.15 is 15%). ``debt_to_equity`` is a
    ratio (0.5 means debt is half of equity); a negative value means negative equity.
    ``market_cap`` is in the instrument's currency. Any figure may be None if unknown.

    ``debt_assumed_zero`` is True when ``debt_to_equity`` is 0 because the filing had no
    debt row, not because it reported zero debt. The screen counts it, and says so.
    """

    published_on: date
    roe: Decimal | None
    debt_to_equity: Decimal | None
    market_cap: Decimal | None
    debt_assumed_zero: bool = False


@dataclass(frozen=True)
class Instrument:
    symbol: str
    currency: str
    bars: tuple[Bar, ...]
    fundamentals: tuple[Fundamentals, ...] = ()
    market: str = field(kw_only=True)  # "LSE" or "US", set by the data layer (see markets)


class ExclusionCode(StrEnum):
    """Why an instrument was not scored. Checked in this order; the first one wins."""

    BAD_DATA = "bad_data"  # structurally invalid bars or fundamentals
    CURRENCY = "currency"  # a currency its market is not screened in (config [markets])
    HISTORY = "insufficient_history"  # too few bars on or before as_of
    STALE = "stale"  # last bar too many trading days before as_of
    GAP = "gap"  # too many consecutive missing trading days in the last year
    PRICE = "price_below_min"  # last close below the minimum price
    LIQUIDITY = "illiquid"  # median traded value below the minimum


class QualityMissing(StrEnum):
    """Why an instrument has no quality score (it gets the neutral 0.5 instead)."""

    NO_FUNDAMENTALS = "no_fundamentals"  # none published on or before as_of
    ROE_MISSING = "roe_missing"
    DEBT_TO_EQUITY_MISSING = "debt_to_equity_missing"
    NEGATIVE_EQUITY = "negative_equity"  # debt_to_equity < 0: not comparable


COMPONENTS = ("momentum", "trend", "quality", "volatility")


class SelectedBy(StrEnum):
    """Why a scored instrument was selected (see ``ranking.select``)."""

    SCORE = "score"  # in the plain top N by combined score
    MARKET_MINIMUM = "market_minimum"  # outside it, selected to meet min_per_market


class NotRankedReason(StrEnum):
    """Why a scored instrument has no rank."""

    THIN_MARKET = "thin_market"  # its market had fewer than min_eligible_per_market eligible


@dataclass(frozen=True)
class Exclusion:
    symbol: str
    currency: str
    code: ExclusionCode
    detail: str
    value: Any = None  # the value that failed (JSON-safe), if there is one
    market: str | None = field(kw_only=True)  # the instrument's; None if not a string

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "currency": self.currency,
            "market": self.market,
            "code": self.code.value,
            "detail": self.detail,
            "value": self.value,
        }


@dataclass(frozen=True)
class RawValues:
    """The measurements behind the scores. Money is Decimal; returns are floats."""

    last_close: Decimal
    median_traded_value: Decimal
    momentum_return: float  # close[-1-skip] / close[-lookback] - 1
    sma_short: Decimal
    sma_long: Decimal
    close_vs_sma_long: float  # close / sma_long - 1
    sma_short_vs_sma_long: float  # sma_short / sma_long - 1
    trend_conditions_met: int  # 0, 1 or 2
    realised_volatility: float  # annualised, from daily log returns
    roe: Decimal | None
    debt_to_equity: Decimal | None
    market_cap: Decimal | None
    fundamentals_published_on: date | None
    roe_percentile: float | None
    debt_to_equity_percentile: float | None
    debt_assumed_zero: bool = False  # debt_to_equity is 0 because no debt row was filed

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            out[name] = value.isoformat() if isinstance(value, date) else value
        return out


@dataclass(frozen=True)
class ScoredInstrument:
    symbol: str
    currency: str
    rank: int | None  # 1 is best, by combined score across the ranked markets; None: thin
    selected: bool  # selected for the analyst (the top N with the minimum per market)
    combined: float
    components: dict[str, float]  # percentile in [0, 1] for each of COMPONENTS
    raw: RawValues
    quality_missing: QualityMissing | None = None
    market: str = field(kw_only=True)  # the instrument's, as the data layer set it
    market_rank: int | None = field(kw_only=True)  # 1 is best within its market; None: thin
    selected_by: SelectedBy | None = field(kw_only=True)  # None: not selected
    displaced: bool = field(kw_only=True)  # in the plain top N, out for another market's minimum
    not_ranked_reason: NotRankedReason | None = field(kw_only=True)  # None: ranked

    @property
    def flags(self) -> tuple[str, ...]:
        return ("quality_missing",) if self.quality_missing is not None else ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "currency": self.currency,
            "market": self.market,
            "rank": self.rank,
            "market_rank": self.market_rank,
            "selected": self.selected,
            "selected_by": None if self.selected_by is None else self.selected_by.value,
            "displaced": self.displaced,
            "not_ranked_reason": (
                None if self.not_ranked_reason is None else self.not_ranked_reason.value
            ),
            "combined": self.combined,
            "components": dict(self.components),
            "raw": self.raw.to_dict(),
            "flags": list(self.flags),
            "quality_missing_reason": (
                None if self.quality_missing is None else self.quality_missing.value
            ),
        }


@dataclass(frozen=True)
class MarketSummary:
    """One market's part of a screen: its data date and how many were screened, were
    eligible, were selected, were selected only to meet the minimum, and were displaced
    from the plain top N by another market's minimum. ``thin``: fewer than
    ``min_eligible_per_market`` were eligible, so none was ranked or selected."""

    as_of: date
    universe: int
    eligible: int
    selected: int
    by_minimum: int
    displaced: int
    thin: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "universe": self.universe,
            "eligible": self.eligible,
            "selected": self.selected,
            "by_minimum": self.by_minimum,
            "displaced": self.displaced,
            "thin": self.thin,
        }


@dataclass(frozen=True)
class ScreenResult:
    as_of: date
    config_hash: str
    universe_size: int
    top_n: int
    # Every eligible instrument: the ranked ones in rank order, then those of thin
    # markets by combined score and symbol.
    scored: tuple[ScoredInstrument, ...]
    excluded: tuple[Exclusion, ...]  # sorted by symbol
    weights: dict[str, float] = field(default_factory=dict)
    # The canonical config (ScreenerConfig.canonical()), so the decision can be rebuilt
    # from the log: hashing it gives config_hash.
    config: dict[str, Any] = field(default_factory=dict)
    min_per_market: int = field(kw_only=True)
    min_eligible_per_market: int = field(kw_only=True)
    # London and every other market in the universe, by code.
    markets: dict[str, MarketSummary] = field(kw_only=True)

    @property
    def selected(self) -> tuple[ScoredInstrument, ...]:
        return tuple(s for s in self.scored if s.selected)

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "config_hash": self.config_hash,
            "universe_size": self.universe_size,
            "eligible_count": len(self.scored),
            "excluded_count": len(self.excluded),
            "top_n": self.top_n,
            "min_per_market": self.min_per_market,
            "min_eligible_per_market": self.min_eligible_per_market,
            "markets": {m: summary.to_dict() for m, summary in self.markets.items()},
            "weights": dict(self.weights),
            "scored": [s.to_dict() for s in self.scored],
            "excluded": [e.to_dict() for e in self.excluded],
            "config": self.config,
        }
