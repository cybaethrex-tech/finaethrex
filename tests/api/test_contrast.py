"""Both themes meet WCAG AA on the core colour pairs: 4.5:1 for text, 3:1 for the parts
of a control or chart that carry meaning. Read from app.css (and, for the sign-in page,
login.css), so the test follows them."""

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


# The sign-in page (login.css): dark in both themes, text over a colourful scene. Each
# text colour is checked over the brightest thing that can sit behind it: the scene's
# lightest base stop with all three glows stacked at their full centre strength (they
# drift, so assume they meet), and the market cards, feature row and sign-in card as
# their translucent backing composited over that worst case.
LOGIN_CSS = (
    Path(__file__).resolve().parents[2] / "src" / "finaethrex" / "api" / "static" / "login.css"
).read_text()
LG = re.search(r"\.lg-page\s*\{(.*?)\}", LOGIN_CSS, re.S).group(1)


def lg_hex(name: str) -> str:
    return re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", LG).group(1)


def lg_rgba(name: str) -> tuple[tuple[int, int, int], float]:
    r, g, b, a = re.search(rf"--{name}:\s*rgb\((\d+) (\d+) (\d+) / ([\d.]+)\)", LG).groups()
    return (int(r), int(g), int(b)), float(a)


def to_hex(rgb) -> str:
    return "#" + "".join(f"{round(c):02x}" for c in rgb)


def from_hex(h: str) -> tuple[int, int, int]:
    return tuple(int(h[i : i + 2], 16) for i in (1, 3, 5))


def over(top: tuple[tuple[int, int, int], float], below: str) -> str:
    (rgb, alpha), base = top, from_hex(below)
    return to_hex(alpha * t + (1 - alpha) * b for t, b in zip(rgb, base, strict=True))


def worst_scene() -> str:
    lit = []
    for stop in ("lg-base-1", "lg-base-2", "lg-base-3"):
        colour = lg_hex(stop)
        for glow in ("lg-glow-1", "lg-glow-2", "lg-glow-3"):
            colour = over(lg_rgba(glow), colour)
        lit.append(colour)
    return max(lit, key=luminance)


SCENE = worst_scene()
PANEL = over(lg_rgba("lg-panel"), SCENE)
CARD = over(lg_rgba("lg-card"), SCENE)
FIELD = lg_hex("lg-field")
ERROR_BG = re.search(r"\.lg-msg \{[^}]*background:\s*(#[0-9a-f]{6})", LOGIN_CSS).group(1)
BUTTON = re.findall(
    r"#[0-9a-f]{6}",
    " ".join(re.findall(r"\.lg-submit(?::hover|:active)? \{[^}]*?background:([^;]*);", LOGIN_CSS)),
)
LOGIN_TEXT = [  # (what, text colour, the colour behind it)
    ("wordmark and section titles over the scene", lg_hex("lg-ink"), SCENE),
    ("tagline and notes over the scene", lg_hex("lg-ink-2"), SCENE),
    ("market card text", lg_hex("lg-ink"), PANEL),
    ("market card hours and exchange", lg_hex("lg-ink-2"), PANEL),
    ("OPEN pill", lg_hex("lg-green"), over(((61, 245, 166), 0.12), PANEL)),
    ("CLOSED pill", lg_hex("lg-ink-2"), over(((255, 255, 255), 0.08), PANEL)),
    ("feature row", lg_hex("lg-ink"), PANEL),
    ("card title, labels, mode word", lg_hex("lg-ink"), CARD),
    ("card hints, banner text, notes, date", lg_hex("lg-ink-2"), CARD),
    ("typed text in a field", lg_hex("lg-ink"), FIELD),
    ("the error message", lg_hex("lg-ink"), ERROR_BG),
    ("LIVE mode word", lg_hex("live-text"), lg_hex("live-bg")),
] + [("Sign in on its gradient", "#ffffff", stop) for stop in BUTTON]
LOGIN_UI = [  # 3:1: a field's edge, the focus ring
    ("field edge against the field", lg_hex("lg-edge"), FIELD),
    ("field edge against the card", lg_hex("lg-edge"), CARD),
    ("focus ring against the card", lg_hex("accent"), CARD),
    ("focus ring against a field", lg_hex("accent"), FIELD),
]


def test_the_sign_in_page_text_meets_aa_over_its_worst_backdrop():
    assert len(BUTTON) == 6  # two stops each: rest, hover, pressed
    failures = [(what, fg, bg, round(ratio(fg, bg), 2)) for what, fg, bg in LOGIN_TEXT
                if ratio(fg, bg) < 4.5]  # fmt: skip
    assert not failures, failures


def test_the_sign_in_page_ui_parts_meet_3_to_1():
    failures = [(what, fg, bg, round(ratio(fg, bg), 2)) for what, fg, bg in LOGIN_UI
                if ratio(fg, bg) < 3]  # fmt: skip
    assert not failures, failures
