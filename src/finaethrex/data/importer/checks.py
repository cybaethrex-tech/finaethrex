"""Checks on one symbol's download that fail the whole symbol, whatever the provider.

A bad bar is not dropped here: a dropped bar leaves a quiet gap and shifts every average
over it. The symbol is skipped for this download instead, with the reason recorded, so
the problem is visible and nothing built on the bad bar is ever written.
"""

from __future__ import annotations

from decimal import Decimal

from finaethrex.data.importer.sources import Download, RateDownload, SourceError

DEFAULT_MAX_DAILY_MOVE_PCT = Decimal(60)
# GBPUSD's largest one-day move in decades was about 8% (24 June 2016). A bigger jump
# between two rates in a row is a data error, not a market move.
MAX_RATE_MOVE_PCT = Decimal(10)


def check_moves(download: Download, max_move_pct: Decimal) -> None:
    """Raise SourceError if the traded close moves more than ``max_move_pct`` percent
    between two bars in a row.

    A split date is no exception. The provider's history is already split-adjusted, so a
    correct split leaves no jump on its date; a jump there means the adjustment is missing
    and every earlier bar is in the wrong units.
    """
    splits = set(download.split_dates)
    limit = max_move_pct / 100
    bars = download.bars
    for prev, bar in zip(bars, bars[1:], strict=False):
        move = Decimal(bar["close"]) / Decimal(prev["close"]) - 1
        if abs(move) <= limit:
            continue
        where = (
            "on a split date: the split adjustment is missing"
            if bar["date"] in splits
            else "with no split that day"
        )
        raise SourceError(
            f"{download.symbol}: the close moved {move * 100:+.1f}% in one day on "
            f"{bar['date']} ({prev['close']} to {bar['close']}), more than "
            f"{max_move_pct:g}%, {where}; skipped as bad data"
        )


def check_rate_moves(download: RateDownload, max_move_pct: Decimal = MAX_RATE_MOVE_PCT) -> None:
    """Raise SourceError if the rate moves more than ``max_move_pct`` percent between
    two rates in a row."""
    limit = max_move_pct / 100
    rows = download.rows
    for prev, row in zip(rows, rows[1:], strict=False):
        move = Decimal(row["rate"]) / Decimal(prev["rate"]) - 1
        if abs(move) > limit:
            raise SourceError(
                f"{download.pair}: the rate moved {move * 100:+.1f}% in one day on "
                f"{row['date']} ({prev['rate']} to {row['rate']}), more than "
                f"{max_move_pct:g}%; refused as bad data"
            )
