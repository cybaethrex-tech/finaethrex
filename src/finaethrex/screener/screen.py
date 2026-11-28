"""The screen: universe + as_of + config -> ScreenResult. Pure: no I/O, no clock.

Steps:

1. Calendar coverage. ``as_of`` and the start of the lookback window must both fall
   in years with at least one listed holiday. An empty year means the holiday list is
   stale, not that the market never closed, so the screen raises
   :class:`ScreenerInputError` rather than miscount trading days.
2. Universe checks. Duplicate symbols, or more than ``max_bad_data_pct`` of the
   universe with structurally bad data, mean the feed itself is broken: raise
   :class:`ScreenerInputError` and produce no result.
3. Per instrument: drop everything after ``as_of``, check what is left (``bad_data``),
   then run the eligibility filters in order. The first failure is the reason.
4. Raw values for each eligible instrument, then each component as a percentile
   across the eligible universe:

   * momentum: higher ``momentum_return`` is better.
   * trend: more conditions met (close above the long average; short average above
     the long) is better; within the same count, a higher mean distance is better.
   * quality: the mean of the ROE percentile (higher is better) and the debt-to-equity
     percentile (lower is better), ranked again across instruments that have both.
     An instrument without usable fundamentals gets the neutral 0.5 and a
     ``quality_missing`` flag with the reason: missing data is neither rewarded nor
     counted as zero.
   * volatility: lower realised volatility is better.

5. Combined score: the weighted average of the components. Ranked by the combined
   score rounded to ``score_precision`` (descending), ties broken by symbol; the
   first ``top_n`` are selected.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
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
    QualityMissing,
    RawValues,
    ScoredInstrument,
    ScreenResult,
)
from finaethrex.screener.ranking import percentiles
from finaethrex.screener.validate import BadData, ScreenerInputError, check_symbol, known_data

NEUTRAL = 0.5


@dataclass(frozen=True)
class _Eligible:
    symbol: str
    currency: str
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


def _round(value: float, places: int) -> float:
    return round(value, places) + 0.0  # + 0.0 turns -0.0 into 0.0


def _plain(value: Decimal) -> Decimal:
    """A Decimal the store can hold exactly in plain notation (no positive exponent)."""
    return value.quantize(Decimal(1)) if value.as_tuple().exponent > 0 else value


def lookback_start(calendar: TradingCalendar, as_of: date, config: ScreenerConfig) -> date:
    """The first trading day of the longest window the screen looks back over.

    ``min_history_bars`` is at least every bar window (validated in the config), so
    the longer of it and the gap lookback covers everything the screen reads.
    """
    e = config.eligibility
    return calendar.window_start(as_of, max(e.min_history_bars, e.gap_lookback_trading_days))


def _check_holiday_coverage(calendar: TradingCalendar, as_of: date, config: ScreenerConfig) -> None:
    start = lookback_start(calendar, as_of, config)
    for what, day in (("as_of", as_of), ("the start of the lookback window", start)):
        if day.year not in calendar.years_covered:
            raise ScreenerInputError(
                f"no holidays are listed for {day.year}, the year of {what} ({day}): "
                "the holiday list in the config is stale; add that year's closures"
            )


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
        momentum_return=metrics.momentum_return(closes, s.momentum_lookback, s.momentum_skip),
        sma_short=sma_short,
        sma_long=sma_long,
        close_vs_sma_long=metrics.ratio_minus_one(last, sma_long),
        sma_short_vs_sma_long=metrics.ratio_minus_one(sma_short, sma_long),
        trend_conditions_met=int(last > sma_long) + int(sma_short > sma_long),
        realised_volatility=metrics.realised_volatility(closes, s.vol_window),
        quality_missing=missing,
    )


def screen(universe: Iterable[Instrument], as_of: date, config: ScreenerConfig) -> ScreenResult:
    """Screen ``universe`` as it was knowable on ``as_of``. Same input, same output."""
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise ScreenerInputError("as_of must be a date")
    if not isinstance(config, ScreenerConfig):
        raise ScreenerInputError("config must be a ScreenerConfig")
    calendar = TradingCalendar(config.holidays)
    _check_holiday_coverage(calendar, as_of, config)
    instruments = _check_universe(universe)

    excluded: list[Exclusion] = []
    eligible: list[_Eligible] = []
    bad = 0
    for instrument in instruments:
        symbol = instrument.symbol
        currency = instrument.currency if isinstance(instrument.currency, str) else ""
        try:
            data = known_data(instrument, as_of, calendar)
        except BadData as exc:
            bad += 1
            excluded.append(Exclusion(symbol, currency, ExclusionCode.BAD_DATA, str(exc)))
            continue
        if not data.bars:
            failure = (
                ExclusionCode.HISTORY,
                f"0 bars on or before as_of, need {config.eligibility.min_history_bars}",
                0,
            )
        else:
            failure = first_failure(
                FilterInput(instrument.currency, data.bars, as_of, config, calendar)
            )
        if failure is not None:
            code, detail, value = failure
            if isinstance(value, Decimal):
                value = _plain(value)
            excluded.append(Exclusion(symbol, currency, code, detail, value))
            continue
        eligible.append(_Eligible(symbol, instrument.currency, data.bars, data.fundamentals))

    if Decimal(bad) * 100 > config.max_bad_data_pct * len(instruments):
        raise ScreenerInputError(
            f"{bad} of {len(instruments)} instruments have bad data, more than "
            f"{config.max_bad_data_pct}%: the data feed looks broken"
        )

    places = config.score_precision
    measured = {m.eligible.symbol: m for m in (_measure(item, config) for item in eligible)}
    scored = _score(measured, config)
    return ScreenResult(
        as_of=as_of,
        config_hash=config.config_hash(),
        universe_size=len(instruments),
        top_n=config.top_n,
        scored=scored,
        excluded=tuple(sorted(excluded, key=lambda x: x.symbol)),
        weights={c: _round(w, places) for c, w in config.weights.normalised().items()},
    )


def _score(measured: dict[str, _Measured], config: ScreenerConfig) -> tuple[ScoredInstrument, ...]:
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

    rows.sort(key=lambda r: (-r[0], r[1]))
    out = []
    for i, (combined, symbol, components, m) in enumerate(rows):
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
        )
        out.append(
            ScoredInstrument(
                symbol=symbol,
                currency=m.eligible.currency,
                rank=i + 1,
                selected=i < config.top_n,
                combined=combined,
                components=components,
                raw=raw,
                quality_missing=m.quality_missing,
            )
        )
    return tuple(out)


def _maybe_round(value: float | None, places: int) -> float | None:
    return None if value is None else _round(value, places)
