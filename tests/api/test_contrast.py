"""Both themes meet WCAG AA on the core colour pairs: 4.5:1 for text, 3:1 for the parts
of a control or chart that carry meaning. Read from app.css, so the test follows it."""

import re
from pathlib import Path

import pytest

CSS = (
    Path(__file__).resolve().parents[2] / "src" / "finaethrex" / "api" / "static" / "app.css"
).read_text()


def theme(selector: str) -> dict[str, str]:
    block = re.search(re.escape(selector) + r"\s*\{(.*?)\}", CSS, re.S).group(1)
    return dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})", block))


THEMES = {
    "dark": theme(':root[data-theme="dark"]'),
    "light": theme(':root[data-theme="light"]'),
}


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def ratio(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


TEXT_PAIRS = [
    (fg, bg)
    for fg in ("text", "text-muted", "accent", "pos", "neg")
    for bg in ("bg", "surface", "surface-alt")
] + [("accent-text", "accent"), ("live-text", "live-bg")]
UI_PAIRS = [  # meter fills and the over-limit fill against their track
    ("accent", "surface-alt"),
    ("neg", "surface-alt"),
]


@pytest.mark.parametrize("name", THEMES)
def test_text_pairs_meet_aa(name):
    t = THEMES[name]
    failures = [(fg, bg, round(ratio(t[fg], t[bg]), 2)) for fg, bg in TEXT_PAIRS
                if ratio(t[fg], t[bg]) < 4.5]  # fmt: skip
    assert not failures, failures


@pytest.mark.parametrize("name", THEMES)
def test_ui_parts_meet_3_to_1(name):
    t = THEMES[name]
    failures = [(fg, bg, round(ratio(t[fg], t[bg]), 2)) for fg, bg in UI_PAIRS
                if ratio(t[fg], t[bg]) < 3]  # fmt: skip
    assert not failures, failures


def test_both_themes_define_the_same_tokens():
    assert set(THEMES["dark"]) == set(THEMES["light"])
    assert {"bg", "surface", "text", "text-muted", "accent", "pos", "neg"} <= set(THEMES["dark"])


def test_the_page_has_no_gradients_glows_or_outside_assets():
    for banned in ("gradient", "box-shadow", "text-shadow", "@import", "url(", "@font-face"):
        assert banned not in CSS, banned
