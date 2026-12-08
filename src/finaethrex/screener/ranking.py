"""Percentile ranks, and the selection of the combined top N with a minimum per market.

A percentile is in [0, 1]: (average rank - 1) / (n - 1), where rank 1 is the worst.
Equal keys share their average rank, so equal values always get equal percentiles and
the result never depends on input order. A universe of one scores 1.0. The screen takes
percentiles within each market, over that market's eligible instruments only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from finaethrex.markets import MARKETS
from finaethrex.screener.models import SelectedBy


def percentiles(keys: Mapping[str, Any], *, higher_is_better: bool) -> dict[str, float]:
    """Map each symbol to the percentile of its key (any totally ordered values)."""
    n = len(keys)
    if n == 0:
        return {}
    if n == 1:
        return dict.fromkeys(keys, 1.0)
    # Sort by key, then symbol, only to make the grouping below deterministic.
    ordered = sorted(keys, key=lambda s: (keys[s], s), reverse=not higher_is_better)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and keys[ordered[j + 1]] == keys[ordered[i]]:
            j += 1
        average_rank = (i + j) / 2 + 1  # ranks i+1 .. j+1, worst first
        for symbol in ordered[i : j + 1]:
            out[symbol] = (average_rank - 1) / (n - 1)
        i = j + 1
    return out


@dataclass(frozen=True)
class Placement:
    rank: int | None  # 1-based, by (-combined, symbol) across the ranked markets
    market_rank: int | None  # the same order, within the instrument's own market
    selected_by: SelectedBy | None  # None: not selected
    displaced: bool  # in the plain top N, but not selected
    thin: bool  # its market had too few eligible: not ranked (rank None), not selected


def select(
    entries: Mapping[str, tuple[str, float]],
    top_n: int,
    min_per_market: int,
    min_eligible: int,
) -> dict[str, Placement]:
    """Place each symbol, given its ``(market, combined score)``.

    A market with fewer than ``min_eligible`` entries is thin: none of its symbols is
    ranked or selected, and it reserves nothing. The rest are placed as follows.

    The order is (-score, symbol) everywhere: symbols are unique across markets, so it
    is total and does not depend on input order. Each market keeps its best
    ``min(min_per_market, its count)``; the remaining places, up to ``top_n`` in all,
    go to the best of the rest across every market. So every place is filled while
    there are instruments, and a market with fewer than the minimum gives all it has
    (design: docs/design/screening-per-market.md, section 5.2).
    """
    if min_per_market * len(MARKETS) > top_n:
        raise ValueError(f"min_per_market {min_per_market} times the markets exceeds top_n {top_n}")
    counts = Counter(market for market, _ in entries.values())
    thin = {market for market, n in counts.items() if n < min_eligible}
    out = {
        symbol: Placement(None, None, None, displaced=False, thin=True)
        for symbol, (market, _) in entries.items()
        if market in thin
    }
    order = sorted((s for s in entries if s not in out), key=lambda s: (-entries[s][1], s))
    market_rank: dict[str, int] = {}
    per_market: dict[str, int] = {}
    reserved: set[str] = set()
    for symbol in order:
        market = entries[symbol][0]
        per_market[market] = per_market.get(market, 0) + 1
        market_rank[symbol] = per_market[market]
        if market_rank[symbol] <= min_per_market:
            reserved.add(symbol)
    fill = top_n - len(reserved)
    chosen = set(reserved) | set([s for s in order if s not in reserved][: max(fill, 0)])
    top = set(order[:top_n])
    for i, symbol in enumerate(order):
        if symbol not in chosen:
            by = None
        else:
            by = SelectedBy.SCORE if symbol in top else SelectedBy.MARKET_MINIMUM
        out[symbol] = Placement(
            rank=i + 1,
            market_rank=market_rank[symbol],
            selected_by=by,
            displaced=symbol in top and symbol not in chosen,
            thin=False,
        )
    return out
