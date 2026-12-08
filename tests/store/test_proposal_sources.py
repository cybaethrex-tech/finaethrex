"""Proposals from an analysis, a rule or the user. Only exits may skip the analysis."""

import sqlite3
from decimal import Decimal

import pytest

from finaethrex.risk import Decision, evaluate
from finaethrex.store import ProposalSource, StoreError, trace
from tests.risk.helpers import exit_order
from tests.store.helpers import INVESTED, LIMITS, T0, at, build_proposal, fixture_order


def proposal_row(**changes):
    values = {
        "run_id": None,
        "analysis_id": None,
        "source": "manual",
        "reason": "user closing before earnings",
        "symbol": "AAPL",
        "side": "sell",
        "intent": "exit",
        "qty": 100,
        "instrument": "equity",
        "currency": "GBP",
        "order_hash": "0" * 64,
        "created_at": "2026-11-25T15:00:00.000000+00:00",
    }
    values.update(changes)
    return values


def insert_raw(conn, values):
    conn.execute(
        f"INSERT INTO proposals ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )


def test_manual_exit_outside_a_run(store, conn):
    proposal = store.add_exit_proposal(
        exit_order("AAPL", 100), at(0), source="manual", reason="closing before earnings"
    )
    assert proposal.source is ProposalSource.MANUAL
    assert (proposal.run_id, proposal.analysis_id) == (None, None)
    assert proposal.reason == "closing before earnings"
    assert proposal.order == exit_order("AAPL", 100)

    t = trace(conn, proposal.id)
    assert (t.candidate, t.analysis) == (None, None)
    assert t.proposal == proposal


def test_rule_exit_inside_a_run(store):
    run = store.start_run(T0)
    proposal = store.add_exit_proposal(
        exit_order("MSFT", 50), at(5), source="rule", reason="stop hit", run_id=run.id
    )
    assert proposal.source is ProposalSource.RULE
    assert proposal.run_id == run.id


def test_manual_exit_full_chain_through_the_gate(store, conn):
    """A manual exit goes through the same gate, approval, send verdict and fills."""
    order = exit_order("AAPL", 100)
    proposal = store.add_exit_proposal(order, at(0), source="manual", reason="take profit")

    def gate(now):
        (verdict,) = evaluate([order], INVESTED, LIMITS, now=now)
        assert verdict.decision is Decision.PASS, verdict.reasons
        return verdict

    shown = store.add_risk_verdict(proposal.id, gate(at(1)))
    approval = store.add_approval(shown.id, "approve", at(30))
    fresh = store.add_risk_verdict(proposal.id, gate(at(31)))
    sent = store.add_order(
        approval.id,
        fresh.id,
        client_order_id="manual-1",
        broker="paper",
        mode="paper",
        payload={"symbol": "AAPL", "side": "sell", "qty": 100},
        sent_at=at(32),
    )
    store.add_fill(
        sent.id,
        broker_fill_id="F1",
        qty=100,
        price=Decimal("201.50"),
        fee=Decimal("1.00"),
        currency="GBP",
        side="sell",
        leg="exit",
        filled_at=at(33),
    )
    t = trace(conn, proposal.id)
    assert (t.candidate, t.analysis) == (None, None)
    assert [v.id for v in t.risk_verdicts] == [shown.id, fresh.id]
    assert t.approval == approval
    assert t.order == sent
    assert [(f.side, f.leg, f.qty) for f in t.fills] == [("sell", "exit", 100)]


def test_analysis_proposal_records_source_and_optional_reason(store):
    chain = build_proposal(store)
    assert chain.proposal.source is ProposalSource.ANALYSIS
    assert chain.proposal.reason is None
    assert chain.proposal.analysis_id == chain.analysis.id
    with_reason = store.add_proposal(
        chain.analysis.id, fixture_order(qty=40), at(200), reason="resized after news"
    )
    assert with_reason.reason == "resized after news"


def test_analysis_may_propose_an_exit(store):
    chain = build_proposal(store)
    proposal = store.add_proposal(
        chain.analysis.id, exit_order("XYZ", 10), at(200), reason="thesis invalidated"
    )
    assert proposal.order.intent == "exit"


# Store refusals -------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["rule", "manual"])
def test_rule_or_manual_entry_is_refused(store, source):
    with pytest.raises(StoreError, match="must be an exit; entries must come from an analysis"):
        store.add_exit_proposal(fixture_order(), at(0), source=source, reason="why not")


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_rule_or_manual_exit_needs_a_reason(store, reason):
    with pytest.raises(StoreError, match="needs a reason"):
        store.add_exit_proposal(exit_order("AAPL", 1), at(0), source="rule", reason=reason)


def test_add_exit_proposal_refuses_source_analysis(store):
    with pytest.raises(StoreError, match="must go through add_proposal"):
        store.add_exit_proposal(exit_order("AAPL", 1), at(0), source="analysis", reason="x")


def test_unknown_source_is_refused(store):
    with pytest.raises(StoreError, match="source must be one of"):
        store.add_exit_proposal(exit_order("AAPL", 1), at(0), source="hunch", reason="x")


def test_exit_in_an_unknown_run_is_refused(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.add_exit_proposal(
            exit_order("AAPL", 1), at(0), source="rule", reason="stop", run_id=99
        )


# Database CHECKs, written around the Store ---------------------------------------------


def test_raw_manual_exit_is_accepted(conn):
    insert_raw(conn, proposal_row())
    assert conn.execute("SELECT count(*) FROM proposals").fetchone() == (1,)


@pytest.mark.parametrize(
    "changes",
    [
        {"intent": "entry", "side": "buy"},  # entries must come from an analysis
        {"intent": "entry", "source": "rule"},
        {"reason": None},
        {"reason": ""},
        {"reason": "  "},
        {"reason": None, "source": "rule"},
        {"source": "hunch"},
        {"source": None},
    ],
)
def test_database_refuses_bad_non_analysis_proposals(conn, changes):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK|NOT NULL"):
        insert_raw(conn, proposal_row(**changes))


def test_database_refuses_an_analysis_proposal_without_an_analysis_id(conn):
    """The market trigger (0011) refuses it first: it has no candidate to take a market
    from. Without that trigger the CHECK still refuses it on its own."""
    row = proposal_row(source="analysis", market="LSE")
    with pytest.raises(sqlite3.IntegrityError, match="has its candidate's market"):
        insert_raw(conn, row)
    conn.execute("DROP TRIGGER proposals_analysis_market_is_the_candidates")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_raw(conn, row)


def test_database_refuses_analysis_id_on_a_manual_proposal(store, conn):
    chain = build_proposal(store)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_raw(
            conn,
            proposal_row(analysis_id=chain.analysis.id, run_id=chain.run.id, symbol="XYZ"),
        )


def test_database_refuses_analysis_proposal_without_run(store, conn):
    """Without run_id the composite foreign key would not be checked at all."""
    chain = build_proposal(store)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_raw(
            conn,
            proposal_row(
                source="analysis",
                analysis_id=chain.analysis.id,
                symbol="XYZ",
                intent="entry",
                market="LSE",  # its candidate's, so only the missing run is wrong
            ),
        )


def test_database_still_ties_analysis_proposals_to_their_analysis(store, conn):
    chain = build_proposal(store)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_raw(
            conn,
            proposal_row(
                source="analysis",
                analysis_id=chain.analysis.id,
                run_id=chain.run.id,
                symbol="OTHER",
                market="LSE",  # its candidate's, so only the symbol is wrong
            ),
        )


def test_database_refuses_unknown_run_on_a_manual_exit(conn):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_raw(conn, proposal_row(run_id=99))
