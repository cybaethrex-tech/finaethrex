"""The colourful charts: daily candles with volume and the two averages, a legend in
words, an area-filled equity curve, the allocation donut and coloured score bars. Each
draws only what the data holds: no candle without an open, high and low, no volume bar
without a volume, and slices that add up to exactly the charted share."""

import re
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from finaethrex.api import charts
from finaethrex.screener import Bar
from tests.api.test_charts import AS_OF, fixed_bars, render


def wavy_bars(n: int = 300) -> list[Bar]:
    """fixed_bars with real bodies: even days close above their open, odd days below."""
    out = []
    for i, b in enumerate(fixed_bars(n)):
        o = b.close - Decimal("0.05") if i % 2 == 0 else b.close + Decimal("0.05")
        out.append(replace(b, open=o, high=max(o, b.close) + Decimal("0.1"),
                           low=min(o, b.close) - Decimal("0.1"), volume=1000 + i))  # fmt: skip
    return out


def svgs(html: str) -> list[str]:
    return re.findall(r"<svg class=\"chart-svg\".*?</svg>", html, re.S)


# candles -------------------------------------------------------------------------------


def test_one_candle_per_bar_with_up_and_down_by_close_against_open():
    bars = wavy_bars()
    frame = charts.price_chart("FIXT", bars, AS_OF)
    shown = bars[-charts.YEAR_BARS :]
    assert len(frame.candles) == len(shown)
    assert [c.up for c in frame.candles] == [b.close >= b.open for b in shown]
    wide = svgs(str(render("chart_frame", frame, "x")))[0]
    assert wide.count('<rect class="body up"') == sum(b.close >= b.open for b in shown)
    assert wide.count('<rect class="body down"') == sum(b.close < b.open for b in shown)
    assert wide.count('class="wick ') == len(shown)


def test_a_candle_spans_its_high_and_low_and_its_body_is_at_least_one_pixel():
    frame = charts.price_chart("FIXT", fixed_bars(), AS_OF)  # open == close: all doji
    for c in frame.candles:
        assert c.height >= 1 and c.width >= 1
        assert c.high <= c.top and c.low >= c.top  # the wick reaches past the body
        assert c.x < c.wick_x < c.x + c.width  # and is centred on it


def test_no_candle_is_invented_for_a_day_without_open_high_or_low():
    bars = wavy_bars()
    gaps = {len(bars) - 10, len(bars) - 9, len(bars) - 40}
    for i in gaps:  # the shape a source with missing fields could hand over
        bars[i] = replace(bars[i], open=None, high=None, low=None)
    bars[len(bars) - 60] = replace(bars[-60], high=bars[-60].close - 1)  # high below close
    frame = charts.price_chart("FIXT", bars, AS_OF)
    assert len(frame.candles) == charts.YEAR_BARS - 4
    closes = [s for s in frame.series if s.cls == "line-close"]
    assert len(closes) == 3  # the two neighbouring days are one stretch of line
    assert any("close line, not a candle" in n for n in frame.notes)
    assert any(k.kind == "line-close" for k in frame.legend)


def test_a_bar_with_every_price_still_has_no_close_line():
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF)
    assert not any(s.cls == "line-close" for s in frame.series)
    assert not any("close line" in n for n in frame.notes)


# volume --------------------------------------------------------------------------------


def test_volume_bars_follow_the_volume_and_take_their_candle_colour():
    bars = wavy_bars()
    frame = charts.price_chart("FIXT", bars, AS_OF)
    assert len(frame.volume) == charts.YEAR_BARS
    tallest = max(frame.volume, key=lambda v: v.height)
    assert tallest.x == frame.volume[-1].x  # the latest day has the largest volume
    assert all(v.y + v.height == frame.bottom for v in frame.volume)
    assert [v.cls for v in frame.volume] == ["up" if c.up else "down" for c in frame.candles]
    assert any(k.kind == "volume" for k in frame.legend)


def test_no_volume_draws_no_histogram():
    bars = [replace(b, volume=0) for b in wavy_bars()]
    frame = charts.price_chart("FIXT", bars, AS_OF)
    assert not frame.volume and not frame.narrow.volume
    html = str(render("chart_frame", frame, "x"))
    assert 'class="vol ' not in html.replace('class="vol vol-plain" x="2"', "")
    assert not any(k.kind == "volume" for k in frame.legend)


# averages, legend and labels ------------------------------------------------------------


def test_the_averages_are_smooth_lines_named_in_the_legend():
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF)
    lines = {s.cls: s for s in frame.series}
    assert set(lines) == {"line-short", "line-long"}
    assert all(s.d.startswith("M") and " C" in s.d for s in lines.values())
    html = str(render("chart_frame", frame, "x"))
    legend = re.search(r'<ul class="legend".*?</ul>', html, re.S).group(0)
    for words in ("Up day", "Down day", "50-day average", "200-day average", "Volume",
                  "Last close"):  # fmt: skip
        assert words in legend


def test_the_lines_carry_no_end_labels_that_could_overlap():
    # The old chart wrote "Close", "50-day" and "200-day" at the lines' ends, where they
    # landed on top of each other when the lines met. The legend names them instead.
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF)
    html = str(render("chart_frame", frame, "x"))
    assert "series-label" not in html
    for svg in svgs(html):
        assert ">50-day" not in svg and ">200-day" not in svg and ">Close<" not in svg


def test_level_labels_and_the_last_close_tag_never_overlap():
    last = wavy_bars()[-1].close
    near = [("Limit", last + Decimal("0.01")), ("Stop", last - Decimal("0.02")),
            ("Target", last + Decimal("0.03"))]  # fmt: skip
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF, "GBP", near)
    for drawing in (frame, frame.narrow):
        placed = sorted(drawing.levels, key=lambda lv: lv.label_y)
        assert len(placed) == 4 and sum(1 for lv in placed if lv.tag_w) == 1
        for a, b in zip(placed, placed[1:], strict=False):
            gap = charts.TAG_GAP if a.tag_w or b.tag_w else charts.LABEL_GAP
            assert round(b.label_y - a.label_y, 2) >= gap >= 11  # at least the 11px font


def test_a_narrow_screen_gets_the_last_three_months_in_its_own_drawing():
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF)
    assert len(frame.narrow.candles) == charts.NARROW_BARS
    assert frame.narrow.width < frame.width
    assert "the last 63 trading days" in frame.narrow_note
    html = str(render("chart_frame", frame, "x"))
    assert 'class="chart-wide"' in html and 'class="chart-narrow"' in html
    assert len(svgs(html)) == 2


def test_a_proposal_card_draws_the_chart_at_its_own_width():
    frame = charts.price_chart("FIXT", wavy_bars(), AS_OF, width=charts.CARD_W)
    assert frame.width == charts.CARD_W and frame.right == charts.CARD_W - charts.RIGHT


# equity curve ----------------------------------------------------------------------------


def points(*values):
    return [charts.Point(datetime(2026, 11, 20 + i, tzinfo=UTC), Decimal(v))
            for i, v in enumerate(values)]  # fmt: skip


def test_the_equity_curve_fills_the_area_under_its_line():
    frame = charts.equity_curve(points(100000, 101000, 100500))
    assert frame.area.startswith("M") and frame.area.endswith("Z")
    assert f",{frame.bottom} L" in frame.area  # closed down to the axis
    html = str(render("chart_frame", frame, "eq"))
    assert 'fill="url(#eq-fill)"' in html and 'id="eq-fill"' in html
    assert [k.label for k in frame.legend] == ["Equity used for risk"]
    assert len(frame.dots) == 3
    assert frame.narrow.width < frame.width and frame.narrow.area  # a phone's own drawing


def test_a_benchmark_is_a_second_line_named_in_the_legend():
    bench = points(100000, 100200, 100100)
    frame = charts.equity_curve(points(100000, 101000, 100500), "GBP", bench)
    assert [s.cls for s in frame.series] == ["line-equity", "line-bench"]
    assert [k.label for k in frame.legend] == ["Equity used for risk", "Benchmark"]
    assert not frame.notes


def test_a_flat_equity_curve_has_whole_pound_ticks_that_fit_beside_the_axis_title():
    frame = charts.equity_curve(points(100000, 100000))
    labels = [t.label for t in frame.y_ticks]
    assert all("." not in label for label in labels)
    longest = max(len(label) for label in labels)
    assert frame.left - 6 - longest * charts.MONO_W >= 18  # clear of the rotated title


def test_the_equity_dates_never_overlap_even_on_a_phone():
    same_day = [charts.Point(datetime(2026, 12, 7, 19, 53, s, tzinfo=UTC), Decimal(100000))
                for s in (1, 9)]  # fmt: skip
    for pts in (same_day, points(100000, 100500)):
        frame = charts.equity_curve(pts)
        for drawing in (frame, frame.narrow):
            ticks = drawing.x_ticks
            if len(ticks) == 2:
                ends = (ticks[0].pos + len(ticks[0].label) * charts.MONO_W,
                        ticks[1].pos - len(ticks[1].label) * charts.MONO_W)  # fmt: skip
                assert ends[0] < ends[1]
            assert ticks[0].anchor == "start"


# allocation donut --------------------------------------------------------------------------


def test_the_donut_slices_are_the_shares_of_the_equity():
    rows = [("AAA", Decimal(30000)), ("BBB", Decimal(10000))]
    bars = charts.allocation(rows, Decimal(60000), Decimal(100000))
    angles = {s.label: s.angle for s in bars.donut.slices}
    assert angles == {"AAA": 108.0, "BBB": 36.0, "Cash": 216.0}
    assert sum(angles.values()) == pytest.approx(360)
    assert [s.share_text for s in bars.donut.slices] == [r.sub_text for r in bars.rows]
    assert bars.donut.centre_value == "£100,000.00"
    assert len({s.cls for s in bars.donut.slices}) == 3


def test_holdings_left_out_of_the_chart_leave_the_ring_short_of_whole():
    # 20,000 is held in another currency, so it is not among the charted rows
    rows = [("AAA", Decimal(30000))]
    bars = charts.allocation(rows, Decimal(50000), Decimal(100000))
    charted = (30000 + 50000) / 100000
    assert sum(s.angle for s in bars.donut.slices) == pytest.approx(charted * 360)


def test_negative_cash_keeps_the_bars_and_draws_no_donut():
    bars = charts.allocation([("AAA", Decimal(120000))], Decimal(-20000), Decimal(100000))
    assert bars.donut is None and len(bars.rows) == 2


def test_the_donut_table_names_every_slice_with_value_and_share():
    rows = [("AAA", Decimal(30000)), ("BBB", Decimal(10000))]
    html = str(render("donut_chart", charts.allocation(rows, Decimal(60000), Decimal(100000)), "a"))
    assert html.count('<path class="slice ') == 3
    table = re.search(r"<table.*?</table>", html, re.S).group(0)
    for words in ("AAA", "£30,000.00", "30.00%", "Cash", "£60,000.00", "60.00%"):
        assert words in table
    assert 'scope="row"' in table and "<caption" in table


def test_the_portfolio_page_draws_the_donut(client):
    text = client.get("/portfolio").text
    assert 'class="donut"' in text and 'class="data donut-legend"' in text
    assert "HLDA" in re.search(r'class="data donut-legend".*?</table>', text, re.S).group(0)


# score bars ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, band", [(0.12, "band-low"), (0.5, "band-mid"), (0.84, "band-high"), (1.0, "band-high")]
)
def test_a_score_bar_is_coloured_by_band_and_carries_its_number(value, band):
    html = str(render("score", value))
    assert band in html and f'<span class="score-num">{value:.2f}</span>' in html
    assert f'width="{round(value * 40, 2)}"' in html


def test_a_missing_score_is_a_dash_not_a_bar():
    assert str(render("score", None)) == "—"


def test_the_proposal_card_score_bars_take_the_band_colours():
    scored = {"components": {"momentum": 0.9, "trend": 0.5, "quality": 0.1}}
    rows = {r.label: r.cls for r in charts.score_bars("FIXT", scored).rows}
    assert rows == {"Momentum": "band-high", "Trend": "band-mid", "Quality": "band-low",
                    "Volatility": ""}  # fmt: skip


def test_research_and_symbol_pages_show_score_bars_with_numbers(client):
    for page in ("/research?run=1", "/symbols/ACME"):
        text = client.get(page).text
        bar = r'<span class="score band-\w+">.*?<span class="score-num">([\d.]+)</span>'
        bars = re.findall(bar, text, re.S)
        assert bars, page


def big_bars() -> list[Bar]:
    """wavy_bars scaled to prices over £1,000, so labels read like 'Target £1,234.56'."""
    k = Decimal(100)
    return [replace(b, open=b.open * k, high=b.high * k, low=b.low * k, close=b.close * k,
                    adj_close=b.adj_close * k) for b in wavy_bars()]  # fmt: skip


@pytest.mark.parametrize(
    "bars, levels",
    [
        (wavy_bars, ("16.18", "15.68", "16.28")),
        (big_bars, ("1234.56", "1198.40", "1276.99")),
    ],
)
@pytest.mark.parametrize("width", [charts.PRICE_W, charts.CARD_W])
def test_every_level_label_and_the_tag_fit_inside_the_drawing(bars, levels, width):
    named = [(n, Decimal(v)) for n, v in zip(("Limit", "Stop", "Target"), levels, strict=True)]
    frame = charts.price_chart("FIXT", bars(), AS_OF, "GBP", named, width)
    for drawing in (frame, frame.narrow):
        assert len(drawing.levels) == 4
        for lv in drawing.levels:
            end = (drawing.right + 2 + lv.tag_w if lv.tag_w
                   else drawing.right + 6 + len(lv.label) * charts.MONO_W)  # fmt: skip
            assert end <= drawing.width, (drawing.width, lv.label)


def test_level_labels_stay_above_the_volume_band():
    # levels crowded at the bottom of the price area: labels push up, not into the volume
    bars = wavy_bars()
    low = min(b.low for b in bars[-charts.YEAR_BARS :])
    near = [("Limit", low), ("Stop", low - Decimal("0.01")), ("Target", low + Decimal("0.01"))]
    frame = charts.price_chart("FIXT", bars, AS_OF, "GBP", near)
    for drawing in (frame, frame.narrow):
        band_top = min(v.y for v in drawing.volume)
        placed = sorted(drawing.levels, key=lambda lv: lv.label_y)
        assert placed[-1].label_y + 8 <= band_top
        for a, b in zip(placed, placed[1:], strict=False):
            gap = charts.TAG_GAP if a.tag_w or b.tag_w else charts.LABEL_GAP
            assert round(b.label_y - a.label_y, 2) >= gap


def scaled(k: str, n: int = 300) -> list[Bar]:
    f = Decimal(k)
    return [replace(b, open=b.open * f, high=b.high * f, low=b.low * f, close=b.close * f,
                    adj_close=b.adj_close * f) for b in wavy_bars(n)]  # fmt: skip


SPANS = [300, 120, 70, 40]  # a year and more, a few months, about three months, two months
PRICES = ["1", "0.05", "70", "800"]  # ~£15, fractional ticks, ~£1,010, ~£12,345


@pytest.mark.parametrize("n", SPANS)
@pytest.mark.parametrize("width", [charts.PRICE_W, charts.CARD_W])
def test_time_axis_labels_never_overlap_or_leave_the_drawing(n, width):
    bars = scaled("70", n)  # four-figure prices: long level labels, a wide right margin
    last = bars[-1].close
    levels = [("Limit", last), ("Stop", last * Decimal("0.97")), ("Target", last * Decimal("1.05"))]
    frame = charts.price_chart("FIXT", bars, AS_OF, "GBP", levels, width)
    for drawing in (frame, frame.narrow):
        half = [(t.pos, len(t.label) * charts.MONO_W / 2) for t in drawing.x_ticks]
        spans = sorted((pos - h, pos + h) for pos, h in half)
        assert spans, (n, drawing.width)
        assert spans[0][0] >= drawing.left and spans[-1][1] <= drawing.width
        for (_, end), (start, _) in zip(spans, spans[1:], strict=False):
            assert end < start


def test_the_phone_time_axis_writes_the_year_once_or_when_it_changes():
    frame = charts.price_chart("FIXT", scaled("1"), AS_OF)
    labels = [t.label for t in frame.narrow.x_ticks]
    assert " " in labels[0]  # 'Sep 2026'
    years = [label.split()[1] for label in labels if " " in label]
    assert len(years) == len(set(years))


@pytest.mark.parametrize("k", PRICES)
@pytest.mark.parametrize("width", [charts.PRICE_W, charts.CARD_W])
def test_price_labels_clear_the_axis_title_and_the_left_edge(k, width):
    frame = charts.price_chart("FIXT", scaled(k), AS_OF, width=width)
    for drawing in (frame, frame.narrow):
        for t in drawing.y_ticks:
            start = drawing.left - 6 - len(t.label) * charts.MONO_W
            assert start >= 12 + 6 >= 0, (t.label, drawing.left)  # the title is 11px tall at x=12


def test_crowded_level_labels_stay_inside_the_price_area():
    levels = [charts.Level(30.0 + i, "level-x", f"L{i}") for i in range(12)]
    levels.append(charts.Level(31.5, "level-last", "£1.00", tag_w=40))
    placed = charts.spread_labels(levels, lowest=120.0, highest=22.0)
    ys = [lv.label_y for lv in placed]
    assert ys == sorted(ys) and min(ys) >= 22.0 and max(ys) <= 120.0
    many = [charts.Level(float(i), "level-x", f"L{i}") for i in range(30)]  # cannot all fit
    ys = [lv.label_y for lv in charts.spread_labels(many, lowest=100.0, highest=22.0)]
    assert ys == sorted(ys) and min(ys) >= 22.0 and max(ys) <= 100.0


def test_each_drawing_has_its_own_legend_below_it():
    frame = charts.price_chart("FIXT", scaled("1"), AS_OF)
    html = str(render("chart_frame", frame, "x"))
    wide = re.search(r'<div class="chart-wide">.*?</div>', html, re.S).group(0)
    narrow = re.search(r'<div class="chart-narrow">.*?</div>', html, re.S).group(0)
    assert 'class="legend"' in wide and 'class="legend"' in narrow


def ring_end(d: str) -> str:
    """The outer arc's end point of a slice path: 'M start A r,r 0 big 1 END L ...'."""
    return d.split(" L")[0].split()[-1]


def test_a_whole_portfolio_whose_rounded_angles_overshoot_still_gets_its_donut():
    # Seven holdings and cash adding up to the whole: each angle rounded to 4 places
    # used to sum past the 360.0001 check, and the page fell back to bars.
    values = ["19203.07", "19010.74", "13098.06", "7344.05", "18340.17", "9589.53", "4826.69"]
    rows = [(f"S{i}", Decimal(v)) for i, v in enumerate(values)]
    bars = charts.allocation(rows, Decimal("8587.69"), Decimal(100000))
    assert bars.donut is not None
    assert sum(s.angle for s in bars.donut.slices) == pytest.approx(360, abs=1e-9)
    first, last = bars.donut.slices[0].d, bars.donut.slices[-1].d
    assert ring_end(last) == first[1:].split()[0]  # the last closes where the first starts


def test_the_donut_is_drawn_for_every_valid_whole_and_its_slices_meet_end_to_end():
    import random

    rng = random.Random(20261208)
    total = Decimal(100000)
    for _ in range(500):
        values = [Decimal(rng.randint(1, 2_000_000)) / 100 for _ in range(rng.randint(1, 9))]
        if sum(values) > total:
            continue
        rows = [(f"S{i}", v) for i, v in enumerate(values)]
        bars = charts.allocation(rows, total - sum(values), total)
        assert bars.donut is not None, values
        drawn = [s for s in bars.donut.slices if s.d]
        assert sum(s.angle for s in bars.donut.slices) == pytest.approx(360, abs=1e-9)
        for a, b in zip(drawn, drawn[1:], strict=False):  # no gap and no overlap
            assert ring_end(a.d) == b.d[1:].split()[0]
