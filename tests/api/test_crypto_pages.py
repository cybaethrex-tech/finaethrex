"""The read-only Crypto section: /crypto and /crypto/{pair}.

The coin files are written by the real fetcher from the offline fixtures (invented
values in Coinbase's shape, see tests/data/test_crypto_importer.py). The dashboard reads
files only; no test here, and no page, goes to the network.
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.crypto import CryptoSection
from finaethrex.data.crypto import refresh
from finaethrex.data.crypto_importer import SOURCES
from tests.api.helpers import login, make_client
from tests.data.test_crypto_importer import NOW, source

CONFIG_TEXT = (
    'source = "coinbase"\nstale_after_hours = 36\n'
    'pairs = ["BTC-GBP", "ETH-GBP", "SOL-GBP"]\nview_only = ["SOL-GBP"]\n'
)
RESEARCH_ONLY = "Research only. Crypto trading is not available yet."


def section(tmp_path: Path, folder: Path | None) -> CryptoSection:
    config = tmp_path / "crypto.toml"
    config.write_text(CONFIG_TEXT)
    return CryptoSection.load(config, folder, SOURCES)


@pytest.fixture
def folder(tmp_path):
    out = tmp_path / "market_data" / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)
    refresh(source(), out, "ETH-GBP", NOW)
    return out


def client_for(store, crypto, *, at=NOW + timedelta(hours=1), **kw):
    client = make_client(store, FixedClock(at), crypto=crypto, **kw)
    if kw.get("token", "x") is not None:
        assert login(client).status_code == 303
    return client


def main_part(html: str) -> str:
    return re.search(r"<main.*?</main>", html, flags=re.S).group(0)


def test_the_overview_shows_price_change_volume_time_source_and_listing(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        page = c.get("/crypto")
    assert page.status_code == 200
    text = page.text
    assert RESEARCH_ONLY in text
    for want in (
        "BTC-GBP",
        "ETH-GBP",
        "£1,600.00",  # price
        "+6.67%",  # 24h change: 1600 against 1500 a day before
        "123.4568 BTC",  # 24h volume, in the coin
        "8 Dec 2026 11:59 UTC",  # the price's time
        "Coinbase Exchange public market data",  # its source
        "Listed on: Coinbase",
    ):
        assert want in text, want
    assert 'href="/crypto/BTC-GBP"' in text
    # SOL-GBP is configured but has no file yet: said so, not an error.
    assert "SOL-GBP" in text and "No data yet" in text
    assert "View only" in text  # SOL-GBP is marked as never going to the screen


def test_the_coin_page_shows_the_figures_and_a_price_chart(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        page = c.get("/crypto/btc-gbp")
    assert page.status_code == 200
    text = page.text
    assert RESEARCH_ONLY in text
    for want in (
        "£1,600.00",
        "+6.67%",
        "123.4568 BTC",
        "8 Dec 2026 11:59 UTC",
        "Coinbase Exchange public market data",
        "Listed on: Coinbase",
        "£1,700.00",  # 24h high
        "£1,450.00",  # 24h low
    ):
        assert want in text, want
    assert '<svg class="chart-svg"' in text
    assert "BTC-GBP: daily prices" in text
    assert "<script>" not in text and "style=" not in main_part(text)


def test_an_unknown_pair_is_not_found(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        assert c.get("/crypto/XRP-GBP").status_code == 404
        assert c.get("/crypto/..%2Fsecret").status_code == 404


@pytest.mark.parametrize("path", ["/crypto", "/crypto/BTC-GBP", "/crypto/SOL-GBP"])
def test_crypto_pages_have_no_form_no_button_and_no_route_to_trading(store, tmp_path, folder, path):
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get(path).text
    main = main_part(text)
    assert "<form" not in main and "<button" not in main
    assert not re.search(r"\b(buy|sell)\b", main, flags=re.I)
    assert "/proposals" not in main and "/attention" not in main
    # The whole page: its only form is the shell's log out, and no button buys or sells.
    assert re.findall(r'<form[^>]*action="([^"]*)"', text) == ["/logout"]
    for button in re.findall(r"<button.*?</button>", text, flags=re.S):
        assert not re.search(r"buy|sell", button, flags=re.I)
    assert "approve" not in text.lower() and "/reject" not in text


def test_a_post_to_a_crypto_page_is_refused(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        token = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/crypto").text).group(1)
        assert c.post("/crypto", data={"csrf_token": token}).status_code == 405


def test_an_old_price_shows_as_stale_with_its_age(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder), at=NOW + timedelta(days=3)) as c:
        overview, coin = c.get("/crypto").text, c.get("/crypto/BTC-GBP").text
    for text in (overview, coin):
        assert "Stale" in text
        assert "last updated 3 days ago" in text
    assert "older than 36 hours" in coin


def test_a_failed_fetch_shows_as_stale_with_the_reason_and_keeps_the_old_price(
    store, tmp_path, folder
):
    later = NOW + timedelta(days=3)
    refresh(source(fail="HTTP 503 from the exchange"), folder, "BTC-GBP", later)
    with client_for(store, section(tmp_path, folder), at=later + timedelta(minutes=5)) as c:
        overview, coin = c.get("/crypto").text, c.get("/crypto/BTC-GBP").text
    for text in (overview, coin):
        assert "Stale" in text
        assert "last updated 3 days ago: the last fetch failed: HTTP 503 from the exchange" in text
        assert "£1,600.00" in text


def test_a_coin_never_fetched_shows_the_failure(store, tmp_path, folder):
    refresh(source(fail="network error: timed out"), folder, "SOL-GBP", NOW)
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto/SOL-GBP").text
    assert "No price yet: every fetch so far failed" in text
    assert "network error: timed out" in text


def test_an_unreadable_file_is_said_so_not_an_error(store, tmp_path, folder):
    (folder / "ETH-GBP.json").write_text("{broken")
    with client_for(store, section(tmp_path, folder)) as c:
        overview, coin = c.get("/crypto"), c.get("/crypto/ETH-GBP")
    assert overview.status_code == coin.status_code == 200
    assert "could not be read" in overview.text and "could not be read" in coin.text


def test_a_missing_folder_shows_no_crypto_data_yet(store, tmp_path):
    with client_for(store, section(tmp_path, tmp_path / "nowhere")) as c:
        page, coin = c.get("/crypto"), c.get("/crypto/BTC-GBP")
    assert page.status_code == coin.status_code == 200
    assert "No crypto data yet" in page.text and RESEARCH_ONLY in page.text
    assert "crypto_importer" in page.text


def test_without_a_data_directory_the_page_still_explains(store, tmp_path):
    with client_for(store, section(tmp_path, None)) as c:
        page = c.get("/crypto")
    assert page.status_code == 200
    assert "No crypto data yet" in page.text and RESEARCH_ONLY in page.text


def test_with_a_broken_config_the_page_says_so(store, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("pairs = [")
    with client_for(store, CryptoSection.load(bad, tmp_path, SOURCES)) as c:
        page = c.get("/crypto")
    assert page.status_code == 200
    assert "config/crypto.toml could not be used" in page.text


def test_the_crypto_pages_are_behind_login(store, tmp_path, folder):
    with make_client(store, FixedClock(NOW), crypto=section(tmp_path, folder)) as anon:
        for path in ("/crypto", "/crypto/BTC-GBP"):
            r = anon.get(path)
            assert r.status_code == 303 and r.headers["location"] == "/login"


def test_the_crypto_pages_work_in_the_read_only_demo(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder), read_only=True) as c:
        for path in ("/crypto", "/crypto/BTC-GBP"):
            r = c.get(path)
            assert r.status_code == 200 and "Read-only demo" in r.text
            assert "£1,600.00" in r.text


def test_the_nav_has_a_crypto_entry_marked_current_on_crypto_pages(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        home, coin = c.get("/").text, c.get("/crypto/BTC-GBP").text
    assert re.search(r'<a href="/crypto">.*?<span>Crypto</span></a>', home, flags=re.S)
    assert re.search(r'<a href="/crypto" aria-current=page>', coin)


# Review fixes ---------------------------------------------------------------------------


def edit_snapshot(folder: Path, pair: str, **changes) -> None:
    import json

    path = folder / f"{pair}.json"
    body = json.loads(path.read_text())
    for key, value in changes.items():
        if key in ("fetched_at", "last_error", "snapshot"):
            body[key] = value
        else:
            body["snapshot"][key] = value
    path.write_text(json.dumps(body))


def test_a_zero_24h_open_is_an_unreadable_file_not_a_500(store, tmp_path, folder):
    edit_snapshot(folder, "BTC-GBP", open_24h="0")
    with client_for(store, section(tmp_path, folder)) as c:
        overview, coin = c.get("/crypto"), c.get("/crypto/BTC-GBP")
    assert overview.status_code == coin.status_code == 200
    assert "could not be read" in overview.text and "could not be read" in coin.text


def test_a_crypto_toml_that_is_not_utf8_only_disables_the_section(store, tmp_path, folder):
    bad = tmp_path / "bad.toml"
    bad.write_bytes(b'source = "\xff"\n')
    with client_for(store, CryptoSection.load(bad, folder, SOURCES)) as c:
        page = c.get("/crypto")
    assert page.status_code == 200 and "config/crypto.toml could not be used" in page.text


def test_the_dashboard_starts_with_a_broken_crypto_toml(tmp_path):
    import shutil

    from finaethrex.api.main import build

    config = tmp_path / "config"
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", config)
    (config / "crypto.toml").write_bytes(b"\xff\xfe not toml")
    app = build(
        db=str(tmp_path / "x.db"),
        host="127.0.0.1",
        config_dir=config,
        environ={},
        clock=FixedClock(NOW),
        data_dir=tmp_path / "market_data",
    )
    app.state.deps.store.conn.close()


def test_a_last_trade_older_than_the_limit_is_stale_with_its_age(store, tmp_path, folder):
    """A thin pair: fetched an hour ago, but its last trade was three days before."""
    old = (NOW - timedelta(days=3)).isoformat()
    edit_snapshot(folder, "BTC-GBP", price_time=old)
    with client_for(store, section(tmp_path, folder)) as c:
        overview, coin = c.get("/crypto").text, c.get("/crypto/BTC-GBP").text
    for text in (overview, coin):
        assert "Stale" in text and "last trade 3 days ago" in text


def test_a_fetch_time_in_the_future_is_stale_with_the_reason(store, tmp_path, folder):
    edit_snapshot(folder, "BTC-GBP", fetched_at=(NOW + timedelta(days=2)).isoformat())
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto/BTC-GBP").text
    assert "Stale" in text and "in the future" in text


def test_a_coin_with_no_figures_and_no_error_says_no_reason_was_recorded(store, tmp_path, folder):
    edit_snapshot(folder, "BTC-GBP", snapshot=None, fetched_at=None, last_error=None)
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto/BTC-GBP").text
    assert "no reason recorded" in text and "None" not in main_part(text)


def test_a_coin_page_is_not_found_when_crypto_is_not_set_up(store):
    with client_for(store, None) as c:
        assert c.get("/crypto/BTC-GBP").status_code == 404


def test_the_stale_sentence_is_left_out_without_a_config(store, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("pairs = [")
    with client_for(store, CryptoSection.load(bad, tmp_path, SOURCES)) as c:
        text = c.get("/crypto").text
    assert "hours old" not in text and "too many" not in text


def test_the_chart_is_dated_by_its_latest_day(store, tmp_path, folder):
    import json

    path = folder / "BTC-GBP.json"
    body = json.loads(path.read_text())
    body["snapshot"]["candles"].reverse()  # written newest first by something else
    path.write_text(json.dumps(body))
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto/BTC-GBP").text
    assert "daily prices for the year to 7 Dec 2026" in text


# Round 2 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"fetched_at": "9999-12-31T23:59:59-05:00"},
        {"price_time": "0001-01-01T00:00:00+05:00"},
    ],
)
def test_a_time_at_the_edge_of_the_calendar_is_unreadable_not_a_500(
    store, tmp_path, folder, changes
):
    edit_snapshot(folder, "BTC-GBP", **changes)
    with client_for(store, section(tmp_path, folder)) as c:
        overview, coin = c.get("/crypto"), c.get("/crypto/BTC-GBP")
    assert overview.status_code == coin.status_code == 200
    assert "could not be read" in overview.text and "could not be read" in coin.text


def test_with_a_broken_config_a_coin_page_shows_the_problem_but_is_not_a_coin_page(
    store, tmp_path, folder
):
    """The pair cannot be checked against a config that could not be read, so the page
    is not a 200 for it: a not-found page with a generic heading that gives the reason."""
    bad = tmp_path / "bad.toml"
    bad.write_text("pairs = [")
    with client_for(store, CryptoSection.load(bad, folder, SOURCES)) as c:
        page = c.get("/crypto/XRP-GBP")
    assert page.status_code == 404
    assert "config/crypto.toml could not be used" in page.text
    assert "XRP-GBP" not in re.search(r"<h1>.*?</h1>", page.text, flags=re.S).group(0)
    assert "XRP-GBP" not in re.search(r"<title>.*?</title>", page.text).group(0)


def test_a_failed_fetch_also_says_when_the_last_trade_is_too_old(store, tmp_path, folder):
    later = NOW + timedelta(hours=2)
    edit_snapshot(folder, "BTC-GBP", price_time=(NOW - timedelta(days=3)).isoformat())
    refresh(source(fail="HTTP 503 from the exchange"), folder, "BTC-GBP", later)
    with client_for(store, section(tmp_path, folder), at=later) as c:
        text = c.get("/crypto/BTC-GBP").text
    assert "the last fetch failed: HTTP 503 from the exchange" in text
    assert "The last trade was 3 days ago" in text


def test_an_unexpected_config_error_is_logged_with_its_traceback(tmp_path, caplog, monkeypatch):
    from finaethrex.api import crypto as crypto_view

    def explode(path, sources):
        raise RuntimeError("surprise")

    monkeypatch.setattr(crypto_view, "load_crypto_config", explode)
    with caplog.at_level("WARNING"):
        got = CryptoSection.load(tmp_path / "x.toml", None, SOURCES)
    assert got.config is None and "RuntimeError" in got.problem
    assert any(r.exc_info for r in caplog.records)


# Round 3, and the owner's default: off unless the local dashboard turns it on. -------------


def test_crypto_is_off_by_default_no_routes_no_nav(store):
    with client_for(store, None) as c:
        home = c.get("/").text
        assert c.get("/crypto").status_code == 404
        assert c.get("/crypto/BTC-GBP").status_code == 404
    assert 'href="/crypto"' not in home and "<span>Crypto</span>" not in home


def test_the_dashboard_build_leaves_crypto_off_unless_asked(tmp_path):
    import shutil

    from finaethrex.api.main import build

    config = tmp_path / "config"
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", config)

    def paths(**kw):
        app = build(
            db=str(tmp_path / "x.db"),
            host="127.0.0.1",
            config_dir=config,
            environ={},
            clock=FixedClock(NOW),
            data_dir=tmp_path / "market_data",
            **kw,
        )
        app.state.deps.store.conn.close()
        return {getattr(r, "path", "") for r in app.routes}

    assert "/crypto" not in paths()  # the default: no setting at all
    assert "/crypto" not in paths(crypto=False)
    assert {"/crypto", "/crypto/{pair}"} <= paths(crypto=True)


def test_the_command_line_switch_is_off_unless_given():
    from finaethrex.api.main import parser

    assert parser().parse_args([]).crypto is False
    assert parser().parse_args(["--crypto"]).crypto is True


def test_the_config_problem_shown_has_no_absolute_path(store, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("pairs = [")
    with client_for(store, CryptoSection.load(bad, tmp_path, SOURCES)) as c:
        text = c.get("/crypto").text
    assert "could not be used" in text and str(tmp_path) not in text


def test_a_future_time_with_a_failed_fetch_says_both(store, tmp_path, folder):
    later = NOW + timedelta(hours=1)
    refresh(source(fail="HTTP 503 from the exchange"), folder, "BTC-GBP", later)
    edit_snapshot(folder, "BTC-GBP", fetched_at=(NOW + timedelta(days=2)).isoformat())
    with client_for(store, section(tmp_path, folder), at=later) as c:
        text = c.get("/crypto/BTC-GBP").text
    assert "in the future" in text
    assert "the last fetch failed: HTTP 503 from the exchange" in text
