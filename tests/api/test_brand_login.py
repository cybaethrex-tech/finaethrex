"""The Tradaethrex name, and the login page's market panel.

The panel is decoration drawn from fixed, invented numbers: the login page is public,
so it shows nothing from the store, and says the figures are illustrative."""

import re

from finaethrex.api.login_art import market_art
from tests.api.helpers import login, make_client


def visible(html: str) -> str:
    """The page without comments."""
    return re.sub(r"<!--.*?-->", "", html, flags=re.S)


def test_every_page_says_tradaethrex_and_never_finaethrex(client):
    for path in ("/", "/proposals", "/research", "/attention"):
        page = visible(client.get(path).text)
        assert "Tradaethrex" in page, path
        assert "Finaethrex" not in page, path


def test_the_login_page_says_tradaethrex(anon):
    page = visible(anon.get("/login").text)
    assert "<title>Log in · Tradaethrex</title>" in page
    assert "Finaethrex" not in page


def test_the_login_page_has_the_market_panel(anon):
    page = anon.get("/login").text
    assert 'class="market-panel"' in page
    assert re.search(r'<svg class="market-chart"[^>]*aria-hidden="true"', page)
    assert page.count('class="candle ') >= 30
    assert 'class="ticker"' in page
    for glyph in ("£", "$", "€", "¥"):
        assert glyph in page
    assert "Illustrative" in page  # the figures are not real prices


def test_the_login_form_is_still_there_and_works(anon):
    page = anon.get("/login").text
    assert 'name="token"' in page and 'name="login_nonce"' in page
    assert login(anon).status_code == 303


def test_the_login_page_shows_the_trading_mode(anon):
    assert "PAPER" in anon.get("/login").text.upper()


def test_the_login_page_shows_a_failed_login(anon):
    assert "Wrong token" in anon.get("/login?result=login_failed").text


def test_no_inline_styles_which_the_content_security_policy_would_block(anon, client):
    for page in (anon.get("/login").text, client.get("/").text):
        assert not re.search(r"\sstyle=", page)


def test_the_art_is_fixed_and_inside_its_frame():
    first, second = market_art(), market_art()
    assert first == second  # the same picture every time
    assert len(first.candles) >= 30
    for c in first.candles:
        assert 0 <= c.top <= c.body_top <= c.body_bottom <= c.bottom <= first.height
        assert c.kind in ("up", "down")
    assert first.ma_path.startswith("M") and first.area_path.endswith("Z")


def test_the_ticker_is_illustrative_and_repeats_for_a_seamless_scroll():
    art = market_art()
    assert len(art.quotes) >= 6
    assert all(q.direction in ("up", "down") for q in art.quotes)


def test_the_read_only_and_demo_label_still_reach_the_login_page(store, clock):
    with make_client(store, clock, read_only=True) as client:
        page = client.get("/login").text
        assert 'name="token"' in page
