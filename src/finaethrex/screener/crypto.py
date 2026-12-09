"""The crypto screen (C2): an eligibility check plus scores for the allowed GBP pairs.

With two to five pairs this is less a ranking than a check (docs/design/crypto.md,
section 2.4): each pair is eligible or excluded with its reason, and carries its scores
for the analyst. Nothing is ranked, stored or shown here.

It reads prices only through :func:`finaethrex.data.crypto.analysis_coins`, so it never
runs on a view-only source (Coinbase: its terms bar AI use; owner, 9 Dec 2026), and a
pair whose figures are stale, failed or from another source is left out with the gate's
reason. Only complete UTC days before today are used: no look-ahead.

    python -m finaethrex.screener.crypto --config config/crypto.toml --data market_data/crypto
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.data.crypto import (
    DEFAULT_MIN_AVG_DAILY_VOLUME_GBP,
    Candle,
    CryptoConfig,
    CryptoConfigError,
    NotForAnalysis,
    analysis_coins,
    load_crypto_config,
)
from finaethrex.screener.metrics import momentum_return, ratio_minus_one, realised_volatility, sma

__all__ = ["DEFAULT_MIN_AVG_DAILY_VOLUME_GBP", "HISTORY_DAYS", "screen_crypto", "main"]

DAYS_PER_YEAR = 365  # crypto trades every day
# The design's starting windows, in days (section 2.4).
MOMENTUM_LOOKBACK, MOMENTUM_SKIP = 180, 7
TREND_SHORT, TREND_LONG = 50, 200
VOLATILITY_WINDOW = 30
VOLUME_WINDOW = 30  # the liquidity floor's window (owner, 9 Dec 2026)
# Closes needed: momentum's start is MOMENTUM_LOOKBACK days before the last day, so one
# more close than days; volatility needs one more close than returns.
HISTORY_DAYS = max(MOMENTUM_LOOKBACK + 1, TREND_LONG, VOLATILITY_WINDOW + 1, VOLUME_WINDOW)


@dataclass(frozen=True)
class PairScreen:
    pair: str
    eligible: bool
    reason: str | None  # why it is excluded; None when eligible
    last_day: date | None = None  # the last complete day used
    avg_daily_volume_gbp: Decimal | None = None  # mean of close * volume, VOLUME_WINDOW days
    momentum: float | None = None
    trend_50: float | None = None  # last close against its 50-day average, minus one
    trend_200: float | None = None
    volatility_30d: float | None = None  # annualised with DAYS_PER_YEAR


@dataclass(frozen=True)
class CryptoScreen:
    at: datetime
    source: str  # the configured source's name in the config
    floor_gbp: Decimal
    pairs: tuple[PairScreen, ...]  # the screen pairs, in the config's order


def screen_crypto(
    folder: Path,
    config: CryptoConfig,
    sources: Mapping[str, Callable[[], Any]],
    now: datetime,
) -> CryptoScreen:
    """Screen the config's screen pairs. Raises NotForAnalysis when the configured source
    is not licensed for analysis: the screen does not run at all then."""
    gate = analysis_coins(folder, config, sources, now)
    yesterday = now.astimezone(UTC).date() - timedelta(days=1)
    results = []
    for pair in config.screen_pairs:
        coin = gate.coins.get(pair)
        if coin is None:
            results.append(PairScreen(pair, False, f"left out: {gate.left_out[pair]}"))
            continue
        assert coin.snapshot is not None
        bars = [c for c in coin.snapshot.candles if c.day <= yesterday]
        results.append(_screen_pair(pair, bars, yesterday, config.min_avg_daily_volume_gbp))
    return CryptoScreen(now, config.source, config.min_avg_daily_volume_gbp, tuple(results))


def _screen_pair(pair: str, bars: Sequence[Candle], yesterday: date, floor: Decimal) -> PairScreen:
    if any(a.day >= b.day for a, b in zip(bars, bars[1:], strict=False)):
        # The file's own order is not trusted: swapped days would give wrong scores.
        return PairScreen(pair, False, "its candles are not in day order, oldest first")
    if not bars or bars[-1].day != yesterday:
        last = bars[-1].day.isoformat() if bars else "none"
        return PairScreen(
            pair, False, f"no candle for {yesterday.isoformat()} (the last is {last})"
        )
    window = bars[-HISTORY_DAYS:]
    if len(window) < HISTORY_DAYS:
        return PairScreen(
            pair,
            False,
            f"needs {HISTORY_DAYS} days of history, has {len(window)}",
            last_day=bars[-1].day,
        )
    if (window[-1].day - window[0].day).days != HISTORY_DAYS - 1:
        return PairScreen(
            pair,
            False,
            f"days are missing in the last {HISTORY_DAYS} days of history",
            last_day=bars[-1].day,
        )
    closes = [b.close for b in window]
    # The owner's floor is the average (9 Dec 2026), not the design's median: one very
    # busy day counts in full.
    traded = [b.close * b.volume for b in window[-VOLUME_WINDOW:]]
    average = sum(traded, Decimal(0)) / VOLUME_WINDOW
    scores = {
        "last_day": window[-1].day,
        "avg_daily_volume_gbp": average,
        # momentum_return counts closes: the close MOMENTUM_LOOKBACK days before the last
        # day is the (MOMENTUM_LOOKBACK + 1)th from the end.
        "momentum": momentum_return(closes, MOMENTUM_LOOKBACK + 1, MOMENTUM_SKIP),
        "trend_50": ratio_minus_one(closes[-1], sma(closes, TREND_SHORT)),
        "trend_200": ratio_minus_one(closes[-1], sma(closes, TREND_LONG)),
        "volatility_30d": realised_volatility(closes, VOLATILITY_WINDOW, DAYS_PER_YEAR),
    }
    if average < floor:
        reason = (
            f"average daily traded value £{average:,.0f} over {VOLUME_WINDOW} days is below "
            f"the floor of £{floor:,.0f}"
        )
        return PairScreen(pair, False, reason, **scores)
    return PairScreen(pair, True, None, **scores)


# the command ------------------------------------------------------------------------------


def main(
    argv: list[str] | None = None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sources: Mapping[str, Callable[[], Any]] | None = None,
) -> int:
    from finaethrex.data.crypto_importer import SOURCES

    sources = SOURCES if sources is None else sources
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("config/crypto.toml"))
    parser.add_argument("--data", type=Path, default=Path("market_data/crypto"))
    args = parser.parse_args(argv)
    try:
        config = load_crypto_config(args.config, sources)
        result = screen_crypto(args.data, config, sources, now())
    except (CryptoConfigError, NotForAnalysis) as exc:
        print(f"refused: {exc}")
        return 2
    print(
        f"Crypto screen at {result.at.isoformat()}, source {result.source}, "
        f"floor £{result.floor_gbp:,.0f}"
    )
    for p in result.pairs:
        if p.momentum is None:
            print(f"{p.pair:<10} excluded: {p.reason}")
            continue
        scores = (
            f"momentum {p.momentum:+.1%}, trend50 {p.trend_50:+.1%}, trend200 {p.trend_200:+.1%}, "
            f"volatility {p.volatility_30d:.0%}, avg traded £{p.avg_daily_volume_gbp:,.0f}"
        )
        state = "eligible" if p.eligible else f"excluded: {p.reason}"
        print(f"{p.pair:<10} {state}; {scores}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
