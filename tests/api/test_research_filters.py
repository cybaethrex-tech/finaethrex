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
from finaethrex.data.provider import DataError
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
        assert "row-trend" not in r and "No price trend available" in r


def test_the_line_draws_the_closes_without_numbers(page):
    r = row(page(), "GRIT.US")
    spark = re.search(r'<svg class="spark".*?</svg>', r, re.S).group(0)
    assert 'aria-hidden="true"' in spark
    assert "<text" not in spark
    assert len(re.search(r'points="([^"]+)"', spark).group(1).split()) == charts.TREND_BARS


def test_one_bars_lookup_for_the_listed_symbols_shown(page, data):
    page()
    assert [sorted(c) for c in data.bars_calls] == [sorted(UK | US)]
    data.bars_calls.clear()
    page("&country=us")
    assert [sorted(c) for c in data.bars_calls] == [sorted(US)]


class Broken:
    """A data source whose every call fails, as an unreadable directory does. It counts
    the calls but name's: the company name was looked up per row before this page had
    filters, and is not this change's to count."""

    def __init__(self, error):
        self.error = error
        self.calls = 0

    def _fail(self, *args, **kwargs):
        self.calls += 1
        raise self.error

    universe = currency = bars = fundamentals = evidence = fx_rates = _fail

    def name(self, symbol):
        raise self.error


def store_with_rows(n: int):
    """The seeded run with ``n`` more scored, not selected symbols."""
    spec = copy.deepcopy(helpers.SPEC)
    spec["screen"]["scored"] += [
        {"symbol": f"X{i:03}", "rank": 10 + i, "selected": False, "combined": 0.1} for i in range(n)
    ]
    original = helpers.SPEC
    helpers.SPEC = spec
    try:
        return helpers.seeded_store()
    finally:
        helpers.SPEC = original


@pytest.mark.parametrize("error", [DataError("bad manifest"), OSError("disk")])
def test_a_broken_data_source_is_asked_a_few_times_not_per_row(error):
    store = store_with_rows(100)
    source = Broken(error)
    with make_client(store, FixedClock(NOW), data=source) as c:
        login(c)
        source.calls = 0
        text = c.get("/research?run=1").text
    store.conn.close()
    rows = symbols(text)
    assert len(rows) > 100
    assert source.calls <= 3, source.calls  # not two per row
    assert "row-trend" not in text
    assert text.count("No price trend available") == len(rows)
    assert options(text, "country")[-1][1] == f"Unknown ({len(rows)})"
    assert options(text, "currency")[-1][1] == f"Unknown ({len(rows)})"


# the geometry


def bars(closes, end=AS_OF):
    days = weekdays_to(end, len(closes))
    return [Bar(d, c, c, c, c, c, 1000) for d, c in zip(days, closes, strict=True)]


def trend(closes, end=AS_OF, as_of=AS_OF):
    return charts.close_trend(bars(closes, end), as_of)


def test_close_trend_needs_the_whole_window():
    assert trend(line("1", "2", 62)) is None
    assert trend(line("1", "2", 63)) is not None


def test_close_trend_ending_a_few_days_before_the_run_is_drawn():
    # a holiday or two: the last close five weekdays before as_of still counts
    assert trend(line("1", "2"), end=AS_OF - timedelta(days=7)) is not None


def test_close_trend_that_ended_long_before_the_run_is_not_drawn():
    # the last close in June, the run in November: not "the last 3 months"
    assert trend(line("1", "2"), end=date(2026, 6, 30)) is None
    assert trend(line("1", "2"), end=AS_OF - timedelta(days=8)) is None  # 6 weekdays


def test_close_trend_whose_63_closes_span_far_more_than_3_months_is_not_drawn():
    # 63 closes up to as_of, but with weeks missing: they reach back half a year
    spread = [b for i, b in enumerate(bars(line("1", "2", 126))) if i % 2 == 0 or i > 120]
    spread = spread[-charts.TREND_BARS :]
    assert spread[-1].date == AS_OF and (AS_OF - spread[0].date).days > 100
    assert charts.close_trend(spread, AS_OF) is None


def test_close_trend_uses_the_newest_window_only():
    t = trend([Decimal("1")] * 10 + line("4.00", "3.00"))
    assert (t.direction, t.change_pct) == ("down", Decimal("-25.0"))
    assert t.text == "down 25.0% over 3 months (63 trading days)"


def test_close_trend_without_a_positive_first_close_is_none():
    assert trend([Decimal("0")] + line("1", "2", 62)) is None


def test_a_change_that_rounds_to_zero_is_flat():
    t = trend(line("100.00", "100.04"))
    assert t.direction == "flat" and t.text.startswith("flat")
