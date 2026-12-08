"""The dashboard's look: an icon beside every navigation item and stat tile, a coloured
accent on each tile by meaning, and a sparkline only where the store holds a history.
Colour never carries a meaning alone: the label, sign and words stay."""

import re
from datetime import timedelta
from decimal import Decimal

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from finaethrex.api import charts, workspace
from finaethrex.api import format as fmt
from finaethrex.api.glossary import GLOSSARY
from finaethrex.risk import Position
from tests.api.helpers import NOW, add_snapshot
from tests.api.test_charts import TEMPLATES

NAV = ("Home", "Recommendations", "Research", "Crypto", "Portfolio", "Performance", "Activity")


def ui(macro: str, *args, **kwargs) -> str:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(fmt.FILTERS)
    env.globals["GLOSSARY"] = GLOSSARY
    return str(getattr(env.get_template("_ui.html").module, macro)(*args, **kwargs))


def tiles(text: str) -> list[str]:
    return re.findall(r'<div class="tile[ "].*?</dd>', text, re.S)


# sparklines ---------------------------------------------------------------------------


def points(*values):
    return [charts.Point(NOW + timedelta(days=i), Decimal(v)) for i, v in enumerate(values)]


def test_a_sparkline_needs_two_points_and_never_invents_one():
    assert charts.sparkline([]) is None
    assert charts.sparkline(points("100")) is None


def test_a_sparkline_fits_its_box_and_rises_with_the_values():
    spark = charts.sparkline(points("100", "90", "120"))
    assert spark.count == 3
    xy = [tuple(map(float, p.split(","))) for p in spark.points.split()]
    assert len(xy) == 3
    assert all(0 <= x <= charts.SPARK_W and 0 <= y <= charts.SPARK_H for x, y in xy)
    assert xy[0][0] == 0 and xy[-1][0] == charts.SPARK_W
    assert xy[2][1] < xy[0][1] < xy[1][1]  # SVG y grows downwards
    assert spark.area.startswith(spark.points) and spark.area.endswith(f"0,{charts.SPARK_H}")


def test_a_flat_history_draws_a_flat_line():
    spark = charts.sparkline(points("5", "5"))
    ys = {p.split(",")[1] for p in spark.points.split()}
    assert len(ys) == 1


def test_home_tiles_with_a_snapshot_history_get_a_sparkline(store):
    hold = (Position("HLDA", 10, Decimal("100.00"), "GBP"),)
    for i, cash in enumerate(("90000", "88000", "87500")):
        add_snapshot(store, cash, hold, NOW + timedelta(hours=i + 1))
    home = workspace.home_tiles_history(store)
    assert home["equity_used_for_risk"].count >= 3
    assert set(home) == {"equity_used_for_risk", "cash", "invested"}


def test_a_single_snapshot_draws_no_sparkline():
    from tests.api.test_home import empty_store

    store = empty_store()
    add_snapshot(store, "1000", (), NOW)
    assert workspace.home_tiles_history(store) == {}


def test_snapshots_in_another_currency_stay_out_of_the_line():
    from tests.api.test_home import empty_store

    store = empty_store()
    add_snapshot(store, "1000", (), NOW)
    store.add_snapshot(
        taken_at=NOW + timedelta(hours=1),
        currency="USD",
        cash=Decimal("5"),
        equity=Decimal("5"),
        positions=(),
        markets={},
    )
    add_snapshot(store, "1100", (), NOW + timedelta(hours=2))
    history = workspace.home_tiles_history(store)
    assert history["cash"].count == 2


def test_the_home_page_draws_sparklines_only_on_tiles_with_history(client, store):
    for i in range(2):
        add_snapshot(store, "87100", (), NOW + timedelta(hours=i + 1))
    text = client.get("/").text
    rendered = {t: ('class="spark' in t) for t in tiles(text)}
    with_line = [t for t, has in rendered.items() if has]
    assert len(with_line) == 3
    for tile in rendered:
        if "profit or loss" in tile:
            assert 'class="spark' not in tile
    for tile in with_line:
        svg = re.search(r"<svg class=\"spark.*?</svg>", tile, re.S).group(0)
        assert 'aria-hidden="true"' in svg
        assert "<text" not in svg  # a shape, no numbers


# tile accents and icons -----------------------------------------------------------------


def test_a_tile_is_teal_for_a_gain_coral_for_a_loss_and_violet_otherwise():
    gain = ui("stat_tile", workspace.Tile("pnl_total", Decimal("12.50"), "signed_money"))
    loss = ui("stat_tile", workspace.Tile("pnl_total", Decimal("-3.00"), "signed_money"))
    flat = ui("stat_tile", workspace.Tile("pnl_total", Decimal("0"), "signed_money"))
    unknown = ui("stat_tile", workspace.Tile("pnl_total", None, "signed_money", "Not known."))
    plain = ui("stat_tile", workspace.Tile("cash", Decimal("100")))
    assert 'class="tile tile-teal"' in gain and "+£12.50" in gain
    assert 'class="tile tile-coral"' in loss and "−£3.00" in loss
    for neutral in (flat, unknown, plain):
        assert 'class="tile tile-violet"' in neutral


def test_every_home_tile_has_an_icon_beside_its_label(client):
    found = tiles(client.get("/").text)
    assert len(found) == 5
    for tile in found:
        assert re.search(r'<span class="tile-icon">\s*<svg[^>]*aria-hidden="true"', tile)


def test_every_performance_tile_has_an_icon_beside_its_label(client):
    found = tiles(client.get("/performance").text)
    assert len(found) == 4
    for tile in found:
        assert re.search(r'<span class="tile-icon">\s*<svg[^>]*aria-hidden="true"', tile)
        assert 'class="tile tile-violet"' in tile


def test_every_navigation_item_has_an_icon_and_keeps_its_label(client):
    nav = re.search(r'<ul class="nav">(.*?)</ul>', client.get("/").text, re.S).group(1)
    items = re.findall(r"<a [^>]*>(.*?)</a>", nav, re.S)
    assert len(items) == 8
    for item in items:
        assert re.search(r'<svg[^>]*aria-hidden="true"', item)
        label = re.sub(r"<[^>]+>", "", item).strip()
        assert label, item
    labels = [re.sub(r"<[^>]+>", "", i).strip() for i in items]
    assert labels[: len(NAV)] == list(NAV) and labels[-1] == "Needs attention"


def test_a_hover_lift_keeps_help_popovers_on_top():
    """A transform makes the hovered element its own stacking context, so a "?" popover
    inside it (z-index 20) would only count within it and the next tile or card would
    paint over it. Every hover lift therefore raises its element too, while hovered or
    while something inside it (the "?" button) has focus."""
    from tests.api.test_contrast import rules

    lifts = [
        sel
        for sel, body in rules()
        if ":hover" in sel and re.search(r"transform:\s*(?!none)", body)
    ]
    assert lifts, "no hover lifts found: update this test"
    raised = {
        part.strip()
        for sel, body in rules()
        if re.search(r"z-index:\s*[1-9]", body)
        for part in sel.split(",")
    }
    for sel in lifts:
        for part in sel.split(","):
            hovered = part.strip()
            focused = hovered.replace(":hover", ":focus-within")
            assert hovered in raised and focused in raised, hovered


def test_every_scroll_box_holds_its_absolutely_placed_children():
    """An absolutely placed child (the tables' .sr-only labels) is laid out against its
    nearest positioned ancestor. If a scroll box is left static, its hidden rows' labels
    escape it and stretch the page: /research scrolled about 25,000px of blank space past
    the footer. So every box that scrolls (overflow auto or scroll) is positioned."""
    from tests.api.test_contrast import PLAIN

    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", PLAIN)
    css = re.sub(r"@media[^{]*\{", "", css)
    scrollers = [
        (sel.strip(), body)
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if re.search(r"overflow(?:-[xy])?:\s*(?:auto|scroll)", body)
    ]
    assert scrollers, "no scroll boxes found: update this test"
    for sel, body in scrollers:
        assert re.search(r"(?<![\w-])position:\s*(?:relative|absolute|sticky|fixed)", body), sel


def test_screen_reader_text_takes_no_room():
    """The usual visually-hidden recipe: no margin, padding or border to add a pixel."""
    from tests.api.test_contrast import PLAIN

    body = re.search(r"\.sr-only\s*\{([^}]*)\}", PLAIN).group(1)
    for decl in ("margin: -1px", "padding: 0", "border: 0"):
        assert decl in body, decl
