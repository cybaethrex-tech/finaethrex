"""The outcome ledger on the proposal page and the symbol page (L3): display only."""

import pytest

from finaethrex.api import FixedClock
from tests.api.helpers import NOW, login, make_client
from tests.ledger.test_build import data, setup, store  # noqa: F401  (fixtures)

LATER = FixedClock(NOW.replace(day=2, month=12))  # 2 December 2026


@pytest.fixture
def client(store, data):  # noqa: F811
    with make_client(store, LATER, data=data, ledger=setup(data)) as c:
        assert login(c).status_code == 303
        yield c


def pid(store, symbol):  # noqa: F811
    return next(p.id for p in store.get_proposals(1) if p.order.symbol == symbol)


def test_the_proposal_page_shows_what_it_would_have_done(client, store):  # noqa: F811
    page = client.get(f"/proposals/{pid(store, 'ACME')}").text
    assert "If it had been placed" in page
    assert "Reached the target" in page
    assert "day 1 of 5" in page
    # after estimated costs first, then before costs (decision F)
    assert page.index("after estimated costs") < page.index("before costs")
    assert "spread is not included" in page
    assert "Example index tracker" in page and "Example pound cash rate" in page
    assert "reinvested dividends and the trades don't yet" in page
    assert "Simulated on daily prices" in page  # never presented as a fill


def test_a_proposal_with_missing_data_says_why(client, store):  # noqa: F811
    page = client.get(f"/proposals/{pid(store, 'BOLT')}").text
    assert "Not simulated" in page and "no bar on 2026-12-01" in page
    assert "Return after estimated costs" not in page  # no empty figures beside it


def test_an_exit_has_no_card(client, store):  # noqa: F811
    assert "If it had been placed" not in client.get(f"/proposals/{pid(store, 'HLDA')}").text


def test_the_symbol_page_lists_each_proposal_s_outcome(client):
    page = client.get("/symbols/ACME").text
    assert "If placed" in page and "Reached the target" in page


def test_without_the_ledger_set_up_the_card_says_so(store, data):  # noqa: F811
    with make_client(store, LATER, data=data) as c:
        login(c)
        page = c.get(f"/proposals/{pid(store, 'ACME')}").text
    assert "If it had been placed" in page and "not set up" in page
