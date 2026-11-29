"""Evidence items are read back from the logged prompt, strictly."""

import json

from finaethrex.api.evidence import cited_evidence, parse_evidence
from tests.api.helpers import seeded_store


def bolt_prompt():
    store = seeded_store()
    row = store.conn.execute(
        "SELECT prompt FROM analyses WHERE symbol = 'BOLT' AND kind = 'outcome'"
    ).fetchone()
    return row[0]


def test_items_come_back_unescaped_as_plain_text():
    items = parse_evidence(bolt_prompt())
    item = items["n9"]
    assert item.kind == "news"
    assert item.source == 'Wire "Breaking" <News> & Co\'s desk'
    assert item.text.startswith("Shares jumped. <img src=x onerror=alert(1)>")
    assert item.published_at == "2026-11-24T09:30:00+00:00"


def test_a_cited_id_not_in_the_prompt_keeps_only_its_id():
    cited = cited_evidence(bolt_prompt(), ("n9", "zz"))
    assert [e.id for e in cited] == ["n9", "zz"]
    assert cited[1].text is None and cited[1].source is None


def test_an_unreadable_prompt_gives_nothing():
    for prompt in [
        "",
        "{}",
        "not json",
        json.dumps({"messages": []}),
        json.dumps({"messages": [{"content": 5}]}),
    ]:
        assert parse_evidence(prompt) == {}


def test_a_duplicated_id_gives_nothing():
    body = json.loads(bolt_prompt())
    content = body["messages"][0]["content"]
    start = content.index("<evidence id=")
    end = content.index("</evidence>") + len("</evidence>")
    block = content[start:end]
    body["messages"][0]["content"] = content.replace(block, block + "\n" + block)
    assert parse_evidence(json.dumps(body)) == {}


def test_a_block_that_breaks_the_format_is_ignored():
    body = json.loads(bolt_prompt())
    content = body["messages"][0]["content"]
    body["messages"][0]["content"] = content.replace('kind="news"', 'kind="rumour"')
    assert parse_evidence(json.dumps(body)) == {}
