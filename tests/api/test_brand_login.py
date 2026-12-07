"""The Tradaethrex name, and the sign-in page.

The page is the first screen of a trading terminal: a brand panel (wordmark, one-line
statement, three proof points, one quiet line chart) beside the sign-in form. The page
is public, so it shows only facts the server knows without a login: the trading mode
and today's date. No index names, tickers or prices, real or invented."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import finaethrex.api as api
from finaethrex.api.login_art import market_art
from tests.api.helpers import login, make_client
from tests.api.test_account_login import make

CSS = (Path(api.__file__).parent / "static" / "app.css").read_text()


def visible(html: str) -> str:
    """The page without comments."""
    return re.sub(r"<!--.*?-->", "", html, flags=re.S)


class Text(HTMLParser):
    """The text a visitor can read or hear: element text plus the attributes that are
    shown or spoken. Script bodies and SVG geometry are not text."""

    SPOKEN = ("title", "aria-label", "placeholder", "alt", "label")

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        for name, value in attrs:
            if name in self.SPOKEN and value:
                self.parts.append(value)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def readable(html: str) -> str:
    parser = Text()
    parser.feed(visible(html))
    return " ".join(" ".join(parser.parts).split())


# Market, index, currency and commodity names, and a few tickers.
MARKET_NAMES = re.compile(
    r"\b(FTSE|S&P|NASDAQ|Nasdaq|Dow|DJIA|DAX|CAC|Nikkei|Hang Seng|Stoxx|STOXX|"
    r"Russell|VIX|GBP|USD|EUR|JPY|CHF|AUD|CAD|BTC|ETH|Bitcoin|Brent|WTI|Crude|Gold|"
    r"Silver|Oil|AAPL|MSFT|TSLA|NVDA|AMZN)\b"
)
# Anything that reads as a quote: a decimal (1.2703), thousands (8,312), a percentage,
# a signed change (+0.4), a currency amount, or an up/down arrow.
PRICE_LIKE = re.compile(r"\d[.,]\d|\d\s?%|[+−-]\d|[£$€¥]\s?\d|\d\s?[£$€¥]|[▲▼↑↓]")
CURRENCY = re.compile(r"[£$€¥]")


def login_pages(store, clock):
    """The sign-in page in each of its forms: the account form, the token form, the
    read-only demo, and with each message the page can show."""
    pages = []
    with make(store, clock) as client:
        for suffix in ("", "?result=login_failed", "?result=login_slowed", "?result=logged_out"):
            pages.append(client.get("/login" + suffix).text)
    with make_client(store, clock) as client:
        pages.append(client.get("/login").text)
        pages.append(client.get("/login?result=login_failed").text)
    with make_client(store, clock, read_only=True) as client:
        pages.append(client.get("/login").text)
    return pages


def test_every_page_says_tradaethrex_and_never_finaethrex(client):
    for path in ("/", "/proposals", "/research", "/attention"):
        page = visible(client.get(path).text)
        assert "Tradaethrex" in page, path
        assert "Finaethrex" not in page, path


def test_the_sign_in_page_says_tradaethrex(anon):
    page = visible(anon.get("/login").text)
    assert "<title>Sign in · Tradaethrex</title>" in page
    assert re.search(r'<p class="lg-wordmark">.*Tradaethrex</p>', page, flags=re.S)
    assert "Finaethrex" not in page


def test_the_brand_panel_says_what_the_product_is(anon):
    text = readable(anon.get("/login").text)
    assert "AI research, rule-based risk control" in text
    for proof in ("Every order risk-checked", "Every decision logged", "Paper trading by default"):
        assert proof in text


def test_the_page_shows_no_figures_beside_a_market_or_index_name(store, clock):
    for page in login_pages(store, clock):
        text = readable(page)
        assert not MARKET_NAMES.search(text), MARKET_NAMES.search(text)
        assert not PRICE_LIKE.search(text), PRICE_LIKE.search(text)
        assert not CURRENCY.search(text), CURRENCY.search(text)


def test_the_figure_checks_would_catch_a_ticker():
    # The patterns above are what keep quotes off the page: prove they bite, and that
    # they leave the page's real facts alone.
    for quote in ("FTSE 100 8,312.4 +0.42%", "GBP/USD 1.2703", "S&P 500 ▲", "Gold 2412"):
        assert MARKET_NAMES.search(quote) or PRICE_LIKE.search(quote), quote
    for fact in ("PAPER", "27 Nov 2026", "6-digit code", "Wait 10 seconds and try again."):
        assert not (MARKET_NAMES.search(fact) or PRICE_LIKE.search(fact)), fact


def test_the_chart_is_one_quiet_line_with_no_labels(anon):
    page = anon.get("/login").text
    svg = re.search(r'<svg class="lg-chart".*?</svg>', page, flags=re.S)
    assert svg, "the brand panel has its chart"
    svg = svg.group(0)
    assert 'aria-hidden="true"' in svg.split(">", 1)[0]
    assert svg.count('class="lg-line"') == 1
    assert svg.count('class="lg-grid"') >= 3
    assert "<text" not in svg  # no axis numbers, no labels
    assert "<rect" not in svg and "<circle" not in svg  # no candles, no markers


def test_the_strip_shows_the_mode_and_the_servers_date(anon):
    page = anon.get("/login").text
    assert '<div class="banner paper" role="status" id="mode-banner">' in page
    assert '<strong class="mode">PAPER</strong>' in page
    # The tests' fixed clock reads 27 Nov 2026, 17:30 UTC: the date is the server's.
    assert '<span class="lg-date num">27 Nov 2026</span>' in page


def test_the_account_form_has_labels_hints_and_one_button(store, clock):
    with make(store, clock) as client:
        page = client.get("/login").text
    order = [page.index(f'<label for="{name}"') for name in ("username", "password", "code")]
    assert order == sorted(order)
    assert re.search(r'<input id="username" name="username"[^>]*autocomplete="username"', page)
    assert re.search(
        r'<input id="password" name="password"[^>]*autocomplete="current-password"', page
    )
    code = re.search(r'<input id="code" name="code"[^>]*>', page).group(0)
    for attr in ('inputmode="numeric"', 'autocomplete="one-time-code"', 'pattern="[0-9 ]{6,7}"'):
        assert attr in code
    assert "lg-code" in code
    assert "placeholder" not in page  # labels, not placeholder text
    assert page.count('type="submit"') == 1
    assert '<button type="submit" class="lg-submit">Sign in</button>' in page
    assert 'name="login_nonce"' in page


def test_the_token_form_still_works(anon):
    page = anon.get("/login").text
    assert '<label for="token">Access token</label>' in page
    assert 'name="token"' in page and 'name="login_nonce"' in page
    assert login(anon).status_code == 303


def test_an_error_appears_once_above_the_button(store, clock):
    with make(store, clock) as client:
        page = client.get("/login?result=login_failed").text
    assert page.count('role="alert"') == 1
    alert = page.index('role="alert"')
    assert page.index('name="code"') < alert < page.index('type="submit"')
    assert "Wrong username, password or code, or too many attempts. Wait and try again." in page
    assert "token" not in page[alert : page.index('type="submit"')].lower()


def test_the_token_form_s_error_speaks_of_the_token_only(anon):
    page = anon.get("/login?result=login_failed").text
    assert "Wrong token, or too many attempts. Wait and try again." in page
    assert "username" not in page.lower()


def test_the_footnote_sits_under_the_form(anon):
    page = anon.get("/login").text
    note = "Research prototype. Paper trading only. Not financial advice."
    assert note in page
    assert page.index("</form>") < page.index(note)


def test_no_inline_styles_which_the_content_security_policy_would_block(anon, client):
    for page in (anon.get("/login").text, client.get("/").text):
        assert not re.search(r"\sstyle=", page)
        assert "<style" not in page


def sign_in_css() -> str:
    return CSS[CSS.index("/* Sign-in page") :]


@pytest.mark.parametrize("word", ["infinite", "alternate", "ticker", "drift", "pulse", "glyph"])
def test_nothing_on_the_page_moves_without_end(word):
    assert word not in sign_in_css()


def test_the_draw_in_animation_runs_once_and_respects_reduced_motion():
    css = sign_in_css()
    assert re.search(r"animation: lg-draw [^;]*forwards", css)
    reduced = css[css.index("@media (prefers-reduced-motion: reduce)") :]
    assert ".lg-line" in reduced and "animation: none" in reduced


def test_the_art_is_fixed_and_inside_its_frame():
    first, second = market_art(), market_art()
    assert first == second  # the same picture every time
    assert first.line_path.startswith("M")
    numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", first.line_path)]
    xs, ys = numbers[0::2], numbers[1::2]
    assert len(xs) >= 30
    assert all(0 <= x <= first.width for x in xs)
    assert all(0 <= y <= first.height for y in ys)
    assert all(0 < g < first.height for g in first.gridlines)


def test_the_read_only_and_demo_label_still_reach_the_login_page(store, clock):
    with make_client(store, clock, read_only=True) as client:
        page = client.get("/login").text
        assert 'name="token"' in page
        assert "Read-only demo" in page


@pytest.mark.parametrize(
    ("file_live", "env_live", "note"),
    [
        (False, False, "Research prototype. Paper trading only. Not financial advice."),
        (True, False, "Research prototype. Paper trading only. Not financial advice."),
        (False, True, "Research prototype. Paper trading only. Not financial advice."),
        (True, True, "Research prototype. Live trading: orders are real. Not financial advice."),
    ],
)
def test_the_footnote_follows_the_trading_mode(file_live, env_live, note):
    """The note under the form can never contradict the banner: it says paper exactly
    when the banner does."""
    from finaethrex.store import Store
    from finaethrex.trading_mode import TradingMode
    from tests.api.helpers import NOW, FixedClock, seeded_store

    mode = TradingMode(file_live=file_live, env_live=env_live)
    store = Store(seeded_store().conn, allow_live=mode.live)
    with make_client(store, FixedClock(NOW), mode=mode) as client:
        page = client.get("/login").text
    assert note in page
    assert ("Paper trading only" in page) is (not mode.live)
    assert f'<strong class="mode">{mode.label}</strong>' in page
