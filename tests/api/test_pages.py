"""Every page renders, shows what it should, and a GET never writes."""

import pytest

from tests.api.helpers import proposal_id

PAGES = [
    "/",
    "/proposals",
    "/proposals?run=1",
    *(f"/proposals?tab={t}" for t in ("awaiting", "approved", "rejected", "blocked", "expired")),
    "/attention",
    "/research",
    "/research?run=1&q=hld&status=proposed&sort=combined&dir=desc",
    "/portfolio",
    "/portfolio?sort=pnl&dir=desc",
    "/performance",
    "/activity",
    *(f"/activity?type={t}" for t in ("run", "decision", "order", "fill")),
    "/login",
]


def all_pages(store):
    ids = [r[0] for r in store.conn.execute("SELECT id FROM proposals").fetchall()]
    pages = list(PAGES)
    for pid in ids:
        pages += [f"/proposals/{pid}", f"/proposals/{pid}/trace"]
    for symbol in ("ACME", "BOLT", "CALM", "DRFT", "ECHO", "FOGG", "GRIT", "HLDA", "HLDD"):
        pages += [f"/symbols/{symbol}", f"/research?q={symbol}"]
    return pages


def test_every_page_renders(client, store):
    for page in all_pages(store):
        response = client.get(page)
        assert response.status_code == 200, page
        assert "text/html" in response.headers["content-type"]
        assert 'id="mode-banner"' in response.text, page


def test_a_get_never_writes(client, store):
    before = store.conn.total_changes
    for page in all_pages(store):
        client.get(page)
        client.head(page)
    client.get("/proposals/2/approve")  # a GET to an action URL is refused, not run
    assert store.conn.total_changes == before


def test_a_get_to_an_action_url_is_refused(client, store):
    pid = proposal_id(store, "ACME")
    assert client.get(f"/proposals/{pid}/approve").status_code == 405
    assert store.trace(pid).approval is None


def test_a_proposal_card_shows_the_numbers_and_the_verdict(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'ACME')}").text
    for expected in [
        "Order book up 30% year on year",
        "A weekly close below the 200-day average",
        "Customer concentration",
        "Example Wire",  # cited evidence n1, read back from the logged prompt
        "<code>f1</code>",
        '£10.00<span class="cell-sub">on 27 Nov 2026</span>',  # reference price and date
        "£10.05",  # limit
        "£9.05",  # stop
        "£12.05",  # target
        "<dd>995</dd>",
        "£9,999.75",  # cost
        "£995.00 (1.00% of £100,000.00 equity)",
        'class="verdict PASS"',
        'formaction="/proposals/2/approve"',
    ]:
        assert expected in text, expected


def test_a_blocked_card_shows_every_reason_and_no_approve_button(client, store):
    pid = proposal_id(store, "BOLT")
    text = client.get(f"/proposals/{pid}").text
    assert 'class="verdict BLOCK"' in text
    assert "<code>DAILY_LOSS</code>" in text
    assert f'formaction="/proposals/{pid}/approve"' not in text
    assert f'formaction="/proposals/{pid}/reject"' in text


def test_needs_attention_lists_failed_and_disagreed_reviews(client):
    text = client.get("/attention").text
    assert "HLDB" in text and "call_failed" in text
    assert "HLDC" in text and "disagreement" in text
    assert "HLDA" not in text and "HLDD" not in text
    assert text.count('action="/attention/exit"') == 2


@pytest.mark.parametrize(
    "symbol, status, expected",
    [
        ("FOGG", "excluded", ["Its price is below the minimum the screen accepts.", "price"]),
        ("GRIT", "not selected", ["Ranked 6 of 6 eligible; only the top 5 go to the analyst."]),
        ("CALM", "skipped", ["The analyst&#39;s verdict was avoid, so nothing was proposed."]),
        ("ECHO", "skipped", ["At least one analyst call gave no usable answer", "call_failed"]),
        ("DRFT", "skipped", ["confidence was below the minimum", "confidence 0.45 is below 0.6"]),
        (
            "BOLT",
            "blocked",
            ["Today&#39;s losses plus the risk of today&#39;s entries", "DAILY_LOSS"],
        ),
        ("ACME", "proposed", ["Passed the risk gate; waiting for your decision."]),
        ("HLDD", "skipped", ["The analyst&#39;s verdict was hold"]),
        ("HLDA", "proposed", ["Proposal #1"]),
    ],
)
def test_research_says_where_each_symbol_got_to_in_plain_english(client, symbol, status, expected):
    text = client.get(f"/research?run=1&q={symbol.lower()}").text
    row = text[text.index(f'href="/symbols/{symbol}"') :]
    row = row[: row.index("</tr>")]
    assert f">{status}</span>" in row, status
    for line in expected:
        assert line in row, line


def test_research_lists_the_whole_universe_and_held_reviews(client):
    text = client.get("/research?run=1").text
    for symbol in ("ACME", "BOLT", "CALM", "DRFT", "ECHO", "FOGG", "GRIT", "HLDA", "HLDD"):
        assert f'href="/symbols/{symbol}"' in text, symbol
    assert "Nothing matches." in client.get("/research?run=1&q=NOPE").text


def test_research_filters_by_status_and_sorts(client):
    text = client.get("/research?run=1&status=blocked").text
    assert 'href="/symbols/BOLT"' in text and 'href="/symbols/ACME"' not in text
    text = client.get("/research?run=1&sort=combined&dir=desc").text
    assert 'aria-sort="descending"' in text
    assert client.get("/research?run=999").status_code == 404


def test_old_pages_redirect_to_their_replacements(client):
    r = client.get("/why-not?symbol=acme&run=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/research?run=1&q=ACME"
    r = client.get("/history", follow_redirects=False)
    assert r.headers["location"] == "/activity?type=run"


def test_history_lists_runs_and_the_trace_shows_the_chain(client, store):
    text = client.get("/activity?type=run").text
    assert 'href="/research?run=1"' in text
    pid = proposal_id(store, "ACME")
    trace = client.get(f"/proposals/{pid}/trace").text
    for part in [
        "Candidate",
        "origin screener",
        "Call 1, attempt 1",
        "Call 2, attempt 1",
        "Prompt sent",
        "Risk verdicts",
        "PASS",
        "Not sent.",
    ]:
        assert part in trace, part


def test_unknown_and_malformed_ids(client):
    assert client.get("/proposals/999").status_code == 404
    assert client.get("/proposals/abc").status_code == 400
    assert client.get("/proposals?run=999").status_code == 404
    assert client.get("/no-such-page").status_code == 404


def test_an_exit_card_shows_only_the_numbers_that_apply(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'HLDA')}").text
    assert "A full exit at market: it has no stop, target or loss at the stop." in text
    assert "Loss at the stop" not in text
