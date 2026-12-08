"""Home: account tiles, the equity note, Action needed, risk meters, open positions and
the latest run, on the fixture store, an empty store and a store whose latest run
failed. Every figure comes from the store; a missing one is shown with its reason."""

import dataclasses
import re
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, workspace
from finaethrex.data import DataError
from finaethrex.risk import Position
from finaethrex.store import Store, connect, migrate
from tests.api import helpers
from tests.api.helpers import LIMITS, NOW, ZONE, add_entry, add_snapshot, login, make_client
from tests.api.test_escaping import assert_inert
from tests.store.helpers import build_full

HOSTILE = '<script>alert("name")</script> & "Co" <img src=x onerror=1>'


class Names:
    """A data provider that only knows names; one of them is hostile."""

    def __init__(self, names):
        self.names = names

    def name(self, symbol):
        if symbol not in self.names:
            raise DataError(f"{symbol} is not listed")
        return self.names[symbol]

    def bars(self, symbols, as_of):
        raise DataError("this fake has no prices")


def client_for(store, *, data=None, now=NOW):
    client = make_client(store, FixedClock(now), data=data)
    login(client)
    return client


def empty_store() -> Store:
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, NOW - timedelta(days=1))
    return Store(conn)


# the fixture store ---------------------------------------------------------------------


def test_home_renders_the_tiles_meters_positions_and_latest_run(client):
    text = client.get("/").text
    for label in ("Equity used for risk", "Cash", "Invested", "Today&#39;s profit or loss"):
        assert label in text, label
    assert "Total profit or loss" in text
    assert "£87,100.00" in text  # cash
    # today's P&L and total P&L are not known: a dash with the reason, never £0.00
    assert "Not known: an account snapshot is taken once per run" in text
    assert "No fills recorded: the broker module does not send orders yet." in text
    for meter in ("Open positions", "New trades this week", "Daily loss budget"):
        assert meter in text, meter
    assert "Cash buffer" in text and "Largest position" in text
    for symbol in ("HLDA", "HLDB", "HLDC", "HLDD"):
        assert f'href="/symbols/{symbol}"' in text, symbol
    assert 'id="latest-run"' in text and "Run #1" in text


def test_every_symbol_links_to_its_symbol_page(client):
    text = client.get("/").text
    symbols = re.findall(r'class="sym num" href="/symbols/([A-Z0-9.]+)">\1<', text)
    assert {"HLDA", "HLDB", "HLDC", "HLDD"} <= set(symbols)


def test_a_symbol_link_opens_its_symbol_page(client):
    response = client.get("/symbols/HLDA")
    assert response.status_code == 200
    assert "<h1>HLDA" in response.text
    assert client.get("/symbols/%3Cx%3E").status_code == 404
    assert client.get("/symbols/ZZZZ").status_code == 404  # nothing recorded for it


def test_action_needed_counts_the_proposals_waiting_and_links_to_them(client):
    text = client.get("/").text
    assert re.search(r'href="/proposals"><strong>\d+ proposals? waiting for your decision', text)
    assert 'href="/attention"><strong>' in text


def test_a_newer_run_expires_the_older_ones_and_they_are_not_counted_as_waiting(store, clock):
    with client_for(store) as before:
        waiting_before = re.search(r"<strong>(\d+) proposals? waiting", before.get("/").text)
    add_entry(store, "NEWB", NOW)  # a newer run that succeeds, with one passing entry
    with client_for(store) as after:
        text = after.get("/").text
    assert re.search(r"<strong>1 proposal waiting for your decision", text)
    assert "from older runs have expired" in text or "from older runs has expired" in text
    assert waiting_before is not None and waiting_before.group(1) != "1"


def test_the_latest_run_is_the_highest_that_succeeded(store):
    """A newer run that failed is listed under Action needed, but the run shown as the
    latest is the highest that succeeded: the same rule proposal expiry uses."""
    failed = store.start_run(NOW - timedelta(minutes=2))
    store.fail_run(failed.id, step="screen", error="boom", at=NOW - timedelta(minutes=1))
    with client_for(store) as client:
        text = client.get("/").text
    assert "Run #1" in text and 'aria-labelledby="latest-run-title"' in text
    panel = text[text.index('id="latest-run"') :]
    assert "Run #1" in panel[:400]
    assert f"Run #{failed.id} failed at step screen" in text  # Action needed
    assert f'#{failed.id}</a></span> <span class="badge badge-block">' in text  # top bar


# the equity note -------------------------------------------------------------------------


@pytest.fixture
def uncounted_store(store):
    """The latest snapshot holds one stale, one unpriced and one foreign holding."""
    add_snapshot(
        store,
        "87100",
        (
            Position("HLDA", 300, Decimal("20.00"), "GBP"),
            Position(
                "STAL", 100, Decimal("6.91"), "GBP", True, NOW.date() - timedelta(days=14), 10
            ),
            Position("GONE", 50, Decimal("4.00"), "GBP", True),
            Position("USDX", 10, Decimal("21.00"), "USD"),
        ),
        NOW - timedelta(minutes=1),
    )
    return store


def test_the_equity_note_lists_stale_unpriced_and_foreign_holdings(uncounted_store):
    with client_for(uncounted_store) as client:
        text = client.get("/").text
    note = text[text.index('class="equity-note"') :]
    note = note[: note.index("</div>\n</div>") if "</div>\n</div>" in note else 4000]
    assert "Equity used for risk" in note
    assert "STAL" in note and "stale price" in note and "10 trading days old" in note
    assert "GONE" in note and "no price" in note
    assert "USDX" in note and "in USD" in note and "without currency conversion" in note
    # never added across currencies: the GBP and USD totals are shown apart
    assert "£891.00" in note and "$210.00" in note


def test_the_note_names_the_snapshot_it_came_from(uncounted_store):
    note = workspace.equity_note(uncounted_store.latest_snapshot())
    assert [u.kind for u in note.uncounted] == ["stale", "unpriced", "foreign"]
    assert note.totals() == [("GBP", Decimal("891.00")), ("USD", Decimal("210.00"))]


# positions and their cost basis ------------------------------------------------------------


def test_position_figures_come_from_the_fills():
    """Fills: 20 at 100.05 (fee 1.00) and 30 at 99.90 (fee 1.50): an average cost of
    100.01 a share, fees included. Held 50 at 110.00, stop 80.00, target 140.00."""
    store = empty_store()
    build_full(store)
    add_snapshot(store, "50000", (Position("XYZ", 50, Decimal("110.00"), "GBP"),), NOW)
    (row,) = workspace.position_rows(store, store.latest_snapshot(), None)
    assert row.avg_cost == Decimal("100.01")
    assert row.pnl == Decimal("499.50")
    assert round(row.pnl_pct, 2) == Decimal("9.99")
    assert round(row.to_stop_pct, 2) == Decimal("-27.27")
    assert round(row.to_target_pct, 2) == Decimal("27.27")
    with client_for(store) as client:
        text = client.get("/").text
    assert "£100.01" in text and "+£499.50" in text and "+9.99%" in text
    assert "−27.27%" in text and "+27.27%" in text  # a true minus sign


def test_fills_that_do_not_match_the_holding_leave_the_cost_missing_with_the_reason():
    store = empty_store()
    build_full(store)
    add_snapshot(store, "50000", (Position("XYZ", 80, Decimal("110.00"), "GBP"),), NOW)
    (row,) = workspace.position_rows(store, store.latest_snapshot(), None)
    assert row.avg_cost is None and row.pnl is None
    assert row.cost_reason == "The fills add up to 50 shares, but 80 are held."


def test_positions_sort_on_the_server_and_missing_values_go_last(client):
    text = client.get("/?sort=value&dir=desc").text
    order = re.findall(r'class="sym num" href="/symbols/(HLD[A-D])"', text)
    # values: HLDA 6000, HLDD 3000, HLDC 2400, HLDB 1500
    assert order[:4] == ["HLDA", "HLDD", "HLDC", "HLDB"]
    assert 'aria-sort="descending"' in text
    assert client.get("/?sort=%3Cx%3E&dir=sideways").status_code == 200  # ignored


def test_names_come_from_the_data_provider_and_stay_inert(store):
    names = Names({"HLDA": HOSTILE, "HLDB": "Hold B plc"})
    with client_for(store, data=names) as client:
        text = client.get("/").text
    assert "Hold B plc" in text
    assert "&lt;script&gt;alert(&#34;name&#34;)&lt;/script&gt; &amp; &#34;Co&#34;" in text
    assert_inert(text)


def test_without_a_data_source_names_are_missing_with_the_reason(client):
    assert "start it with --data-dir" in client.get("/").text


# other stores ----------------------------------------------------------------------------


def test_an_empty_store_shows_getting_started_with_the_exact_command():
    store = empty_store()
    with client_for(store) as client:
        text = client.get("/").text
    assert 'id="getting-started"' in text
    assert (
        "python -m finaethrex.pipeline weekly --analyst stub --data sample_data "
        "--db finaethrex.db --starting-cash 100000"
    ) in text
    assert 'class="tiles' not in text  # no wall of empty tiles


def test_a_store_whose_only_run_failed_renders_with_the_failure():
    store = empty_store()
    run = store.start_run(NOW - timedelta(minutes=5))
    store.fail_run(run.id, step="universe", error="DataError: no manifest", at=NOW)
    with client_for(store) as client:
        response = client.get("/")
    assert response.status_code == 200
    text = response.text
    assert "No account snapshot is recorded." in text
    assert "DataError: no manifest" in text  # the failed step in the run panel
    assert "not reached: an earlier step failed" in text


def test_home_is_inert_and_a_get_never_writes(client, store):
    before = store.conn.total_changes
    for page in ("/", "/?sort=pnl&dir=desc", "/?sort=to_stop", "/symbols/HLDA"):
        response = client.get(page)
        assert response.status_code in (200, 303)
        if response.status_code == 200:
            assert_inert(response.text)
        client.head(page)
    assert store.conn.total_changes == before


def test_the_footer_and_theme_switch_are_on_every_page(client):
    for page in ("/", "/proposals", "/attention", "/research", "/activity"):
        text = client.get(page).text
        assert (
            "Paper trading research tool. Past results do not predict future results. "
            "Not financial advice."
        ) in text, page
        assert 'id="theme-toggle"' in text, page
        assert '<html lang="en" data-theme="dark">' in text, page


def test_meters_show_both_numbers(store):
    now = NOW
    meters = workspace.meters(
        store.latest_snapshot(), LIMITS, SnapshotAccountProvider(store, ZONE), now
    )
    by_term = {m.term: m for m in meters}
    assert by_term["open_positions"].used_text == "4"
    assert by_term["open_positions"].limit_text == "10"
    assert by_term["daily_loss_budget"].ratio is None  # used is not known
    assert by_term["cash_buffer"].connector == "minimum"


def test_a_zero_position_limit_shows_every_holding_over_it_and_home_still_renders(
    store, monkeypatch
):
    """max_position_pct = 0 is a valid limit (no new positions); the meter must not divide
    by it."""
    zero = dataclasses.replace(LIMITS, max_position_pct=Decimal(0))
    assert zero.validate() == []
    meters = workspace.meters(
        store.latest_snapshot(), zero, SnapshotAccountProvider(store, ZONE), NOW
    )
    largest = {m.term: m for m in meters}["largest_position"]
    assert largest.over and largest.ratio == 1
    monkeypatch.setattr(helpers, "LIMITS", zero)
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        response = client.get("/")
    assert response.status_code == 200
    assert "over the limit" in response.text


def test_home_does_not_say_the_latest_run_succeeded_when_the_only_run_failed():
    store = empty_store()
    run = store.start_run(NOW - timedelta(minutes=10))
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=9),
        currency="GBP",
        cash=Decimal("100000"),
        equity=Decimal("100000"),
        positions=(),
        markets={},
        run_id=run.id,
    )
    store.fail_run(run.id, step="proposer", error="boom", at=NOW - timedelta(minutes=5))
    with client_for(store) as client:
        text = client.get("/").text
    assert "latest run succeeded" not in text
    assert f"Run #{run.id} failed at step proposer" in text


def test_total_pnl_is_unknown_when_a_holding_is_left_out(uncounted_store):
    """A stale, unpriced or foreign-currency holding has no P&L the tile can count, so the
    total is not shown as a precise figure that silently leaves it out."""
    with client_for(uncounted_store) as client:
        text = client.get("/").text
    assert "Not added up: GONE has no price; STAL is valued at a stale price; USDX" in text


def gate_step(store, run_id: int = 1) -> str:
    return {s.name: s.summary for s in workspace.run_panel(store, store.get_run(run_id)).steps}[
        "Risk gate"
    ]


def counts(summary: str) -> tuple[int, int]:
    passed, blocked = summary.split(" (")[0].split(", ")
    return int(passed.split()[0]), int(blocked.split()[0])


def recheck_acme_as_blocked(store) -> None:
    """A later re-check of ACME, through the real gate with a stricter limit."""
    from finaethrex.risk import evaluate
    from tests.api.helpers import proposal_id

    pid = proposal_id(store, "ACME")
    order = store.trace(pid).proposal.order
    account = SnapshotAccountProvider(store, ZONE).account_state(NOW)
    strict = dataclasses.replace(LIMITS, min_reward_risk=Decimal("100"))
    (verdict,) = evaluate([order], account, strict, now=NOW)
    assert verdict.decision.value == "BLOCK"
    store.add_risk_verdict(pid, verdict)


def test_the_run_panel_counts_each_proposal_by_its_latest_verdict(store):
    """ACME passed when proposed; a later re-check blocks it. Home counts it as BLOCK,
    as Recommendations does, not by its first verdict."""
    p0, b0 = counts(gate_step(store))
    recheck_acme_as_blocked(store)
    assert counts(gate_step(store)) == (p0 - 1, b0 + 1)


def test_the_run_panel_and_recommendations_share_one_latest_verdict_rule(store, monkeypatch):
    """Both count through queries.latest_verdict: change the rule there and both follow."""
    from finaethrex.api import queries

    monkeypatch.setattr(queries, "latest_verdict", lambda _store, _pid: None)
    passed, blocked = counts(gate_step(store))
    summary = queries.run_summary(store, store.get_run(1))
    assert passed == 0 and blocked > 0
    assert (summary.passed, summary.blocked) == (passed, blocked)


def test_the_run_panel_says_when_its_count_includes_later_rechecks(store):
    assert "re-check" not in gate_step(store)
    recheck_acme_as_blocked(store)
    assert gate_step(store).endswith("(after re-checks)")


def test_a_holding_of_an_unknown_kind_gets_a_neutral_reason():
    from types import SimpleNamespace

    row = SimpleNamespace(symbol="XYZ", kind="halted", currency="GBP")
    reason = workspace._left_out(row, "GBP")
    assert "exchange rates" not in reason and "XYZ" in reason
    foreign = SimpleNamespace(symbol="USDX", kind="foreign", currency="USD")
    assert "held in USD" in workspace._left_out(foreign, "GBP")


def test_one_holding_left_out_reads_as_one(store):
    add_snapshot(
        store,
        "90000",
        (
            Position("HLDA", 300, Decimal("20.00"), "GBP"),
            Position("GONE", 50, Decimal("4.00"), "GBP", True),
        ),
        NOW - timedelta(minutes=1),
    )
    with client_for(store) as client:
        text = client.get("/").text
    assert "GONE has no price. A total without it would be wrong" in text


def test_total_pnl_reason_says_why_each_holding_is_left_out(uncounted_store):
    """Stale and foreign holdings do have a P&L; only an unpriced one has none."""
    with client_for(uncounted_store) as client:
        text = client.get("/").text
    assert "GONE has no price" in text
    assert "STAL is valued at a stale price" in text
    assert "USDX is held in USD, which cannot be added to GBP without exchange rates" in text
    assert "have no profit or loss that can be counted" not in text
