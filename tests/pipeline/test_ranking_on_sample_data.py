"""Ranking per market (PR 4.4) on the sample data: its one US share is screened in
dollars (PR 4.6) but is alone in a thin market, so the run selects exactly the London
candidates it selected before. A thin
market (too few eligible shares) gets no new candidates, but a position held in it is
still reviewed."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from finaethrex.data import FileDataProvider
from finaethrex.pipeline import PipelineAccount, run_weekly
from finaethrex.risk import Position
from finaethrex.store import RunStatus
from tests.pipeline.helpers import (
    AS_OF,
    CASH,
    CONFIGS,
    SAMPLE,
    T0,
    ZONE,
    Ticker,
    new_store,
    run,
    stub_client,
)

# The candidates the sample data gave before PR 4.4, in rank order.
BEFORE = [
    "BLMX", "TRYD", "SVRD", "GRVN", "QVRN", "KNTO", "WNDL", "CYLD", "ULNX", "FYRN",
    "BRKZ", "MDNA", "CRWX", "ORBX", "NRVQ", "DRVQ", "HMBQ", "PXTR", "HRVZ", "GLTH",
    "OSKV", "FLMB", "TLMZ", "JSPR", "SNTV", "PLNQ",
]  # fmt: skip


def test_the_sample_data_gives_the_same_candidates_with_the_new_fields():
    store = new_store()
    try:
        weekly = run(store)
        r = weekly.run
        assert [c.symbol for c in store.get_candidates(r.id)] == BEFORE
        # London is not thin; the US, with its one eligible share, is, and the note says
        # so with its counts.
        assert weekly.notes == (
            "US: 1 of 1 shares eligible, fewer than the 20 needed to rank the market, so "
            "no new US candidates this run; held US positions are still reviewed",
        )
        result = store.get_screen_run(r.id).result
        assert result["min_per_market"] == 10
        assert result["min_eligible_per_market"] == 20
        assert result["markets"] == {
            "LSE": {
                "as_of": AS_OF.isoformat(),
                "universe": 29,
                "eligible": 26,
                "selected": 26,
                "by_minimum": 0,
                "displaced": 0,
                "thin": False,
            },
            "US": {
                "as_of": AS_OF.isoformat(),
                "universe": 1,
                "eligible": 1,
                "selected": 0,
                "by_minimum": 0,
                "displaced": 0,
                "thin": True,  # 1 eligible, below min_eligible_per_market (20)
            },
        }
        (us_row,) = [row for row in result["scored"] if row["market"] == "US"]
        assert (us_row["symbol"], us_row["rank"], us_row["selected"]) == ("QXDL.US", None, False)
        assert us_row["not_ranked_reason"] == "thin_market"
        for row in result["scored"]:
            if row["market"] == "US":
                continue
            assert (row["market_rank"], row["selected_by"], row["displaced"]) == (
                row["rank"],
                "score",
                False,
            )
    finally:
        store.conn.close()


def test_a_position_held_in_a_thin_market_is_still_reviewed():
    # London has 26 eligible shares in the sample data; a threshold of 30 makes it thin.
    store = new_store()
    try:
        held = Position("QVRN", 100, Decimal("6.00"), "GBP")
        store.add_snapshot(
            taken_at=T0 - timedelta(hours=1),
            currency="GBP",
            cash=CASH,
            equity=CASH + held.last_price * held.qty,
            positions=(held,),
            markets={"QVRN": "LSE"},
        )
        configs = replace(CONFIGS, screener=replace(CONFIGS.screener, min_eligible_per_market=30))
        weekly = run_weekly(
            store,
            FileDataProvider(SAMPLE),
            stub_client(),
            configs,
            PipelineAccount(store, ZONE, None),
            as_of=AS_OF,
            analyst="stub",
            data_dir=str(SAMPLE),
            rerun=False,
            clock=Ticker(),
        )
        r = weekly.run
        assert (
            "LSE: 26 of 29 shares eligible, fewer than the 30 needed to rank the market, so "
            "no new LSE candidates this run; held LSE positions are still reviewed"
        ) in weekly.notes
        assert store.get_run(r.id).status is RunStatus.SUCCEEDED
        result = store.get_screen_run(r.id).result
        assert result["markets"]["LSE"]["thin"] is True
        assert result["markets"]["LSE"]["eligible"] == 26
        assert result["markets"]["LSE"]["selected"] == 0
        assert not any(s["selected"] for s in result["scored"])
        # no new candidates, but the holding is still a subject and is reviewed
        candidates = store.get_candidates(r.id)
        assert [(c.symbol, c.origin, c.market) for c in candidates] == [("QVRN", "held", "LSE")]
        reviews = [a for a in store.get_analyses(r.id) if a.symbol == "QVRN"]
        assert reviews and {a.mode for a in reviews} == {"review"}
        assert all(p.order.intent == "exit" for p in store.get_proposals(r.id))  # no entries
    finally:
        store.conn.close()
