"""Ranking within each market and the combined top N with a minimum per market.

Design: docs/design/screening-per-market.md, section 5 (decisions 3, 4 and 5).

Until PR 4.6 the currency filter excludes every US share priced in dollars, so the
screen-level tests here give their US instruments a GBP price currency. That is only a
way to get US instruments past today's filter; the screener does not check it.
"""

import itertools
import random
from dataclasses import replace
from datetime import date, timedelta

import pytest

from finaethrex.screener import Instrument, MarketSummary, SelectedBy, screen
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.ranking import select
from finaethrex.store.codec import decode_json, encode_json
from tests.screener.helpers import AS_OF, by_symbol, config, universe

SCORE, MINIMUM = SelectedBy.SCORE, SelectedBy.MARKET_MINIMUM

# Fixture instruments with no deliberate gap or staleness, so they stay eligible when
# their bars are moved onto US trading days.
CLEAN = ("MOMO", "DOWN", "CHOP", "CALM", "NOFUN", "NOROE", "NEGEQ", "FUTFUN", "TIEA")


def us_days(end: date, count: int) -> list[date]:
    cal = TradingCalendar(config().us_holidays)
    days, day = [], end
    while len(days) < count:
        if cal.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def us_clone(symbol: str, as_symbol: str | None = None) -> Instrument:
    """A London fixture instrument's bars and fundamentals, as a US share."""
    inst = by_symbol(symbol)
    days = us_days(AS_OF, len(inst.bars))
    bars = tuple(replace(b, date=d) for b, d in zip(inst.bars, days, strict=True))
    return replace(inst, symbol=as_symbol or f"{symbol}.US", bars=bars, market="US")


def summary(as_of, universe, eligible, selected, by_minimum=0, displaced=0):
    return MarketSummary(as_of, universe, eligible, selected, by_minimum, displaced)


def by_sym(result):
    return {s.symbol: s for s in result.scored}


# 5.1 percentiles within each market ----------------------------------------------------


def test_adding_us_shares_changes_no_london_score_and_vice_versa():
    us = [us_clone(s) for s in CLEAN]
    lse_only = screen(universe(), AS_OF, config())
    us_only = screen(us, AS_OF, config())
    both = by_sym(screen((*universe(), *us), AS_OF, config(top_n=40)))
    assert len(lse_only.scored) == 14 and len(us_only.scored) == len(CLEAN)
    for alone in (*lse_only.scored, *us_only.scored):
        mixed = both[alone.symbol]
        assert (mixed.components, mixed.combined, mixed.raw) == (
            alone.components,
            alone.combined,
            alone.raw,
        )
        assert mixed.market_rank == alone.rank  # its place within its own market


def test_each_market_scores_on_its_own_figures():
    # The US has only MOMO's and DOWN's figures, so each is best or worst there.
    us = [us_clone("MOMO"), us_clone("DOWN")]
    s = by_sym(screen((*universe(), *us), AS_OF, config(top_n=40)))
    assert s["MOMO.US"].components["momentum"] == 1.0
    assert s["DOWN.US"].components["momentum"] == 0.0
    assert s["MOMO.US"].components["trend"] == 1.0
    assert (s["MOMO.US"].market_rank, s["DOWN.US"].market_rank) == (1, 2)


def test_quality_is_neutral_in_a_market_with_fewer_than_two_to_rank():
    # One US share with fundamentals: nothing to rank it against within the US.
    us = [us_clone("MOMO"), us_clone("NOFUN")]
    s = by_sym(screen((*universe(), *us), AS_OF, config(top_n=40)))
    assert s["MOMO.US"].components["quality"] == 0.5
    assert s["MOMO.US"].raw.roe_percentile is None
    assert s["MOMO"].components["quality"] != 0.5  # London still ranks its own


# 5.2 the selection, on the screen -------------------------------------------------------


def test_with_only_london_eligible_the_selection_is_the_plain_top_n():
    usd = replace(us_clone("MOMO"), currency="USD")  # excluded for its currency until 4.6
    result = screen((*universe(), usd), AS_OF, config())
    assert [s.symbol for s in result.selected] == ["MOMO", "EDGEHIST", "CALM", "NEGEQ", "NOFUN"]
    for s in result.scored:
        assert s.selected == (s.rank <= 5)
        assert s.selected_by == (SCORE if s.rank <= 5 else None)
        assert s.market_rank == s.rank and not s.displaced
    assert result.min_per_market == 2
    assert result.markets == {
        "LSE": summary(AS_OF, 22, 14, 5),
        "US": summary(AS_OF, 1, 0, 0),
    }


def test_a_market_summary_carries_its_markets_date():
    us_date = date(2026, 11, 25)
    usd = replace(us_clone("MOMO"), currency="USD")
    result = screen((*universe(), usd), date(2026, 11, 26), config(), market_dates={"US": us_date})
    assert result.markets["US"].as_of == us_date
    assert result.markets["LSE"].as_of == date(2026, 11, 26)


def test_the_minimum_brings_in_a_weak_market_and_displaces_the_lowest_of_the_top_n():
    # Two identical US shares: every US percentile is 0.5, so neither is in the top 5.
    us = [us_clone("CHOP", "AAA.US"), us_clone("CHOP", "BBB.US")]
    result = screen((*universe(), *us), AS_OF, config(top_n=5, min_per_market=2))
    s = by_sym(result)
    assert s["AAA.US"].combined == s["BBB.US"].combined == 0.5
    assert s["AAA.US"].rank > 5 and s["BBB.US"].rank > 5
    assert [x.symbol for x in result.selected] == ["MOMO", "EDGEHIST", "CALM", "AAA.US", "BBB.US"]
    assert (s["AAA.US"].selected_by, s["BBB.US"].selected_by) == (MINIMUM, MINIMUM)
    assert (s["AAA.US"].market_rank, s["BBB.US"].market_rank) == (1, 2)
    assert [x.symbol for x in result.scored if x.displaced] == ["NEGEQ", "NOFUN"]
    assert not s["NEGEQ"].selected and s["NEGEQ"].selected_by is None
    assert [x.rank for x in result.scored] == list(range(1, len(result.scored) + 1))
    assert result.markets["US"] == summary(AS_OF, 2, 2, 2, by_minimum=2)
    assert result.markets["LSE"] == summary(AS_OF, 22, 14, 3, displaced=2)
    # With no minimum the plain top 5 stands.
    plain = screen((*universe(), *us), AS_OF, config(top_n=5, min_per_market=0))
    assert [x.symbol for x in plain.selected] == ["MOMO", "EDGEHIST", "CALM", "NEGEQ", "NOFUN"]


def test_to_dict_carries_the_new_fields():
    us = [us_clone("CHOP", "AAA.US"), us_clone("CHOP", "BBB.US")]
    result = screen((*universe(), *us), AS_OF, config(top_n=5, min_per_market=2))
    data = decode_json(encode_json(result.to_dict(), "result"))
    assert data["min_per_market"] == 2
    assert data["markets"]["US"] == {
        "as_of": "2026-11-27",
        "universe": 2,
        "eligible": 2,
        "selected": 2,
        "by_minimum": 2,
        "displaced": 0,
    }
    rows = {r["symbol"]: r for r in data["scored"]}
    assert (rows["AAA.US"]["market_rank"], rows["AAA.US"]["selected_by"]) == (1, "market_minimum")
    assert (rows["MOMO"]["selected_by"], rows["MOMO"]["displaced"]) == ("score", False)
    assert (rows["NOFUN"]["selected_by"], rows["NOFUN"]["displaced"]) == (None, True)
    assert [r["symbol"] for r in data["scored"]][:3] == ["MOMO", "EDGEHIST", "CALM"]


# 5.2 the selection rule, exactly --------------------------------------------------------


def picks(entries, top_n, k):
    placed = select(entries, top_n, k)
    return {s for s, p in placed.items() if p.selected_by is not None}, placed


def test_each_market_keeps_its_best_k_and_the_rest_go_by_score():
    entries = {
        "A": ("LSE", 0.9),
        "B": ("LSE", 0.8),
        "C": ("LSE", 0.7),
        "D": ("LSE", 0.6),
        "X.US": ("US", 0.5),
        "Y.US": ("US", 0.4),
    }
    chosen, p = picks(entries, 4, 1)
    assert chosen == {"A", "B", "C", "X.US"}
    assert (p["X.US"].selected_by, p["X.US"].rank, p["X.US"].market_rank) == (MINIMUM, 5, 1)
    assert p["D"].displaced and p["D"].selected_by is None and p["D"].rank == 4
    assert p["Y.US"].selected_by is None and not p["Y.US"].displaced
    assert {s: p[s].selected_by for s in "ABC"} == dict.fromkeys("ABC", SCORE)


def test_a_market_with_fewer_than_k_gives_all_and_no_place_is_left_empty():
    entries = {s: ("LSE", 0.9 - i / 10) for i, s in enumerate("ABCDEF")} | {"X.US": ("US", 0.0)}
    chosen, p = picks(entries, 4, 2)
    assert chosen == {"A", "B", "C", "X.US"}  # LSE's 2, the US's only 1, then C by score
    assert p["C"].selected_by is SCORE and p["X.US"].selected_by is MINIMUM


def test_a_market_with_none_eligible_reserves_nothing():
    entries = {s: ("LSE", 0.9 - i / 10) for i, s in enumerate("ABCDEF")}
    chosen, _ = picks(entries, 4, 2)
    assert chosen == {"A", "B", "C", "D"}
    assert select({}, 4, 2) == {}


def test_when_every_market_has_k_in_the_top_n_the_minimum_changes_nothing():
    entries = {
        "A": ("LSE", 0.9),
        "B.US": ("US", 0.85),
        "C": ("LSE", 0.8),
        "D.US": ("US", 0.7),
        "E": ("LSE", 0.6),
    }
    chosen, p = picks(entries, 4, 2)
    assert chosen == {"A", "B.US", "C", "D.US"}
    assert all(x.selected_by in (SCORE, None) and not x.displaced for x in p.values())


def test_ties_go_by_score_then_symbol_across_and_within_markets():
    entries = {"BBB": ("LSE", 0.5), "AAA.US": ("US", 0.5), "CCC": ("LSE", 0.5)}
    _, p = picks(entries, 1, 0)
    assert [s for s in sorted(p, key=lambda s: p[s].rank)] == ["AAA.US", "BBB", "CCC"]
    assert p["AAA.US"].selected_by is SCORE
    _, p = picks(entries, 2, 1)
    assert (p["BBB"].selected_by, p["AAA.US"].selected_by) == (SCORE, SCORE)
    assert p["CCC"].selected_by is None and p["CCC"].market_rank == 2


def test_input_order_does_not_matter():
    rng = random.Random(7)
    entries = {f"S{i}": (rng.choice(["LSE", "US"]), rng.choice([0.1, 0.5, 0.9])) for i in range(30)}
    expected = select(entries, 10, 3)
    for _ in range(5):
        items = list(entries.items())
        rng.shuffle(items)
        assert select(dict(items), 10, 3) == expected


def test_k_times_the_markets_above_top_n_is_refused_by_select():
    with pytest.raises(ValueError, match="min_per_market"):
        select({"A": ("LSE", 0.5)}, 3, 2)


def brute_force(entries, n, k):
    """The best set by the order (-score, symbol) that meets every minimum: of all such
    sets of the right size, the one whose sorted positions are lexicographically
    smallest. Written without the rule, to check it."""
    order = sorted(entries, key=lambda s: (-entries[s][1], s))
    size = min(n, len(order))
    need = {
        m: min(k, sum(1 for e in entries.values() if e[0] == m))
        for m in {e[0] for e in entries.values()}
    }
    best = None
    for combo in itertools.combinations(range(len(order)), size):
        counts = {m: 0 for m in need}
        for i in combo:
            counts[entries[order[i]][0]] += 1
        if all(counts[m] >= need[m] for m in need) and (best is None or combo < best):
            best = combo
    return {order[i] for i in best}


@pytest.mark.parametrize("seed", range(300))
def test_selection_properties_over_random_inputs(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 8)
    k = rng.randint(0, n // 2)
    markets = rng.choice([["LSE"], ["US"], ["LSE", "US"]])
    names = rng.sample([f"{c}{c}" for c in "ABCDEFGHIJ"], rng.randint(0, 10))
    entries = {}
    for name in names:
        market = rng.choice(markets)
        symbol = f"{name}.US" if market == "US" else name
        entries[symbol] = (market, rng.choice([0.1, 0.25, 0.5, 0.75, 0.9]))
    chosen, p = picks(entries, n, k)

    eligible = {m: [s for s in entries if entries[s][0] == m] for m in ("LSE", "US")}
    assert len(chosen) == min(n, len(entries))
    for members in eligible.values():
        assert len(chosen & set(members)) >= min(k, len(members))
        # monotone within a market: everything ranked above a selected one is selected
        for x in members:
            for y in members:
                if x in chosen and p[y].market_rank < p[x].market_rank:
                    assert y in chosen
        assert sorted(p[s].market_rank for s in members) == list(range(1, len(members) + 1))
    top = {s for s in entries if p[s].rank <= n}
    by_min = {s for s in chosen if p[s].selected_by is MINIMUM}
    displaced = {s for s in entries if p[s].displaced}
    assert by_min == chosen - top and displaced == top - chosen
    assert len(by_min) == len(displaced)
    assert {s for s in chosen if p[s].selected_by is SCORE} == chosen & top
    if all(len(top & set(eligible[m])) >= min(k, len(eligible[m])) for m in eligible):
        assert chosen == top
    if entries:
        assert chosen == brute_force(entries, n, k)
