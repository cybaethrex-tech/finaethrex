"""Nothing is written to a run after it has finished (migration 0003).

Every row tied to a run must be written while the run is still running: candidates,
the screen result, analyses, proposals from an analysis, and account snapshots taken
for a run. Rule and manual exits are the exception on purpose: their run is optional
so that an exit is never blocked, and that stays true after the run has finished.
"""

from datetime import date
from decimal import Decimal

import pytest

from finaethrex.store import Store, StoreError
from tests.risk.helpers import exit_order
from tests.store.helpers import CHAIN, T0, at, build_proposal, fixture_order

HASH = "ab" * 32


def finished(store: Store, status: str = "succeeded"):
    run = store.start_run(T0)
    store.finish_run(run.id, status, at(1000))
    return run


def add_analysis(store: Store, candidate_id: int):
    a = CHAIN["analysis"]
    return store.add_analysis(
        candidate_id,
        model=a["model"],
        prompt=a["prompt"],
        response=a["response"],
        verdict=a["verdict"],
        confidence=Decimal(a["confidence"]),
        thesis=a["thesis"],
        invalidation=a["invalidation"],
        created_at=at(1200),
    )


def add_screen_run(store: Store, run_id: int):
    return store.add_screen_run(
        run_id, as_of=date(2026, 11, 20), config_hash=HASH, result={}, created_at=at(1100)
    )


def add_snapshot(store: Store, run_id: int | None):
    return store.add_snapshot(
        taken_at=at(1100),
        currency="GBP",
        cash=Decimal("100"),
        equity=Decimal("100"),
        positions=(),
        markets={},
        run_id=run_id,
    )


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_no_candidate_after_the_run_finished(store, status):
    run = finished(store, status)
    with pytest.raises(StoreError, match="candidates: the run has finished"):
        store.add_candidate(run.id, "XYZ", "GBP", {}, at(1100), market="LSE")


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_no_screen_result_after_the_run_finished(store, status):
    run = finished(store, status)
    with pytest.raises(StoreError, match="screen_runs: the run has finished"):
        add_screen_run(store, run.id)


def test_no_analysis_after_the_run_finished(store):
    run = store.start_run(T0)
    candidate = store.add_candidate(run.id, "XYZ", "GBP", {}, at(60), market="LSE")
    store.finish_run(run.id, "succeeded", at(1000))
    with pytest.raises(StoreError, match="analyses: the run has finished"):
        add_analysis(store, candidate.id)


def test_no_proposal_from_an_analysis_after_the_run_finished(store):
    chain = build_proposal(store)
    store.finish_run(chain.run.id, "succeeded", at(1000))
    with pytest.raises(StoreError, match="proposals: the run has finished"):
        store.add_proposal(chain.analysis.id, fixture_order(), at(1100))


def test_no_snapshot_for_a_finished_run(store):
    run = finished(store)
    with pytest.raises(StoreError, match="account_snapshots: the run has finished"):
        add_snapshot(store, run.id)


def test_a_snapshot_outside_any_run_is_still_allowed(store):
    finished(store)
    assert add_snapshot(store, None).run_id is None


@pytest.mark.parametrize("source", ["rule", "manual"])
def test_rule_and_manual_exits_are_never_blocked_by_a_finished_run(store, source):
    run = finished(store)
    proposal = store.add_exit_proposal(
        exit_order("AAPL", 10), at(1100), source=source, reason="stop hit", run_id=run.id
    )
    assert proposal.run_id == run.id


def test_every_per_run_write_works_while_the_run_is_running(store):
    chain = build_proposal(store)
    add_screen_run(store, chain.run.id)
    add_snapshot(store, chain.run.id)
    add_analysis(store, chain.candidate.id)


def test_an_unknown_run_is_still_a_foreign_key_error(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.add_candidate(99, "XYZ", "GBP", {}, at(0), market="LSE")
