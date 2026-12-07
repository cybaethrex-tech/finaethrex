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
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", block))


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


# The sign-in page's accents, adjusted per theme: teal gain, coral loss, gold, violet (the
# primary accent), and cyan and pink for chart series. Each wash is the faint tint a
# gradient or glow fades from, so text over it is checked as if the wash were solid.
ACCENTS = ("teal", "coral", "gold", "violet", "cyan", "pink")
WASHES = ("wash-violet", "wash-teal", "wash-coral", "wash-gold")
BACKGROUNDS = ("bg", "surface", "surface-alt", *WASHES)
TEXT_PAIRS = [
    (fg, bg)
    for fg in ("text", "text-muted", "accent", "pos", "neg", *ACCENTS)
    for bg in BACKGROUNDS
] + [("accent-text", "accent"), ("live-text", "live-bg")]
UI_PAIRS = [  # meter fills, the over-limit fill, sparklines and series against their ground
    ("accent", "surface-alt"),
    ("neg", "surface-alt"),
    # the allocation donut: violet-deep is its fifth slice, cash is grey
    ("violet-deep", "surface"),
    ("text-muted", "surface"),
] + [(fg, bg) for fg in ACCENTS for bg in ("surface", "surface-alt", *WASHES)]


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


HEAT = ("flat", *(f"{d}-{n}" for d in ("up", "down") for n in range(1, 5)))


@pytest.mark.parametrize("name", THEMES)
def test_heatmap_tile_text_meets_aa_on_every_tile_colour(name):
    """Each shade's own ink (white on the deep ones; in the light theme, near black on
    the pale ones) against that shade, both themes."""
    t = THEMES[name]
    pairs = [(t[f"heat-ink-{b}"], t[f"heat-{b}"], b) for b in HEAT]
    failures = [(b, round(ratio(fg, bg), 2)) for fg, bg, b in pairs if ratio(fg, bg) < 4.5]
    assert not failures, failures


def lab(hex_colour: str) -> tuple[float, float, float]:
    """CIE L*a*b* (D65), for colour differences that count hue, not only lightness."""
    c = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    xyz = (
        (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047,
        0.2126 * r + 0.7152 * g + 0.0722 * b,
        (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883,
    )
    fx, fy, fz = [v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116 for v in xyz]
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def delta_e(a: str, b: str) -> float:
    """CIE76: about 2.3 is just noticeable; 14 is plainly a different colour."""
    return sum((x - y) ** 2 for x, y in zip(lab(a), lab(b), strict=True)) ** 0.5


@pytest.mark.parametrize("name", THEMES)
def test_heatmap_shades_step_evenly_away_from_flat(name):
    """Calm near zero, strongest at the cap: each step up or down moves further from the
    flat shade's lightness, so the scale reads in order."""
    t = THEMES[name]
    flat = luminance(t["heat-flat"])
    for d in ("up", "down"):
        gaps = [abs(luminance(t[f"heat-{d}-{n}"]) - flat) for n in range(1, 5)]
        assert gaps == sorted(gaps) and len(set(gaps)) == 4, (d, gaps)
        # the first step is visibly apart from flat (and so is flat from the page),
        # so a small unlabelled +0.4% tile never reads as unchanged
        first = delta_e(t[f"heat-{d}-1"], t["heat-flat"])
        assert first >= 14, (d, round(first, 1))
    assert delta_e(t["heat-flat"], t["bg"]) >= 6, round(delta_e(t["heat-flat"], t["bg"]), 1)


def test_heatmap_rules_use_only_contrast_tested_colours():
    """The tiles, the scale and the detail card: every colour is a token, never a
    literal (the card's shadow aside), and the tile text is the band's tested ink."""
    rules = re.findall(r"(\.heat-[^{]*)\{([^}]*)\}", CSS)
    assert rules
    for selector, body in rules:
        props = re.findall(r"(?<![-\w])(fill|stroke|color|background)\s*:\s*([^;]+)", body)
        for prop, value in props:
            assert "#" not in value and "rgb" not in value, (selector, prop, value)
    assert re.search(r"\.heat-sym, \.heat-pct \{ fill: var\(--heat-ink\);", CSS)


def test_both_themes_define_the_same_tokens():
    assert set(THEMES["dark"]) == set(THEMES["light"])
    core = {"bg", "surface", "text", "text-muted", "accent", "pos", "neg"}
    assert core | set(ACCENTS) | set(WASHES) <= set(THEMES["dark"])


@pytest.mark.parametrize("name", THEMES)
def test_gain_and_loss_are_the_teal_and_coral_and_the_accent_is_violet(name):
    t = THEMES[name]
    assert (t["pos"], t["neg"], t["accent"]) == (t["teal"], t["coral"], t["violet"])


def test_the_page_uses_no_outside_assets_and_no_text_glow():
    # Gradients and box-shadow glows are allowed on cards and the top bar; nothing may
    # load from outside the stylesheet (not even a data: URI), and text never glows.
    for banned in ("@import", "@font-face", "url(", "text-shadow", "filter:"):
        assert banned not in CSS, banned


# Motion: brief, once, transform and opacity only, and off under reduced motion.
REDUCED = "@media (prefers-reduced-motion: reduce)"
PLAIN = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)


def keyframes() -> dict[str, str]:
    return dict(re.findall(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*[^{}]*)\}", PLAIN))


def rules() -> list[tuple[str, str]]:
    """(selector, body) for every rule outside @keyframes and the reduced-motion block."""
    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", PLAIN)
    css = css[: css.index(REDUCED)]
    css = re.sub(r"@media[^{]*\{", "", css)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def test_keyframes_move_only_transform_and_opacity():
    frames = keyframes()
    assert frames
    for name, body in frames.items():
        props = set(re.findall(r"([\w-]+)\s*:", body))
        assert props and props <= {"transform", "opacity"}, (name, props)


def test_transitions_move_only_transform_and_opacity_and_briefly():
    found = 0
    for selector, body in rules():
        for value in re.findall(r"(?<![-\w])transition:\s*([^;]+)", body):
            found += 1
            props = {part.split()[0] for part in value.split(",")}
            assert props <= {"transform", "opacity"}, (selector, value)
            for seconds in re.findall(r"(\d*\.?\d+)s\b", value):
                assert float(seconds) <= 0.3, (selector, value)
    assert found
    assert "transition-property" not in PLAIN


def test_no_animation_loops_and_each_is_brief():
    assert "infinite" not in PLAIN
    assert not re.search(r"animation-(name|iteration-count)", PLAIN)
    started = 0
    for selector, body in rules():
        for value in re.findall(r"(?<![-\w])animation:\s*([^;]+)", body):
            if value.strip() == "none":
                continue
            started += 1
            assert re.search(r"\b(" + "|".join(keyframes()) + r")\b", value), (selector, value)
            seconds = [float(s) for s in re.findall(r"(\d*\.?\d+)s\b", value)]
            assert seconds and sum(seconds) <= 0.6, (selector, value)
    assert started


def test_reduced_motion_turns_every_animation_and_transition_off():
    block = PLAIN[PLAIN.index(REDUCED) :]
    assert re.search(r"\*,\s*\*::before,\s*\*::after\s*\{[^}]*animation: none !important", block)
    assert re.search(r"\{[^}]*transition: none !important", block)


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


def test_home_world_strip_and_movers_use_only_contrast_tested_colours():
    """Home's world-markets strip and top movers (both themes): every colour is a token
    whose pairs are checked above, never a literal."""
    rules = re.findall(r"(\.(?:world|movers|mover)[^{]*)\{([^}]*)\}", CSS)
    assert rules
    tested = {"text", "text-muted", "teal", "coral", "border", "border-strong", "surface"}
    tested |= set(WASHES) | {"violet", "accent"}
    for _selector, body in rules:
        for prop, value in re.findall(
            r"(color|background|border(?:-color)?|box-shadow)\s*:\s*([^;]+)", body
        ):
            assert "#" not in value and "rgb" not in value, (prop, value)
            assert set(re.findall(r"var\(--([\w-]+)\)", value)) <= tested, (prop, value)


def test_holdings_bars_use_only_contrast_tested_colours():
    """The holdings breakdown's segments (both themes): the series accents and the muted
    grey for cash, each checked against the cards above; never a literal colour."""
    rules = re.findall(r"(\.(?:series-|seg|stack|swatch|holdings)[^{]*)\{([^}]*)\}", CSS)
    assert any(".series-cash" in s for s, _ in rules)
    tested = {"text", "text-muted", "border", "border-strong", "surface", "surface-alt"}
    tested |= set(ACCENTS) | set(WASHES)
    for _selector, body in rules:
        for prop, value in re.findall(
            r"(fill|stroke|color|background|border(?:-color)?)\s*:\s*([^;]+)", body
        ):
            assert "#" not in value and "rgb" not in value, (prop, value)
            assert set(re.findall(r"var\(--([\w-]+)\)", value)) <= tested, (prop, value)
