"""Writing a screen result to the store."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from finaethrex.screener import candidate_scores, record_screen, screen
from finaethrex.screener.config import canonical_hash
from finaethrex.store import Store, StoreError, connect, migrate
from tests.screener.helpers import AS_OF, config, universe

NOW = datetime(2026, 11, 28, 7, 0, tzinfo=UTC)


@pytest.fixture
def store():
    conn = connect(":memory:")
    migrate(conn, NOW)
    yield Store(conn)
    conn.close()


@pytest.fixture(scope="module")
def result():
    return screen(universe(), AS_OF, config())


def test_writes_the_full_result_and_the_selected_candidates(store, result):
    run = store.start_run(NOW)
    screen_run, candidates = record_screen(store, run.id, result, NOW)

    assert screen_run.as_of == AS_OF
    assert screen_run.config_hash == result.config_hash
    assert screen_run.result == result.to_dict()  # every exclusion and every score
    assert len(screen_run.result["excluded"]) == 8
    assert len(screen_run.result["scored"]) == 14
    assert store.get_screen_run(run.id) == screen_run

    assert [c.symbol for c in candidates] == ["MOMO", "EDGEHIST", "CALM", "NEGEQ", "NOFUN"]
    assert store.get_candidates(run.id) == candidates
    for c, item in zip(candidates, result.selected, strict=True):
        assert c.currency == "GBP"
        assert c.market == item.market == "LSE"  # the instrument's, set by the data layer
        assert c.scores == candidate_scores(result, item)
        assert c.scores["rank"] == item.rank
        assert c.scores["as_of"] == "2026-11-27"
        assert c.scores["config_hash"] == result.config_hash
        assert (c.scores["market_rank"], c.scores["selected_by"]) == (item.rank, "score")
        assert c.scores["displaced"] is False


def test_the_stored_result_carries_the_markets_and_each_place(store, result):
    run = store.start_run(NOW)
    screen_run, _ = record_screen(store, run.id, result, NOW)
    stored = store.get_screen_run(run.id).result
    assert stored["min_per_market"] == 2
    assert stored["markets"] == {
        "LSE": {
            "as_of": "2026-11-27",
            "universe": 22,
            "eligible": 14,
            "selected": 5,
            "by_minimum": 0,
            "displaced": 0,
            "thin": False,
        }
    }
    for row in stored["scored"]:
        assert row["market_rank"] == row["rank"]
        assert row["selected_by"] == ("score" if row["rank"] <= 5 else None)
        assert row["displaced"] is False
        assert row["not_ranked_reason"] is None


def test_quality_missing_flag_reaches_the_candidate(store, result):
    run = store.start_run(NOW)
    _, candidates = record_screen(store, run.id, result, NOW)
    nofun = {c.symbol: c for c in candidates}["NOFUN"]
    assert nofun.scores["flags"] == ["quality_missing"]
    assert nofun.scores["quality_missing_reason"] == "no_fundamentals"
    assert nofun.scores["components"]["quality"] == 0.5


def test_nothing_is_written_if_any_write_fails(store, result):
    run = store.start_run(NOW)
    store.add_candidate(run.id, "CALM", "GBP", {}, NOW, market="LSE")  # will clash with the screen
    with pytest.raises(StoreError, match="UNIQUE"):
        record_screen(store, run.id, result, NOW)
    with pytest.raises(StoreError, match="no screen run"):
        store.get_screen_run(run.id)
    assert [c.symbol for c in store.get_candidates(run.id)] == ["CALM"]


def test_one_screen_per_run(store, result):
    run = store.start_run(NOW)
    record_screen(store, run.id, result, NOW)
    with pytest.raises(StoreError, match="UNIQUE"):
        record_screen(store, run.id, result, NOW)
    assert len(store.get_candidates(run.id)) == 5


def test_empty_selection_still_records_the_screen(store):
    only_excluded = [i for i in universe() if i.symbol in ("USDCO", "YOUNG")]
    result = screen(only_excluded, AS_OF, config())
    run = store.start_run(NOW)
    screen_run, candidates = record_screen(store, run.id, result, NOW)
    assert candidates == ()
    assert {e["code"] for e in screen_run.result["excluded"]} == {
        "currency",
        "insufficient_history",
    }


# the config is logged, not only its hash -----------------------------------------------


def test_the_config_is_logged_with_the_result(store, result):
    run = store.start_run(NOW)
    screen_run, _ = record_screen(store, run.id, result, NOW)
    logged = screen_run.result["config"]
    assert logged == config().canonical()
    assert canonical_hash(logged) == screen_run.config_hash == config().config_hash()
    markets = logged["fields"]["markets"]["fields"]
    london = markets["LSE"]["fields"]["thresholds"]["fields"]["GBP"]["fields"]
    assert london["min_price"] == {"decimal": str(config().thresholds("LSE", "GBP").min_price)}
    holidays = logged["fields"]["lse_holidays"]["seq"]
    assert len(holidays) == len(config().lse_holidays)


def test_a_result_whose_config_does_not_match_its_hash_is_refused(store, result):
    run = store.start_run(NOW)
    tampered = replace(result, config=config(top_n=1, min_per_market=0).canonical())
    with pytest.raises(ValueError, match="config does not match its hash"):
        record_screen(store, run.id, tampered, NOW)
    with pytest.raises(StoreError, match="no screen run"):
        store.get_screen_run(run.id)
    assert store.get_candidates(run.id) == ()
