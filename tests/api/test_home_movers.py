"""Home's top movers, its world-markets strip, the positions' price lines, and the phone
navigation. Offline: a small data directory is written for each test."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.api import FixedClock, charts, heatmap, movers
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.api.listing import LISTINGS, UNKNOWN
from finaethrex.risk import Position
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar
from tests.api.helpers import NOW, RUN_AT, add_snapshot, login, make_client
from tests.api.test_research_filters import AS_OF, Broken, entry, weekdays_to
from tests.api.test_research_heatmap import BARS, FUND, MANIFEST, csv, store  # noqa: F401
from tests.api.test_world_markets import CALENDARS
from tests.data.helpers import write_dir

D = Decimal
UK, US = LISTINGS["LSE"], LISTINGS["US"]
CSS = Path(__file__).resolve().parents[2] / "src/finaethrex/api/static/app.css"


def series(closes, end=AS_OF):
    days = weekdays_to(end, len(closes))
    return tuple(
        Bar(d, D(c), D(c), D(c), D(c), D(c), 1000) for d, c in zip(days, closes, strict=True)
    )


def company(symbol, last, listing=UK, currency="GBP", end=AS_OF, before=100):
    """A company whose last close is ``last`` against ``before`` the day before."""
    return heatmap.Entry(
        symbol, symbol.title(), listing, currency, series([before] * 5 + [last], end), None
    )


# ranking


def test_the_biggest_rises_and_falls_by_percent_ties_by_symbol():
    entries = [
        company("AAA", 103),
        company("BBB", 110),
        company("CCC", 103),  # ties AAA: by symbol
        company("DDD", 95),
        company("EEE", 100),  # unchanged: in neither list
        company("FFF.US", 120, US, "USD"),  # ranked with the rest: % has no currency
        company("GGG", 99),
    ]
    m = movers.build(entries, AS_OF, "day", top=3)
    assert [x.symbol for x in m.up] == ["FFF.US", "BBB", "AAA"]
    assert [x.symbol for x in m.down] == ["DDD", "GGG"]
    assert m.measured == 7 and m.asked == 7
    assert m.up[0].pct == D("20.0") and m.up[0].close == D(120) and m.up[0].currency == "USD"
    assert m.up[0].text == "up 20.0% since the close of 26 Nov 2026"
    assert movers.build(list(reversed(entries)), AS_OF, "day", top=3) == m


def test_the_period_and_its_date_are_stated():
    m = movers.build([company("AAA", 103)], AS_OF, "day")
    assert m.period_text == "Change over the last trading day to 27 Nov 2026"
    week = movers.build([company("AAA", 103)], AS_OF, "week")
    assert week.period_text == "Change over the last 5 trading days to 27 Nov 2026"
    apart = movers.build(
        [company("AAA", 103), company("B.US", 90, US, "USD", end=AS_OF - timedelta(days=1))],
        AS_OF,
        "day",
    )
    assert apart.period_text == (
        "Change over the last trading day: United Kingdom to 27 Nov 2026, "
        "United States to 26 Nov 2026"
    )


def test_companies_without_a_valid_change_are_not_listed():
    gap = series([100] * 5 + [104])
    gap = gap[:-2] + gap[-1:]  # the close before the last is missing
    entries = [
        company("AAA", 103),
        heatmap.Entry("GAP", None, UK, "GBP", gap, None),
        company("OLD", 90, end=AS_OF - timedelta(days=1)),  # no close on the market's day
        company("UNK", 150, UNKNOWN, None),  # not listed by the data source
        heatmap.Entry("NONE", None, UK, "GBP", (), None),
    ]
    m = movers.build(entries, AS_OF, "day")
    assert [x.symbol for x in m.up] == ["AAA"] and m.down == ()
    assert (m.measured, m.asked) == (1, 5)


def test_a_market_whose_closes_are_stale_is_not_measured():
    m = movers.build([company("AAA", 103)], AS_OF + timedelta(days=7), "day")
    assert m.measured == 0 and m.up == () and m.period_text == ""


def test_a_row_carries_a_one_month_line_with_words_to_match():
    closes = [100 + i for i in range(30)]
    e = heatmap.Entry("AAA", "Aaa", UK, "GBP", series(closes), None)
    row = movers.build([e], AS_OF, "day").up[0]
    assert row.trend is not None and row.trend.window == 21
    assert row.trend.text == "up 18.3% over 1 month (21 trading days)"


def test_the_trend_words_follow_the_window():
    closes = [D(100)] * 62 + [D(110)]
    three = charts.close_trend(series(closes), AS_OF)
    assert three.text == "up 10.0% over 3 months (63 trading days)"
    assert charts.close_trend(series(closes[-21:]), AS_OF, 21).text.endswith(
        "over 1 month (21 trading days)"
    )
    assert charts.window_text(10) == "10 trading days"
    # 21 closes reaching back far more than a month are not drawn
    spread = [b for i, b in enumerate(series([1] * 60)) if i % 3 == 0][-21:]
    assert charts.close_trend(spread, AS_OF, 21) is None


# the page

HELD_MANIFEST = {"symbols": {**MANIFEST["symbols"], "HELD": entry("Held Co", "GBP", "LSE")}}
LONG = [100 + i for i in range(70)]


def client(store, tmp_path, *, bars=None, calendars=None, **kw):  # noqa: F811
    bars = {"HELD": csv([100] * 16), **BARS, **(bars or {})}
    root = write_dir(tmp_path / "md", manifest=HELD_MANIFEST, bars=bars, fundamentals=FUND, **kw)
    return make_client(
        store, FixedClock(NOW), data=DashboardDataSource(root), market_calendars=calendars
    )


def panel(text: str) -> str:
    start = text.index('id="movers"')
    return html.unescape(text[start : text.index("</section>", start)])


def ranked(text: str, caption: str) -> list[str]:
    part = panel(text).split(f"<caption>{caption}</caption>")[1].split("</table>")[0]
    return re.findall(r'href="/symbols/([^"]+)"', part)


def test_home_lists_the_movers_of_the_latest_run(store, tmp_path):  # noqa: F811
    with client(store, tmp_path) as c:
        login(c)
        text = c.get("/").text
    assert ranked(text, "Biggest rises") == ["GRIT.US", "ACME"]
    assert ranked(text, "Biggest falls") == ["BOLT"]
    p = panel(text)
    assert "Change over the last trading day to 27 Nov 2026" in p
    assert "of 5 measured" in p  # CALM and DRFT are unchanged but measured
    assert "▲ </span>+12.5%" in p and "▼ </span>−2.0%" in p
    assert "$9.00" in p and "£110.00" in p  # each in its own currency
    assert "up 12.5% since the close of 26 Nov 2026" in p
    assert "style=" not in p


def test_the_week_toggle(store, tmp_path):  # noqa: F811
    with client(store, tmp_path) as c:
        login(c)
        text = c.get("/?movers=week&sort=qty").text
        assert 'aria-current="page">Day' in c.get("/?movers=year").text
    p = panel(text)
    assert "Change over the last 5 trading days to 27 Nov 2026" in p
    assert re.search(r'movers=week#movers" aria-current="page">Week', p)
    assert "sort=qty" in p  # the toggle keeps the table's sort
    assert "+10.0%" in p and "−5.8%" in p


def test_held_symbols_are_measured_too(store, tmp_path):  # noqa: F811
    add_snapshot(store, "1000", (Position("HELD", 10, D("130"), "GBP"),), RUN_AT)
    bars = {"HELD": csv(LONG[:-1] + [LONG[-2] * 2])}
    with client(store, tmp_path, bars=bars) as c:
        login(c)
        text = c.get("/").text
    assert ranked(text, "Biggest rises")[0] == "HELD"


def test_without_a_data_source_the_panel_says_why(store):  # noqa: F811
    with make_client(store, FixedClock(NOW)) as c:
        login(c)
        p = panel(c.get("/").text)
    assert "No movers." in p and "started without --data-dir" in p


def test_a_broken_data_source_lists_no_movers(store):  # noqa: F811
    with make_client(store, FixedClock(NOW), data=Broken(OSError("disk"))) as c:
        login(c)
        p = panel(c.get("/").text)
    assert "No movers." in p and "could not be read" in p and "<caption>" not in p


# the world-markets strip on Home


def strip(text: str) -> dict[str, str]:
    part = text[
        text.index('<section class="world"') : text.index(
            "</section>", text.index('<section class="world"')
        )
    ]
    out = {}
    for item in re.findall(r'<li class="world-market[^"]*">(.*?)</li>', part, re.S):
        city = re.search(r'class="world-city">([^<]+)', item).group(1)
        out[html.unescape(city)] = item
    return out


@pytest.mark.parametrize(
    "calendars, new_york",
    [
        (CALENDARS, "OPEN"),  # 12:30 in New York on a trading Friday
        ({**CALENDARS, "US": TradingCalendar([date(2026, 1, 1), AS_OF])}, "CLOSED"),
    ],
)
def test_home_shows_the_world_markets_strip(store, tmp_path, calendars, new_york):  # noqa: F811
    with client(store, tmp_path, calendars=calendars) as c:
        login(c)
        cards = strip(c.get("/").text)
    assert list(cards) == ["London", "New York", "Frankfurt", "Tokyo", "Hong Kong", "Mumbai"]
    assert "CLOSED" in cards["London"]  # 17:30 in London
    assert new_york in cards["New York"] and "world-pill" in cards["New York"]
    for city in ("Frankfurt", "Tokyo", "Hong Kong", "Mumbai"):
        assert "OPEN" not in cards[city] and "CLOSED" not in cards[city]
        assert "world-pill" not in cards[city] and " to " in cards[city]
    assert (
        '<time class="world-time num" datetime="2026-11-27T12:30-05:00">12:30</time>'
        in cards["New York"]
    )


def test_without_holiday_lists_no_exchange_claims_open_or_closed(store, tmp_path):  # noqa: F811
    with client(store, tmp_path) as c:
        login(c)
        cards = strip(c.get("/").text)
    assert not any("world-pill" in v for v in cards.values())


# the positions' price lines


@pytest.mark.parametrize("path", ["/", "/portfolio"])
def test_positions_carry_a_three_month_line_or_a_dash(store, tmp_path, path):  # noqa: F811
    held = (Position("HELD", 10, D("169"), "GBP"), Position("GONE", 5, D("2"), "GBP"))
    add_snapshot(store, "1000", held, RUN_AT)
    with client(store, tmp_path, bars={"HELD": csv(LONG)}) as c:
        login(c)
        text = c.get(path).text
    table = text[text.index('id="positions"') :]
    rows = dict(
        re.findall(r'href="/symbols/([A-Z.]+)">.*?<td class="trend-cell">(.*?)</td>', table, re.S)
    )
    assert 'class="row-trend trend-up"' in rows["HELD"] and "<polyline" in rows["HELD"]
    assert "up 57.9% over 3 months (63 trading days)" in rows["HELD"]
    assert "No price trend available" in rows["GONE"] and "<svg" not in rows["GONE"]
    assert "3-month price" in table


# the phone navigation


def test_the_narrow_navigation_keeps_its_own_height():
    css = CSS.read_text()
    block = css[css.index("@media (max-width: 1023px)") :]
    block = block[: block.index("\n}\n")]
    shell = re.search(r"\.shell \{([^}]*)\}", block).group(1)
    sidebar = re.search(r"\.sidebar \{([^}]*)\}", block).group(1)
    assert "grid-template-rows: auto 1fr" in shell  # spare height goes below the content
    assert "height: auto" in sidebar and "align-content: flex-start" in sidebar
    assert "min-height" not in sidebar


# failures


class FlakyUniverse(DashboardDataSource):
    """The data directory, whose universe read fails ``failures`` times first."""

    def __init__(self, root, failures):
        super().__init__(root)
        self.failures = failures
        self.reads = 0

    def universe(self, as_of):
        self.reads += 1
        if self.failures:
            self.failures -= 1
            raise OSError("brief")
        return super().universe(as_of)


def flaky_client(store, tmp_path, failures):  # noqa: F811
    bars = {"HELD": csv([100] * 16), **BARS}
    root = write_dir(tmp_path / "md", manifest=HELD_MANIFEST, bars=bars, fundamentals=FUND)
    source = FlakyUniverse(root, failures)
    return source, make_client(store, FixedClock(NOW), data=source)


def test_one_failed_universe_read_does_not_blank_the_movers_for_the_day(store, tmp_path):  # noqa: F811
    source, c = flaky_client(store, tmp_path, failures=1)
    with c:
        login(c)  # the sign-in page reads nothing from the source
        first = c.get("/").text
        second = c.get("/").text
    p = panel(first)
    assert "<caption>" not in p and "No movers." in p
    assert "could not be read" in p and "lists none" not in p
    assert ranked(second, "Biggest rises") == ["GRIT.US", "ACME"]  # the next request
    assert '<span class="listed-code" aria-hidden="true">UK</span>' in second


def test_a_source_that_keeps_failing_is_asked_again_each_request(store, tmp_path):  # noqa: F811
    source, c = flaky_client(store, tmp_path, failures=10**6)
    with c:
        login(c)
        reads = []
        for _ in range(3):
            p = panel(c.get("/").text)
            assert "No movers." in p and "could not be read" in p
            assert "lists none" not in p
            reads.append(source.reads)
    # asked again on every request, and only once on each
    assert [b - a for a, b in zip([0, *reads], reads, strict=False)] == [1, 1, 1]


def test_a_source_that_lists_none_of_the_symbols_says_so(store, tmp_path):  # noqa: F811
    other = {"symbols": {"ZZZ": entry("Zed", "GBP", "LSE")}}
    root = write_dir(tmp_path / "md", manifest=other, bars={"ZZZ": csv([1] * 16)}, fundamentals={})
    source = FlakyUniverse(root, failures=0)
    with make_client(store, FixedClock(NOW), data=source) as c:
        login(c)
        p = panel(c.get("/").text)
    assert "The data source lists none of the symbols." in p
    assert "could not be read" not in p and source.reads == 1


def test_run_universe_skips_entries_without_a_symbol():
    """A stored screen result is never changed, so a fake store hands one over."""
    from types import SimpleNamespace

    from finaethrex.api import pages

    result = {
        "scored": [{"symbol": "ACME"}, {"rank": 2}, "not a dict", {"symbol": None}],
        "excluded": [{"symbol": "BOLT"}, {"symbol": ""}, {"symbol": "ACME"}],
    }
    fake = SimpleNamespace(
        get_screen_run=lambda run_id: SimpleNamespace(result=result),
        get_candidates=lambda run_id: [SimpleNamespace(symbol="HLDA", origin="held")],
    )
    assert pages.run_universe(fake, 1) == ["ACME", "BOLT", "HLDA"]


def test_an_unexpected_error_shows_the_panels_reason(store, tmp_path, monkeypatch):  # noqa: F811
    from finaethrex.api import pages

    def boom(*a, **k):
        raise KeyError("symbol")

    monkeypatch.setattr(pages, "run_universe", boom)
    with client(store, tmp_path) as c:
        login(c)
        r = c.get("/")
    assert r.status_code == 200
    assert "could not be worked out" in panel(r.text)
