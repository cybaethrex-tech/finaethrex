"""Read the evidence items back out of a logged analyst prompt.

The analyses table keeps only the ids the analyst cited. The items themselves are in
the logged request (``analyst.prompt.build_request``): a JSON body whose user message
holds one ``<evidence ...>`` block per item, with the attributes and text HTML-escaped.

The parser is strict: anything that does not match the exact block format is ignored,
so a malformed or tampered prompt yields fewer items, never a wrong one. The values it
returns are unescaped plain text and are untrusted: templates escape them again.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass

_ITEMS = re.compile(r"<evidence_items>\n(.*)\n</evidence_items>", re.DOTALL)
_BLOCK = re.compile(
    r'<evidence id="([^"<>\n]*)" kind="(news|filing|earnings)" '
    r'source="([^"<>\n]*)" published_at="([^"<>\n]*)">\n'
    r"([^<>]*)\n</evidence>"
)


@dataclass(frozen=True)
class EvidenceView:
    id: str
    kind: str | None = None
    source: str | None = None
    published_at: str | None = None
    text: str | None = None  # None when the item could not be found in the prompt


def parse_evidence(prompt: str) -> dict[str, EvidenceView]:
    """Every evidence item in a logged request, by id. Empty if it cannot be read."""
    try:
        body = json.loads(prompt)
        content = body["messages"][0]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return {}
    if not isinstance(content, str):
        return {}
    match = _ITEMS.search(content)
    if match is None:
        return {}
    items: dict[str, EvidenceView] = {}
    for block in _BLOCK.finditer(match.group(1)):
        item_id, kind, source, published_at, text = block.groups()
        item_id = html.unescape(item_id)
        if item_id in items:
            return {}  # duplicate ids: the prompt is not what the analyst built
        items[item_id] = EvidenceView(
            id=item_id,
            kind=kind,
            source=html.unescape(source),
            published_at=published_at,
            text=html.unescape(text),
        )
    return items


def cited_evidence(prompt: str, evidence_ids: tuple[str, ...] | None) -> list[EvidenceView]:
    """The cited items in citation order; an id not found in the prompt comes back with
    only its id, so the page still shows what was cited."""
    if not evidence_ids:
        return []
    items = parse_evidence(prompt)
    return [items.get(i, EvidenceView(id=i)) for i in evidence_ids]
