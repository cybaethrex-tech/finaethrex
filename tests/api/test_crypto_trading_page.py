"""The Crypto section's Trading page, /crypto/trading: read-only, on fixtures.

Coin files are written by the real fetcher from the offline fixtures, as in
test_crypto_pages.py; nothing here goes to the network.
"""

import re
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finaethrex.api import FixedClock
from finaethrex.api.crypto import CryptoSection
from finaethrex.api.crypto_trading import ACCOUNT_LIMITS, CRYPTO_LIMITS, NOT_SET, trading
from finaethrex.data.crypto import refresh
from finaethrex.data.crypto_importer import SOURCES
from finaethrex.risk.config import load_limits
from finaethrex.store import Store
from finaethrex.trading_mode import TradingMode
from tests.api.helpers import BASE, LIMITS, TOKEN, login
from tests.api.test_crypto_pages import RESEARCH_ONLY, client_for, main_part, section
from tests.data.test_crypto_importer import NOW, source

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"
VIEW_ONLY_SOURCE = (
    "Not built. Nothing would be screened: the configured source (coinbase) is view only, "
    "not for analysis."
)


@pytest.fixture
def folder(tmp_path):
    """BTC-GBP and ETH-GBP fetched at NOW; SOL-GBP never fetched."""
    out = tmp_path / "market_data" / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)
    refresh(source(), out, "ETH-GBP", NOW)
    return out


def steps(text: str) -> dict[str, str]:
    """Each step's name and its badge's word."""
    found = re.findall(
        r'<span class="pipe-name">\d\. ([^<]+)</span>.*?<span class="badge[^"]*">'
        r'(?:<span class="badge-mark"[^>]*>[^<]*</span>)?([^<]+)</span>',
        text,
        flags=re.S,
    )
    return dict(found)


def get(store, crypto, **kw) -> str:
    with client_for(store, crypto, **kw) as c:
        page = c.get("/crypto/trading")
    assert page.status_code == 200
    return page.text


def test_fresh_coins_show_the_steps_prices_and_research_only(store, tmp_path, folder):
    text = get(store, section(tmp_path, folder))
    assert RESEARCH_ONLY in text
    assert steps(text) == {
        "Daily prices": "Needs attention",  # SOL-GBP has no file in the fixture
        "Weekly screen": "Planned",
        "AI analyst": "Waiting",
        "Risk gate": "Planned",
        "Owner approval": "Planned",
        "Paper order": "Planned",
    }
    assert "2 of 3 coins up to date. 1 with no data." in text
    assert "£1,600.00" in text and "Up to date" in text
    assert VIEW_ONLY_SOURCE in text
    assert "Would rank" not in text
    assert "Coinbase&#39;s terms bar using its data to operate AI" in text
    assert "Trading mode now: PAPER" in text
    assert 'href="/crypto/trading" aria-current="page"' in text


def test_every_coin_fresh_makes_the_prices_step_working(store, tmp_path, folder):
    config = tmp_path / "two.toml"
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP"]\n'
    )
    text = get(store, CryptoSection.load(config, folder, SOURCES))
    assert steps(text)["Daily prices"] == "Working"
    assert "2 of 2 coins up to date." in text


def test_stale_coins_need_attention(store, tmp_path, folder):
    text = get(store, section(tmp_path, folder), at=NOW + timedelta(days=3))
    assert steps(text)["Daily prices"] == "Needs attention"
    assert "0 of 3 coins up to date. 2 stale, 1 with no data." in text
    assert "Stale" in text and "last updated 3 days ago" in text


def test_an_unreadable_coin_file_is_said_so(store, tmp_path, folder):
    (folder / "ETH-GBP.json").write_text("{broken")
    text = get(store, section(tmp_path, folder))
    assert steps(text)["Daily prices"] == "Needs attention"
    assert "1 unreadable" in text and "could not be read" in text
    assert "Unreadable" in text


def test_missing_coin_files_say_not_set_up(store, tmp_path):
    text = get(store, section(tmp_path, tmp_path / "nowhere"))
    assert steps(text)["Daily prices"] == "Not set up"
    assert "No crypto data yet" in text and "crypto_importer" in text
    assert "£" not in main_part(text)  # no price without a file


def test_a_broken_config_still_shows_the_page_and_says_so(store, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("pairs = [")
    text = get(store, CryptoSection.load(bad, tmp_path, SOURCES))
    assert steps(text)["Daily prices"] == "Not set up"
    assert "could not be used" in text


def test_the_limits_shown_are_the_loaded_values(store, tmp_path, folder):
    main = main_part(get(store, section(tmp_path, folder)))
    for key, _label, unit in ACCOUNT_LIMITS:
        row = re.search(rf'<tr id="limit-{key}">.*?</tr>', main, flags=re.S).group(0)
        value = getattr(LIMITS, key)
        if isinstance(value, bool):
            assert ("Allowed" if value else "Not allowed") in row, key
        else:
            assert f">{value}{unit if unit.startswith('%') else ''}" in row, key
    for key, _label, _unit in CRYPTO_LIMITS:
        row = re.search(rf'<tr id="limit-{key}">.*?</tr>', main, flags=re.S).group(0)
        assert NOT_SET in row, key
    assert "0 of 9 crypto limits set" in main


def test_the_built_dashboard_shows_the_repo_config_values(tmp_path):
    from finaethrex.api.main import build

    config = tmp_path / "config"
    shutil.copytree(REPO_CONFIG, config)
    data = tmp_path / "market_data"
    refresh(source(), data / "crypto", "BTC-GBP", NOW)
    app = build(
        db=str(tmp_path / "x.db"),
        host="127.0.0.1",
        config_dir=config,
        environ={"FINAETHREX_DASHBOARD_TOKEN": TOKEN},
        clock=FixedClock(NOW + timedelta(hours=1)),
        data_dir=data,
        crypto=True,
    )
    with TestClient(app, base_url=BASE, headers={"Origin": BASE}) as c:
        assert login(c).status_code in (200, 303)
        main = main_part(c.get("/crypto/trading").text)
    limits = load_limits(REPO_CONFIG / "risk_limits.toml")
    assert ">1.0% of equity<" in main  # max_loss_per_trade_pct = 1.0 in the repo's file
    assert f">{limits.max_open_positions}<" in main
    assert f">{limits.max_new_trades_per_week}<" in main
    assert f">{limits.min_reward_risk} times the loss at the stop<" in main
    assert VIEW_ONLY_SOURCE in main


def test_the_page_has_no_form_no_button_and_no_route_to_trading(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto/trading").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', text).group(1)
        assert c.post("/crypto/trading", data={"csrf_token": token}).status_code == 405
    main = main_part(text)
    assert "<form" not in main and "<button" not in main
    assert not re.search(r"\b(buy|sell)\b", main, flags=re.I)
    for route in ("/proposals", "/attention", "/approve", "/reject", "/exit", "/decisions"):
        assert route not in main, route
    assert re.findall(r'<form[^>]*action="([^"]*)"', text) == ["/logout"]
    assert "approve" not in text.lower()


def test_the_page_works_in_the_read_only_demo(store, tmp_path, folder):
    assert "How a trade would go" in get(store, section(tmp_path, folder), read_only=True)


def test_crypto_off_means_no_trading_page_and_no_link(store):
    with client_for(store, None) as c:
        assert c.get("/crypto/trading").status_code == 404
        home = c.get("/").text
    assert "/crypto/trading" not in home and 'href="/crypto"' not in home


def test_the_prices_tab_links_to_the_trading_tab(store, tmp_path, folder):
    with client_for(store, section(tmp_path, folder)) as c:
        text = c.get("/crypto").text
    assert 'href="/crypto/trading"' in text
    assert 'href="/crypto" aria-current="page"' in text


# Review round: nothing unbuilt may look as if it works. ------------------------------


def test_the_fetch_has_no_schedule_and_says_so(store, tmp_path, folder):
    config = tmp_path / "two.toml"  # both coins fresh: the files are fine
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP"]\n'
    )
    text = main_part(get(store, CryptoSection.load(config, folder, SOURCES)))
    assert steps(text)["Daily prices"] == "Working"  # about the files' freshness only
    assert (
        "Fetched when the crypto importer is run (once a day is expected); no schedule yet" in text
    )
    assert "Fetched once a day" not in text
    schedule = re.search(r'<p class="pipe-also">.*?</p>', text, flags=re.S).group(0)
    assert "Daily schedule" in schedule and "Planned" in schedule


@pytest.mark.parametrize(
    "mode, paper",
    [
        (TradingMode(False, False), True),
        (TradingMode(True, False), True),
        (TradingMode(False, True), True),
        (TradingMode(True, True), False),
    ],
)
def test_the_safety_rules_follow_the_real_mode(tmp_path, folder, mode, paper):
    from tests.api.helpers import seeded_store

    store = Store(seeded_store().conn, allow_live=mode.live)
    rules = re.search(
        r'<ul class="crypto-rules">.*?</ul>',
        get(store, section(tmp_path, folder), mode=mode),
        flags=re.S,
    ).group(0)
    assert f"Trading mode now: {mode.label}." in rules
    assert mode.explanation.replace("'", "&#39;") in rules
    assert "No crypto order can be sent in any mode" in rules
    assert ("no real money moves" in rules) is paper
    assert ("Paper only" in rules) is paper


def test_each_step_state_has_a_styled_class(store, tmp_path, folder):
    text = get(store, section(tmp_path, folder))
    found = re.findall(
        r'<li class="pipe-step (is-[a-z-]+)">\s*<span class="pipe-name">\d\. ([^<]+)<', text
    )
    classes = {name: cls for cls, name in found}
    assert classes == {
        "Daily prices": "is-warn",  # SOL-GBP has no file: needs attention
        "Weekly screen": "is-not-reached",
        "AI analyst": "is-not-reached",
        "Risk gate": "is-not-reached",
        "Owner approval": "is-not-reached",
        "Paper order": "is-not-reached",
    }
    css = (Path(__file__).resolve().parents[2] / "src/finaethrex/api/static/app.css").read_text()
    for cls in set(classes.values()) | {"is-done", "is-failed"}:
        assert f".pipe-step.{cls}" in css, cls
    broken = get(store, section(tmp_path, tmp_path / "nowhere"))
    assert '<li class="pipe-step is-failed">' in broken


def test_allow_options_is_listed_and_crypto_limits_have_units(store, tmp_path, folder):
    main = main_part(get(store, section(tmp_path, folder)))
    assert '<tr id="limit-allow_options">' in main
    assert all(unit for _key, _label, unit in CRYPTO_LIMITS)


def licensed_folder(tmp_path):
    from tests.data.test_crypto_use import LicensedFixtureSource

    out = tmp_path / "licensed" / "crypto"
    for pair in ("BTC-GBP", "ETH-GBP"):
        refresh(LicensedFixtureSource(), out, pair, NOW)
    return out


def test_two_view_only_pairs_are_view_only(tmp_path):
    from tests.data.test_crypto_use import SOURCES_WITH_LICENSED

    folder = licensed_folder(tmp_path)

    config = tmp_path / "three.toml"
    config.write_text(
        'source = "licensed"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP", '
        '"SOL-GBP"]\nview_only = ["ETH-GBP", "SOL-GBP"]\n'
    )
    view = trading(CryptoSection.load(config, folder, SOURCES_WITH_LICENSED), LIMITS, NOW)
    screen = next(s for s in view.steps if s.name == "Weekly screen")
    assert "Would rank BTC-GBP once a week; ETH-GBP, SOL-GBP are view only" in screen.summary


def test_a_view_only_source_makes_every_pair_view_only(tmp_path, folder):
    """Coinbase is view only (owner, 9 Dec 2026): the page must not promise a screen."""
    view = trading(section(tmp_path, folder), LIMITS, NOW)
    screen = next(s for s in view.steps if s.name == "Weekly screen")
    assert screen.summary == VIEW_ONLY_SOURCE
    assert view.screen_pairs == ()
    assert view.view_only == ("BTC-GBP", "ETH-GBP", "SOL-GBP")
    assert all(c.view_only for c in view.prices.coins)


def test_a_source_licensed_for_analysis_would_rank_its_screen_pairs(tmp_path):
    from tests.data.test_crypto_use import LicensedFixtureSource

    folder = licensed_folder(tmp_path)

    config = tmp_path / "licensed.toml"
    config.write_text(
        'source = "licensed"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP", '
        '"SOL-GBP"]\nview_only = ["SOL-GBP"]\n'
    )
    sources = {**SOURCES, "licensed": LicensedFixtureSource}
    view = trading(CryptoSection.load(config, folder, sources), LIMITS, NOW)
    screen = next(s for s in view.steps if s.name == "Weekly screen")
    assert "Would rank BTC-GBP, ETH-GBP once a week; SOL-GBP is view only" in screen.summary
    assert [c.view_only for c in view.prices.coins] == [False, False, True]


def test_a_file_a_view_only_source_left_stays_view_only_on_the_page(tmp_path):
    """After switching to a licensed source, a pair whose figures Coinbase fetched is
    still view only: the page agrees with the gate (analysis_coins leaves it out)."""
    from tests.data.test_crypto_use import SOURCES_WITH_LICENSED, LicensedFixtureSource

    out = tmp_path / "market_data" / "crypto"
    refresh(source(), out, "BTC-GBP", NOW)  # Coinbase: view only
    refresh(LicensedFixtureSource(), out, "ETH-GBP", NOW)
    config = tmp_path / "licensed.toml"
    config.write_text(
        'source = "licensed"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP", '
        '"SOL-GBP"]\nview_only = ["SOL-GBP"]\n'
    )
    view = trading(CryptoSection.load(config, out, SOURCES_WITH_LICENSED), LIMITS, NOW)
    assert [c.view_only for c in view.prices.coins] == [True, False, True]
    assert view.screen_pairs == ("ETH-GBP",)
    assert view.view_only == ("BTC-GBP", "SOL-GBP")
    screen = next(s for s in view.steps if s.name == "Weekly screen")
    assert "Would rank ETH-GBP once a week; BTC-GBP, SOL-GBP are view only" in screen.summary
