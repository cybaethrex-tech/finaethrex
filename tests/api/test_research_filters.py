"""Research: filters by country and currency, the grouped view, and each row's price line.

Country comes from the market the data source stores (api/listing.py), currency from the
data source's instrument, the line from its daily closes up to the run's as_of. Offline:
a small data directory is written for each test."""

from __future__ import annotations

import copy
import html
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock, charts
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.screener.models import Bar
from tests.api import helpers
from tests.api.helpers import NOW, login, make_client
from tests.data.helpers import HEADER, write_dir

AS_OF = date.fromisoformat(helpers.SPEC["as_of"])  # 2026-11-27, a Friday


def weekdays_to(end: date, n: int) -> list[date]:
    days, day = [], end
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def csv(closes: list[Decimal], end: date = AS_OF, after: Decimal | None = None) -> str:
    """Daily bars ending on ``end`` with these closes; ``after``: one more bar the next
    Monday, after the run's as_of, which must never be drawn."""
    days = weekdays_to(end, len(closes))
    rows = [(d, c) for d, c in zip(days, closes, strict=True)]
    if after is not None:
        rows.append((end + timedelta(days=3), after))
    return HEADER + "".join(f"{d.isoformat()},{c},{c},{c},{c},{c},100000\n" for d, c in rows)


def line(first: str, last: str, n: int = charts.TREND_BARS) -> list[Decimal]:
    a, b = Decimal(first), Decimal(last)
    return [(a + (b - a) * i / (n - 1)).quantize(Decimal("0.01")) for i in range(n)]


def entry(name, currency, market):
    return {"name": name, "currency": currency, "market": market}


MANIFEST = {
    "symbols": {
        "ACME": entry("Acme", "GBP", "LSE"),
        "BOLT": entry("Bolt", "GBP", "LSE"),
        "CALM": entry("Calm", "USD", "LSE"),  # a London listing priced in dollars
        "DRFT": entry("Drift", "EUR", "LSE"),
        "GRIT.US": entry("Grit", "USD", "US"),
    }
}
BARS = {
    # 7 older bars, then the 63-bar window from 10.00 to 11.00: up 10.0%
    "ACME": csv([Decimal("9.00")] * 7 + line("10.00", "11.00"), after=Decimal("50.00")),
    "BOLT": csv(line("20.00", "15.00")),  # down 25.0%
    "CALM": csv(line("5.00", "6.00", 30)),  # too few closes for a line
    "DRFT": csv([Decimal("5.00")] * charts.TREND_BARS),  # flat
    "GRIT.US": csv(line("8.00", "8.40")),  # up 5.0%
}
UK = {"ACME", "BOLT", "CALM", "DRFT"}
US = {"GRIT.US"}


@pytest.fixture
def store():
    # GRIT becomes GRIT.US, a US share in the data source; FOGG (excluded) becomes
    # FOGG.US, which the data source does not list, so its market is unknown.
    spec = copy.deepcopy(helpers.SPEC)
    for s in spec["screen"]["scored"] + spec["screen"]["excluded"]:
        s["symbol"] = {"GRIT": "GRIT.US", "FOGG": "FOGG.US"}.get(s["symbol"], s["symbol"])
    original = helpers.SPEC
    helpers.SPEC = spec
    try:
        store = helpers.seeded_store()
    finally:
        helpers.SPEC = original
    yield store
    store.conn.close()


class Counting:
    """The data source, counting the bars lookups."""

    def __init__(self, inner):
        self.inner = inner
        self.bars_calls: list[tuple[str, ...]] = []

    def bars(self, symbols, as_of):
        symbols = tuple(symbols)
        self.bars_calls.append(symbols)
        assert as_of == AS_OF
        return self.inner.bars(symbols, as_of)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def data(tmp_path):
    root = write_dir(tmp_path / "md", manifest=MANIFEST, bars=BARS, fundamentals={})
    return Counting(DashboardDataSource(root))


@pytest.fixture
def page(store, data):
    with make_client(store, FixedClock(NOW), data=data) as c:
        login(c)

        def get(query: str = "") -> str:
            r = c.get("/research?run=1" + query)
            assert r.status_code == 200
            return r.text

        yield get


ROW_RE = re.compile(r'<th scope="row"><a class="sym num" href="/symbols/([^"]+)"')


def symbols(text: str) -> list[str]:
    return [html.unescape(s) for s in ROW_RE.findall(text)]


def row(text: str, symbol: str) -> str:
    start = text.index(f'href="/symbols/{symbol}"')
    return text[start : text.index("</tr>", start)]


def options(text: str, name: str) -> list[tuple[str, str, bool]]:
    block = re.search(rf'<select id="{name}" name="{name}">(.*?)</select>', text, re.S).group(1)
    found = re.findall(r'<option value="([^"]*)"( selected)?>([^<]*)</option>', block)
    return [(v, html.unescape(label), bool(sel)) for v, sel, label in found]


# the filters


def test_by_country_from_the_stored_market(page):
    assert set(symbols(page("&country=uk"))) == UK
    assert set(symbols(page("&country=us"))) == US


def test_unknown_country_is_every_symbol_the_source_does_not_list(page):
    everything = set(symbols(page()))
    unknown = set(symbols(page("&country=unknown")))
    assert unknown == everything - UK - US
    assert "FOGG.US" in unknown  # never taken for a US share from its suffix


def test_by_currency_from_the_data_source(page):
    assert set(symbols(page("&currency=USD"))) == {"CALM", "GRIT.US"}
    assert set(symbols(page("&currency=EUR"))) == {"DRFT"}
    assert set(symbols(page("&currency=GBP"))) == {"ACME", "BOLT"}
    everything = set(symbols(page()))
    assert set(symbols(page("&currency=unknown"))) == everything - UK - US


def test_filters_combine(page):
    assert set(symbols(page("&country=uk&currency=USD"))) == {"CALM"}
    assert symbols(page("&country=us&currency=EUR")) == []


def test_the_options_carry_counts_of_the_whole_universe(page):
    text = page("&country=us")
    total = len(symbols(page()))
    unknown = total - len(UK) - len(US)
    assert options(text, "country") == [
        ("", f"All ({total})", False),
        ("uk", "United Kingdom (4)", False),
        ("us", "United States (1)", True),
        ("unknown", f"Unknown ({unknown})", False),
    ]
    assert options(text, "currency") == [
        ("", f"All ({total})", False),  # the first option: shown when none is selected
        ("EUR", "EUR (1)", False),
        ("GBP", "GBP (2)", False),
        ("USD", "USD (2)", False),
        ("unknown", f"Unknown ({unknown})", False),
    ]


@pytest.mark.parametrize(
    "query",
    [
        "&country=fr",
        "&country=UK",
        "&country=gb",
        "&currency=XYZ",
        "&currency=usd",
        "&currency=%3Cscript%3E",
        "&view=bogus",
        "&country=&currency=",
    ],
)
def test_an_unknown_value_falls_back_to_all(page, query):
    plain = page()
    text = page(query)
    assert symbols(text) == symbols(plain)
    assert not any(sel for v, _, sel in options(text, "country") if v)
    assert not any(sel for v, _, sel in options(text, "currency") if v)
    assert "<script>" not in text.split("<main", 1)[-1]


def test_the_sort_links_and_the_form_keep_the_filters_and_the_view(page):
    text = page("&country=uk&currency=USD&view=grouped")
    assert "country=uk" in re.search(r'<a class="sort" href="([^"]+)"', text).group(1)
    assert "currency=USD" in re.search(r'<a class="sort" href="([^"]+)"', text).group(1)
    assert '<input type="hidden" name="view" value="grouped">' in text


def test_without_a_data_source_everything_is_unknown_and_has_no_line(client):
    text = client.get("/research?run=1&country=unknown&currency=unknown").text
    assert len(symbols(text)) == len(symbols(client.get("/research?run=1").text)) > 0
    assert "row-trend" not in text


# the grouped view


def headings(text: str) -> list[str]:
    return [
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip()
        for h in re.findall(r'<h2 class="research-group"[^>]*>(.*?)</h2>', text, re.S)
    ]


def sections(text: str) -> list[list[str]]:
    return [symbols(part) for part in text.split('<h2 class="research-group"')[1:]]


def test_grouped_shows_one_table_per_country_with_a_heading(page):
    text = page("&view=grouped&sort=symbol&dir=asc")
    unknown = len(symbols(page())) - len(UK) - len(US)
    assert headings(text) == ["United Kingdom 4", "United States 1", f"Unknown {unknown}"]
    uk, us, rest = sections(text)
    assert uk == sorted(UK) and us == sorted(US)
    assert rest == sorted(rest) and "FOGG.US" in rest
    assert text.count("<table") == 3
    assert 'class="flag" viewBox' in text.split('<h2 class="research-group"')[1]


def test_grouped_keeps_the_sort_and_the_filters(page):
    text = page("&view=grouped&sort=symbol&dir=desc&currency=GBP")
    assert headings(text) == ["United Kingdom 2"]
    assert sections(text) == [["BOLT", "ACME"]]
    text = page("&view=grouped&sort=symbol&dir=desc&currency=USD")
    assert headings(text) == ["United Kingdom 1", "United States 1"]
    assert sections(text) == [["CALM"], ["GRIT.US"]]


def test_the_toggle_shows_the_current_layout(page):
    flat, grouped = page(), page("&view=grouped")
    current = re.compile(r'<a href="([^"]+)" aria-current="page">([^<]+)</a>')
    assert current.search(flat).group(2) == "One table"
    assert current.search(grouped).group(2) == "By country"
    assert "view=grouped" in re.search(r'<a href="([^"]+)">By country</a>', flat).group(1)
    assert "research-group" not in flat


# the price line


def test_a_rising_row_is_teal_and_says_so(page):
    r = row(page(), "ACME")
    assert 'class="row-trend trend-up"' in r and 'class="spark"' in r
    assert "up 10.0% over 3 months (63 trading days)" in r  # the bar after as_of is left out


def test_a_falling_row_is_coral_and_says_so(page):
    r = row(page(), "BOLT")
    assert 'class="row-trend trend-down"' in r
    assert "down 25.0% over 3 months (63 trading days)" in r


def test_a_flat_row_says_flat(page):
    r = row(page(), "DRFT")
    assert 'class="row-trend trend-flat"' in r and "flat over 3 months" in r


def test_too_few_closes_or_none_get_a_dash(page):
    for sym in ("CALM", "FOGG.US"):  # 30 closes; not in the data source
        r = row(page(), sym)
        assert "row-trend" not in r and "No trend: fewer than 63 daily closes" in r


def test_the_line_draws_the_closes_without_numbers(page):
    r = row(page(), "GRIT.US")
    spark = re.search(r'<svg class="spark".*?</svg>', r, re.S).group(0)
    assert 'aria-hidden="true"' in spark
    assert "<text" not in spark
    assert len(re.search(r'points="([^"]+)"', spark).group(1).split()) == charts.TREND_BARS


def test_one_bars_lookup_per_symbol_shown(page, data):
    text = page()
    shown = symbols(text)
    assert sorted(s for call in data.bars_calls for s in call) == sorted(shown)
    data.bars_calls.clear()
    page("&country=us")
    assert sorted(s for call in data.bars_calls for s in call) == sorted(US)


# the geometry


def bars(closes):
    days = weekdays_to(AS_OF, len(closes))
    return [Bar(d, c, c, c, c, c, 1000) for d, c in zip(days, closes, strict=True)]


def test_close_trend_needs_the_whole_window():
    assert charts.close_trend(bars(line("1", "2", 62))) is None
    assert charts.close_trend(bars(line("1", "2", 63))) is not None


def test_close_trend_uses_the_newest_window_only():
    t = charts.close_trend(bars([Decimal("1")] * 10 + line("4.00", "3.00")))
    assert (t.direction, t.change_pct) == ("down", Decimal("-25.0"))
    assert t.text == "down 25.0% over 3 months (63 trading days)"


def test_close_trend_without_a_positive_first_close_is_none():
    assert charts.close_trend(bars([Decimal("0")] + line("1", "2", 62))) is None


def test_a_change_that_rounds_to_zero_is_flat():
    t = charts.close_trend(bars(line("100.00", "100.04")))
    assert t.direction == "flat" and t.text.startswith("flat")
