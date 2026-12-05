"""Every term a template explains exists in the one glossary, and each entry is short."""

import re
from pathlib import Path

from finaethrex.api.glossary import GLOSSARY

TEMPLATES = Path(__file__).resolve().parents[2] / "src" / "finaethrex" / "api" / "templates"
SOURCES = [*TEMPLATES.glob("*.html"), TEMPLATES.parent / "workspace.py"]


def test_every_term_used_is_defined():
    used = set()
    for path in SOURCES:
        text = path.read_text()
        used |= set(re.findall(r'(?:help|term)\("([a-z_]+)"', text))
        used |= set(re.findall(r'(?:Tile|Meter)\(\s*"([a-z_]+)"', text))
    assert used, "no terms found: the pattern is wrong"
    assert used <= set(GLOSSARY), used - set(GLOSSARY)


def test_the_terms_the_brief_names_are_explained():
    for key in ("atr", "reward_to_risk", "percentile_score", "equity_used_for_risk",
                "loss_at_stop"):  # fmt: skip
        assert key in GLOSSARY, key


def test_entries_are_short_plain_sentences():
    for key, (title, text) in GLOSSARY.items():
        assert title and text.endswith("."), key
        assert len(text) <= 260, key
        for word in ("signal", "tip", "guaranteed", "sure"):
            assert not re.search(rf"\b{word}\b", text, re.IGNORECASE), (key, word)
