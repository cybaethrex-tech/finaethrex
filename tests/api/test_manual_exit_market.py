"""The manual exit form gets its market from the holding (decision 8, migration 0012).

The form's code (``decisions.propose_manual_exit``) is unchanged: it passes no market,
and the store fills the exit's market from the latest snapshot's holding. The data
source here lists the held US share under the other market, to show the exit does not
take its market from there.
"""

from datetime import timedelta
from decimal import Decimal

from finaethrex.api import FixedClock
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.risk import Position
from finaethrex.store import ProposalSource
from tests.api.helpers import NOW, login, make_client, post
from tests.data.helpers import write_dir

AAPL = Position("AAPL.US", 10, Decimal("190.00"), "USD")


class Relisted(DashboardDataSource):
    """Lists every symbol under the other market from the one in its manifest."""

    def market(self, symbol: str) -> str:
        return "LSE" if super().market(symbol) == "US" else "US"


def hold(store, *extra: Position, markets: dict) -> None:
    snap = store.latest_snapshot()
    store.add_snapshot(
        taken_at=NOW - timedelta(minutes=1),
        currency=snap.currency,
        cash=snap.cash,
        equity=snap.equity,
        positions=(*snap.positions, *extra),
        markets=snap.markets | markets,
        fx_rates=snap.fx_rates,
    )


def exit_through_the_form(store, tmp_path, symbol: str):
    manifest = {
        "symbols": {
            "AAPL.US": {"name": "Apple", "currency": "USD", "market": "US"},
            "BBB": {"name": "Beta Example", "currency": "GBP", "market": "LSE"},
        }
    }
    data = Relisted(write_dir(tmp_path / "data", manifest=manifest, fundamentals={}))
    assert data.market("AAPL.US") == "LSE"  # the data source disagrees with the holding
    with make_client(store, FixedClock(NOW), data=data) as client:
        login(client)
        form = post(client, "/attention/exit", {"symbol": symbol, "reason": "Out."}, follow=False)
    assert form.status_code == 303, form.headers.get("location")
    pid = int(form.headers["location"].split("/")[2].split("?")[0])
    return store.trace(pid)


def test_a_manual_exit_of_a_us_holding_takes_its_market_and_currency_from_the_holding(
    store, tmp_path
):
    hold(store, AAPL, markets={"AAPL.US": "US"})
    t = exit_through_the_form(store, tmp_path, "AAPL.US")
    p = t.proposal
    assert p.source is ProposalSource.MANUAL
    assert (p.order.symbol, p.order.intent, p.order.qty) == ("AAPL.US", "exit", 10)
    assert (p.market, p.order.currency) == ("US", "USD")
    assert t.risk_verdicts  # gated as before


def test_a_manual_exit_of_a_london_holding_takes_lse(store, tmp_path):
    held = store.latest_snapshot().positions[0]
    assert store.latest_snapshot().markets[held.symbol] == "LSE"
    t = exit_through_the_form(store, tmp_path, held.symbol)
    assert (t.proposal.market, t.proposal.order.currency) == ("LSE", held.currency)


def test_a_manual_exit_of_a_holding_with_no_market_is_still_proposed(store, tmp_path):
    """An old holding the data source does not list: exits are never blocked."""
    hold(store, Position("OLDCO", 5, Decimal("3.00"), "GBP"), markets={"OLDCO": None})
    t = exit_through_the_form(store, tmp_path, "OLDCO")
    assert t.proposal.market is None
    assert t.proposal.order.qty == 5
    assert store.latest_snapshot().without_market() == ("OLDCO",)


def test_the_skip_text_covers_a_recorded_and_a_missing_market():
    from finaethrex.api.reasons import SKIP

    assert (
        "the holding's recorded market does not match its review" in SKIP["holding_market_mismatch"]
    )


def test_home_lists_a_holding_with_no_recorded_market_under_action_needed(store, tmp_path):
    from tests.api.helpers import NOW as now

    hold(store, Position("OLDCO", 5, Decimal("3.00"), "GBP"), markets={"OLDCO": None})
    with make_client(store, FixedClock(now)) as client:
        login(client)
        page = client.get("/").text
    assert "OLDCO has no recorded market" in page
    assert "It can still be exited." in page


def test_home_lists_a_holding_whose_market_the_data_source_disputes(store):
    """Recorded by the run that wrote the latest snapshot, for a symbol still held."""
    from tests.api.helpers import NOW as now

    hold(store, Position("DSPT", 5, Decimal("3.00"), "GBP"), markets={"DSPT": "LSE"})
    (run_id,) = store.conn.execute(
        "SELECT run_id FROM account_snapshots WHERE run_id IS NOT NULL"
        " ORDER BY taken_at DESC, id DESC LIMIT 1"
    ).fetchone()
    store.add_holding_market_issue(
        run_id, "DSPT", "DSPT is held in the LSE market but the data source lists it in US", now
    )
    with make_client(store, FixedClock(now)) as client:
        login(client)
        page = client.get("/").text
    assert "DSPT is held in the LSE market but the data source lists it in US" in page
