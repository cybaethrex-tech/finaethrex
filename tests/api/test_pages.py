"""Every page renders, shows what it should, and a GET never writes."""

import re

import pytest

from tests.api.helpers import proposal_id

PAGES = ["/", "/proposals", "/proposals?run=1", "/attention", "/why-not", "/history", "/login"]


def all_pages(store):
    ids = [r[0] for r in store.conn.execute("SELECT id FROM proposals").fetchall()]
    pages = list(PAGES)
    for pid in ids:
        pages += [f"/proposals/{pid}", f"/proposals/{pid}/trace"]
    for symbol in ("ACME", "BOLT", "CALM", "DRFT", "ECHO", "FOGG", "GRIT", "HLDD", "NOPE"):
        pages.append(f"/why-not?symbol={symbol}")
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


def test_the_overview_shows_the_counts_and_the_cost(client):
    text = client.get("/").text
    for label, value in [
        ("Screened", "7"),
        ("Sent to analyst", "5"),
        ("Analysed", "9"),
        ("Proposed", "3"),
        ("Passed", "2"),
        ("Blocked", "1"),
        ("Needs attention", "2"),
    ]:
        assert f"<dt>{label}</dt><dd>{value}</dd>" in text, label
    assert "$0.84" in text
    assert "Run #1" in text and "succeeded" in text


def test_a_proposal_card_shows_the_numbers_and_the_verdict(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'ACME')}").text
    for expected in [
        "Order book up 30% year on year",
        "A weekly close below the 200-day average",
        "Customer concentration",
        "Example Wire",  # cited evidence n1, read back from the logged prompt
        "<code>f1</code>",
        "£10.00 on 2026-11-27",  # reference price and date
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
    "symbol, expected",
    [
        ("FOGG", ["Excluded by the screen: price_below_min"]),
        ("GRIT", ["ranked 6 of 6", "only the top 5"]),
        ("NOPE", ["Not in this run&#39;s universe."]),
        ("CALM", ["Verdict avoid", "earnings estimates are falling"]),
        ("ECHO", ["Outcome failed: call_failed"]),
        ("DRFT", ["Skipped: low_confidence: confidence 0.45 is below 0.6"]),
        ("BOLT", ["Blocked.", "DAILY_LOSS: today&#39;s loss plus open risk"]),
        ("ACME", ["Passed.", "Not decided yet."]),
        ("HLDD", ["Held position", "Verdict hold"]),
        ("HLDA", ["Held position", "Verdict sell", "Proposal #1"]),
    ],
)
def test_why_not_shows_where_a_symbol_dropped_out(client, symbol, expected):
    text = client.get(f"/why-not?symbol={symbol.lower()}&run=1").text
    for line in expected:
        assert line in text, line


def test_why_not_refuses_a_bad_symbol(client):
    text = client.get("/why-not?symbol=%3Cx%3E").text
    assert "not a valid symbol" in text


def test_history_lists_runs_and_the_trace_shows_the_chain(client, store):
    text = client.get("/history").text
    assert 'href="/proposals?run=1"' in text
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


def test_the_pipeline_follows_screened_symbols_and_only_narrows(client):
    text = client.get("/").text
    values = re.findall(r'<span class="funnel-value">(\d+)</span>', text)
    assert values == ["7", "5", "5", "2", "1"]  # screened, sent, analysed, entries, passed
    assert values == sorted(values, key=int, reverse=True)
    assert "Also reviewed: <strong>4</strong> held positions" in text


def test_an_exit_card_shows_only_the_numbers_that_apply(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'HLDA')}").text
    assert "A full exit at market: it has no stop, target or loss at the stop." in text
    assert "Loss at the stop" not in text
