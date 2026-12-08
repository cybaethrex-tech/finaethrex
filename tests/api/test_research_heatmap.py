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
from finaethrex.screener.calendar import TradingCalendar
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


MISSING = "a close is missing in the period"


def test_no_change_when_the_last_close_is_not_the_maps_day_or_closes_are_too_few():
    late = bars(CLOSES, AS_OF - timedelta(days=1))
    assert heatmap.change(late, AS_OF, "day") == "no close on 27 Nov 2026"
    assert heatmap.change(bars([100]), AS_OF, "day") == "too few closes"
    assert heatmap.change(bars([100] * 5), AS_OF, "week") == "too few closes"
    assert heatmap.change(bars([0, 1]), AS_OF, "day") == "no usable close to measure from"


def without(series, back):
    """The bars with the one ``back`` places before the last taken out."""
    return [*series[: -1 - back], *series[len(series) - back :]]


def test_a_day_with_the_close_before_missing_is_not_drawn():
    # Wed 100, no close on Thu, Fri 110: not "+10.0% over the last trading day"
    gap = without(bars([100] * 10 + [100, 105, 110]), 1)
    assert gap[-2].date == AS_OF - timedelta(days=2)
    assert heatmap.change(gap, AS_OF, "day") == MISSING


def test_a_week_with_a_close_missing_in_it_is_not_drawn():
    gap = without(bars(CLOSES), 3)  # six trading days back would be measured
    assert heatmap.change(gap, AS_OF, "week") == MISSING


def test_a_span_across_a_listed_holiday_is_drawn():
    thanksgiving = date(2026, 11, 26)
    calendar = TradingCalendar([thanksgiving])
    gap = without(bars([100] * 10 + [100, 105, 110]), 1)  # no close on the holiday
    assert heatmap.change(gap, AS_OF, "day", calendar) == (D("10.0"), date(2026, 11, 25))
    week = without(bars(CLOSES + [111]), 1)  # 6 weekdays of closes, less the holiday
    assert heatmap.change(week, AS_OF, "week", calendar)[1] == date(2026, 11, 19)
    # without the calendar the holiday cannot be told from a missing close
    assert heatmap.change(gap, AS_OF, "day") == MISSING


def test_the_holiday_calendar_is_the_maps_own_market():
    gap = without(bars([100] * 10 + [100, 105, 110]), 1)
    us = company("G.US", US, "USD")
    us = heatmap.Entry(us.symbol, us.name, US, "USD", gap, us.cap)
    uk = heatmap.Entry("G", "G plc", UK, "GBP", gap, us.cap)
    calendars = {"US": TradingCalendar([date(2026, 11, 26)]), "LSE": TradingCalendar()}
    h = heatmap.build([us, uk], AS_OF, "day", calendars)
    assert [t.symbol for g in h.groups for t in g.wide.tiles] == ["G.US"]
    assert dict(h.left_out) == {MISSING: ("G",)}


@pytest.mark.parametrize(
    "pct, period, cls",
    [
        ("0.0", "day", "heat-flat"),
        ("0.1", "day", "heat-up-1"),
        ("0.9", "day", "heat-up-1"),
        ("1.0", "day", "heat-up-2"),  # an edge takes the stronger shade
        ("1.3", "day", "heat-up-2"),
        ("2.4", "day", "heat-up-2"),
        ("2.5", "day", "heat-up-3"),
        ("3.0", "day", "heat-up-3"),
        ("4.9", "day", "heat-up-3"),  # the darkest only from the legend's "5% or more"
        ("5.0", "day", "heat-up-4"),
        ("12.0", "day", "heat-up-4"),
        ("-0.2", "day", "heat-down-1"),
        ("-4.9", "day", "heat-down-3"),
        ("-5.0", "day", "heat-down-4"),
        ("-1.9", "week", "heat-down-1"),
        ("-2.0", "week", "heat-down-2"),
        ("-5.0", "week", "heat-down-3"),
        ("-9.9", "week", "heat-down-3"),
        ("-10.0", "week", "heat-down-4"),
        ("-30", "week", "heat-down-4"),
    ],
)
def test_the_colour_band_is_darkest_only_from_5_percent_a_day_and_10_a_week(pct, period, cls):
    assert heatmap.band(D(pct), period) == cls


def test_the_change_always_carries_a_sign():
    assert heatmap.pct_text(D("1.2")) == "+1.2%"
    assert heatmap.pct_text(D("-0.4")) == "−0.4%"
    assert heatmap.pct_text(D("0.0")) == "±0.0%"


def test_labels_scale_with_the_tile_and_are_hidden_on_the_smallest():
    big = heatmap._label(300, 200, "ACME", "+1.2%", 28)
    mid = heatmap._label(90, 60, "ACME", "+1.2%", 28)
    assert big == (28, 20)  # the cap, with the change under it
    assert mid[0] < big[0] and mid[1] > 0  # smaller, in proportion to the tile
    size, pct = heatmap._label(60, 28, "ACME", "+1.2%", 28)
    assert size >= heatmap.MIN_FONT and pct == 0  # the symbol alone
    assert heatmap._label(20, 20, "ACME", "+1.2%", 28) == (0, 0)
    assert heatmap._label(50, 300, "AAPL.US", "+1.2%", 28) == (0, 0)  # too narrow for it


def fits(t: heatmap.Tile) -> bool:
    """The tile's labels, at the estimated widths, stay inside it with room to spare."""
    pad = 2 * heatmap.PAD
    if not t.size:
        return not t.pct_size
    lines = t.size + (t.size * 0.25 + t.pct_size if t.pct_size else 0)
    return (
        len(t.text) * t.size * heatmap.SANS + pad <= t.w
        and len(t.pct) * t.pct_size * heatmap.MONO + pad <= t.w
        and lines + pad <= t.h
        and t.y <= t.sym_y - t.size / 2
        and (t.pct_y if t.pct_size else t.sym_y) + (t.pct_size or t.size) / 2 <= t.y + t.h + 0.01
        and heatmap.MIN_FONT <= t.size <= 28
        and (not t.pct_size or t.pct_size >= heatmap.MIN_PCT)
    )


def test_labels_never_exceed_their_tile():
    caps = [str(int(3e12 / (i + 1) ** 1.3)) for i in range(160)]
    names = ["W" * (1 + i % 6) + ".US" for i in range(160)]  # wide letters, long and short
    entries = [
        company(n, US, "USD", cap=c, closes=[100] * 10 + [100, 100 + i % 23 - 11])
        for i, (n, c) in enumerate(zip(names, caps, strict=True))
    ]
    h = heatmap.build(entries, AS_OF, "day")
    tiles = [t for g in h.groups for layout in (g.wide, g.narrow) for t in layout.tiles]
    assert any(t.pct_size for t in tiles) and any(t.size and not t.pct_size for t in tiles)
    assert any(not t.size for t in tiles)
    assert all(fits(t) for t in tiles), [t for t in tiles if not fits(t)][:3]


def test_us_labels_drop_the_suffix_but_names_and_links_keep_it():
    h = heatmap.build([company("ACME.US", US, "USD"), company("BT.A")], AS_OF, "day")
    uk, us = h.groups
    assert (us.wide.tiles[0].symbol, us.wide.tiles[0].text) == ("ACME.US", "ACME")
    assert us.wide.tiles[0].label.startswith("ACME.US, ACME.US plc:")
    assert uk.wide.tiles[0].text == "BT.A"
    # the market is the data source's, not the suffix's: a London line keeps its text
    assert heatmap.shown(company("ODD.US", UK, "GBP")) == "ODD.US"


def test_each_map_says_how_many_rose_fell_and_held_and_the_median():
    moves = {"A": [100, 103], "B": [100, 101], "C": [100, 100], "D": [100, 98], "E": [100, 99.5]}
    entries = [company(s, closes=c) for s, c in moves.items()]
    g = heatmap.build(entries, AS_OF, "day").groups[0]
    assert (g.rising, g.falling, g.unchanged, g.median) == (2, 2, 1, "±0.0%")
    g = heatmap.build(entries[:4], AS_OF, "day").groups[0]  # +3, +1, 0, -2: (0 + 1) / 2
    assert (g.rising, g.falling, g.unchanged, g.median) == (2, 1, 1, "+0.5%")
    g = heatmap.build([company("D", closes=[100, 98]), company("E", closes=[100, 99.9])],
                      AS_OF, "day").groups[0]  # fmt: skip
    assert g.median == "−1.1%"  # -1.05, half away from zero


@pytest.mark.parametrize("period", heatmap.PERIODS)
def test_the_legend_prints_exactly_the_band_edges(period):
    scale = heatmap.legend(period)
    assert [cls for cls, _ in scale] == [
        *(f"heat-down-{n}" for n in (4, 3, 2, 1)), "heat-flat",
        *(f"heat-up-{n}" for n in (1, 2, 3, 4)),
    ]  # fmt: skip
    step = D("0.1")
    for i, (cls, edge) in enumerate(scale):
        if not edge or cls == "heat-flat":
            continue
        value = D(edge.replace("−", "-").removesuffix("%"))
        if value > 0:  # the edge starts this shade; just under it is the one to its left
            assert heatmap.band(value, period) == cls
            assert heatmap.band(value - step, period) == scale[i - 1][0]
        else:  # the edge belongs to the stronger shade, on its left
            assert heatmap.band(value, period) == scale[i - 1][0]
            assert heatmap.band(value + step, period) == cls
    assert dict(scale)["heat-flat"] == "0%" and heatmap.band(D(0), period) == "heat-flat"
    assert scale[-1][1] == f"+{heatmap.CAP_PCT[period]}%"


def test_maps_of_a_few_companies_are_compact_strips_sharing_a_row():
    entries = [*(company(f"G{i}") for i in range(5)), company("U", currency="USD"),
               company("E", currency="EUR"), company("X.US", US, "USD")]  # fmt: skip
    h = heatmap.build(entries, AS_OF, "day")
    assert [[(g.currency, g.compact) for g in row] for row in h.rows] == [
        [("GBP", False)],
        [("EUR", True), ("USD", True)],
        [("USD", True)],  # another market's: its own row
    ]
    big, small = h.groups[0], h.groups[1]
    assert small.wide.height < big.wide.height and small.wide.width < big.wide.width
    assert small.narrow.height < big.narrow.height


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
        "no close on 27 Nov 2026": ("LATE",),
        "not listed by the data source": ("GONE",),
        "no recent closes": ("OLD.US",),  # its whole market's closes are stale
    }
    week = heatmap.build(entries, AS_OF, "week")
    assert ("LATE",) in dict(week.left_out).values()


def test_tiles_carry_the_period_colour_and_an_accessible_name():
    h = heatmap.build([company("A"), company("B", closes=[50, 49])], AS_OF, "day")
    a, b = h.groups[0].wide.tiles
    assert (a.band, a.pct) == ("heat-up-4", "+5.8%")  # past the 5% cap
    assert (b.band, b.pct) == ("heat-down-2", "−2.0%")
    assert a.label == (
        "A, A plc: market value £1.00bn (published 1 Aug 2026), up 5.8% since the close of "
        "26 Nov 2026"
    )
    assert h.period_text(h.groups[0].end) == "Change over the last trading day to 27 Nov 2026"
    assert heatmap.build([company("A")], AS_OF, "week").groups[0].wide.tiles[0].pct == "+10.0%"
    assert heatmap.build([company("A")], AS_OF, "fortnight").period == "day"


def test_tiles_too_small_to_draw_are_named_for_that_drawing():
    big = [company(f"B{i}", cap="1000000000000") for i in range(3)]
    tiny = company("TINY", cap="1000")
    h = heatmap.build([*big, tiny], AS_OF, "day")
    g = h.groups[0]
    for layout in (g.wide, g.narrow):
        assert "TINY" not in [t.symbol for t in layout.tiles]
        assert layout.too_small == ("TINY",)
        assert all(t.w >= 2 and t.h >= 2 for t in layout.tiles)
    assert h.left_out == ()  # named under the drawing, which is all that left it out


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
    for fig in re.findall(r'<figure class="heat-group[^"]*">(.*?)</figure>', card(text), re.S):
        title = re.search(r'class="heat-title"[^>]*>(.*?)<span class="tab-count">', fig, re.S)
        heading = html.unescape(re.sub(r"<.*?>", "", title.group(1))).strip()
        wide = fig[fig.index("heat-wide") : fig.index("heat-narrow")]
        out[heading] = re.findall(r'<a href="/symbols/([^"]+)" class="heat-tile ', wide)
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
    assert (
        f'<a href="/symbols/ACME" class="heat-tile heat-up-4" aria-label="{name}" '
        'data-symbol="ACME" data-name="Acme" data-value="£2.00bn · published 1 Aug 2026" '
        'data-pct="+5.8%" data-move="over the last trading day to 27 Nov 2026">'
        f"<title>{name}"
    ) in text
    assert ">+5.8%</text>" in text and ">−2.0%</text>" in text and ">±0.0%</text>" in text
    assert 'class="heat-tile heat-down-2"' in text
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


@pytest.mark.parametrize("calendars, drawn", [(None, False), ("holiday", True)])
def test_the_dashboards_holiday_lists_reach_the_map(store, tmp_path, calendars, drawn):
    days = weekdays_to(AS_OF, 16)
    days.remove(date(2026, 11, 26))  # Thanksgiving: no US close
    grit = HEADER + "".join(f"{d},8,8,8,8,8,1000\n" for d in days[:-1]) + f"{AS_OF},9,9,9,9,9,1\n"
    root = write_dir(tmp_path / "md", manifest=MANIFEST, bars={**BARS, "GRIT.US": grit},
                     fundamentals=FUND)  # fmt: skip
    if calendars:
        calendars = {"US": TradingCalendar([date(2026, 11, 26)]), "LSE": TradingCalendar()}
    data = DashboardDataSource(root)
    with make_client(store, FixedClock(NOW), data=data, market_calendars=calendars) as c:
        login(c)
        text = c.get("/research?run=1").text
    us = "United States · sized by market value in USD"
    assert (maps(text).get(us) == ["GRIT.US"]) is drawn
    assert ("GRIT.US: a close is missing in the period" in html.unescape(text)) is not drawn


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


def test_us_tiles_read_without_the_suffix_and_small_maps_are_compact(page):
    text = html.unescape(card(page()))
    assert ">GRIT</text>" in text and ">GRIT.US</text>" not in text
    link = '<a href="/symbols/GRIT.US" class="heat-tile heat-up-4" aria-label="GRIT.US, Grit:'
    assert link in text
    rows = re.findall(r'<div class="heat-row">(.*?)</figure></div>', text, re.S)
    assert [re.findall(r'<a href="/symbols/([^"]+)" class="heat-tile ', r) for r in rows] == [
        ["ACME", "BOLT", "ACME", "BOLT", "CALM", "CALM"],  # each map's wide and narrow drawing
        ["GRIT.US", "GRIT.US"],
    ]
    assert text.count('<figure class="heat-group heat-compact">') == 3


def test_each_map_heads_with_its_counts_and_median(page):
    text = html.unescape(card(page()))
    found = re.findall(r'<span class="heat-summary">(.*?)</span></span>\n', text, re.S)
    summaries = [re.sub(r"<.*?>|\s+", " ", s).split() for s in found]
    assert [" ".join(s) for s in summaries] == [
        "▲ 1 rising ▼ 1 falling median +1.9%",  # ACME +5.8, BOLT −2.0
        "▲ 0 rising ▼ 0 falling 1 unchanged median ±0.0%",  # CALM
        "▲ 1 rising ▼ 0 falling median +12.5%",  # GRIT.US
    ]


def test_the_legend_shows_the_edges_under_a_graded_scale(page):
    day = html.unescape(card(page()))
    assert re.findall(r'<li class="heat-[\w-]+"><span>(.*?)</span></li>', day) == [
        "",
        "−5%",
        "−2.5%",
        "−1%",
        "0%",
        "",
        "+1%",
        "+2.5%",
        "+5%",
    ]
    assert "Down 5% or more" in day and "Up 5% or more" in day
    week = html.unescape(card(page("&heat=week")))
    assert '<li class="heat-up-4"><span>+10%</span></li>' in week


@pytest.mark.parametrize(
    "currency, cap, shown",
    [
        ("GBP", "2000000000", "£2.00bn"),
        ("USD", "2000000000", "$2.00bn"),
        ("EUR", "2000000000", "€2.00bn"),
        ("CHF", "2000000000", "2.00bn CHF"),
        ("GBP", "500000", "£500,000.00"),
        ("CHF", "500000", "500,000.00 CHF"),
    ],
)
def test_the_card_names_the_currency_once(currency, cap, shown):
    t = heatmap.build([company("A", currency=currency, cap=cap)], AS_OF, "day").groups[0]
    value = t.wide.tiles[0].value
    assert value == f"{shown} · published 1 Aug 2026"
    assert value.count(currency) <= 1


def test_a_symbol_that_is_only_the_suffix_keeps_it():
    h = heatmap.build([company(".US", US, "USD")], AS_OF, "day")
    assert h.groups[0].wide.tiles[0].text == ".US"
    assert heatmap._label(100, 100, "", "+1.0%", 28) == (0, 0)


def test_the_card_has_no_name_when_the_company_has_none():
    e = company("A")
    nameless = heatmap.Entry(e.symbol, None, e.listing, e.currency, e.bars, e.cap)
    assert heatmap.build([nameless], AS_OF, "day").groups[0].wide.tiles[0].name == ""


def test_the_legend_explanation_is_read_by_screen_readers(page):
    text = card(page())
    assert re.search(r'aria-hidden="true">.*?</ol>\s*</div>\s*<p>The shade changes', text, re.S)


# the line under the maps: tile sizes and the oldest market value drawn


def dated(symbol, published, listing=UK, currency="GBP", cap="1000000000"):
    e = company(symbol, listing, currency, cap)
    return heatmap.Entry(e.symbol, e.name, e.listing, e.currency, e.bars,
                         (D(cap), date.fromisoformat(published)))  # fmt: skip


SIZES = "Tile sizes use each company's latest published market value"


def test_the_sizes_line_names_the_oldest_market_value_in_one_map():
    h = heatmap.build(
        [dated("A", "2026-08-01"), dated("B", "2024-12-03"), dated("C", "2026-09-01")],
        AS_OF,
        "day",
    )
    assert h.sizes_notes == ((f"{SIZES}; the oldest is from 3 Dec 2024 (B).", ""),)


def test_the_sizes_line_takes_the_oldest_across_several_maps():
    h = heatmap.build(
        [
            dated("A", "2026-08-01"),
            dated("C", "2026-03-01", currency="USD"),
            dated("BRK.B.US", "2024-12-03", US, "USD"),
            dated("D.US", "2026-09-01", US, "USD"),
        ],
        AS_OF,
        "day",
    )
    assert len(h.groups) == 3
    assert h.sizes_notes == ((f"{SIZES}; the oldest is from 3 Dec 2024 (BRK.B.US).", ""),)


def test_the_sizes_line_names_every_company_tied_for_the_oldest_up_to_three():
    same = [dated(s, "2026-01-29") for s in ("E", "B", "D", "A", "C")]
    h = heatmap.build([dated("Z", "2026-08-01"), *same[:2]], AS_OF, "day")
    assert h.sizes_notes[0][0] == f"{SIZES}; the oldest are from 29 Jan 2026 (B and E)."
    h = heatmap.build([dated("Z", "2026-08-01"), *same], AS_OF, "day")
    assert h.sizes_notes[0][0] == (
        f"{SIZES}; the oldest are from 29 Jan 2026 (A, B, C and 2 others)."
    )


def test_the_sizes_line_counts_only_tiles_drawn_in_each_drawing():
    """A tile too small for a drawing is not drawn there, so its date is not the oldest
    of that drawing: each drawing then has its own line, shown with it."""
    big = [dated(f"B{i}", "2026-08-01", cap="1000000000000") for i in range(3)]
    tiny = dated("TINY", "2020-01-02", cap="1000")
    left = dated("NOCAP", "2026-08-01")
    left = heatmap.Entry(left.symbol, left.name, left.listing, left.currency, left.bars, None)
    h = heatmap.build([*big, tiny, left], AS_OF, "day")
    assert h.sizes_notes == ((f"{SIZES}; the oldest are from 1 Aug 2026 (B0, B1 and B2).", ""),)


def test_the_sizes_line_differs_per_drawing_when_their_tiles_do():
    big = [dated(f"B{i}", "2026-08-01", cap="1000000000000") for i in range(40)]
    small = dated("SMALL", "2025-05-05", cap="35000000000")  # drawn wide, not narrow
    h = heatmap.build([*big, small], AS_OF, "day")
    g = h.groups[0]
    assert "SMALL" in [t.symbol for t in g.wide.tiles]
    assert "SMALL" not in [t.symbol for t in g.narrow.tiles]
    assert h.sizes_notes == (
        (f"{SIZES}; the oldest is from 5 May 2025 (SMALL).", "heat-wide"),
        (f"{SIZES}; the oldest are from 1 Aug 2026 (B0, B1, B10 and 37 others).", "heat-narrow"),
    )


def test_no_sizes_line_without_tiles(page):
    assert heatmap.build([], AS_OF, "day").sizes_notes == ()
    assert heatmap.build([company("A")], None, "day").sizes_notes == ()
    assert heatmap.build([company("NOCAP", cap=None)], AS_OF, "day").sizes_notes == ()


def test_the_page_shows_the_sizes_line_under_the_maps(page):
    shown = html.unescape(card(page()))
    # ACME 1 Aug 2026 is the oldest of the market values drawn (FUND)
    assert f"{SIZES}; the oldest is from 1 Aug 2026 (ACME)." in shown


def test_one_more_tied_company_is_one_other():
    same = [dated(s, "2026-01-29") for s in ("A", "B", "C", "D")]
    h = heatmap.build([dated("Z", "2026-08-01"), *same], AS_OF, "day")
    assert h.sizes_notes[0][0] == f"{SIZES}; the oldest are from 29 Jan 2026 (A, B, C and 1 other)."
