"""The Tradaethrex name, and the sign-in page.

The page is a dark trading scene (wordmark and tagline, a candlestick chart with coins
and small glass cards, a world-markets strip, three feature points) beside a frosted
sign-in card. The page is public, so it shows only facts the server knows without a
login: the trading mode, today's date, and each exchange's local time and usual hours
(OPEN or CLOSED for London and New York when the holiday lists back it). The chart,
coins and cards are decoration with no values. No index names, tickers or prices, real
or invented. Its styles live in login.css, so app.css keeps its plain-design guard
(tests/api/test_contrast.py); login.css has its own guards here."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import finaethrex.api as api
from finaethrex.api import login_art
from finaethrex.api.login_art import market_art
from tests.api.helpers import login, make_client
from tests.api.test_account_login import make

STATIC = Path(api.__file__).parent / "static"
LOGIN_CSS = (STATIC / "login.css").read_text()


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
    for proof in (
        "Every order risk-checked",
        "Every decision logged",
        "AI research with human approval",
    ):
        assert proof in text


STRIP = re.compile(r'<ul class="lg-market-list">.*?</ul>', re.S)
CLOCK = re.compile(r'<time class="lg-market-time num" datetime="[^"]*">([^<]*)</time>')
HOURS = re.compile(r'<span class="lg-hours">((?:<span>[^<]*</span>)*)</span>')
HHMM = re.compile(r"[0-2]\d:[0-5]\d")
SESSION = re.compile(r"[0-2]\d:[0-5]\d to [0-2]\d:[0-5]\d")


def figures(page: str) -> list[str]:
    """Every figure on the page that is not allowed. In the world-markets strip the only
    numbers allowed are an HH:MM clock time inside a card's <time> element and the
    "HH:MM to HH:MM" sessions inside its hours element; nothing else in the strip may
    hold a digit. The rest of the page may hold no quote, market name or currency sign."""
    found = []
    strip = STRIP.search(page)
    rest = page
    if strip:
        rest = page.replace(strip.group(0), "")
        cards = strip.group(0)
        for clock in CLOCK.findall(cards):
            if not HHMM.fullmatch(clock):
                found.append(f"clock {clock!r}")
        cards = CLOCK.sub("", cards)
        for hours in HOURS.findall(cards):
            for session in re.findall(r"<span>([^<]*)</span>", hours):
                if not SESSION.fullmatch(session.rstrip(",")):
                    found.append(f"hours {session!r}")
        cards = HOURS.sub("", cards)
        text = readable(cards)
        found += [f"strip {m!r}" for m in re.findall(r"\S*\d\S*", text)]
        found += [f"strip {m!r}" for m in MARKET_NAMES.findall(text) + CURRENCY.findall(text)]
    text = readable(rest)
    for pattern in (MARKET_NAMES, PRICE_LIKE, CURRENCY):
        found += [m.group(0) for m in pattern.finditer(text)]
    return found


def test_the_page_shows_no_figures_beside_a_market_or_index_name(store, clock):
    for page in login_pages(store, clock):
        assert STRIP.search(page), "the page has its world-markets strip"
        assert not figures(page), figures(page)


def test_the_strip_s_only_numbers_are_clock_times_and_hours(anon):
    page = anon.get("/login").text
    cards = STRIP.search(page).group(0)
    assert len(CLOCK.findall(cards)) == 6
    for city in ("London", "New York", "Frankfurt", "Tokyo", "Hong Kong", "Mumbai"):
        assert f'<span class="lg-market-city">{city}</span>' in cards
    # The fixed clock: Friday 27 Nov 2026, 17:30 UTC.
    assert '<time class="lg-market-time num" datetime="2026-11-27T17:30+00:00">17:30</time>' in page
    assert "<span>09:00 to 11:30,</span><span>12:30 to 15:30</span>" in cards  # Tokyo


def test_the_figure_checks_would_catch_a_ticker(anon):
    # The checks are what keep quotes off the page: prove they bite, and that they
    # leave the page's real facts alone.
    for quote in ("FTSE 100 8,312.4 +0.42%", "GBP/USD 1.2703", "S&P 500 ▲", "Gold 2412"):
        assert MARKET_NAMES.search(quote) or PRICE_LIKE.search(quote), quote
    for fact in ("PAPER", "27 Nov 2026", "6-digit code", "Wait 10 seconds and try again."):
        assert not (MARKET_NAMES.search(fact) or PRICE_LIKE.search(fact)), fact
    page = anon.get("/login").text
    assert not figures(page)
    london = '<span class="lg-market-name">LSE</span>'
    tampered = [
        page.replace(london, '<span class="lg-market-name">LSE 7412</span>'),  # a level
        page.replace(london, london + "<span>+0.4%</span>"),  # a change
        page.replace(">17:30</time>", ">8,312.4</time>"),  # a price in the clock
        page.replace("<span>08:00 to 16:30</span>", "<span>08:00 to 16:30 up 2</span>"),
        page.replace("<span>08:00 to 16:30</span>", "<span>7412.30</span>"),
        page.replace(london, london + "<span>12:30</span>"),  # a time outside <time>
    ]
    for bad in tampered:
        assert bad != page
        assert figures(bad), bad[bad.index("lg-market-list") :][:400]


def test_the_scene_is_decoration_with_no_labels(anon):
    page = anon.get("/login").text
    stage = re.search(r'<div class="lg-stage" aria-hidden="true">.*?<main', page, flags=re.S)
    assert stage, "the scene is hidden from screen readers"
    stage = stage.group(0)
    svg = re.search(r'<svg class="lg-chart".*?</svg>', stage, flags=re.S).group(0)
    assert svg.count('<g class="lg-candle') == len(market_art().candles) >= 30
    assert svg.count("lg-tick lg-tick-") == 3  # the last three candles tick
    assert 'class="lg-ma"' in svg and 'class="lg-ma-glow"' in svg
    assert stage.count('class="lg-coin"') == 4 and stage.count('class="lg-mini ') == 3
    assert "<text" not in page  # no axis numbers, no labels: symbols are drawn
    assert not readable(stage).strip()  # no words or numbers anywhere in the scene


def test_the_card_shows_the_mode_and_the_servers_date(anon):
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


# login.css ------------------------------------------------------------------------------

REDUCED = "@media (prefers-reduced-motion: reduce)"


def css_rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) for every plain rule outside @keyframes and the reduced-motion
    block. Comments dropped."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    css = css[: css.index(REDUCED)] if REDUCED in css else css
    css = re.sub(r"@media[^{]*\{", "", css)  # flatten the layout media blocks
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def keyframes(css: str) -> dict[str, str]:
    return dict(re.findall(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*[^{}]*)\}", css))


def animated() -> dict[str, str]:
    """Selector -> its animation shorthand, for every rule that starts an animation."""
    out = {}
    for selector, body in css_rules(LOGIN_CSS):
        m = re.search(r"(?<![-\w])animation:\s*([^;]+)", body)
        if m and m.group(1).strip() != "none":
            out[selector] = m.group(1).strip()
    return out


def test_login_css_is_linked_from_the_sign_in_page_only(anon, client):
    assert '<link rel="stylesheet" href="/static/login.css">' in anon.get("/login").text
    assert "login.css" not in client.get("/").text
    assert anon.get("/static/login.css").status_code == 200


def test_login_css_uses_no_outside_assets():
    for banned in ("@import", "@font-face"):
        assert banned not in LOGIN_CSS, banned
    assert all(arg.strip() == "none" for arg in re.findall(r"url\(([^)]*)\)", LOGIN_CSS))


def test_animations_move_only_transform_and_opacity():
    frames = keyframes(LOGIN_CSS)
    assert len(frames) >= 8
    for name, body in frames.items():
        props = set(re.findall(r"([\w-]+)\s*:", body))
        assert props and props <= {"transform", "opacity"}, (name, props)
    for selector, body in css_rules(LOGIN_CSS):
        for value in re.findall(r"(?<![-\w])transition:\s*([^;]+)", body):
            props = {part.split()[0] for part in value.split(",")}
            assert props <= {"transform", "opacity"}, (selector, value)
    # No animation is started by a longhand that would escape the shorthand check.
    assert not re.search(r"animation-name", LOGIN_CSS)


def test_every_animation_stops_under_reduced_motion():
    reduced = LOGIN_CSS[LOGIN_CSS.index(REDUCED) :]
    block = re.search(r"\{\s*([^{}]*?)\s*\{([^{}]*)\}", reduced)
    selectors = {s.strip() for s in block.group(1).split(",")}
    assert "animation: none" in block.group(2)
    moving = animated()
    assert len(moving) >= 10
    missing = [s for s in moving if not set(s.split(", ")) <= selectors]
    assert not missing, missing


def test_the_draw_in_runs_once_and_the_rest_moves_slowly():
    moving = animated()
    assert "infinite" not in moving[".lg-wipe"] and "lg-wipe" in moving[".lg-wipe"]
    assert "infinite" not in moving[".lg-marker"]
    for glow in (".lg-glow-1", ".lg-glow-2", ".lg-glow-3"):
        seconds = float(re.search(r"(\d+(?:\.\d+)?)s", moving[glow]).group(1))
        assert 40 <= seconds <= 90, (glow, seconds)
    for selector, value in moving.items():
        seconds = float(re.search(r"(\d+(?:\.\d+)?)s", value).group(1))
        assert seconds >= 0.6, (selector, value)
        if "infinite" in value:
            assert seconds >= 2, (selector, value)


def test_the_form_never_waits_for_an_animation():
    # Nothing in the card is animated, and every one-off animation ends where the page
    # would be without it, so with animation off (reduced motion, or a browser without
    # CSS animation) the page is complete and the form usable from the first paint.
    for selector in animated():
        assert not re.search(r"lg-(card|form|field|submit|main|msg|note|title)", selector)
    frames = keyframes(LOGIN_CSS)
    assert "scaleX(1)" in frames["lg-wipe"].split("to", 1)[1]
    assert "opacity: 1" in frames["lg-fade"].split("to", 1)[1]


def test_the_page_renders_with_animation_disabled(store, clock):
    # The served page is the same whatever the visitor's motion setting: the form is in
    # the HTML, and login.css's reduced-motion block (checked above) turns every
    # animation off. Without login.css at all the form is still a plain working form.
    with make(store, clock) as client:
        page = client.get("/login").text
    no_css = re.sub(r'<link rel="stylesheet"[^>]*>', "", page)
    for name in ("username", "password", "code", "login_nonce"):
        assert f'name="{name}"' in no_css
    assert '<form method="post" action="/login" class="lg-form">' in no_css
    assert no_css.index("<main") < no_css.index('<section class="lg-markets"')


def test_the_page_weighs_under_300_kb(store, clock):
    with make(store, clock) as client:
        page = client.get("/login")
        linked = re.findall(r'(?:href|src)="(/static/[^"]+)"', page.text)
        assert set(linked) == {"/static/app.css", "/static/login.css", "/static/app.js"}
        total = len(page.content) + sum(len(client.get(u).content) for u in linked)
    # No images or outside files; url() in the page only points at the page's own #ids.
    assert re.search(r'<img|src="http|href="http|url\((?!#)', page.text) is None
    assert total < 300_000, total


def test_the_art_is_fixed_crisp_and_inside_its_frame():
    first, second = market_art(), market_art()
    assert first == second  # the same picture every time
    assert 70 <= len(first.candles) <= 90
    for c in first.candles:
        assert 0 <= c.x and c.x + login_art.BODY <= first.width
        assert c.wick_x == c.x + login_art.BODY // 2  # a 1px wick centred on a 7px body
        assert c.height >= 1
        assert login_art.TOP <= c.high <= c.top < c.top + c.height <= c.low + 1
        assert c.low <= login_art.PRICE_BOTTOM < login_art.VOLUME_TOP <= c.volume_top
    xs = [c.x for c in first.candles]
    assert {b - a for a, b in zip(xs, xs[1:], strict=False)} == {login_art.STEP}
    assert 0.6 <= login_art.BODY / login_art.STEP <= 0.7
    assert login_art.HEIGHT - login_art.VOLUME_TOP <= 0.15 * login_art.HEIGHT + 1
    assert [c.tick for c in first.candles[-3:]] == [1, 2, 3]
    assert first.ma_path.startswith("M") and "C" in first.ma_path  # a smooth curve
    assert set(first.symbols) == {"dollar", "pound", "euro", "yen"}


def test_the_chart_data_tells_a_market_story():
    """A range, a breakout, a pullback that holds above the range, then higher highs;
    55-60% up bars, small gaps, no bar that dwarfs the rest, no two alike in a row."""
    rows = login_art.series()
    opens, highs, lows, closes = ([r[k] for r in rows] for k in range(4))
    ranges = sorted(h - lo for h, lo in zip(highs, lows, strict=True))
    median = ranges[len(ranges) // 2]
    assert 0.55 <= sum(c >= o for o, c in zip(opens, closes, strict=True)) / len(rows) <= 0.60
    assert ranges[-1] <= 3.2 * median
    gaps = [abs(o - c) for o, c in zip(opens[1:], closes, strict=False)]
    assert max(gaps) < 0.5 * median
    breakout, pullback, rally = (
        login_art.RANGE_END,
        login_art.BREAKOUT_END,
        login_art.PULLBACK_END,
    )
    range_high = max(highs[:breakout])
    assert max(highs[breakout:pullback]) > range_high + 2 * median  # the breakout
    assert min(lows[pullback:rally]) > range_high  # the pullback holds above the range
    assert max(highs[-8:]) == max(highs) > max(highs[breakout:pullback]) + 2 * median
    dojis = sum(abs(close - o) < 0.05 * median for o, close in zip(opens, closes, strict=True))
    assert 3 <= dojis <= 7  # a few doji, not many
    drawn = [(k.top, k.height, k.high, k.low, k.up) for k in market_art().candles]
    assert all(x != y for x, y in zip(drawn, drawn[1:], strict=False))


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
    # The sample-data note is for the paper demo: beside "orders are real" it would
    # contradict the banner, so it follows the mode as this note does.
    with make_client(store, FixedClock(NOW), mode=mode) as client:
        login(client)
        home = client.get("/").text
    for shown in (page, home):
        assert ("Prices are delayed sample data" in shown) is (not mode.live)


SAMPLE_DATA_NOTE = "Prices are delayed sample data for demonstration only."


def test_the_sign_in_page_says_prices_are_sample_data(store, clock):
    """Owner, 9 Dec 2026: the prices come from a free source that does not license public
    display, so every form of the sign-in page says what they are."""
    for page in login_pages(store, clock):
        assert SAMPLE_DATA_NOTE in readable(page)


def test_every_dashboard_page_says_prices_are_sample_data(client):
    for path in ("/", "/proposals", "/research", "/attention"):
        assert SAMPLE_DATA_NOTE in readable(client.get(path).text), path
