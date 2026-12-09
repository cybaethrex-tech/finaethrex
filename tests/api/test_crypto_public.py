"""The Crypto section on the public demo (--crypto-public).

The pages and their six steps are shown, but a source whose terms do not allow public
display (Coinbase's do not) is never read: no price, chart, volume or figure derived
from them can appear, even if its files were on the server. A source whose licence
allows display shows its prices on the same pages with no further change.
"""

from datetime import timedelta

import pytest
from markupsafe import escape

from finaethrex.api import FixedClock
from finaethrex.api import crypto as crypto_view
from finaethrex.api.crypto import HIDDEN, CryptoSection
from finaethrex.data.crypto import DataUse, refresh
from finaethrex.data.crypto_importer import SOURCES
from tests.api.helpers import login, make_client
from tests.api.test_crypto_pages import CONFIG_TEXT, main_part
from tests.data.test_crypto_importer import NOW, source

PAIRS = ("BTC-GBP", "ETH-GBP", "SOL-GBP")
SHOWN = str(escape(HIDDEN))  # as the page writes it
# Figures the fixtures' Coinbase-shaped files hold (see test_crypto_pages), and the
# words that would only appear beside them.
FIGURES = ("£", "+6.67%", "123.4568", "1,600", "1600", "Listed on", "<svg", "chart-frame")


@pytest.fixture
def folder(tmp_path):
    """Coinbase files present, as if copied to the server by mistake."""
    out = tmp_path / "market_data" / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)
    refresh(source(), out, "ETH-GBP", NOW)
    return out


def section(tmp_path, folder, sources=SOURCES, public=True):
    config = tmp_path / "crypto.toml"
    config.write_text(CONFIG_TEXT)
    return CryptoSection.load(config, folder, sources, public=public)


def client_for(store, crypto):
    client = make_client(store, FixedClock(NOW + timedelta(hours=1)), crypto=crypto)
    assert login(client).status_code == 303
    return client


@pytest.fixture
def never_read(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a coin file was read in public mode")

    monkeypatch.setattr(crypto_view, "read_coin", refuse)


@pytest.mark.parametrize("files", [True, False], ids=["files present", "no data at all"])
def test_every_page_renders_and_no_coinbase_figure_appears(
    store, tmp_path, folder, never_read, files
):
    crypto = section(tmp_path, folder if files else None)
    with client_for(store, crypto) as c:
        pages = {p: c.get(p) for p in ("/", "/crypto", "/crypto/trading", "/crypto/BTC-GBP")}
    assert all(r.status_code == 200 for r in pages.values())
    assert 'href="/crypto"' in pages["/"].text  # the menu link
    overview = main_part(pages["/crypto"].text)
    for pair in PAIRS:
        assert f'id="coin-{pair.lower()}"' in overview  # a card for each coin
    assert overview.count(SHOWN) == len(PAIRS)
    for path, response in pages.items():
        if path == "/":
            continue
        body = main_part(response.text)
        for figure in FIGURES:
            assert figure not in body, (path, figure)
    assert SHOWN in main_part(pages["/crypto/BTC-GBP"].text)


def test_the_trading_overview_shows_its_six_steps_and_why_prices_are_not_shown(
    store, tmp_path, folder, never_read
):
    with client_for(store, section(tmp_path, folder)) as c:
        body = main_part(c.get("/crypto/trading").text)
    for step in (
        "Daily prices",
        "Weekly screen",
        "AI analyst",
        "Risk gate",
        "Owner approval",
        "Paper order",
    ):
        assert step in body, step
    assert "Not shown" in body and SHOWN in body
    assert "up to date" not in body  # no freshness count: the files are not looked at


def test_the_section_reads_no_folder_in_public_mode(tmp_path, folder):
    crypto = section(tmp_path, folder)
    assert crypto.folder is None and crypto.hidden == HIDDEN
    assert all(c.status == HIDDEN and c.coin is None for c in crypto_view.page(crypto, NOW).coins)


class Licensed:
    """A source whose licence allows public display (a later, paid one)."""

    name = "Licensed test source"
    use = DataUse.VIEW_ONLY
    public_display = True

    def __init__(self):
        self._inner = source()

    def __getattr__(self, attr):
        return getattr(self._inner, attr)


def test_a_source_that_allows_display_shows_its_prices_on_the_same_pages(store, tmp_path):
    out = tmp_path / "licensed" / "crypto"
    refresh(Licensed(), out, "BTC-GBP", NOW)  # written by the licensed source itself
    crypto = section(tmp_path, out, sources={"coinbase": Licensed})
    assert crypto.hidden is None and crypto.folder == out
    with client_for(store, crypto) as c:
        body = main_part(c.get("/crypto").text)
        coin = main_part(c.get("/crypto/BTC-GBP").text)
    assert "£1,600.00" in body and "Licensed test source" in body
    assert "£1,600.00" in coin
    assert body.count(SHOWN) == 0  # ETH-GBP and SOL-GBP have no file: "No data yet"


def test_files_another_source_wrote_stay_hidden_under_a_licensed_source(store, tmp_path, folder):
    """Coinbase files left in the folder (or kept by a failed fetch) are never shown,
    whatever source is configured now."""
    refresh(Licensed(), folder, "ETH-GBP", NOW)  # replaces its Coinbase file
    crypto = section(tmp_path, folder, sources={"coinbase": Licensed})
    with client_for(store, crypto) as c:
        body = main_part(c.get("/crypto").text)
        coin = main_part(c.get("/crypto/BTC-GBP").text)
        trading = main_part(c.get("/crypto/trading").text)
    assert body.count(SHOWN) == 1  # BTC-GBP: still Coinbase's file
    assert "Licensed test source" in body  # ETH-GBP: the licensed source's own
    for page in (coin, trading):
        assert "123.4568" not in page and "+6.67%" not in page and "<svg" not in page
    assert SHOWN in coin


def test_the_local_dashboard_still_shows_coinbase_files(store, tmp_path, folder):
    crypto = section(tmp_path, folder, public=False)
    with client_for(store, crypto) as c:
        assert "£1,600.00" in main_part(c.get("/crypto").text)


@pytest.mark.parametrize("flag", [True, "yes", 1, None])
def test_only_an_explicit_true_allows_public_display(tmp_path, folder, flag):
    class Maybe(Licensed):
        public_display = flag

    crypto = section(tmp_path, folder, sources={"coinbase": Maybe})
    assert (crypto.hidden is None) is (flag is True)


def test_a_source_that_cannot_start_is_hidden(tmp_path, folder):
    def broken():
        raise RuntimeError("no")

    assert section(tmp_path, folder, sources={"coinbase": broken}).hidden == HIDDEN


def test_coinbase_does_not_allow_public_display():
    assert getattr(SOURCES["coinbase"](), "public_display", None) is False


def test_the_local_dashboard_is_unchanged(tmp_path, folder):
    crypto = section(tmp_path, folder, public=False)
    assert crypto.hidden is None and crypto.folder == folder


def test_the_server_flag_builds_the_public_section(tmp_path, monkeypatch):
    from finaethrex.api import main

    seen = {}

    def load(path, folder, sources, public=False):
        seen.update(folder=folder, public=public)
        return CryptoSection(None, None, "x")

    monkeypatch.setattr(main.CryptoSection, "load", staticmethod(load))
    args = main.parser().parse_args(["--crypto-public", "--db", "x.db"])
    assert args.crypto_public and not args.crypto
    section_for = main.crypto_section(args.config_dir, tmp_path, crypto=False, public=True)
    assert section_for is not None and seen["public"] is True
    assert main.crypto_section(args.config_dir, tmp_path, crypto=False, public=False) is None


class SameName(Licensed):
    """A licensed feed that writes the same name as Coinbase's free one."""

    name = "Coinbase Exchange public market data"


def test_coinbase_files_stay_hidden_under_a_licensed_source_with_the_same_name(
    store, tmp_path, folder
):
    assert source().name == SameName.name
    refresh(SameName(), folder, "BTC-GBP", NOW)  # replaces its free-tier file
    crypto = section(tmp_path, folder, sources={"coinbase": SameName})
    with client_for(store, crypto) as c:
        body = main_part(c.get("/crypto").text)
        coin = main_part(c.get("/crypto/ETH-GBP").text)
    assert body.count(SHOWN) == 1  # ETH-GBP: fetched when display was not allowed
    assert "£1,600.00" in body  # BTC-GBP: fetched under the licence
    assert SHOWN in coin and "<svg" not in coin and "£" not in coin


def test_each_file_records_whether_its_figures_may_be_shown(tmp_path):
    from finaethrex.data.crypto import read_coin

    out = tmp_path / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)
    refresh(Licensed(), out, "ETH-GBP", NOW)
    assert read_coin(out, "BTC-GBP").public_display is False
    assert read_coin(out, "ETH-GBP").public_display is True


def test_figures_kept_after_a_failed_fetch_keep_their_own_record(tmp_path):
    from finaethrex.data.crypto import read_coin

    class Failing(Licensed):
        def fetch(self, pair, now):
            raise RuntimeError("down")

    out = tmp_path / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)
    refresh(Failing(), out, "BTC-GBP", NOW)
    assert read_coin(out, "BTC-GBP").public_display is False


def test_a_file_written_before_the_record_counts_as_not_allowed(tmp_path):
    import json

    from finaethrex.data.crypto import read_coin

    out = tmp_path / "crypto"
    refresh(Licensed(), out, "BTC-GBP", NOW)
    path = out / "BTC-GBP.json"
    body = json.loads(path.read_text())
    del body["public_display"]
    path.write_text(json.dumps(body))
    assert read_coin(out, "BTC-GBP").public_display is False


def test_an_error_from_a_source_that_may_not_be_shown_hides_the_kept_figures(store, tmp_path):
    """The error text of a failed fetch can quote the failing source's own figures, so
    kept licensed figures stop being shown once such a source's error is recorded."""
    from finaethrex.data.crypto import FetchError, read_coin

    class QuotingFailure:
        name = "Coinbase Exchange public market data"
        listed_on = "Coinbase"
        use = DataUse.VIEW_ONLY
        public_display = False

        def fetch(self, pair, now):
            raise FetchError("a candle has the wrong shape: ['1733702400', '71234.5']")

    out = tmp_path / "crypto"
    refresh(Licensed(), out, "BTC-GBP", NOW)
    refresh(QuotingFailure(), out, "BTC-GBP", NOW + timedelta(minutes=5))
    assert read_coin(out, "BTC-GBP").public_display is False
    crypto = section(tmp_path, out, sources={"coinbase": Licensed})
    with client_for(store, crypto) as c:
        for path in ("/crypto", "/crypto/trading", "/crypto/BTC-GBP"):
            body = main_part(c.get(path).text)
            assert "71234.5" not in body and "1733702400" not in body, path


def test_a_failed_fetch_by_a_source_that_allows_display_keeps_the_figures_shown(tmp_path):
    from finaethrex.data.crypto import read_coin

    class Failing(Licensed):
        def fetch(self, pair, now):
            raise RuntimeError("down")

    out = tmp_path / "crypto"
    refresh(Licensed(), out, "BTC-GBP", NOW)
    refresh(Failing(), out, "BTC-GBP", NOW)
    assert read_coin(out, "BTC-GBP").public_display is True
