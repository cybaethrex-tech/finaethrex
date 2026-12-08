"""The run funnel per market on Home (docs/design/screening-per-market.md, 10.3).

Read-only. The screen's figures come from the stored result (``markets``, written by the
screener since PR 4.4); what was analysed from the analyst's outcomes joined to
``candidates.market``; what was proposed from ``proposals.market``; what passed from
each proposal's latest verdict, as in the run panel's gate count. A run screened before
the result carried ``markets`` has no funnel per market: Home shows the single one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from finaethrex.api import queries
from finaethrex.markets import MARKETS
from finaethrex.risk import Decision
from finaethrex.store import Analysis, Proposal, Store

UNKNOWN = "unknown"  # a row written before the market columns (migration 0011)
NOT_ANALYSED = "budget_exhausted"  # the analyst's budget ran out before it was reached


@dataclass(frozen=True)
class FunnelRow:
    market: str
    as_of: date | None  # the market's own data date
    universe: int | None  # None: not in the stored screen result (an unknown market)
    eligible: int | None
    selected: int | None
    by_minimum: int | None  # of ``selected``, picked only to meet the minimum per market
    analysed: int  # screened candidates with an analyst outcome, budget skips left out
    agreed_buy: int
    proposed: int  # entries
    passed: int  # entries whose latest verdict is PASS
    # Too few eligible to be ranked (PR 4.4): none of its shares was selected.
    thin: bool = False
    min_eligible: int | None = None  # the screen's min_eligible_per_market, when stored


def screen_markets(result: Any) -> Mapping[str, Any] | None:
    """The stored screen result's figures per market; None for an older result."""
    if not isinstance(result, Mapping):
        return None
    markets = result.get("markets")
    return markets if isinstance(markets, Mapping) and markets else None


def ordered(markets: Iterable[str]) -> list[str]:
    """The platform's market order (London first), then any other code, then unknown."""
    seen = set(markets)
    known = [m for m in MARKETS if m in seen]
    rest = sorted(m for m in seen if m not in MARKETS and m != UNKNOWN)
    return known + rest + ([UNKNOWN] if UNKNOWN in seen else [])


def by_market(counts: Mapping[str, int]) -> str:
    """ "LSE 5, US 4", in the platform's market order."""
    return ", ".join(f"{m} {counts[m]}" for m in ordered(counts))


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def market_funnel(
    store: Store,
    run_id: int,
    result: Any,
    proposals: Iterable[Proposal],
    outcomes: Iterable[Analysis],
) -> tuple[FunnelRow, ...] | None:
    markets = screen_markets(result)
    if markets is None:
        return None
    candidates = {c.id: c for c in store.get_candidates(run_id)}
    analysed: Counter[str] = Counter()
    agreed_buy: Counter[str] = Counter()
    for a in outcomes:
        c = candidates.get(a.candidate_id)
        if c is None or c.origin == "held" or a.outcome == NOT_ANALYSED:
            continue  # the funnel follows screened symbols; held reviews are not in it
        m = c.market or UNKNOWN
        analysed[m] += 1
        agreed_buy[m] += a.outcome in ("agreed", None) and a.verdict == "buy"
    proposed: Counter[str] = Counter()
    passed: Counter[str] = Counter()
    for p in proposals:
        if p.order.intent != "entry":
            continue
        m = p.market or UNKNOWN
        proposed[m] += 1
        latest = queries.latest_verdict(store, p.id)
        passed[m] += latest is not None and latest.decision is Decision.PASS
    rows = []
    for m in ordered({*markets, *analysed, *proposed}):
        s = markets.get(m)
        s = s if isinstance(s, Mapping) else {}
        rows.append(
            FunnelRow(
                market=m,
                as_of=_day(s.get("as_of")),
                universe=_int(s.get("universe")),
                eligible=_int(s.get("eligible")),
                selected=_int(s.get("selected")),
                by_minimum=_int(s.get("by_minimum")),
                analysed=analysed[m],
                agreed_buy=agreed_buy[m],
                proposed=proposed[m],
                passed=passed[m],
                thin=s.get("thin") is True,
                min_eligible=_int(result.get("min_eligible_per_market")),
            )
        )
    return tuple(rows)
