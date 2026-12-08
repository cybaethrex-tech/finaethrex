"""What the database enforces for the proposer (migration 0005)."""

from datetime import date
from decimal import Decimal

import pytest

from finaethrex.store import StoreError
from tests.risk.helpers import exit_order
from tests.store.helpers import T0, at, build_proposal, fixture_order

HASH = "ef" * 32
DETAILS = {
    "reference_price": Decimal("99.50"),
    "reference_date": date(2026, 11, 20),
    "atr": Decimal("10.25"),
    "proposer_config_hash": HASH,
}


@pytest.fixture
def run(store):
    return store.start_run(T0)


def outcome(store, run, symbol="XYZ", verdict="buy", origin="screener"):
    c = store.add_candidate(run.id, symbol, "GBP", {}, at(1), origin=origin, market="LSE")
    mode = "new" if verdict in ("buy", "avoid") else "review"
    return store.add_analysis(
        c.id,
        model="m",
        prompt="{}",
        response="{}",
        verdict=verdict,
        confidence=Decimal("0.8"),
        thesis="t",
        invalidation="i",
        created_at=at(2),
        mode=mode,
        kind="outcome",
        prompt_hash="cd" * 32,
        outcome="agreed",
        key_risks=["r"],
        evidence_ids=["n1"],
    )


def test_an_entry_with_proposer_details_round_trips(store, run):
    a = outcome(store, run)
    p = store.add_proposal(a.id, fixture_order(symbol="XYZ"), at(10), **DETAILS)
    assert store.get_proposals(run.id) == (p,)
    assert (p.reference_price, p.reference_date, p.atr) == (
        Decimal("99.50"),
        date(2026, 11, 20),
        Decimal("10.25"),
    )
    assert p.proposer_config_hash == HASH


def test_an_entry_from_an_outcome_must_be_priced_by_the_proposer(store, run):
    a = outcome(store, run)
    with pytest.raises(StoreError, match="must be priced by the proposer"):
        store.add_proposal(a.id, fixture_order(symbol="XYZ"), at(10))


@pytest.mark.parametrize("missing", ["reference_price", "reference_date", "atr"])
def test_an_entry_needs_every_detail(store, run, missing):
    a = outcome(store, run)
    details = {k: v for k, v in DETAILS.items() if k != missing}
    with pytest.raises(StoreError, match="details do not fit"):
        store.add_proposal(a.id, fixture_order(symbol="XYZ"), at(10), **details)


def test_details_without_the_config_hash_are_refused(store, run):
    a = outcome(store, run)
    details = {k: v for k, v in DETAILS.items() if k != "proposer_config_hash"}
    with pytest.raises(StoreError, match="details do not fit|must be priced"):
        store.add_proposal(a.id, fixture_order(symbol="XYZ"), at(10), **details)


def test_an_exit_carries_only_the_config_hash(store, run):
    a = outcome(store, run, verdict="sell", origin="held")
    order = exit_order("XYZ", 10)
    p = store.add_proposal(a.id, order, at(10), proposer_config_hash=HASH)
    assert p.proposer_config_hash == HASH and p.atr is None
    with pytest.raises(StoreError, match="details do not fit"):
        store.add_proposal(a.id, order, at(11), **DETAILS)


def test_rule_and_manual_exits_carry_no_proposer_details(store, run):
    p = store.add_exit_proposal(
        exit_order("XYZ", 10), at(10), source="manual", reason="closing", run_id=run.id
    )
    assert p.proposer_config_hash is None and p.reference_price is None


def test_legacy_analysis_proposals_are_unaffected(store):
    chain = build_proposal(store)  # an analysis written before migration 0004
    assert chain.proposal.proposer_config_hash is None


def test_entry_symbols_proposed_in_a_window(store, run):
    a = outcome(store, run, "AAA")
    store.add_proposal(a.id, fixture_order(symbol="AAA"), at(10), **DETAILS)
    assert store.entry_symbols_proposed(at(0), at(11)) == {"AAA"}
    assert store.entry_symbols_proposed(at(10), at(11)) == {"AAA"}  # start inclusive
    assert store.entry_symbols_proposed(at(0), at(10)) == frozenset()  # end exclusive


# proposer_runs --------------------------------------------------------------------------


def record(store, run_id, **changes):
    values = {
        "as_of": date(2026, 11, 27),
        "config_hash": HASH,
        "config": {"fields": {}},
        "result": {"proposals": [], "skipped": []},
        "created_at": at(20),
    }
    values.update(changes)
    return store.add_proposer_run(run_id, **values)


def test_a_proposer_run_round_trips(store, run):
    r = record(store, run.id, result={"equity": Decimal("100000.00")})
    assert store.get_proposer_run(run.id) == r
    assert r.result == {"equity": Decimal("100000.00")}


def test_one_proposer_run_per_run_and_append_only(store, run):
    record(store, run.id)
    with pytest.raises(StoreError, match="UNIQUE"):
        record(store, run.id)
    with pytest.raises(Exception, match="append-only"):
        store.conn.execute("UPDATE proposer_runs SET config_hash = config_hash")
    with pytest.raises(Exception, match="append-only"):
        store.conn.execute("DELETE FROM proposer_runs")


def test_no_proposer_run_after_the_run_finished(store, run):
    store.finish_run(run.id, "failed", at(100))
    with pytest.raises(StoreError, match="proposer_runs: the run has finished"):
        record(store, run.id)


def test_a_result_must_be_an_object(store, run):
    with pytest.raises(StoreError, match="CHECK"):
        record(store, run.id, result=[1, 2])
