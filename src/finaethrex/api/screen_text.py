"""The screen's per-market words for Research and the symbol page: market ranks, why a
share was or was not selected, and which shares are research only.

Every figure is read from the stored screen result (``screen_runs.result_json``) or the
proposer's logged config: the top N and the minimum per market are never written into
the text. A result from before ranking per market (no ``markets`` or ``market_rank``)
keeps the old wording.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from finaethrex.markets import MARKETS

#: How a market is named in a sentence ("6 of 6 eligible London shares").
MARKET_WORDS = {"LSE": "London", "US": "US"}
PENCE = "GBX"  # excluded for its unit, not because the line cannot be traded


def market_word(market: str | None) -> str:
    return MARKET_WORDS.get(market or "", market or "unknown")


def _per_market(result: Mapping[str, Any], scored: Mapping[str, Any]) -> bool:
    """The result ranks within each market: the newer wording applies."""
    markets = result.get("markets")
    return (
        isinstance(markets, Mapping)
        and isinstance(markets.get(scored.get("market")), Mapping)
        and scored.get("market_rank") is not None
        and result.get("min_per_market") is not None
    )


THIN = "thin_market"  # a market with too few eligible shares to rank this run


def _minimum_eligible(result: Mapping[str, Any]) -> Any:
    found = result.get("min_eligible_per_market")
    if found is None and isinstance(result.get("config"), Mapping):
        found = result["config"].get("min_eligible_per_market")
    return found


def thin_markets(result: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    """(market, eligible, minimum) for each market too thin to rank in this run."""
    markets = result.get("markets")
    if not isinstance(markets, Mapping):
        return []
    return [
        (m, s.get("eligible"), _minimum_eligible(result))
        for m, s in markets.items()
        if isinstance(s, Mapping) and s.get("thin") is True
    ]


def thin_text(market: str, eligible: Any, minimum: Any) -> str:
    """Home's sentence for a market too thin to rank."""
    word = market_word(market)
    below = f", below {minimum}" if minimum is not None else ""
    return (
        f"{word}: only {eligible} shares were eligible{below}, so no new {word} candidates "
        f"this run. Held {word} positions were still reviewed."
    )


def ranked_count(result: Mapping[str, Any]) -> Any:
    """How many shares were ranked overall: the eligible ones, less any of a thin market."""
    rows = result.get("scored")
    if isinstance(rows, list) and any(
        isinstance(r, Mapping) and r.get("not_ranked_reason") for r in rows
    ):
        return sum(1 for r in rows if isinstance(r, Mapping) and r.get("rank") is not None)
    return result.get("eligible_count")


def not_selected(scored: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """Why an eligible share was not sent to the analyst."""
    rank, eligible, top_n = scored.get("rank"), ranked_count(result), result.get("top_n")
    if scored.get("not_ranked_reason") == THIN:
        found = next((t for t in thin_markets(result) if t[0] == scored.get("market")), None)
        more = ""
        if found is not None:
            below = f", below {found[2]}" if found[2] is not None else ""
            more = f" Only {found[1]} {market_word(found[0])} shares were eligible{below}."
        return f"Not ranked: too few eligible shares this run.{more}"
    k = result.get("min_per_market")
    if scored.get("displaced"):
        mine = scored.get("market")
        others = [
            market_word(m)
            for m, s in (result.get("markets") or {}).items()
            if m != mine and isinstance(s, Mapping) and s.get("by_minimum")
        ]
        whose = " or ".join(others) if others else "another market's"
        return (
            f"Ranked {rank} of {eligible} overall, within the top {top_n}, but its place went "
            f"to a {whose} share selected to meet the minimum of {k} per market."
        )
    if not _per_market(result, scored):
        return f"Ranked {rank} of {eligible} eligible; only the top {top_n} go to the analyst."
    market = scored.get("market")
    in_market = result["markets"][market].get("eligible")
    return (
        f"Ranked {scored.get('market_rank')} of {in_market} eligible {market_word(market)} "
        f"shares ({rank} of {eligible} overall). The top {top_n} overall go to the analyst, "
        f"with at least {k} from each market."
    )


def rank_note(scored: Mapping[str, Any], result: Mapping[str, Any]) -> str | None:
    """The rank cell's note: not ranked in a thin market, or selected only to meet its
    market's minimum."""
    if scored.get("not_ranked_reason") == THIN:
        return "not ranked in its market: too few eligible"
    if scored.get("selected_by") != "market_minimum":
        return None
    k = result.get("min_per_market")
    return f"selected to meet the minimum of {k} {market_word(scored.get('market'))} shares"


def selected_text(scored: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """Why a share was sent to the analyst, for the symbol page's stages."""
    if not _per_market(result, scored):
        return f"Selected, rank {scored.get('rank')}."
    market = scored.get("market")
    word = market_word(market)
    ranks = (
        f"ranked {scored.get('market_rank')} of {result['markets'][market].get('eligible')} "
        f"eligible {word} shares ({scored.get('rank')} of {ranked_count(result)} overall)."
    )
    if scored.get("selected_by") == "market_minimum":
        k = result.get("min_per_market")
        return f"Selected to meet the minimum of {k} {word} shares: {ranks}"
    return f"Selected, {ranks}"


def rank_phrase(symbol: str, scored: Mapping[str, Any]) -> str:
    """ "<symbol> ranked ..." for the score bars' summary, from the scored row alone."""
    if scored.get("not_ranked_reason") == THIN:
        return f"{symbol} was not ranked: too few eligible shares this run"
    if scored.get("market_rank") is None:
        return f"{symbol} ranked {scored.get('rank')}"
    word = market_word(scored.get("market"))
    text = (
        f"{symbol} ranked {scored['market_rank']} among {word} shares "
        f"({scored.get('rank')} overall)"
    )
    if scored.get("selected_by") == "market_minimum":
        text += f", selected to meet the minimum of {word} shares"
    elif scored.get("displaced"):
        text += ", displaced by another market's minimum"
    return text


def history_note(scored: Mapping[str, Any]) -> str:
    """The symbol page's one-word-or-so screen outcome for a run."""
    if scored.get("not_ranked_reason") == THIN:
        return "not ranked: too few eligible in its market"
    if scored.get("selected_by") == "market_minimum":
        return "selected to meet its market's minimum"
    if scored.get("selected"):
        return "selected for the analyst"
    if scored.get("displaced"):
        return "not selected: displaced by another market's minimum"
    return "not selected"


def entry_markets(proposer_config: Any) -> tuple[str, ...]:
    """The markets whose shares the run could propose as entries: the proposer's logged
    ``entry_markets``, or, for a run logged before that switch existed (or with no
    proposer record), every market the platform reads."""
    if isinstance(proposer_config, Mapping):
        found = proposer_config.get("entry_markets")
        if isinstance(found, list | tuple) and all(isinstance(m, str) for m in found):
            return tuple(found)
    return tuple(MARKETS)


def research_only(
    market: str | None,
    currency: str | None,
    exclusion: str | None,
    entry: Collection[str],
) -> str | None:
    """Why a share can be shown but not traded here, or None when nothing stops it.

    - Its market is not among the run's entry markets (US entries switched off, or a
      market we have data for but do not trade).
    - Its screen excluded it for a currency its market is not screened in (a London line
      priced in USD or EUR). Pence (GBX) is a unit to convert, not a reason.
    A share whose market is unknown is not claimed either way."""
    if market is None:
        return None
    word = market_word(market)
    if market not in entry:
        return f"Research only: entries in {word} shares are switched off."
    if exclusion == "currency" and currency and currency != PENCE:
        return (
            f"Research only: {word} lines in {currency} are not screened, so it cannot be "
            "traded here."
        )
    return None
