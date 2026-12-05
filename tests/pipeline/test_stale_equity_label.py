"""Where the dashboard shows equity, a stale holding changes its label and shows what
was left out, so it is clear why the figure is lower: on the proposal card and on
Home. (Unpriced and foreign holdings: tests/api/test_home.py.)"""

from tests.pipeline.helpers import new_store, run
from tests.pipeline.test_stale_held import holding
from tests.pipeline.test_stub_banner import client_for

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
    assert "13 Nov 2026" in card
    assert "£465.00" in card  # 100 at the last known close of 4.65


def test_no_label_without_a_stale_holding():
    store = new_store()
    run(store)
    card = first_card(store)
    assert LABEL not in card
    assert "equity" in card


def test_home_names_the_stale_holding_beside_the_equity():
    store = holding()
    run(store, starting_cash=None)
    with client_for(store, store.get_run(1).finished_at) as client:
        text = client.get("/").text
    note = text[text.index('class="equity-note"') :][:3000]
    assert LABEL in note and "VELK" in note and "13 Nov 2026" in note
    assert "£465.00" in note
