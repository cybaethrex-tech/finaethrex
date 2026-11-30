"""Where the dashboard shows equity, a stale holding changes its label and shows what
was left out, so it is clear why the figure is lower."""

from tests.api.test_stub_banner import client_for
from tests.pipeline.helpers import new_store, run
from tests.pipeline.test_stale_held import holding

LABEL = "Equity used for risk"


def first_card(store) -> str:
    pid = store.get_proposals(1)[0].id
    with client_for(store, store.get_run(1).finished_at) as client:
        page = client.get(f"/proposals/{pid}")
        assert page.status_code == 200
        return page.text


def test_the_equity_label_and_the_stale_value_with_its_price_date():
    store = holding()
    run(store, starting_cash=None)
    card = first_card(store)
    assert LABEL in card
    assert "VELK" in card
    assert "2026-11-13" in card
    assert "£691.00" in card  # 100 at the last known close of 6.91


def test_no_label_without_a_stale_holding():
    store = new_store()
    run(store)
    card = first_card(store)
    assert LABEL not in card
    assert "equity" in card
