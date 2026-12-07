"""The Research page's market heatmap: the squarified layout, the change over a day or a
week from the data source's closes, one map per market and currency, and the page.
Offline: a small data directory is written for each test."""

from __future__ import annotations

import copy
import html
import itertools
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.analyst.models import FundamentalsSnapshot
from finaethrex.api import FixedClock, heatmap
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.api.listing import LISTINGS, UNKNOWN
from finaethrex.screener.models import Bar
from tests.api import helpers
from tests.api.helpers import NOW, login, make_client
from tests.api.test_research_filters import AS_OF, Broken, entry, weekdays_to
from tests.data.helpers import HEADER, write_dir

D = Decimal

# the treemap


def overlap(a: heatmap.Rect, b: heatmap.Rect) -> float:
    w = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    h = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return max(0.0, w) * max(0.0, h)


@pytest.mark.parametrize(
    "values, width, height",
    [
        ([6, 6, 4, 3, 2, 2, 1], 600, 400),
        ([1], 300, 100),
        ([5, 1], 100, 300),
        ([3000, 1200, 800, 40, 7, 7, 3, 1, 0.5], 1100, 460),
        ([float(v) for v in range(1, 120)], 360, 560),
    ],
)
def test_squarify_areas_are_proportional_inside_the_box_without_overlaps(values, width, height):
    rects = heatmap.squarify(values, width, height)
    assert len(rects) == len(values)
    total = sum(values)
    for v, r in zip(values, rects, strict=True):
        assert r.w * r.h == pytest.approx(v / total * width * height, rel=1e-6)
        assert r.x >= -1e-6 and r.y >= -1e-6
        assert r.x + r.w <= width + 1e-6 and r.y + r.h <= height + 1e-6
    for a, b in itertools.combinations(rects, 2):
        assert overlap(a, b) < 1e-6
    assert heatmap.squarify(values, width, height) == rects  # deterministic


def test_squarify_keeps_the_order_given_and_puts_the_biggest_top_left():
    rects = heatmap.squarify([1, 9, 3], 300, 300)
    assert (rects[1].x, rects[1].y) == (0, 0)
    assert rects[1].w * rects[1].h > rects[2].w * rects[2].h > rects[0].w * rects[0].h


def test_squarify_keeps_tiles_near_square():
    rects = heatmap.squarify([1.0] * 16, 400, 400)
    assert all(max(r.w / r.h, r.h / r.w) < 1.01 for r in rects)


def test_squarify_refuses_a_value_that_is_not_above_zero():
    assert heatmap.squarify([], 10, 10) == []
    with pytest.raises(ValueError):
        heatmap.squarify([3, 0], 10, 10)


# the change, its colour and its words


def bars(closes, end=AS_OF):
    days = weekdays_to(end, len(closes))
    return [Bar(d, D(c), D(c), D(c), D(c), D(c), 1000) for d, c in zip(days, closes, strict=True)]


CLOSES = [100] * 10 + [100, 101, 102, 103, 104, 110]


def test_a_day_is_the_last_close_against_the_one_before():
    assert heatmap.change(bars(CLOSES), AS_OF, "day") == (D("5.8"), AS_OF - timedelta(days=1))


def test_a_week_is_the_last_close_against_the_one_five_trading_days_before():
    pct, base = heatmap.change(bars(CLOSES), AS_OF, "week")
    assert pct == D("10.0") and base == AS_OF - timedelta(days=7)


def test_no_change_when_the_last_close_is_not_the_maps_day_or_closes_are_missing():
    late = bars(CLOSES, AS_OF - timedelta(days=1))
    assert heatmap.change(late, AS_OF, "day") is None  # its last close is a day early
    assert heatmap.change(bars([100]), AS_OF, "day") is None
    assert heatmap.change(bars([100] * 5), AS_OF, "week") is None
    gap = bars(CLOSES)
    gap = [*gap[:-2], gap[-1]]  # the close before the last is missing: still within a week
    assert heatmap.change(gap, AS_OF, "day") is not None
    far = [Bar(AS_OF - timedelta(days=20), *[D(100)] * 5, 1), gap[-1]]
    assert heatmap.change(far, AS_OF, "day") is None
    assert heatmap.change(bars([0, 1]), AS_OF, "day") is None


@pytest.mark.parametrize(
    "pct, period, cls",
    [
        ("0.0", "day", "heat-flat"),
        ("0.1", "day", "heat-up-1"),
        ("1.3", "day", "heat-up-2"),
        ("3.0", "day", "heat-up-3"),
        ("5.0", "day", "heat-up-4"),
        ("12.0", "day", "heat-up-4"),
        ("-0.2", "day", "heat-down-1"),
        ("-4.9", "day", "heat-down-4"),
        ("-5.0", "week", "heat-down-2"),
        ("-30", "week", "heat-down-4"),
    ],
)
def test_the_colour_band_is_capped_at_5_percent_a_day_and_10_a_week(pct, period, cls):
    assert heatmap.band(D(pct), period) == cls


def test_the_change_always_carries_a_sign():
    assert heatmap.pct_text(D("1.2")) == "+1.2%"
    assert heatmap.pct_text(D("-0.4")) == "−0.4%"
    assert heatmap.pct_text(D("0.0")) == "±0.0%"


def test_labels_are_hidden_on_small_tiles():
    assert heatmap._label(200, 100, "ACME", "+1.2%", (30, 22)) == (30, True)
    assert heatmap._label(60, 22, "ACME", "+1.2%", (30, 22, 12)) == (12, False)
    assert heatmap._label(20, 20, "ACME", "+1.2%", (30, 22, 12)) == (0, False)
    assert heatmap._label(300, 20, "AAPL.US", "+1.2%", (12,)) == (12, False)


def test_market_values_read_short():
    assert heatmap.compact_money(D("3210000000000"), "USD") == "$3.21tn"
    assert heatmap.compact_money(D("7703531863"), "GBP") == "£7.70bn"
    assert heatmap.compact_money(D("412000000"), "EUR") == "€412m"
    assert heatmap.compact_money(D("15000000"), "CHF") == "15.0m CHF"


def test_the_latest_published_market_value_above_zero():
    def snap(day, cap):
        return FundamentalsSnapshot(date.fromisoformat(day), date(2025, 1, 1), {"market_cap": cap})

    snaps = (snap("2026-03-01", D(5)), snap("2026-08-01", D(7)), snap("2026-10-01", None))
    assert heatmap.latest_cap(snaps) == (D(7), date(2026, 8, 1))
    assert heatmap.latest_cap((snap("2026-03-01", D(0)),)) is None
    assert heatmap.latest_cap(None) is None


# the groups


UK, US = LISTINGS["LSE"], LISTINGS["US"]


def company(symbol, listing=UK, currency="GBP", cap="1000000000", closes=CLOSES, end=AS_OF):
    capped = None if cap is None else (D(cap), date(2026, 8, 1))
    return heatmap.Entry(symbol, f"{symbol} plc", listing, currency, bars(closes, end), capped)


def test_groups_never_mix_currencies_or_markets():
    entries = [
        company("A"),
        company("B", cap="3000000000"),
        company("C", currency="USD"),
        company("D.US", US, "USD"),
        company("E.US", US, "USD", cap="2000000000"),
    ]
    h = heatmap.build(entries, AS_OF, "day")
    found = [(g.listing.market, g.currency, [t.symbol for t in g.wide.tiles]) for g in h.groups]
    assert found == [
        ("LSE", "GBP", ["B", "A"]),  # biggest first
        ("LSE", "USD", ["C"]),
        ("US", "USD", ["E.US", "D.US"]),
    ]
    for g in h.groups:
        assert [t.symbol for t in g.narrow.tiles] == [t.symbol for t in g.wide.tiles]
    assert h.left_out == ()


def test_companies_without_a_market_value_or_a_change_are_left_out_and_named():
    entries = [
        company("A"),
        company("NOCAP", cap=None),
        company("LATE", end=AS_OF - timedelta(days=1)),
        heatmap.Entry("GONE", None, UNKNOWN, None, (), None),
        company("OLD.US", US, "USD", end=AS_OF - timedelta(days=21)),
    ]
    h = heatmap.build(entries, AS_OF, "day")
    assert [t.symbol for g in h.groups for t in g.wide.tiles] == ["A"]
    assert dict(h.left_out) == {
        "no market value": ("NOCAP",),
        f"no close on {AS_OF.day} Nov 2026 or the one before it": ("LATE",),
        "not listed by the data source": ("GONE",),
        "no recent closes": ("OLD.US",),  # its whole market's closes are stale
    }
    week = heatmap.build(entries, AS_OF, "week")
    assert ("LATE",) in dict(week.left_out).values()


def test_tiles_carry_the_period_colour_and_an_accessible_name():
    h = heatmap.build([company("A"), company("B", closes=[50, 49])], AS_OF, "day")
    a, b = h.groups[0].wide.tiles
    assert (a.band, a.pct) == ("heat-up-4", "+5.8%")
    assert (b.band, b.pct) == ("heat-down-2", "−2.0%")
    assert a.label == (
        "A, A plc: market value £1.00bn (published 1 Aug 2026), up 5.8% since the close of "
        "26 Nov 2026"
    )
    assert h.period_text(h.groups[0].end) == "Change over the last trading day to 27 Nov 2026"
    assert heatmap.build([company("A")], AS_OF, "week").groups[0].wide.tiles[0].pct == "+10.0%"
    assert heatmap.build([company("A")], AS_OF, "fortnight").period == "day"


def test_without_a_data_date_there_is_no_map():
    h = heatmap.build([company("A")], None, "day")
    assert h.groups == () and h.problem


# the page

FUND = {
    "ACME": [{"published_on": "2026-08-01", "period_end": "2026-06-30", "roe": "0.1",
              "debt_to_equity": "0.5", "market_cap": "2000000000"}],
    "BOLT": [{"published_on": "2026-09-01", "period_end": "2026-06-30", "roe": "0.1",
              "debt_to_equity": "0.5", "market_cap": "1000000000"}],
    "CALM": [{"published_on": "2026-09-01", "period_end": "2026-06-30", "roe": "0.1",
              "debt_to_equity": "0.5", "market_cap": "500000000"}],
    "GRIT.US": [{"published_on": "2026-09-01", "period_end": "2026-06-30", "roe": "0.1",
                 "debt_to_equity": "0.5", "market_cap": "3000000000"}],
}  # fmt: skip


def csv(closes, end=AS_OF, after=None):
    days = weekdays_to(end, len(closes))
    rows = list(zip(days, closes, strict=True))
    if after is not None:
        rows.append((end + timedelta(days=3), after))  # after the run's as_of: never used
    return HEADER + "".join(f"{d.isoformat()},{c},{c},{c},{c},{c},100000\n" for d, c in rows)


MANIFEST = {
    "symbols": {
        "ACME": entry("Acme", "GBP", "LSE"),
        "BOLT": entry("Bolt", "GBP", "LSE"),
        "CALM": entry("Calm", "USD", "LSE"),  # a London listing priced in dollars
        "DRFT": entry("Drift", "EUR", "LSE"),  # no market value
        "GRIT.US": entry("Grit", "USD", "US"),
    }
}
BARS = {
    "ACME": csv(CLOSES, after=500),  # day +5.8%, week +10.0%
    "BOLT": csv([52] * 11 + [50, 50, 50, 50, 49]),  # day −2.0%, week −5.8%
    "CALM": csv([5] * 16),  # unchanged
    "DRFT": csv([5] * 16),
    "GRIT.US": csv([8] * 15 + [9]),  # day +12.5%
}


@pytest.fixture
def store():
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


@pytest.fixture
def page(store, tmp_path):
    root = write_dir(tmp_path / "md", manifest=MANIFEST, bars=BARS, fundamentals=FUND)
    with make_client(store, FixedClock(NOW), data=DashboardDataSource(root)) as c:
        login(c)

        def get(query: str = "") -> str:
            r = c.get("/research?run=1" + query)
            assert r.status_code == 200
            return r.text

        yield get


def card(text: str) -> str:
    start = text.index('<section class="card heat-card"')
    return text[start : text.index("</section>", start)]


def maps(text: str) -> dict[str, list[str]]:
    """Each map's heading -> the symbols of its wide drawing's tiles, in order."""
    out = {}
    for fig in re.findall(r'<figure class="heat-group">(.*?)</figure>', card(text), re.S):
        title = re.search(r'class="heat-title"[^>]*>(.*?)<span class="tab-count">', fig, re.S)
        heading = html.unescape(re.sub(r"<.*?>", "", title.group(1))).strip()
        wide = fig[fig.index("heat-wide") : fig.index("heat-narrow")]
        out[heading] = re.findall(r'<a href="/symbols/([^"]+)" class="heat-tile"', wide)
    return out


def test_one_map_per_market_and_currency_sized_by_market_value(page):
    assert maps(page()) == {
        "United Kingdom · sized by market value in GBP": ["ACME", "BOLT"],
        "United Kingdom · sized by market value in USD": ["CALM"],
        "United States · sized by market value in USD": ["GRIT.US"],
    }


def test_left_out_companies_are_named_with_the_reason(page):
    text = html.unescape(card(page()))
    assert "Not in the map: DRFT: no market value." in text
    assert (
        "Not in the map: ECHO, FOGG.US, HLDA, HLDB, HLDC, HLDD: not listed by the data source."
        in text
    )


def test_tiles_link_to_their_symbol_and_are_named(page):
    text = html.unescape(card(page()))
    name = (
        "ACME, Acme: market value £2.00bn (published 1 Aug 2026), up 5.8% since the close "
        "of 26 Nov 2026"
    )
    assert f'<a href="/symbols/ACME" class="heat-tile" aria-label="{name}"><title>{name}' in text
    assert ">+5.8%</text>" in text and ">−2.0%</text>" in text and ">±0.0%</text>" in text
    assert 'class="heat-up-4"' in text and 'class="heat-down-2"' in text
    assert "Change over the last trading day to 27 Nov 2026" in text
    assert "style=" not in text and "<script" not in text


def test_week_measures_five_trading_days(page):
    text = html.unescape(card(page("&heat=week")))
    assert ">+10.0%</text>" in text and ">−5.8%</text>" in text
    assert "Change over the last 5 trading days to 27 Nov 2026" in text
    assert "Up 10% or more" in text


def test_the_toggle_marks_the_period_and_keeps_the_filters(page):
    text = page("&heat=week&country=uk&currency=GBP&sort=symbol&dir=desc&view=grouped")
    toggle = re.search(r'aria-label="Heatmap period">(.*?)</nav>', text, re.S).group(1)
    links = dict(
        (label, href) for href, label in re.findall(r'href="([^"]+)"[^>]*>(\w+)</a>', toggle)
    )
    assert 'aria-current="page">Week</a>' in toggle
    for href in links.values():
        href = html.unescape(href)
        for kept in (
            "country=uk",
            "currency=GBP",
            "sort=symbol",
            "dir=desc",
            "view=grouped",
            "run=1",
        ):
            assert kept in href
    assert "heat=day" in html.unescape(links["Day"]) and "heat=week" not in links["Day"]
    assert '<input type="hidden" name="heat" value="week">' in text
    sort_link = html.unescape(re.search(r'<a class="sort" href="([^"]+)"', text).group(1))
    assert "heat=week" in sort_link


def test_an_unknown_period_is_a_day(page):
    assert 'aria-current="page">Day</a>' in page("&heat=year")


def test_the_filters_apply_to_the_map(page):
    assert maps(page("&country=us")) == {
        "United States · sized by market value in USD": ["GRIT.US"]
    }
    assert list(maps(page("&q=acme")).values()) == [["ACME"]]
    assert list(maps(page("&currency=USD")).values()) == [["CALM"], ["GRIT.US"]]
    assert "heat-card" not in page("&q=nothing-matches")


def test_without_a_data_source_there_is_no_map_and_it_says_why(store):
    with make_client(store, FixedClock(NOW)) as c:
        login(c)
        text = c.get("/research?run=1").text
    assert "No heatmap." in text and "heat-tile" not in text
    assert "started without --data-dir" in text


@pytest.mark.parametrize("error", [OSError("disk")])
def test_a_broken_data_source_draws_no_map(store, error):
    with make_client(store, FixedClock(NOW), data=Broken(error)) as c:
        login(c)
        text = c.get("/research?run=1").text
    assert "heat-tile" not in text and "No heatmap." in text
