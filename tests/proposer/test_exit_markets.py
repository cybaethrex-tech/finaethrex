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
