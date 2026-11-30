"""Migration 0006: pipeline runs, run failures, and approval only after a run succeeded.

A proposal from an analysis can be approved only once its run has succeeded. Rule and
manual exits stay approvable whatever the state of any run, so a position can always be
exited by hand, even when the AI's "sell" is stuck in a failed run.
"""

from datetime import date

import pytest

from finaethrex.risk import Decision, evaluate
from finaethrex.store import RunStatus, Store, StoreError
from tests.risk.helpers import exit_order
from tests.store.helpers import INVESTED, LIMITS, at, build_proposal, gate

AS_OF = date(2026, 11, 20)


def pipeline_run(store: Store, started: float, *, rerun: bool = False, analyst: str = "stub"):
    run = store.start_run(at(started))
    store.add_pipeline_run(
        run.id,
        as_of=AS_OF,
        analyst=analyst,
        data_dir="sample_data",
        rerun=rerun,
        created_at=at(started),
    )
    return run


def shown_pass(store: Store, chain):
    return store.add_risk_verdict(chain.proposal.id, gate(chain.proposal.order, at(190)))


def exit_verdict(store: Store, source: str, run_id: int | None):
    order = exit_order("AAPL", 100)
    proposal = store.add_exit_proposal(
        order, at(200), source=source, reason="cut the position", run_id=run_id
    )
    (verdict,) = evaluate([order], INVESTED, LIMITS, now=at(210))
    assert verdict.decision is Decision.PASS, verdict.reasons
    return store.add_risk_verdict(proposal.id, verdict)


# the approval guard ----------------------------------------------------------------


def test_analysis_proposal_in_a_failed_run_cannot_be_approved(store):
    chain = build_proposal(store)
    verdict = shown_pass(store, chain)
    store.fail_run(chain.run.id, step="snapshot", error="boom", at=at(195))
    with pytest.raises(StoreError, match="needs its run to have succeeded"):
        store.add_approval(verdict.id, "approve", at(200))
    # Rejecting is always allowed: it clears the proposal from the queue.
    assert store.add_approval(verdict.id, "reject", at(200)).decision == "reject"


def test_analysis_proposal_in_a_running_run_cannot_be_approved(store):
    chain = build_proposal(store)
    verdict = shown_pass(store, chain)
    with pytest.raises(StoreError, match="needs its run to have succeeded"):
        store.add_approval(verdict.id, "approve", at(200))


def test_analysis_proposal_in_a_succeeded_run_can_be_approved(store):
    chain = build_proposal(store)
    verdict = shown_pass(store, chain)
    store.finish_run(chain.run.id, "succeeded", at(195))
    assert store.add_approval(verdict.id, "approve", at(200)).decision == "approve"


@pytest.mark.parametrize("source", ["manual", "rule"])
@pytest.mark.parametrize("run_state", ["failed", "running", "succeeded", "no run"])
def test_rule_and_manual_exits_are_approvable_whatever_the_run(store, source, run_state):
    run_id = None
    if run_state != "no run":
        run_id = store.start_run(at(0)).id
    verdict = exit_verdict(store, source, run_id)
    if run_state == "failed":
        store.fail_run(run_id, step="analyst", error="boom", at=at(220))
    elif run_state == "succeeded":
        store.finish_run(run_id, "succeeded", at(220))
    assert store.add_approval(verdict.id, "approve", at(230)).decision == "approve"


@pytest.mark.parametrize("source", ["manual", "rule"])
def test_exits_stay_approvable_while_another_run_failed_or_is_open(store, source):
    failed = build_proposal(store)
    shown_pass(store, failed)
    store.fail_run(failed.run.id, step="proposer", error="boom", at=at(195))
    store.start_run(at(196))  # another run still open
    verdict = exit_verdict(store, source, None)
    assert store.add_approval(verdict.id, "approve", at(230)).decision == "approve"


# run failures ------------------------------------------------------------------------


def test_fail_run_records_the_step_and_error(store):
    run = store.start_run(at(0))
    finished = store.fail_run(run.id, step="screen", error="ScreenerInputError: empty", at=at(5))
    assert finished.status is RunStatus.FAILED
    assert finished.finished_at == at(5)
    failure = store.get_run_failure(run.id)
    assert (failure.step, failure.error, failure.created_at) == (
        "screen",
        "ScreenerInputError: empty",
        at(5),
    )


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_fail_run_refuses_a_finished_run_and_changes_nothing(store, conn, status):
    run = store.start_run(at(0))
    store.finish_run(run.id, status, at(5))
    before = conn.execute("SELECT * FROM runs").fetchall()
    with pytest.raises(StoreError, match="is not open"):
        store.fail_run(run.id, step="abandoned", error="x", at=at(9))
    assert conn.execute("SELECT * FROM runs").fetchall() == before
    assert store.get_run_failure(run.id) is None
    assert not conn.in_transaction


def test_database_refuses_a_failure_row_on_a_finished_run(store, conn):
    run = store.start_run(at(0))
    store.finish_run(run.id, "succeeded", at(5))
    with pytest.raises(Exception, match="run_failures: the run has finished"):
        conn.execute(
            "INSERT INTO run_failures (run_id, step, error, created_at) VALUES (?, ?, ?, ?)",
            (run.id, "x", "y", "2026-11-23T09:00:09.000000+00:00"),
        )


def test_run_with_a_failure_cannot_succeed(store, conn):
    run = store.start_run(at(0))
    conn.execute(
        "INSERT INTO run_failures (run_id, step, error, created_at) VALUES (?, ?, ?, ?)",
        (run.id, "x", "y", "2026-11-23T09:00:01.000000+00:00"),
    )
    with pytest.raises(StoreError, match="cannot succeed"):
        store.finish_run(run.id, "succeeded", at(5))


def test_unknown_run(store):
    with pytest.raises(StoreError, match="no row in runs"):
        store.fail_run(99, step="x", error="y", at=at(0))


def test_open_runs(store):
    a = store.start_run(at(0))
    b = store.start_run(at(1))
    store.finish_run(a.id, "failed", at(2))
    assert [r.id for r in store.open_runs()] == [b.id]


# pipeline runs -----------------------------------------------------------------------


def test_pipeline_run_round_trips(store):
    run = pipeline_run(store, 0, rerun=True, analyst="live")
    record = store.get_pipeline_run(run.id)
    assert (record.as_of, record.analyst, record.data_dir, record.rerun, record.stub) == (
        AS_OF,
        "live",
        "sample_data",
        True,
        False,
    )
    assert store.get_pipeline_run(run.id + 1) is None


def test_pipeline_run_analyst_must_be_live_or_stub(store):
    run = store.start_run(at(0))
    with pytest.raises(StoreError, match="'live' or 'stub'"):
        store.add_pipeline_run(
            run.id, as_of=AS_OF, analyst="fake", data_dir="d", rerun=False, created_at=at(0)
        )


def test_pipeline_run_needs_an_open_run(store):
    run = store.start_run(at(0))
    store.finish_run(run.id, "failed", at(1))
    with pytest.raises(StoreError, match="the run has finished"):
        store.add_pipeline_run(
            run.id, as_of=AS_OF, analyst="stub", data_dir="d", rerun=False, created_at=at(2)
        )


def test_second_success_for_the_same_as_of_needs_rerun(store):
    first = pipeline_run(store, 0)
    store.finish_run(first.id, "succeeded", at(5))
    second = pipeline_run(store, 10)
    with pytest.raises(StoreError, match="already succeeded"):
        store.finish_run(second.id, "succeeded", at(15))
    third = pipeline_run(store, 20, rerun=True)
    store.finish_run(third.id, "succeeded", at(25))
    assert [r.id for r in store.succeeded_runs_for(AS_OF)] == [first.id, third.id]
    assert store.succeeded_runs_for(date(2026, 11, 13)) == ()


def started_for(store: Store, started: float, as_of: date):
    run = store.start_run(at(started))
    store.add_pipeline_run(
        run.id, as_of=as_of, analyst="stub", data_dir="d", rerun=False, created_at=at(started)
    )
    return run


def test_database_refuses_a_pipeline_run_backdated_before_a_succeeded_one(store):
    """The pipeline refuses this first (check_can_start); the database is the backstop
    that keeps "most recent run by id" (proposal expiry, 0007) also the latest as_of."""
    done = started_for(store, 0, AS_OF)
    store.finish_run(done.id, "succeeded", at(5))
    backdated = store.start_run(at(10))
    with pytest.raises(StoreError, match="earlier than the as_of of a run that succeeded"):
        store.add_pipeline_run(
            backdated.id,
            as_of=date(2026, 11, 12),
            analyst="stub",
            data_dir="d",
            rerun=True,
            created_at=at(10),
        )
    assert store.get_pipeline_run(backdated.id) is None


def test_the_same_or_a_later_as_of_is_allowed_and_failed_runs_do_not_count(store):
    done = started_for(store, 0, AS_OF)  # 20 Nov, succeeded
    store.finish_run(done.id, "succeeded", at(5))
    failed = started_for(store, 10, date(2026, 11, 27))  # later, but failed
    store.fail_run(failed.id, step="universe", error="boom", at=at(12))
    # earlier than the failed run, later than the success: allowed
    between = started_for(store, 20, date(2026, 11, 24))
    store.fail_run(between.id, step="universe", error="boom", at=at(22))
    assert started_for(store, 30, AS_OF).id  # the same as_of as the success (a rerun)
