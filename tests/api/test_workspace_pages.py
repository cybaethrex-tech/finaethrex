"""Recommendations, Research, the Symbol page, Portfolio, Performance and Activity on the
fixture store, an empty store and a store whose latest run failed."""

import copy
import re
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock, pages, workspace
from finaethrex.api.demo import seed_run
from finaethrex.risk import Position
from finaethrex.store import Store, connect, migrate
from tests.api.helpers import (
    ANALYST,
    CALENDAR,
    LIMITS,
    NOW,
    PROPOSER,
    RUN_AT,
    SPEC,
    add_entry,
    add_snapshot,
    login,
    make_client,
    post,
    proposal_id,
)
from tests.api.test_escaping import assert_inert
from tests.api.test_home import HOSTILE, Names, empty_store
from tests.store.helpers import build_full

NEW_PAGES = [
    "/proposals",
    *(f"/proposals?tab={t}" for t, _ in pages.TABS),
    "/research",
    "/research?q=hld",
    "/portfolio",
    "/performance",
    "/activity",
    *(f"/activity?type={k}" for k in pages.KINDS),
    "/attention",
]


def client_for(store, data=None):
    client = make_client(store, FixedClock(NOW), data=data)
    login(client)
    return client


def seeded_store_from(spec) -> Store:
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, RUN_AT - timedelta(days=1))
    store = Store(conn)
    seed_run(
        store,
        spec,
        limits=LIMITS,
        proposer_config=PROPOSER,
        analyst_config=ANALYST,
        calendar=CALENDAR,
    )
    return store


# Recommendations ------------------------------------------------------------------------------


def tab_counts(text: str) -> dict[str, int]:
    found = re.findall(r'\?tab=([a-z]+)[^>]*>[^<]+<span class="tab-count num">(\d+)</span>', text)
    return {k: int(v) for k, v in found}


def test_the_tabs_count_each_state_and_list_only_their_own(client, store):
    text = client.get("/proposals").text
    counts = tab_counts(text)
    assert counts["blocked"] >= 1 and counts["awaiting"] >= 1
    assert (
        sum(counts.values()) == store.conn.execute("SELECT count(*) FROM proposals").fetchone()[0]
    )
    blocked = client.get("/proposals?tab=blocked").text
    assert f'id="proposal-{proposal_id(store, "BOLT")}"' in blocked
    assert f'id="proposal-{proposal_id(store, "ACME")}"' not in blocked


def test_a_decision_moves_a_proposal_to_its_tab(client, store):
    acme = proposal_id(store, "ACME")
    post(client, f"/proposals/{acme}/approve")
    assert f'id="proposal-{acme}"' in client.get("/proposals?tab=approved").text
    bolt = proposal_id(store, "BOLT")
    post(client, f"/proposals/{bolt}/reject")
    assert f'id="proposal-{bolt}"' in client.get("/proposals?tab=rejected").text


def test_the_expired_tab_lists_proposals_from_superseded_runs(client, store):
    acme = proposal_id(store, "ACME")
    add_entry(store, "NEWB", NOW)  # a newer run succeeds
    text = client.get("/proposals?tab=expired").text
    assert f'id="proposal-{acme}"' in text
    assert "This proposal has expired." in text
    assert f'formaction="/proposals/{acme}/approve"' not in text
    assert f'formaction="/proposals/{acme}/reject"' in text


def test_a_blocked_card_explains_every_reason_in_plain_english(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'BOLT')}").text
    assert (
        "Today&#39;s losses plus the risk of today&#39;s entries would pass the daily loss budget."
        in text
    )
    assert "<code>DAILY_LOSS</code>" in text


def test_approve_and_reject_are_reachable_without_a_mouse(client, store):
    acme = proposal_id(store, "ACME")
    text = client.get(f"/proposals/{acme}").text
    assert f'<button type="submit" formaction="/proposals/{acme}/approve"' in text
    assert f'<button type="submit" formaction="/proposals/{acme}/reject"' in text
    assert not re.search(r'tabindex="[1-9]', text)  # no tab order jumps
    note = text.index(f'id="note-{acme}"')
    assert note < text.index(f'formaction="/proposals/{acme}/approve"')  # note, then decide


def test_charts_say_when_there_is_no_data_source(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'ACME')}").text
    assert "No price data: the dashboard was started without --data-dir." in text


# Research -------------------------------------------------------------------------------------


def test_research_search_finds_by_name_too(store):
    with client_for(store, Names({"ACME": "Acme Widgets plc"})) as client:
        text = client.get("/research?run=1&q=widgets").text
    assert 'href="/symbols/ACME"' in text and 'href="/symbols/BOLT"' not in text


# Portfolio -------------------------------------------------------------------------------------


def test_portfolio_total_loss_at_the_stops_from_the_fills():
    """Held 50 XYZ at 110.00, stop 80.00 from its filled entry: 1,500.00 if stopped."""
    store = empty_store()
    build_full(store)
    add_snapshot(store, "50000", (Position("XYZ", 50, Decimal("110.00"), "GBP"),), NOW)
    view = pages.portfolio(store, None)
    assert view.loss_at_stops == Decimal("1500.00")
    with client_for(store) as client:
        text = client.get("/portfolio").text
    assert "−£1,500.00" in text


def test_portfolio_without_fills_says_why_there_is_no_loss_figure(client):
    text = client.get("/portfolio").text
    assert "No fills recorded: the broker module does not send orders yet." in text
    assert "Allocation of the equity used for risk" in text


def test_portfolio_lists_every_kind_of_uncounted_holding(store):
    add_snapshot(
        store,
        "87100",
        (
            Position("HLDA", 300, Decimal("20.00"), "GBP"),
            Position("STAL", 100, Decimal("6.91"), "GBP", True, NOW.date(), 10),
            Position("GONE", 50, Decimal("4.00"), "GBP", True),
            Position("USDX", 10, Decimal("21.00"), "USD"),
        ),
        NOW,
    )
    with client_for(store) as client:
        text = client.get("/portfolio").text
    assert "Equity used for risk" in text
    for word in ("stale price", "no price", "in USD"):
        assert word in text, word
    assert "Not in the chart: STAL, GONE, USDX" in text


# Performance: the under-20 rule -----------------------------------------------------------------


@pytest.mark.parametrize(("n", "shown"), [(0, False), (19, False), (20, True)])
def test_statistics_need_20_closed_trades(store, monkeypatch, n, shown):
    trades = tuple(
        workspace.ClosedTrade("XYZ", 10, Decimal(100 if i % 2 else -50), NOW) for i in range(n)
    )
    monkeypatch.setattr(
        workspace, "cost_basis", lambda _store: workspace.CostBasis(bool(n), {}, trades)
    )
    view = pages.performance(store, None)
    stats = {s.label: s for s in view.stats}
    assert stats["Closed trades"].value == f"{n}"
    for label in ("Win rate", "Average win", "Average loss"):
        if shown:
            assert stats[label].value is not None, label
        else:
            assert stats[label].value is None, label
            assert (
                f"{n} closed trade" in stats[label].reason
                and "not enough data yet" in stats[label].reason
            )
    if shown:
        assert stats["Win rate"].value == "50.00%"
        assert stats["Average win"].value == "£100.00"
        assert stats["Average loss"].value == "−£50.00"


def test_performance_lists_agreed_buys_and_says_why_prices_are_missing(client):
    text = client.get("/performance").text
    assert 'href="/symbols/ACME"' in text
    assert "No price data: the dashboard was started without --data-dir." in text
    assert "not enough data yet" in text


# Activity ---------------------------------------------------------------------------------------


def test_activity_lists_runs_and_decisions_newest_first_with_links(client, store):
    post(client, f"/proposals/{proposal_id(store, 'ACME')}/approve")
    text = client.get("/activity").text
    assert "Approved buy 995 ACME" in text
    assert text.index("Approved buy 995 ACME") < text.index("Run #1 started")
    assert f'href="/proposals/{proposal_id(store, "ACME")}/trace"' in text
    runs = client.get("/activity?type=run").text
    assert "Approved" not in runs and "Run #1 succeeded" in runs
    assert "the broker module does not send orders yet" in client.get("/activity?type=fill").text


# hostile text, empty and failed stores ------------------------------------------------------


def test_hostile_names_stay_inert_on_every_page(store):
    names = Names({s: HOSTILE for s in ("ACME", "BOLT", "HLDA", "HLDB", "HLDC", "HLDD", "FOGG")})
    with client_for(store, names) as client:
        for page in [*NEW_PAGES, "/", "/symbols/ACME", "/symbols/HLDA", "/research?q=%3Cscript%3E"]:
            response = client.get(page)
            assert response.status_code == 200, page
            assert_inert(response.text)
        assert "&lt;script&gt;alert(&#34;name&#34;)" in client.get("/research").text


def test_every_page_renders_on_an_empty_store_with_an_empty_state():
    store = empty_store()
    with client_for(store) as client:
        for page in NEW_PAGES:
            response = client.get(page)
            assert response.status_code == 200, page
            assert 'class="empty-state' in response.text or "alert" in response.text, page
        assert client.get("/symbols/ACME").status_code == 404


def test_every_page_renders_when_the_latest_run_failed(store):
    failed = store.start_run(NOW - timedelta(minutes=2))
    store.fail_run(
        failed.id, step="analyst", error="RuntimeError: boom", at=NOW - timedelta(minutes=1)
    )
    with client_for(store) as client:
        for page in [*NEW_PAGES, f"/research?run={failed.id}", "/symbols/ACME"]:
            response = client.get(page)
            assert response.status_code == 200, page
            assert_inert(response.text)
        assert f"Run #{failed.id} failed at step analyst" in client.get("/activity").text


def test_no_get_writes_on_any_new_page(client, store):
    before = store.conn.total_changes
    for page in [
        *NEW_PAGES,
        "/symbols/ACME",
        "/symbols/HLDA",
        "/research?run=1&sort=quality&dir=desc",
    ]:
        client.get(page)
        client.head(page)
    assert store.conn.total_changes == before


def test_a_broken_data_source_costs_the_chart_not_the_page(store):
    class Broken:
        def name(self, symbol):
            raise RuntimeError("disk on fire")

        def bars(self, symbols, as_of):
            raise RuntimeError("disk on fire")

    with client_for(store, Broken()) as client:
        for page in ("/", "/proposals", "/research", "/symbols/ACME", "/performance"):
            response = client.get(page)
            assert response.status_code == 200, page
            assert "disk on fire" not in response.text
        assert (
            "could not supply prices for ACME"
            in client.get(f"/proposals/{proposal_id(store, 'ACME')}").text
        )


def test_a_held_position_the_screen_excluded_shows_the_analyst_review():
    """HLDA is held, fails the screen as illiquid, and is still reviewed: Research shows the
    review and its proposal, with the exclusion kept beside it."""
    spec = copy.deepcopy(SPEC)
    spec["screen"]["excluded"].append(
        {"symbol": "HLDA", "code": "illiquid", "detail": "median value traded 1,200 < 50,000"}
    )
    held_store = seeded_store_from(spec)
    with client_for(held_store) as client:
        text = client.get("/research?run=1&q=hlda").text
    row = text[text.index('href="/symbols/HLDA"') :]
    row = row[: row.index("</tr>")]
    assert ">proposed</span>" in row and ">excluded</span>" not in row
    assert ">held</span>" in row
    assert "Proposal #" in row
    assert "Too little of it trades each day." in row  # the exclusion is not lost
    assert text.count('href="/symbols/HLDA"') == 1  # one row, not two
