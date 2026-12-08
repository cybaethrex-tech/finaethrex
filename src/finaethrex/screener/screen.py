"""The screen: universe + as_of + config -> ScreenResult. Pure: no I/O, no clock.

Steps:

1. Calendar coverage. Every year from the start of the lookback window to ``as_of``
   must have at least one listed holiday. An empty year means the holiday list is
   stale, not that the market never closed, so the screen raises
   :class:`ScreenerInputError` rather than miscount trading days.
2. Universe checks. Duplicate symbols, or more than ``max_bad_data_pct`` of the
   universe with structurally bad data, mean the feed itself is broken: raise
   :class:`ScreenerInputError` and produce no result.
3. Per instrument: drop everything after ``as_of`` and every bar older than the screen
   reads, check what is left (``bad_data``), then run the eligibility filters in
   order. The first failure is the reason.
4. Raw values for each eligible instrument, then each component as a percentile
   within the instrument's own market, over that market's eligible instruments only
   (so no pound and dollar figures are ever compared):

   * momentum: higher ``momentum_return`` is better.
   * trend: more conditions met (close above the long average; short average above
     the long) is better; within the same count, a higher mean distance is better.
   * quality: the mean of the ROE percentile (higher is better) and the debt-to-equity
     percentile (lower is better), ranked again across the market's instruments that
     have both. An instrument without usable fundamentals gets the neutral 0.5 and a
     ``quality_missing`` flag with the reason: missing data is neither rewarded nor
     counted as zero. With fewer than two instruments in the market to rank against
     each other, quality says nothing, so all of them get 0.5 (one alone would
     otherwise score 1.0 just for having data).
   * volatility: lower realised volatility is better.

5. Combined score: the weighted average of the components, with the same weights in
   every market. Ranked by the combined score rounded to ``score_precision``
   (descending), ties broken by symbol, across every market. Each market keeps its best
   ``min_per_market`` and the rest of the ``top_n`` places go by that ranking
   (``ranking.select``; design: docs/design/screening-per-market.md, section 5).
   A market with fewer than ``min_eligible_per_market`` eligible is thin: its shares
   are scored but not ranked or selected (``not_ranked_reason = "thin_market"``), and
   its places go to the other markets. Held positions are reviewed regardless: the
   packs step adds them as held candidates, apart from this selection.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Any

from finaethrex.screener import metrics
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.config import ScreenerConfig
from finaethrex.screener.filters import FilterInput, first_failure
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
from finaethrex.screener.ranking import percentiles, select
from finaethrex.screener.validate import BadData, ScreenerInputError, check_symbol, known_data

NEUTRAL = 0.5
MIN_QUALITY_RANKED = 2  # fewer instruments with fundamentals than this: quality is neutral


@dataclass(frozen=True)
class _Eligible:
    symbol: str
    currency: str
    market: str
    bars: tuple[Bar, ...]
    fundamentals: Fundamentals | None


@dataclass(frozen=True)
class _Measured:
    eligible: _Eligible
    last_close: Decimal
    median_traded_value: Decimal
    momentum_return: float
    sma_short: Decimal
    sma_long: Decimal
    close_vs_sma_long: float
    sma_short_vs_sma_long: float
    trend_conditions_met: int
    realised_volatility: float
    quality_missing: QualityMissing | None


_Row = tuple[float, str, dict[str, float], _Measured]  # combined, symbol, components


def _round(value: float, places: int) -> float:
    return round(value, places) + 0.0  # + 0.0 turns -0.0 into 0.0


def _plain(value: Decimal) -> Decimal:
    """A Decimal the store can hold exactly in plain notation (no positive exponent).

    Quantizing needs a digit of precision for every integer digit, so the context is
    widened for huge values (``1E+30`` has 31) instead of raising InvalidOperation.
    """
    if value.as_tuple().exponent <= 0:
        return value
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, value.adjusted() + 1)
        return value.quantize(Decimal(1))


def lookback_start(calendar: TradingCalendar, as_of: date, config: ScreenerConfig) -> date:
    """The first trading day of the longest window the screen looks back over.

    ``min_history_bars`` is at least every bar window (validated in the config), so
    the longer of it and the gap lookback covers everything the screen reads.
    """
    e = config.eligibility
    return calendar.window_start(as_of, max(e.min_history_bars, e.gap_lookback_trading_days))


def _check_holiday_coverage(
    calendar: TradingCalendar, as_of: date, start: date, market: str = "LSE"
) -> None:
    """Every year from ``start`` to ``as_of`` must list at least one of ``market``'s
    holidays."""
    stale = f"the {market} holiday list in the config is stale; add that year's closures"
    for what, day in (("as_of", as_of), ("the start of the lookback window", start)):
        if day.year not in calendar.years_covered:
            raise ScreenerInputError(
                f"no {market} holidays are listed for {day.year}, the year of {what} "
                f"({day}): {stale}"
            )
    for year in range(start.year + 1, as_of.year):
        if year not in calendar.years_covered:
            raise ScreenerInputError(
                f"no {market} holidays are listed for {year}, a year inside the lookback "
                f"window ({start} to {as_of}): {stale}"
            )


@dataclass(frozen=True)
class _MarketView:
    """One market as the screen reads it: its calendar, data date and window."""

    calendar: TradingCalendar
    as_of: date
    start: date


def _market_views(
    instruments: list[Instrument],
    as_of: date,
    config: ScreenerConfig,
    market_dates: Mapping[str, date] | None,
) -> dict[str, _MarketView]:
    """A view for London and for each other known market in the universe. A market's
    date defaults to the run's; none may be after it."""
    dates = dict(market_dates or {})
    for market, day in dates.items():
        if isinstance(day, datetime) or not isinstance(day, date):
            raise ScreenerInputError(f"the {market} date must be a date")
        if day > as_of:
            raise ScreenerInputError(
                f"the {market} date {day} is after the run's as_of {as_of}: no market is "
                "read past it"
            )
    markets = {"LSE"} | {i.market for i in instruments if isinstance(i.market, str)}
    views = {}
    for market in sorted(markets):
        try:
            calendar = config.calendar_for(market)
        except KeyError:
            continue  # its instruments are bad data
        day = as_of if market == "LSE" else dates.get(market, as_of)
        start = lookback_start(calendar, day, config)
        _check_holiday_coverage(calendar, day, start, market)
        views[market] = _MarketView(calendar, day, start)
    return views


def _check_universe(universe: Any) -> list[Instrument]:
    if isinstance(universe, (str, bytes)) or not isinstance(universe, Iterable):
        raise ScreenerInputError("universe must be a sequence of Instrument")
    items = list(universe)
    if not items:
        raise ScreenerInputError("universe is empty")
    seen: set[str] = set()
    duplicates: set[str] = set()
    for i, instrument in enumerate(items):
        symbol = check_symbol(instrument, i)
        (duplicates if symbol in seen else seen).add(symbol)
    if duplicates:
        raise ScreenerInputError(f"symbols appear more than once: {', '.join(sorted(duplicates))}")
    return items


def _measure(item: _Eligible, config: ScreenerConfig) -> _Measured:
    s, e = config.scoring, config.eligibility
    # Momentum and volatility are returns, so they use the dividend-adjusted close: a
    # dividend paid out is not a fall in the stock. Everything else uses the traded
    # (split-adjusted only) close, trend included: its levels and ratios, the ones logged
    # and the lines on the chart all come from one series, and a later download with a
    # new dividend in it changes none of them.
    returns = [b.adj_close for b in item.bars]
    closes = [b.close for b in item.bars]
    sma_short = metrics.sma(closes, s.sma_short)
    sma_long = metrics.sma(closes, s.sma_long)
    last = closes[-1]
    f = item.fundamentals
    if f is None:
        missing = QualityMissing.NO_FUNDAMENTALS
    elif f.roe is None:
        missing = QualityMissing.ROE_MISSING
    elif f.debt_to_equity is None:
        missing = QualityMissing.DEBT_TO_EQUITY_MISSING
    elif f.debt_to_equity < 0:
        missing = QualityMissing.NEGATIVE_EQUITY
    else:
        missing = None
    return _Measured(
        eligible=item,
        last_close=last,
        median_traded_value=metrics.median_traded_value(item.bars, e.liquidity_window),
        momentum_return=metrics.momentum_return(returns, s.momentum_lookback, s.momentum_skip),
        sma_short=sma_short,
        sma_long=sma_long,
        close_vs_sma_long=metrics.ratio_minus_one(last, sma_long),
        sma_short_vs_sma_long=metrics.ratio_minus_one(sma_short, sma_long),
        trend_conditions_met=int(last > sma_long) + int(sma_short > sma_long),
        realised_volatility=metrics.realised_volatility(returns, s.vol_window),
        quality_missing=missing,
    )


def screen(
    universe: Iterable[Instrument],
    as_of: date,
    config: ScreenerConfig,
    *,
    market_dates: Mapping[str, date] | None = None,
) -> ScreenResult:
    """Screen ``universe`` as it was knowable on ``as_of``. Same input, same output.

    Each instrument is read on its own market's calendar, as of its market's date in
    ``market_dates`` (the run's ``as_of`` for London, and for any market not given)."""
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise ScreenerInputError("as_of must be a date")
    if not isinstance(config, ScreenerConfig):
        raise ScreenerInputError("config must be a ScreenerConfig")
    _market_views([], as_of, config, market_dates)  # London's holidays, before the universe
    instruments = _check_universe(universe)
    views = _market_views(instruments, as_of, config, market_dates)

    excluded: list[Exclusion] = []
    eligible: list[_Eligible] = []
    bad = 0
    for instrument in instruments:
        symbol = instrument.symbol
        currency = instrument.currency if isinstance(instrument.currency, str) else ""
        # A market that is not a string is None here; the detail shows its repr.
        market = instrument.market if isinstance(instrument.market, str) else None
        view = None if market is None else views.get(market)
        if view is None:
            bad += 1
            detail = f"market {instrument.market!r} is not LSE or US"
            excluded.append(
                Exclusion(symbol, currency, ExclusionCode.BAD_DATA, detail, market=market)
            )
            continue
        try:
            data = known_data(
                instrument,
                view.as_of,
                view.calendar,
                window_start=view.start,
                min_bars=config.eligibility.min_history_bars,
            )
        except BadData as exc:
            bad += 1
            excluded.append(
                Exclusion(symbol, currency, ExclusionCode.BAD_DATA, str(exc), market=market)
            )
            continue
        if not data.bars:
            failure = (
                ExclusionCode.HISTORY,
                f"0 bars on or before as_of, need {config.eligibility.min_history_bars}",
                0,
            )
        else:
            failure = first_failure(
                FilterInput(
                    instrument.currency, data.bars, view.as_of, config, view.calendar, market
                )
            )
        if failure is not None:
            code, detail, value = failure
            if isinstance(value, Decimal):
                value = _plain(value)
            excluded.append(Exclusion(symbol, currency, code, detail, value, market=market))
            continue
        eligible.append(
            _Eligible(symbol, instrument.currency, market, data.bars, data.fundamentals)
        )

    if Decimal(bad) * 100 > config.max_bad_data_pct * len(instruments):
        raise ScreenerInputError(
            f"{bad} of {len(instruments)} instruments have bad data, more than "
            f"{config.max_bad_data_pct}%: the data feed looks broken"
        )

    places = config.score_precision
    measured = {m.eligible.symbol: m for m in (_measure(item, config) for item in eligible)}
    scored = _score(measured, config)
    markets = {
        market: _summary(market, view.as_of, instruments, scored, config.min_eligible_per_market)
        for market, view in views.items()
    }
    return ScreenResult(
        as_of=as_of,
        config_hash=config.config_hash(),
        config=config.canonical(),
        universe_size=len(instruments),
        top_n=config.top_n,
        scored=scored,
        excluded=tuple(sorted(excluded, key=lambda x: x.symbol)),
        weights={c: _round(w, places) for c, w in config.weights.normalised().items()},
        min_per_market=config.min_per_market,
        min_eligible_per_market=config.min_eligible_per_market,
        markets=markets,
    )


def thin_market_notes(result: ScreenResult) -> tuple[str, ...]:
    """A note for each thin market, with its counts, so a run that adds no new
    candidates from a market says why."""
    need = result.min_eligible_per_market
    return tuple(
        f"{market}: {m.eligible} of {m.universe} shares eligible, fewer than the {need} "
        f"needed to rank the market, so no new {market} candidates this run; held "
        f"{market} positions are still reviewed"
        for market, m in sorted(result.markets.items())
        if m.thin
    )


def _summary(
    market: str,
    as_of: date,
    universe: list[Instrument],
    scored: tuple[ScoredInstrument, ...],
    min_eligible: int,
) -> MarketSummary:
    own = [s for s in scored if s.market == market]
    return MarketSummary(
        as_of=as_of,
        universe=sum(1 for i in universe if i.market == market),
        eligible=len(own),
        selected=sum(1 for s in own if s.selected),
        by_minimum=sum(1 for s in own if s.selected_by == SelectedBy.MARKET_MINIMUM),
        displaced=sum(1 for s in own if s.displaced),
        thin=len(own) < min_eligible,
    )


def _score(measured: dict[str, _Measured], config: ScreenerConfig) -> tuple[ScoredInstrument, ...]:
    by_market: dict[str, dict[str, _Measured]] = {}
    for symbol, m in measured.items():
        by_market.setdefault(m.eligible.market, {})[symbol] = m
    rows: list[_Row] = []
    roe_pct: dict[str, float] = {}
    de_pct: dict[str, float] = {}
    for market in sorted(by_market):  # percentiles within each market only
        market_rows, roe, de = _market_components(by_market[market], config)
        rows += market_rows
        roe_pct |= roe
        de_pct |= de
    places = config.score_precision
    placed = select(
        {symbol: (m.eligible.market, combined) for combined, symbol, _, m in rows},
        config.top_n,
        config.min_per_market,
        config.min_eligible_per_market,
    )
    # Ranked rows in rank order, then the thin markets' rows by score and symbol.
    rows.sort(key=lambda r: (placed[r[1]].thin, placed[r[1]].rank or 0, -r[0], r[1]))
    out = []
    for combined, symbol, components, m in rows:
        p = placed[symbol]
        f = m.eligible.fundamentals
        raw = RawValues(
            last_close=_plain(m.last_close),
            median_traded_value=_plain(m.median_traded_value),
            momentum_return=_round(m.momentum_return, places),
            sma_short=_plain(m.sma_short),
            sma_long=_plain(m.sma_long),
            close_vs_sma_long=_round(m.close_vs_sma_long, places),
            sma_short_vs_sma_long=_round(m.sma_short_vs_sma_long, places),
            trend_conditions_met=m.trend_conditions_met,
            realised_volatility=_round(m.realised_volatility, places),
            roe=None if f is None or f.roe is None else _plain(f.roe),
            debt_to_equity=(
                None if f is None or f.debt_to_equity is None else _plain(f.debt_to_equity)
            ),
            market_cap=None if f is None or f.market_cap is None else _plain(f.market_cap),
            fundamentals_published_on=None if f is None else f.published_on,
            roe_percentile=_maybe_round(roe_pct.get(symbol), places),
            debt_to_equity_percentile=_maybe_round(de_pct.get(symbol), places),
            debt_assumed_zero=f is not None and f.debt_assumed_zero,
        )
        out.append(
            ScoredInstrument(
                symbol=symbol,
                currency=m.eligible.currency,
                market=m.eligible.market,
                rank=p.rank,
                selected=p.selected_by is not None,
                combined=combined,
                components=components,
                raw=raw,
                quality_missing=m.quality_missing,
                market_rank=p.market_rank,
                selected_by=p.selected_by,
                displaced=p.displaced,
                not_ranked_reason=NotRankedReason.THIN_MARKET if p.thin else None,
            )
        )
    return tuple(out)


def _market_components(
    measured: dict[str, _Measured], config: ScreenerConfig
) -> tuple[list[_Row], dict[str, float], dict[str, float]]:
    """One market's rows (combined, symbol, components, measured), with its ROE and
    debt-to-equity percentiles: every percentile is within this market."""
    places = config.score_precision
    momentum = percentiles(
        {s: m.momentum_return for s, m in measured.items()}, higher_is_better=True
    )
    trend = percentiles(
        {
            s: (m.trend_conditions_met, (m.close_vs_sma_long + m.sma_short_vs_sma_long) / 2)
            for s, m in measured.items()
        },
        higher_is_better=True,
    )
    volatility = percentiles(
        {s: m.realised_volatility for s, m in measured.items()}, higher_is_better=False
    )
    with_quality = {
        s: m.eligible.fundamentals for s, m in measured.items() if m.quality_missing is None
    }
    if len(with_quality) < MIN_QUALITY_RANKED:
        with_quality = {}  # nothing to rank against: everyone gets the neutral score
    roe_pct = percentiles({s: f.roe for s, f in with_quality.items()}, higher_is_better=True)
    de_pct = percentiles(
        {s: f.debt_to_equity for s, f in with_quality.items()}, higher_is_better=False
    )
    quality = percentiles(
        {s: (roe_pct[s] + de_pct[s]) / 2 for s in with_quality}, higher_is_better=True
    )

    weights = config.weights.normalised()
    rows = []
    for symbol, m in measured.items():
        # Rounded first, so the combined score can be recomputed from the output.
        components = {
            "momentum": _round(momentum[symbol], places),
            "trend": _round(trend[symbol], places),
            "quality": _round(quality.get(symbol, NEUTRAL), places),
            "volatility": _round(volatility[symbol], places),
        }
        combined = sum(weights[c] * components[c] for c in COMPONENTS)
        rows.append((_round(combined, places), symbol, components, m))
    return rows, roe_pct, de_pct


def _maybe_round(value: float | None, places: int) -> float | None:
    return None if value is None else _round(value, places)
