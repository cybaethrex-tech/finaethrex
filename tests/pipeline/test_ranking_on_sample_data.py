"""Ranking per market (PR 4.4) on the sample data: while US shares are still excluded by
the currency filter, the run selects exactly the candidates it selected before."""

from tests.pipeline.helpers import AS_OF, new_store, run

# The candidates the sample data gave before PR 4.4, in rank order.
BEFORE = [
    "BLMX", "TRYD", "SVRD", "GRVN", "QVRN", "KNTO", "WNDL", "CYLD", "ULNX", "FYRN",
    "BRKZ", "MDNA", "CRWX", "ORBX", "NRVQ", "DRVQ", "HMBQ", "PXTR", "HRVZ", "GLTH",
    "OSKV", "FLMB", "TLMZ", "JSPR", "SNTV", "PLNQ",
]  # fmt: skip


def test_the_sample_data_gives_the_same_candidates_with_the_new_fields():
    store = new_store()
    try:
        r = run(store).run
        assert [c.symbol for c in store.get_candidates(r.id)] == BEFORE
        result = store.get_screen_run(r.id).result
        assert result["min_per_market"] == 10
        assert result["markets"] == {
            "LSE": {
                "as_of": AS_OF.isoformat(),
                "universe": 29,
                "eligible": 26,
                "selected": 26,
                "by_minimum": 0,
                "displaced": 0,
            },
            "US": {
                "as_of": AS_OF.isoformat(),
                "universe": 1,
                "eligible": 0,
                "selected": 0,
                "by_minimum": 0,
                "displaced": 0,
            },
        }
        for row in result["scored"]:
            assert (row["market_rank"], row["selected_by"], row["displaced"]) == (
                row["rank"],
                "score",
                False,
            )
    finally:
        store.conn.close()
