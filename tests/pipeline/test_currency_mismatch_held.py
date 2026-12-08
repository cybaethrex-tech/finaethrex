"""A held position whose recorded currency differs from the data source's does not stop
the run (owner, 2026-12-08: "same rule as PR #13").

It is skipped like an unpriced holding: counted as zero in the equity used for risk,
not sent to the analyst, named in a run note with both currencies and what to do,
listed under Action needed on Home with the reason, and still exitable by hand in its
own market and currency. Every other holding is still reviewed and its sell proposed.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, decisions, queries
from finaethrex.api.decisions import Result
from finaethrex.api.equity import uncounted
from finaethrex.api.workspace import actions, shell
from finaethrex.data import FileDataProvider
from finaethrex.risk import Decision, Position
from finaethrex.store import ProposalSource, RunStatus
from tests.pipeline.helpers import CASH, CONFIGS, SAMPLE, T0, ZONE, new_store, run

WNDL = Position("WNDL", 100, Decimal("5.00"), "GBP")  # listed in LSE, in GBP
BLMX = Position("BLMX", 100, Decimal("5.00"), "GBP")  # the screener picks it; stub: sell


class Repriced:
    """The sample data, with some symbols priced in another currency."""

    def __init__(self, currencies: dict[str, str]) -> None:
        self.provider = FileDataProvider(SAMPLE)
        self.currencies = currencies

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def currency(self, symbol: str) -> str:
        return self.currencies.get(symbol) or self.provider.currency(symbol)


@pytest.fixture
def mismatched():
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=(BLMX, WNDL),
        markets={"BLMX": "LSE", "WNDL": "LSE"},
    )
    result = run(store, starting_cash=None, provider=Repriced({"WNDL": "USD"}))
    yield store, result
    store.conn.close()


def test_the_run_succeeds(mismatched):
    store, result = mismatched
    assert result.run.status is RunStatus.SUCCEEDED
    assert store.get_run(1).status is RunStatus.SUCCEEDED


def test_the_holding_is_unpriced_and_counts_as_zero(mismatched):
    store, _ = mismatched
    snap = store.snapshot_for_run(1)
    held = {p.symbol: p for p in snap.positions}
    w = held["WNDL"]
    assert (w.qty, w.currency, w.stale, w.price_date) == (100, "GBP", True, None)
    assert snap.markets["WNDL"] == "LSE"  # kept: an exit takes it from the holding
    b = held["BLMX"]
    assert not b.stale
    assert snap.equity == CASH + b.last_price * b.qty  # WNDL counts as zero
    assert [(u.kind, u.position.symbol) for u in uncounted(snap)] == [("unpriced", "WNDL")]


def test_it_is_not_sent_to_the_analyst(mismatched):
    store, result = mismatched
    assert "WNDL" not in {s.pack.symbol for s in result.subjects}
    assert [a for a in store.get_analyses(1) if a.symbol == "WNDL"] == []


def test_a_run_note_names_it_both_currencies_and_what_to_do(mismatched):
    _, result = mismatched
    (note,) = [n for n in result.notes if n.startswith("WNDL")]
    assert "held in GBP" in note and "prices it in USD" in note
    assert "counted as zero" in note and "or reviewed" in note
    assert "exited by hand" in note


def test_it_is_listed_under_action_needed_with_the_reason(mismatched):
    store, _ = mismatched
    issues = store.holding_market_issues(1, kind="currency")
    assert set(issues) == {"WNDL"}
    assert "held in GBP" in issues["WNDL"] and "prices it in USD" in issues["WNDL"]
    assert "WNDL" not in store.holding_market_issues(1)  # not a market issue
    item = {i.symbol: i for i in queries.needs_attention(store, 1)}["WNDL"]
    assert item.outcome == "currency mismatch"
    assert item.held_qty == 100
    assert "prices it in USD" in item.failure_reason
    assert "has no price for it" not in item.failure_reason  # not PR #13's other reason


def test_home_shows_the_reason(mismatched):
    store, _ = mismatched
    found = actions(store, shell(store), store.latest_snapshot(), [], T0.date())
    (action,) = [a for a in found if "currency" in a.title]
    assert "WNDL is held in GBP but the data source prices it in USD" in action.detail


def test_another_holdings_sell_is_still_proposed(mismatched):
    store, _ = mismatched
    (sell,) = [p for p in store.get_proposals(1) if p.order.symbol == "BLMX"]
    assert (sell.order.intent, sell.market) == ("exit", "LSE")
    assert [p for p in store.get_proposals(1) if p.order.symbol == "WNDL"] == []


def test_it_can_be_exited_by_hand_in_its_own_currency(mismatched):
    store, _ = mismatched
    out = decisions.propose_manual_exit(
        store,
        "WNDL",
        "Currency does not match the data source.",
        account_provider=SnapshotAccountProvider(store, ZONE),
        limits=CONFIGS.limits,
        clock=FixedClock(store.get_run(1).finished_at + timedelta(minutes=5)),
    )
    assert out.result is Result.EXIT_PROPOSED
    t = store.trace(out.proposal_id)
    p = t.proposal
    assert p.source is ProposalSource.MANUAL
    assert (p.order.intent, p.order.qty, p.order.currency, p.market) == ("exit", 100, "GBP", "LSE")
    assert t.risk_verdicts[-1].decision is Decision.PASS
