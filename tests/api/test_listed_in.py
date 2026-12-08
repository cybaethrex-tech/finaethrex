"""Where each symbol is listed: from the market the data source stores, never guessed."""

import html
import re

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.api.listing import LISTINGS, UNKNOWN, Listings
from finaethrex.data.provider import DataError
from finaethrex.markets import MARKETS
from finaethrex.screener.models import Instrument
from tests.api.helpers import NOW, add_entry, login, make_client, post, proposal_id
from tests.data.helpers import write_dir

UK = "Listed in United Kingdom · London Stock Exchange"
US = "Listed in United States · US exchange (NYSE or Nasdaq)"
NOT_KNOWN = "Listed in: unknown"


def text(page: str) -> str:
    """The page as read: tags dropped, entities decoded, spaces collapsed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


class Fake:
    """A data source whose universe is given; it counts the calls."""

    def __init__(self, instruments=(), error=None):
        self.instruments = tuple(instruments)
        self.error = error
        self.calls = 0

    def universe(self, as_of, *, market_dates=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.instruments


def inst(symbol, market):
    return Instrument(symbol=symbol, currency="GBP", bars=(), market=market)


def lookup(source):
    return Listings(lambda: source, FixedClock(NOW))


# the lookup


def test_a_known_london_share_is_listed_in_the_united_kingdom():
    assert lookup(Fake([inst("ACME", "LSE")]))("ACME") == LISTINGS["LSE"]


def test_a_known_us_share_is_listed_in_the_united_states():
    assert lookup(Fake([inst("WIDG.US", "US")]))("WIDG.US") == LISTINGS["US"]


def test_a_symbol_the_source_does_not_list_is_unknown():
    assert lookup(Fake([inst("ACME", "LSE")]))("BOLT") is UNKNOWN


def test_without_a_data_source_every_symbol_is_unknown():
    assert lookup(None)("ACME") is UNKNOWN


def test_a_failing_data_source_reads_as_unknown():
    assert lookup(Fake(error=DataError("bad manifest")))("ACME") is UNKNOWN
    assert lookup(object())("ACME") is UNKNOWN  # no universe at all


def test_the_market_is_never_taken_from_the_suffix():
    # absent from the source: unknown, though it ends in .US
    assert lookup(Fake([inst("ACME", "LSE")]))("BOLT.US") is UNKNOWN
    # the stored market is what counts, whatever the symbol looks like
    assert lookup(Fake([inst("ODD.US", "LSE")]))("ODD.US") == LISTINGS["LSE"]
    assert lookup(Fake([inst("ODD", "US")]))("ODD") == LISTINGS["US"]


def test_a_market_without_display_text_is_unknown():
    assert lookup(Fake([inst("ACME", "TSE")]))("ACME") is UNKNOWN


def test_the_universe_is_read_once_per_day_not_per_symbol():
    source = Fake([inst("ACME", "LSE"), inst("WIDG.US", "US")])
    find = lookup(source)
    for _ in range(50):
        find("ACME"), find("WIDG.US"), find("NOPE")
    assert source.calls == 1


def test_a_refreshed_data_directory_is_read_again(tmp_path):
    root = write_dir(tmp_path / "md", manifest=manifest(), fundamentals={})
    source = DashboardDataSource(root)
    find = Listings(lambda: source, FixedClock(NOW))
    assert find("NEW.US") is UNKNOWN
    root2 = write_dir(
        tmp_path / "md2",
        manifest={"symbols": {**manifest()["symbols"], "NEW.US": us("New")}},
        fundamentals={},
    )
    source.current = DashboardDataSource(root2).current  # as refresh() does on a change
    assert find("NEW.US") == LISTINGS["US"]


# the label text


def test_every_market_has_display_text():
    assert set(LISTINGS) == set(MARKETS)


def test_the_label_for_each_market():
    assert LISTINGS["LSE"].text == UK
    assert (LISTINGS["LSE"].flag, LISTINGS["LSE"].short) == ("gb", "UK")
    assert LISTINGS["US"].text == US
    assert (LISTINGS["US"].flag, LISTINGS["US"].short) == ("us", "US")
    assert UNKNOWN.text == NOT_KNOWN


def test_a_us_share_is_never_given_one_exchange():
    assert "NYSE or Nasdaq" in LISTINGS["US"].exchange


# the pages


def lse(name):
    return {"name": name, "currency": "GBP", "market": "LSE"}


def us(name):
    return {"name": name, "currency": "USD", "market": "US"}


def manifest():
    return {
        "symbols": {
            "ACME": lse("Acme"),
            "HLDA": lse("Held A"),
            "WIDG.US": us("Widget"),
        }
    }


@pytest.fixture
def data(tmp_path):
    return DashboardDataSource(write_dir(tmp_path / "md", manifest=manifest(), fundamentals={}))


@pytest.fixture
def with_data(store, data):
    with make_client(store, FixedClock(NOW), data=data) as c:
        login(c)
        yield c


def test_the_symbol_page_shows_where_it_is_listed(with_data):
    assert UK in text(with_data.get("/symbols/ACME").text)
    assert US in text(with_data.get("/symbols/WIDG.US").text)


def test_a_symbol_the_source_does_not_list_shows_unknown(with_data):
    page = text(with_data.get("/symbols/BOLT").text)  # in the store, not in the source
    assert NOT_KNOWN in page and "Listed in United" not in page


def test_tables_show_the_short_form_with_the_full_label_for_screen_readers(with_data):
    page = with_data.get("/").text
    assert re.search(r'<span class="listed"><svg class="flag"[^>]*aria-hidden="true"', page)
    assert '<span class="listed-code" aria-hidden="true">UK</span>' in page
    assert f'<span class="sr-only">{html.escape(UK, quote=False)}</span>' in page  # HLDA
    assert f'<span class="sr-only">{NOT_KNOWN}</span>' in page  # HLDB: not in the source


def test_proposals_show_the_full_label(with_data, store):
    pid = proposal_id(store, "ACME")
    assert UK in text(with_data.get(f"/proposals/{pid}").text)
    assert UK in text(with_data.get("/proposals").text)


def test_a_us_proposal_never_names_one_exchange(store, data):
    add_entry(store, "WIDG.US", NOW, currency="USD", market="US")
    with make_client(store, FixedClock(NOW), data=data) as c:
        login(c)
        page = text(c.get(f"/proposals/{proposal_id(store, 'WIDG.US')}").text)
    assert US in page


def test_without_a_data_source_pages_say_unknown(client, store):
    pid = proposal_id(store, "ACME")
    for url in ("/", "/research", f"/proposals/{pid}", "/symbols/ACME"):
        page = text(client.get(url).text)
        assert NOT_KNOWN in page, url
        assert "Listed in United" not in page, url


def test_a_us_looking_symbol_absent_from_the_source_is_unknown(store, data):
    add_entry(store, "GHST.US", NOW, currency="USD", market="US")  # in the store only
    with make_client(store, FixedClock(NOW), data=data) as c:
        login(c)
        page = text(c.get(f"/proposals/{proposal_id(store, 'GHST.US')}").text)
    assert NOT_KNOWN in page and "Listed in United States" not in page


def test_activity_shows_where_a_decided_share_is_listed(with_data, store):
    post(with_data, f"/proposals/{proposal_id(store, 'ACME')}/reject", {"note": "not now"})
    post(with_data, f"/proposals/{proposal_id(store, 'BOLT')}/reject", {"note": "not now"})
    page = text(with_data.get("/activity?type=decision").text)
    assert UK in page and NOT_KNOWN in page


class Flaky(Fake):
    """A source whose universe read fails ``failures`` times, then works."""

    def __init__(self, instruments, failures):
        super().__init__(instruments)
        self.failures = failures

    def universe(self, as_of):
        if self.failures:
            self.failures -= 1
            self.calls += 1
            raise OSError("brief")
        return super().universe(as_of)


def test_a_failed_universe_read_is_not_cached():
    source = Flaky([inst("ACME", "LSE")], failures=1)
    find = lookup(source)
    assert find("ACME") is UNKNOWN and find.failed  # unknown for this request
    find.retry()  # the next request
    assert find("ACME") == LISTINGS["LSE"]  # asked again, and it works
    find.retry()
    assert find("ACME") == LISTINGS["LSE"] and source.calls == 2  # then cached
    assert not find.failed


def test_a_source_that_keeps_failing_is_asked_once_per_request():
    source = Flaky([inst("ACME", "LSE")], failures=99)
    find = lookup(source)
    assert [find("ACME") for _ in range(3)] == [UNKNOWN] * 3
    assert source.calls == 1  # not re-read per symbol within a request
    for _ in range(3):
        find.retry()
        assert find("ACME") is UNKNOWN
    assert source.calls == 4  # but asked again on every request
