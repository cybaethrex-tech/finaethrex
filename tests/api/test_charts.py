"""Charts are SVG drawn on the server from fixed data. The price chart for a fixed set
of bars must match the golden file byte for byte; regenerate it on purpose with
UPDATE_GOLDEN=1 and review the diff."""

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from finaethrex.api import charts
from finaethrex.api import format as fmt
from finaethrex.api.glossary import GLOSSARY
from finaethrex.screener import Bar

GOLDEN = Path(__file__).resolve().parent.parent / "fixtures" / "api" / "charts"
TEMPLATES = Path(__file__).resolve().parents[2] / "src" / "finaethrex" / "api" / "templates"
AS_OF = date(2026, 11, 27)


def fixed_bars(n: int = 300) -> list[Bar]:
    """Weekdays back from AS_OF; a deterministic zigzag rising from 10.00."""
    days, d = [], AS_OF
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    out = []
    for i, day in enumerate(days):
        close = Decimal("10.00") + Decimal(i) / 50 + Decimal((i % 7) - 3) / 10
        out.append(
            Bar(day, close, close + Decimal("0.1"), close - Decimal("0.1"), close, close, 1000)
        )
    return out


def render(macro: str, *args) -> str:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(fmt.FILTERS)
    env.globals["GLOSSARY"] = GLOSSARY
    return getattr(env.get_template("_charts.html").module, macro)(*args)


def check_golden(name: str, text: str):
    path = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(text, encoding="utf-8")
    assert path.exists(), f"no golden file {path}: run with UPDATE_GOLDEN=1"
    assert text == path.read_text(encoding="utf-8")


def test_the_price_chart_matches_the_golden_file():
    frame = charts.price_chart(
        "FIXT",
        fixed_bars(),
        AS_OF,
        "GBP",
        [("Limit", Decimal("16.20")), ("Stop", Decimal("15.90")), ("Target", Decimal("17.10"))],
    )
    check_golden("price_chart.svg.html", str(render("chart_frame", frame, "fixt")))


def test_the_price_chart_says_what_it_shows_and_cuts_at_as_of():
    bars = fixed_bars() + [
        Bar(
            AS_OF + timedelta(days=3),
            Decimal(99),
            Decimal(99),
            Decimal(99),
            Decimal(99),
            Decimal(99),
            1,
        )
    ]
    frame = charts.price_chart("FIXT", bars, AS_OF)
    assert frame.title == "FIXT: daily prices for the year to 27 Nov 2026"
    assert frame.summary.startswith("FIXT closed at £")
    assert "50-day average" in frame.summary and "200-day average" in frame.summary
    # nothing after as_of: the last close is the 27th's, and the axis never reaches £99
    assert "on 27 Nov 2026" in frame.summary
    assert max(int(t.label.strip("£").replace(",", "")) for t in frame.y_ticks) < 99
    assert {s.label for s in frame.series} == {"50-day average", "200-day average"}
    html = str(render("chart_frame", frame, "x"))
    assert 'role="img"' in html and "Data as of 27 Nov 2026" in html
    assert 'aria-labelledby="x-title x-summary"' in html


def test_a_short_history_leaves_out_the_long_average_and_says_so():
    frame = charts.price_chart("FIXT", fixed_bars(120), AS_OF)
    assert [s.label for s in frame.series] == ["50-day average"]
    assert "No 200-day average: fewer than 200 daily prices." in frame.notes


def test_no_history_is_an_empty_state_not_a_blank_chart():
    frame = charts.price_chart("FIXT", fixed_bars(1), AS_OF)
    assert not frame.series
    assert "Not enough price history" in str(render("chart_frame", frame, "x"))


def test_level_labels_never_overlap():
    levels = [
        charts.Level(100.0, "a", "A"),
        charts.Level(104.0, "b", "B"),
        charts.Level(50.0, "c", "C"),
    ]
    placed = charts.spread_labels(levels)
    ys = sorted(lv.label_y for lv in placed)
    assert all(b - a >= charts.LABEL_GAP for a, b in zip(ys, ys[1:], strict=False))
    assert {lv.y for lv in placed} == {100.0, 104.0, 50.0}  # the lines stay at their prices


def test_moving_average_and_nice_steps():
    closes = [Decimal(v) for v in (1, 2, 3, 4)]
    assert charts.moving_average(closes, 2) == [
        None,
        Decimal("1.5"),
        Decimal("2.5"),
        Decimal("3.5"),
    ]
    assert charts.nice_step(7.3) == 2.0
    assert charts.nice_step(0.9) == 0.25


def test_score_bars_show_each_raw_value():
    scored = {
        "rank": 3,
        "combined": 0.71,
        "components": {"momentum": 0.96, "trend": 0.84, "quality": 0.12, "volatility": 0.68},
        "raw": {
            "momentum_return": 0.2,
            "trend_conditions_met": 2,
            "roe": "0.1",
            "debt_to_equity": "1.05",
            "realised_volatility": 0.3,
        },
        "quality_missing_reason": None,
    }  # fmt: skip
    bars = charts.score_bars("FIXT", scored)
    texts = {r.label: (r.value_text, r.sub_text) for r in bars.rows}
    assert texts["Momentum"] == ("0.96", "return from 12 months to 1 month ago +20.00%")
    assert texts["Trend"] == ("0.84", "2 of 2 trend conditions met")
    assert texts["Quality"] == ("0.12", "return on equity 10.00%, debt to equity 1.05")
    assert texts["Volatility"] == ("0.68", "annualised volatility 30.00%")
    assert "ranked 3" in bars.summary


def test_the_quality_text_says_when_no_debt_was_assumed():
    scored = {
        "components": {"quality": 0.9},
        "raw": {"roe": "0.1", "debt_to_equity": "0", "debt_assumed_zero": True},
        "quality_missing_reason": None,
    }
    texts = {r.label: r.sub_text for r in charts.score_bars("FIXT", scored).rows}
    assert texts["Quality"] == (
        "return on equity 10.00%, debt to equity 0.00 (assumed: no debt row in the filing)"
    )


def test_the_equity_curve_needs_two_snapshots_and_says_there_is_no_benchmark():
    one = [charts.Point(datetime(2026, 11, 27, tzinfo=UTC), Decimal(100000))]
    frame = charts.equity_curve(one)
    assert not frame.series and "A curve needs two" in frame.summary
    assert "No benchmark: the data source does not supply one." in frame.notes
    two = one + [charts.Point(datetime(2026, 12, 4, tzinfo=UTC), Decimal(101000))]
    frame = charts.equity_curve(two)
    assert frame.series and "(+1.00%)" in frame.summary


def test_allocation_bars_are_shares_of_the_equity_used_for_risk():
    bars = charts.allocation(
        [("AAA", Decimal(30000)), ("BBB", Decimal(10000))], Decimal(60000), Decimal(100000)
    )
    assert [(r.label, r.width, r.sub_text) for r in bars.rows] == [
        ("AAA", 30.0, "30.00%"), ("BBB", 10.0, "10.00%"), ("Cash", 60.0, "60.00%")
    ]  # fmt: skip


@pytest.mark.parametrize("hostile", ["<script>alert(1)</script>", '" onmouseover="x'])
def test_chart_text_is_escaped(hostile):
    frame = charts.price_chart(hostile, fixed_bars(), AS_OF)
    html = str(render("chart_frame", frame, "x"))
    assert "<script>" not in html and '" onmouseover="' not in html
