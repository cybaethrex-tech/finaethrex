"""Research and Home with a screen across two markets (US PR 4.5a).

A run screened London and US shares with top_n 5 and a minimum of 2 per market. Six
London shares rank 1 to 6 overall and two weak US shares rank 7 and 8. The minimum
selects both US shares, so London keeps its top 3 and its ranks 4 and 5 are displaced.
Every symbol is invented. Offline; the store is in memory.
"""

from __future__ import annotations

import html
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock, queries
from finaethrex.store import Store, connect, migrate
from tests.api.helpers import NOW, RUN_AT, login, make_client

AS_OF = date(2026, 11, 27)
LSE = ["ORVA", "ORVB", "ORVC", "ORVD", "ORVE", "ORVF"]
US = ["TALQ.US", "TALR.US"]
SELECTED_BY = {"ORVA": "score", "ORVB": "score", "ORVC": "score"}
SELECTED_BY |= {"TALQ.US": "market_minimum", "TALR.US": "market_minimum"}
DISPLACED = {"ORVD", "ORVE"}


def scored_rows() -> list[dict]:
    rows = []
    for i, symbol in enumerate(LSE + US):
        us = symbol in US
        rows.append(
            {
                "symbol": symbol,
                "currency": "USD" if us else "GBP",
                "market": "US" if us else "LSE",
                "rank": i + 1,
                "market_rank": US.index(symbol) + 1 if us else i + 1,
                "selected": symbol in SELECTED_BY,
                "selected_by": SELECTED_BY.get(symbol),
                "displaced": symbol in DISPLACED,
                "combined": round(0.9 - i * 0.05, 6),
                "components": {},
                "raw": {},
                "flags": [],
                "quality_missing_reason": None,
            }
        )
    return rows


RESULT = {
    "as_of": AS_OF.isoformat(),
    "config_hash": "c0" * 32,
    "universe_size": 10,
    "eligible_count": 8,
    "excluded_count": 2,
    "top_n": 5,
    "min_per_market": 2,
    "markets": {
        "LSE": {
            "as_of": AS_OF.isoformat(),
            "universe": 7,
            "eligible": 6,
            "selected": 3,
            "by_minimum": 0,
            "displaced": 2,
        },
        "US": {
            "as_of": (AS_OF - timedelta(days=1)).isoformat(),
            "universe": 3,
            "eligible": 2,
            "selected": 2,
            "by_minimum": 2,
            "displaced": 0,
        },
    },
    "weights": {},
    "scored": scored_rows(),
    "excluded": [
        {
            "symbol": "CPXL",
            "currency": "USD",
            "market": "LSE",
            "code": "currency",
            "detail": "currency USD is not the base currency GBP",
            "value": "USD",
        },
        {
            "symbol": "MINQ.US",
            "currency": "USD",
            "market": "US",
            "code": "price_below_min",
            "detail": "last close 0.05 is below the minimum 0.10",
            "value": "0.05",
        },
    ],
    "config": {},
}

FAILED = {"verdict": None, "confidence": None, "thesis": None, "invalidation": None}


def outcome(store: Store, candidate_id: int, at, value: str, verdict: str | None = None):
    agreed = value == "agreed"
    return store.add_analysis(
        candidate_id,
        model="claude-opus-5-5",
        prompt="{}",
        response="{}" if agreed else "",
        created_at=at,
        mode="new",
        kind="outcome",
        prompt_hash="ab" * 32 if agreed else None,
        outcome=value,
        failure_reason=None if agreed else "max_tokens_per_run",
        key_risks=["Market"] if agreed else None,
        evidence_ids=["n1"] if agreed else None,
        **(
            {
                "verdict": verdict,
                "confidence": Decimal("0.8"),
                "thesis": "Invented.",
                "invalidation": "Invented.",
            }
            if agreed
            else FAILED
        ),
    )


def mixed_store(*, stopped_by: str | None = "max_tokens_per_run", entry_markets=None) -> Store:
    """The mixed run. ``entry_markets``: the proposer config the run logged (None: no
    proposer run, as before PR 4.3)."""
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, RUN_AT - timedelta(days=1))
    store = Store(conn)
    start = RUN_AT - timedelta(hours=1)
    tick = iter(start + timedelta(seconds=s) for s in range(1, 1000))
    run = store.start_run(start)
    store.add_screen_run(
        run.id, as_of=AS_OF, config_hash="c0" * 32, result=RESULT, created_at=next(tick)
    )
    ids = {}
    for symbol in SELECTED_BY:
        us = symbol in US
        ids[symbol] = store.add_candidate(
            run.id,
            symbol,
            "USD" if us else "GBP",
            {"combined": 0.5},
            next(tick),
            market="US" if us else "LSE",
        ).id
    outcome(store, ids["ORVA"], next(tick), "agreed", "avoid")
    outcome(store, ids["ORVB"], next(tick), "agreed", "avoid")
    agreed_us = outcome(store, ids["TALQ.US"], next(tick), "agreed", "buy")
    outcome(store, ids["ORVC"], next(tick), "budget_exhausted")
    outcome(store, ids["TALR.US"], next(tick), "budget_exhausted")
    store.add_analyst_run(
        run.id,
        model="claude-opus-5-5",
        config_hash="c0" * 32,
        config={},
        subjects=5,
        symbols_called=3,
        calls=6,
        input_tokens=100,
        output_tokens=10,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        estimated_cost=Decimal("0.01"),
        cost_currency="USD",
        stopped_by=stopped_by,
        created_at=next(tick),
    )
    if entry_markets is not None:
        store.add_proposer_run(
            run.id,
            as_of=AS_OF,
            config_hash="cd" * 32,
            config={"entry_markets": entry_markets},
            result={
                "proposals": [],
                "skipped": [
                    {
                        "symbol": "TALQ.US",
                        "analysis_id": agreed_us.id,
                        "reason": "market_not_traded",
                        "detail": "entries in US shares are switched off (entry_markets)",
                    }
                ],
                "needs_attention": [],
            },
            created_at=next(tick),
        )
    store.finish_run(run.id, "succeeded", RUN_AT)
    return store


def page(store: Store, path: str) -> str:
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        response = client.get(path)
        assert response.status_code == 200
        return html.unescape(response.text)


def row(text: str, symbol: str) -> str:
    """The table row of ``symbol`` on a Research page."""
    start = text.index(f'href="/symbols/{symbol}"')
    start = text.rindex("<tr>", 0, start)
    return text[start : text.index("</tr>", start)]


# Research ---------------------------------------------------------------------------------


def test_research_shows_each_market_its_market_rank_and_the_overall_rank():
    text = page(mixed_store(), "/research")
    assert '<th scope="col">Market</th>' in text
    talr = row(text, "TALR.US")
    assert ">US<" in talr and "2 US" in talr and "8 overall" in talr
    orvb = row(text, "ORVB")
    assert ">LSE<" in orvb and "2 LSE" in orvb and "2 overall" in orvb


def test_a_displaced_share_says_its_place_went_to_another_market_not_outside_the_top_n():
    text = page(mixed_store(), "/research")
    for symbol, rank in (("ORVD", 4), ("ORVE", 5)):
        r = row(text, symbol)
        assert "only the top 5 go to the analyst" not in r
        assert (
            f"Ranked {rank} of 8 overall, within the top 5, but its place went to a US share "
            "selected to meet the minimum of 2 per market." in r
        )


def test_a_share_outside_the_top_n_gives_its_rank_in_its_market_and_overall():
    r = row(page(mixed_store(), "/research"), "ORVF")
    assert (
        "Ranked 6 of 6 eligible London shares (6 of 8 overall). The top 5 overall go to the "
        "analyst, with at least 2 from each market." in r
    )


def test_a_share_selected_by_the_minimum_says_so_in_its_rank_cell():
    text = page(mixed_store(), "/research")
    assert "selected to meet the minimum of 2 US shares" in row(text, "TALR.US")
    assert "selected to meet the minimum" not in row(text, "ORVA")


def test_the_currency_exclusion_no_longer_says_pounds_and_a_london_dollar_line_is_research_only():
    text = page(mixed_store(), "/research")
    assert "not priced in pounds" not in text
    cpxl = row(text, "CPXL")
    assert "It is priced in a currency its market is not screened in." in cpxl
    assert "Research only" in cpxl
    assert "London lines in USD are not screened, so no new entry can be made here." in cpxl
    assert "Research only" not in row(text, "MINQ.US")  # excluded on price, still tradable


def test_with_us_entries_switched_off_us_shares_are_research_only():
    text = page(mixed_store(entry_markets=["LSE"]), "/research")
    talq = row(text, "TALQ.US")
    assert "Research only: new entries in US shares are switched off." in talq
    assert "entries in US shares are switched off (entry_markets)" in talq  # the recorded detail
    for symbol in ("TALR.US", "MINQ.US"):
        assert "Research only" in row(text, symbol)
    assert "Research only" not in row(text, "ORVA")


def test_the_status_filter_counts_and_shows_research_only_shares():
    text = page(mixed_store(entry_markets=["LSE"]), "/research?status=research+only")
    assert "Research only (4)" in text  # CPXL, TALQ.US, TALR.US, MINQ.US
    assert "Showing 4 of 10" in text
    assert 'href="/symbols/ORVA"' not in text


def test_why_not_gives_the_displaced_reason():
    store = mixed_store()
    (stage,) = queries.why_not(store, 1, "ORVD")
    assert stage.status == "dropped"
    assert "only the top 5 go to the analyst" not in stage.detail
    assert "within the top 5, but its place went to a US share" in stage.detail
    (stage,) = queries.why_not(store, 1, "ORVF")
    assert "Ranked 6 of 6 eligible London shares (6 of 8 overall)" in stage.detail


# Home: the budget stop -----------------------------------------------------------------------


def test_home_lists_a_budget_stop_with_the_shares_skipped_per_market():
    text = page(mixed_store(), "/")
    assert "The analyst's token budget stopped run #1 early" in text
    assert "1 London and 1 US shares were not analysed." in text
    assert 'href="/research?run=1&status=skipped"' in text


def test_the_budget_counts_are_the_budget_exhausted_rows_per_candidate_market():
    store = mixed_store()
    assert queries.budget_skips(store, 1) == {"LSE": 1, "US": 1}


def test_a_symbol_limit_stop_names_the_symbol_limit():
    text = page(mixed_store(stopped_by="max_symbols_per_run"), "/")
    assert "The analyst's symbol limit stopped run #1 early" in text


def test_no_budget_item_when_the_run_was_not_stopped():
    text = page(mixed_store(stopped_by=None), "/")
    assert "stopped run #1 early" not in text


# The rule for "research only" -----------------------------------------------------------------


ALL = ("LSE", "US")


@pytest.mark.parametrize(
    "market, currency, exclusion, entry, expected",
    [
        ("LSE", "GBP", None, ALL, None),
        ("US", "USD", None, ALL, None),
        ("LSE", "GBP", "price_below_min", ALL, None),
        ("LSE", "USD", "currency", ALL, "London lines in USD are not screened"),
        ("LSE", "EUR", "currency", ALL, "London lines in EUR are not screened"),
        ("LSE", "GBX", "currency", ALL, None),  # pence: a unit problem, not untradable
        ("US", "USD", None, ("LSE",), "new entries in US shares are switched off"),
        ("US", "USD", "illiquid", ("LSE",), "new entries in US shares are switched off"),
        ("XETR", "EUR", None, ALL, "new entries in XETR shares are switched off"),  # new market
        (None, "GBP", "currency", ("LSE",), None),  # unknown market: nothing is claimed
    ],
)
def test_research_only_rule(market, currency, exclusion, entry, expected):
    from finaethrex.api.screen_text import research_only

    got = research_only(market, currency, exclusion, entry)
    if expected is None:
        assert got is None
    else:
        assert got is not None and got.startswith("Research only: ") and expected in got


# A thin market: too few eligible shares to rank, so no new candidates from it ----------------


def thin_store_result() -> dict:
    """The same screen, but with the US below its minimum of eligible shares: its shares
    are not ranked and none is selected (PR #53's thin-market rule)."""
    import copy

    result = copy.deepcopy(RESULT)
    result["min_eligible_per_market"] = 20
    result["markets"]["US"] |= {"thin": True, "selected": 0, "by_minimum": 0}
    result["markets"]["LSE"]["thin"] = False
    for s in result["scored"]:
        if s["market"] == "US":
            s |= {
                "rank": None,
                "market_rank": None,
                "selected": False,
                "selected_by": None,
                "not_ranked_reason": "thin_market",
            }
    return result


def thin_store() -> Store:
    result = thin_store_result()
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, RUN_AT - timedelta(days=1))
    store = Store(conn)
    run = store.start_run(RUN_AT - timedelta(hours=1))
    store.add_screen_run(
        run.id, as_of=AS_OF, config_hash="c0" * 32, result=result, created_at=RUN_AT
    )
    store.finish_run(run.id, "succeeded", RUN_AT)
    return store


def test_research_shows_a_thin_markets_shares_as_not_ranked():
    text = page(thin_store(), "/research")
    r = row(text, "TALQ.US")
    assert "Not ranked: too few eligible shares this run." in r
    assert "Only 2 US shares were eligible, below 20." in r
    assert "only the top 5" not in r and "within the top" not in r
    assert "not ranked in its market: too few eligible" in r  # the rank cell


def test_overall_ranks_count_only_the_ranked_markets():
    # The US shares are eligible but unranked: "overall" counts the 6 ranked London ones.
    r = row(page(thin_store(), "/research"), "ORVF")
    assert "Ranked 6 of 6 eligible London shares (6 of 6 overall)." in r


def test_home_names_the_thin_market_and_how_many_were_eligible():
    text = page(thin_store(), "/")
    assert "No new US candidates in run #1" in text
    assert (
        "US: only 2 shares were eligible, below 20, so no new US candidates this run. "
        "Held US positions were still reviewed." in text
    )
    assert "No new London candidates" not in text


def test_no_thin_market_item_when_every_market_is_ranked():
    assert "No new US candidates" not in page(mixed_store(), "/")


# The symbol page's texts: never "ranked None", and percentiles within the market -------------


def test_the_score_bars_of_a_thin_row_never_say_ranked_none():
    from finaethrex.api import charts

    (talq,) = [s for s in thin_store_result()["scored"] if s["symbol"] == "TALQ.US"]
    summary = charts.score_bars("TALQ.US", talq).summary
    assert "None" not in summary
    assert "TALQ.US was not ranked: too few eligible shares this run" in summary


def test_the_score_bars_give_the_market_rank_and_say_percentiles_are_within_the_market():
    from finaethrex.api import charts

    (talr,) = [s for s in RESULT["scored"] if s["symbol"] == "TALR.US"]
    summary = charts.score_bars("TALR.US", talr, min_per_market=2).summary
    assert summary.startswith(
        "TALR.US ranked 2 among US shares (8 overall), selected to meet the minimum of 2 US shares"
    )
    assert "among this run's eligible stocks in its market" in summary


def test_the_symbol_page_of_a_thin_row_never_says_none():
    text = page(thin_store(), "/symbols/TALQ.US")
    assert "ranked None" not in text and "Ranked None" not in text and "rank None" not in text
    assert "not ranked: too few eligible in its market" in text  # the scores-across-runs note


def test_why_not_says_a_share_was_selected_by_the_minimum():
    (stage, *_rest) = queries.why_not(mixed_store(), 1, "TALR.US")
    assert stage.status == "passed"
    assert (
        "Selected to meet the minimum of 2 US shares: ranked 2 of 2 eligible US shares "
        "(8 of 8 overall)." == stage.detail
    )


def test_the_percentile_glossary_covers_old_and_per_market_runs():
    from finaethrex.api.glossary import GLOSSARY

    text = GLOSSARY["percentile_score"][1]
    assert "within its own market" in text and "all the eligible stocks" in text


def test_old_score_bars_keep_the_old_caption():
    from finaethrex.api import charts

    old = {"symbol": "ORVA", "rank": 1, "combined": 0.9, "components": {}, "raw": {}}
    summary = charts.score_bars("ORVA", old).summary
    assert "best among this run's eligible stocks)." in summary and "in its market" not in summary


# Review of #58 ----------------------------------------------------------------------------


@pytest.mark.parametrize("held, proposed", [(True, False), (False, True)])
def test_a_held_or_proposed_share_is_never_research_only(held, proposed):
    from finaethrex.api.screen_text import research_only

    for args in (("US", "USD", None, ("LSE",)), ("LSE", "USD", "currency", ALL)):
        assert research_only(*args, held=held, proposed=proposed) is None


def with_holdings(store: Store) -> Store:
    """Add held reviews to run 1 (re-opened): TALH.US, a held US share outside the screen,
    and CPXL, the London line in USD the screen excluded, held all the same."""
    run = store.start_run(RUN_AT + timedelta(minutes=1))
    assert run.id == 2
    store.add_screen_run(
        run.id, as_of=AS_OF, config_hash="c0" * 32, result=RESULT, created_at=RUN_AT
    )
    at = RUN_AT + timedelta(minutes=2)
    store.add_candidate(run.id, "TALH.US", "USD", {}, at, market="US", origin="held")
    store.add_candidate(run.id, "CPXL", "USD", {}, at, market="LSE", origin="held")
    store.add_proposer_run(
        run.id,
        as_of=AS_OF,
        config_hash="cd" * 32,
        config={"entry_markets": ["LSE"]},
        result={"proposals": [], "skipped": [], "needs_attention": []},
        created_at=at,
    )
    store.finish_run(run.id, "succeeded", RUN_AT + timedelta(minutes=3))
    return store


def test_held_rows_are_never_marked_research_only():
    text = page(with_holdings(mixed_store(stopped_by=None)), "/research?run=2")
    for symbol in ("TALH.US", "CPXL"):
        assert "held" in row(text, symbol)
        assert "Research only" not in row(text, symbol), symbol
    assert "Research only" in row(text, "TALQ.US")  # not held: still marked


def test_a_displaced_share_with_no_other_market_named_reads_well():
    from finaethrex.api.screen_text import not_selected

    result = {**RESULT, "markets": {"LSE": RESULT["markets"]["LSE"]}}
    (orvd,) = [s for s in RESULT["scored"] if s["symbol"] == "ORVD"]
    text = not_selected(orvd, result)
    assert "a another" not in text
    assert "its place went to a share from another market selected to meet" in text


def test_the_budget_item_lists_only_markets_with_skips():
    from finaethrex.api.workspace import _budget_stop

    store = mixed_store()
    store_skips = queries.budget_skips(store, 1)
    assert store_skips == {"LSE": 1, "US": 1}
    queries_skips = queries.budget_skips
    try:
        queries.budget_skips = lambda _s, _r: {"US": 3}
        (item,) = _budget_stop(store, 1)
    finally:
        queries.budget_skips = queries_skips
    assert item.detail.startswith("3 US shares were not analysed.")


def test_budget_skips_count_each_candidate_once():
    store = mixed_store()
    sql = store.conn.execute
    rows = sql(
        "SELECT count(*) FROM analyses WHERE kind = 'outcome' AND outcome = 'budget_exhausted'"
    ).fetchone()[0]
    assert rows == 2 and sum(queries.budget_skips(store, 1).values()) == 2
    import inspect

    assert "DISTINCT" in inspect.getsource(queries.budget_skips)


def test_one_eligible_share_is_singular():
    from finaethrex.api.screen_text import thin_text

    assert thin_text("US", 1, 20).startswith("US: only 1 share was eligible, below 20")
    result = thin_store_result()
    result["markets"]["US"]["eligible"] = 1
    (talq,) = [s for s in result["scored"] if s["symbol"] == "TALQ.US"]
    from finaethrex.api.screen_text import not_selected

    assert "Only 1 US share was eligible, below 20." in not_selected(talq, result)


def test_the_thin_market_item_has_its_own_kind():
    text = page(thin_store(), "/")
    assert 'class="action action-thin"' in text


def test_the_calendar_not_covered_skip_has_plain_english():
    from finaethrex.api.reasons import plain

    text = plain("skip", "calendar_not_covered")
    assert "no plain-English explanation" not in text
    assert "holiday calendar does not cover the dates needed" in text


def test_the_fx_rate_missing_skip_has_plain_english():
    from finaethrex.api.reasons import plain

    text = plain("skip", "fx_rate_missing")
    assert "no plain-English explanation" not in text and "exchange rate" in text


def with_warnings(store: Store, warnings) -> Store:
    """A second run, now the latest, whose proposer logged ``warnings``."""
    run = store.start_run(RUN_AT + timedelta(minutes=1))
    store.add_screen_run(
        run.id, as_of=AS_OF, config_hash="c0" * 32, result=RESULT, created_at=RUN_AT
    )
    store.add_proposer_run(
        run.id,
        as_of=AS_OF,
        config_hash="cd" * 32,
        config={"entry_markets": ["LSE", "US"]},
        result={"proposals": [], "skipped": [], "needs_attention": [], "warnings": warnings},
        created_at=RUN_AT + timedelta(minutes=2),
    )
    store.finish_run(run.id, "succeeded", RUN_AT + timedelta(minutes=3))
    return store


def test_home_lists_each_proposer_warning_of_the_latest_run():
    # Older runs (and main today) log no warnings key: nothing is shown.
    assert "Proposer warning" not in page(mixed_store(entry_markets=["LSE", "US"]), "/")
    warnings = [
        "no US holidays are listed for 2027: <US entries may be mispriced>",
        "no LSE holidays are listed for 2027",
    ]
    text = page(with_warnings(mixed_store(stopped_by=None), warnings), "/")
    assert text.count('class="action action-warning"') == 2
    assert text.count("Proposer warning in run #2") == 2
    for w in warnings:
        assert w in text  # page() unescapes; the template escaped the angle brackets


@pytest.mark.parametrize(
    "warnings, shown", [("not a list", []), ([1, None, "", "ok"], ["ok"]), ({}, [])]
)
def test_a_malformed_warnings_key_shows_only_its_text_items(warnings, shown):
    from finaethrex.api.workspace import _proposer_warnings

    store = with_warnings(mixed_store(stopped_by=None), warnings)
    assert [a.detail for a in _proposer_warnings(store, 2)] == shown


def test_a_held_share_the_screen_also_scored_is_never_research_only():
    import copy

    result = copy.deepcopy(RESULT)
    result["scored"].append(
        {
            **result["scored"][-1],
            "symbol": "TALS.US",
            "rank": 9,
            "market_rank": 3,
            "selected": False,
            "selected_by": None,
            "displaced": False,
        }
    )
    result["markets"]["US"]["eligible"] = 3
    store = mixed_store(stopped_by=None)
    run = store.start_run(RUN_AT + timedelta(minutes=1))
    store.add_screen_run(
        run.id, as_of=AS_OF, config_hash="c0" * 32, result=result, created_at=RUN_AT
    )
    at = RUN_AT + timedelta(minutes=2)
    store.add_candidate(run.id, "TALS.US", "USD", {}, at, market="US", origin="held")
    store.add_proposer_run(
        run.id,
        as_of=AS_OF,
        config_hash="cd" * 32,
        config={"entry_markets": ["LSE"]},
        result={"proposals": [], "skipped": [], "needs_attention": []},
        created_at=at,
    )
    store.finish_run(run.id, "succeeded", RUN_AT + timedelta(minutes=3))
    text = page(store, "/research?run=2")
    tals = row(text, "TALS.US")
    assert "held" in tals and "Research only" not in tals
    filtered = page(store, "/research?run=2&status=research+only")
    assert 'href="/symbols/TALS.US"' not in filtered
    assert 'href="/symbols/TALQ.US"' in filtered  # an unheld US share is still marked
