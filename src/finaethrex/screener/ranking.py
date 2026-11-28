"""Percentile ranks across the eligible universe.

A percentile is in [0, 1]: (average rank - 1) / (n - 1), where rank 1 is the worst.
Equal keys share their average rank, so equal values always get equal percentiles and
the result never depends on input order. A universe of one scores 1.0.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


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
