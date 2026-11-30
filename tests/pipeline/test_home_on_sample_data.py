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
