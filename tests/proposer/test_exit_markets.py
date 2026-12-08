"""A proposer exit takes its holding's market (decision 8, migration 0012).

The review candidate is written with the holding's market (``held_candidate``, from the
snapshot), so the candidate, the analysis and the exit proposal all carry it. The store
fills the proposal's market from the latest snapshot's holding; the proposer passes none.
"""

from datetime import timedelta
from decimal import Decimal

from finaethrex.analyst import held_candidate
from finaethrex.risk import Position
from tests.proposer.helpers import NOW, _outcome, account

AAPL = Position("AAPL.US", 10, Decimal("190.00"), "USD")


def test_a_proposer_exit_carries_the_holdings_market_through_the_chain(scenario):
    store = scenario.store
    snap = store.add_snapshot(
        taken_at=NOW - timedelta(hours=1),
        currency="GBP",
        cash=Decimal("100000"),
        equity=Decimal("100000"),
        positions=(AAPL,),
        markets={"AAPL.US": "US"},
    )
    candidate = held_candidate(
        store, scenario.run.id, "AAPL.US", "USD", NOW, market=snap.markets["AAPL.US"]
    )
    _outcome(store, candidate.id, "review", "agreed", "sell", "0.8")
    scenario.account = account(positions=(AAPL,))
    summary = scenario.propose()
    (proposal,) = store.get_proposals(scenario.run.id)
    t = store.trace(proposal.id)
    assert (proposal.order.intent, proposal.order.currency) == ("exit", "USD")
    assert (t.candidate.market, proposal.market) == ("US", "US")
    assert t.analysis.candidate_id == candidate.id
    assert [p.symbol for p in summary.proposals] == ["AAPL.US"]


def test_an_exit_of_a_holding_with_no_market_is_skipped_not_the_whole_step(scenario):
    """The review is in LSE but the holding has no recorded market: the store would
    refuse the exit and roll back every proposal. The proposer skips that one exit with
    its reason and writes the rest; the holding can still be exited by hand (NULL)."""
    from finaethrex.proposer import SkipReason
    from finaethrex.risk import Order
    from tests.proposer.helpers import position

    store = scenario.store
    xyz, zzz = position("XYZ", 100), position("ZZZ", 50)
    store.add_snapshot(
        taken_at=NOW - timedelta(hours=1),
        currency="GBP",
        cash=Decimal("100000"),
        equity=Decimal("100000"),
        positions=(xyz, zzz),
        markets={"XYZ": None, "ZZZ": "LSE"},
    )
    scenario.account = account(positions=(xyz, zzz))
    scenario.review("XYZ")
    scenario.review("ZZZ")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["ZZZ"]
    (skip,) = [s for s in summary.skipped if s.symbol == "XYZ"]
    assert skip.reason is SkipReason.HOLDING_MARKET_MISMATCH
    assert "no recorded market" in skip.detail and "manual exit" in skip.detail
    result = store.get_proposer_run(scenario.run.id).result
    assert [s["reason"] for s in result["skipped"]] == ["holding_market_mismatch"]

    manual = store.add_exit_proposal(
        Order("XYZ", "sell", "exit", 100, "equity", "GBP"), NOW, source="manual", reason="Out."
    )
    assert manual.market is None
