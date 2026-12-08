"""Home on a stub run over the committed sample data, with names from the file data
source. Lives under tests/pipeline/ because it uses sample_data/ (CLAUDE.md)."""

from finaethrex.api import FixedClock
from finaethrex.data import FileDataProvider
from tests.api.helpers import login, make_client
from tests.api.test_escaping import assert_inert
from tests.pipeline.helpers import SAMPLE, new_store, run
from tests.pipeline.test_stale_held import holding


def home(store) -> str:
    clock = FixedClock(store.get_run(1).finished_at)
    with make_client(store, clock, data=FileDataProvider(SAMPLE)) as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        return response.text


def test_home_on_the_sample_data():
    store = new_store()
    run(store)
    text = home(store)
    assert_inert(text)
    assert 'Data as of <strong class="num">27 Nov 2026</strong>' in text
    assert "4 proposals waiting for your decision" in text  # TRYD is blocked
    assert "26 analysed" in text and "4 PASS, 1 BLOCK" in text
    assert "STUB ANALYST: not real AI output" in text
    assert "£100,000.00" in text


def test_a_held_position_shows_its_name_from_the_data_source():
    store = holding()  # VELK, stale
    run(store, starting_cash=None)
    text = home(store)
    assert "Velkora Metals" in text
    assert 'href="/symbols/VELK"' in text


PAGES = [
    "/",
    "/proposals",
    "/proposals?tab=blocked",
    "/proposals/1",
    "/proposals/1/trace",
    "/research",
    "/research?q=velkora",
    "/symbols/VELK",
    "/symbols/QXDL.US",
    "/portfolio",
    "/performance",
    "/activity",
    "/attention",
]


def pages(store, paths=PAGES) -> dict[str, str]:
    clock = FixedClock(store.get_run(max(r.id for r in store_runs(store))).finished_at)
    out = {}
    with make_client(store, clock, data=FileDataProvider(SAMPLE)) as client:
        login(client)
        for path in paths:
            response = client.get(path)
            assert response.status_code == 200, path
            assert_inert(response.text)
            out[path] = response.text
    return out


def store_runs(store):
    from finaethrex.api import queries

    return queries.all_runs(store)


def test_every_page_on_the_sample_data_with_charts_and_names():
    store = new_store()
    run(store)
    texts = pages(store)
    card = texts["/proposals/1"]
    assert '<svg class="chart-svg"' in card and "the screener&#39;s percentile scores" in card
    assert "Limit £" in card and "Stop £" in card and "Target £" in card
    research = texts["/research"]
    assert "Velkora Metals" in research and "Its latest price is too old" in research  # VELK
    # QXDL.US is screened in dollars (PR 4.6); alone in the US, its market is too thin
    assert "It is priced in a currency its market is not screened in." not in research
    assert "Not ranked: too few eligible shares this run." in research
    assert "Showing 1 of 30" in texts["/research?q=velkora"]
    assert "excluded: Its latest price is too old" in texts["/symbols/VELK"]
    assert '<svg class="chart-svg"' in texts["/symbols/VELK"]
    assert "After each agreed buy" in texts["/performance"]
    assert "+0.00%" in texts["/performance"]  # the latest run: no time has passed


def test_the_stale_equity_label_on_every_page_that_shows_equity():
    store = holding()  # VELK, stale
    run(store, starting_cash=None)
    texts = pages(store, ["/", "/proposals", "/portfolio", "/symbols/VELK"])
    for path, text in texts.items():
        assert "Equity used for risk" in text, path
        assert "stale price" in text and "13 Nov 2026" in text, path


def test_after_a_rerun_the_first_runs_proposals_are_in_the_expired_tab():
    store = new_store()
    run(store)
    first = [p.id for p in store.get_proposals(1)]
    from tests.pipeline.helpers import Ticker

    run(store, rerun=True, clock=Ticker(store.get_run(1).finished_at))
    texts = pages(store, ["/proposals?tab=expired", "/proposals?tab=awaiting", "/"])
    for pid in first:
        assert f'id="proposal-{pid}"' in texts["/proposals?tab=expired"], pid
        assert f'id="proposal-{pid}"' not in texts["/proposals?tab=awaiting"], pid
    passing = sum(
        1
        for p in store.get_proposals(2)
        if store.trace(p.id).risk_verdicts[-1].decision.value == "PASS"
    )
    assert f"{passing} proposals waiting for your decision" in texts["/"]  # only run 2's
