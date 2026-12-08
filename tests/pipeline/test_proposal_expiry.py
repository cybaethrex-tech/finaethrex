"""Lives under tests/pipeline/ because it runs the pipeline on sample_data/ (CLAUDE.md).

A proposal from an analysis can be approved only while its run is the most recent
run that succeeded. Once a newer run succeeds (a later as_of, or a --rerun of the same
one) the older run's proposals have expired: still shown, still rejectable, never
approvable. Manual and rule exits do not depend on any run and are exempt. Enforced in
the approve flow and by the database."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.analyst.stub import STUB_FILE, StubClient
from finaethrex.api import FixedClock, create_app, decisions, queries
from finaethrex.api.decisions import Result
from finaethrex.risk import Decision, Position
from finaethrex.store import ApprovalDecision, StoreError
from finaethrex.trading_mode import TradingMode
from tests.api.helpers import BASE, TOKEN, login, post
from tests.markets.helpers import markets_for
from tests.pipeline.helpers import (
    AS_OF,
    CASH,
    CONFIGS,
    SAMPLE,
    T0,
    ZONE,
    Ticker,
    new_store,
    run,
)

QVRN = Position("QVRN", 100, Decimal("12.00"), "GBP")


def store_holding(*positions):
    store = new_store()
    if positions:
        store.add_snapshot(
            taken_at=T0 - timedelta(hours=1),
            currency="GBP",
            cash=CASH,
            equity=CASH + sum((p.last_price * p.qty for p in positions), Decimal(0)),
            positions=positions,
            markets=markets_for(positions),
        )
    return store


def later(store) -> Ticker:
    """A clock that starts after every run so far finished."""
    finished = [store.get_run(r).finished_at for r in run_ids(store)]
    return Ticker(max(f for f in finished if f is not None))


def run_ids(store) -> list[int]:
    return [r[0] for r in store.conn.execute("SELECT id FROM runs ORDER BY id")]


def clock_after(store) -> FixedClock:
    return FixedClock(later(store).now + timedelta(minutes=5))


def passing_entry(store, run_id: int) -> int:
    for p in store.get_proposals(run_id):
        if p.order.intent == "entry" and store.trace(p.id).risk_verdicts[-1].decision is (
            Decision.PASS
        ):
            return p.id
    raise AssertionError(f"run {run_id} has no passing entry")


def approve(store, pid: int):
    return decisions.approve(
        store,
        pid,
        None,
        account_provider=SnapshotAccountProvider(store, ZONE),
        limits=CONFIGS.limits,
        clock=clock_after(store),
    )


@pytest.fixture
def two_runs():
    """Run 1 for Thursday, then run 2 for Friday: both succeeded."""
    store = store_holding()
    run(store, as_of=AS_OF - timedelta(days=1))
    run(store, clock=later(store))
    yield store
    store.conn.close()


def test_an_older_runs_entry_is_refused_once_a_newer_run_has_succeeded(two_runs):
    old = passing_entry(two_runs, 1)
    outcome = approve(two_runs, old)
    assert outcome.result is Result.EXPIRED
    assert two_runs.trace(old).approval is None
    view = queries.proposal_view(two_runs, old)
    assert view.expired and not view.can_approve and view.can_reject


def test_the_newest_runs_entry_is_approvable(two_runs):
    new = passing_entry(two_runs, 2)
    assert queries.proposal_view(two_runs, new).can_approve
    assert approve(two_runs, new).result is Result.APPROVED


def test_an_expired_proposal_can_still_be_rejected(two_runs):
    old = passing_entry(two_runs, 1)
    outcome = decisions.reject(two_runs, old, "Superseded.", clock=clock_after(two_runs))
    assert outcome.result is Result.REJECTED
    assert two_runs.trace(old).approval.decision is ApprovalDecision.REJECT


def test_the_database_refuses_to_approve_an_expired_proposal(two_runs):
    old = passing_entry(two_runs, 1)
    verdict = two_runs.trace(old).risk_verdicts[-1]
    with pytest.raises(StoreError, match="most recent run that succeeded"):
        two_runs.add_approval(verdict.id, ApprovalDecision.APPROVE, clock_after(two_runs).now())
    assert two_runs.trace(old).approval is None


def test_a_run_still_open_does_not_expire_the_last_successful_one(two_runs):
    """Only a run that succeeded supersedes: an open or failed run takes nothing away."""
    two_runs.start_run(later(two_runs).now)
    assert approve(two_runs, passing_entry(two_runs, 2)).result is Result.APPROVED


def test_after_a_rerun_only_the_reruns_proposals_are_approvable():
    store = store_holding()
    run(store)
    run(store, rerun=True, clock=later(store))
    assert store.get_pipeline_run(2).rerun
    first, second = passing_entry(store, 1), passing_entry(store, 2)
    assert queries.proposal_view(store, first).expired
    assert approve(store, first).result is Result.EXPIRED
    assert approve(store, second).result is Result.APPROVED


# exits ---------------------------------------------------------------------------------


@pytest.fixture
def held():
    """QVRN is held; run 1 and run 2 both succeed."""
    store = store_holding(QVRN)
    run(store, as_of=AS_OF - timedelta(days=1), starting_cash=None)
    run(store, clock=later(store), starting_cash=None)
    yield store
    store.conn.close()


def manual_exit(store, symbol="QVRN"):
    return decisions.propose_manual_exit(
        store,
        symbol,
        "Leaving.",
        account_provider=SnapshotAccountProvider(store, ZONE),
        limits=CONFIGS.limits,
        clock=clock_after(store),
    )


def test_a_manual_exit_is_unaffected_by_newer_runs(held):
    proposed = manual_exit(held)
    assert proposed.result is Result.EXIT_PROPOSED, proposed
    run(held, rerun=True, clock=later(held), starting_cash=None)  # a newer run succeeds
    assert approve(held, proposed.proposal_id).result is Result.APPROVED


def test_an_expired_ai_exit_does_not_stand_in_the_way_of_a_manual_exit(tmp_path):
    """Run 1's analyst says sell QVRN, so run 1 proposes an AI exit. Once run 2 has
    succeeded that exit has expired: it must not count as an exit already waiting."""
    verdicts = json.loads((SAMPLE / STUB_FILE).read_text())
    verdicts["QVRN"]["review"]["verdict"] = "sell"
    selling = tmp_path / "stub_verdicts.json"
    selling.write_text(json.dumps(verdicts))

    store = store_holding(QVRN)
    run(
        store,
        as_of=AS_OF - timedelta(days=1),
        starting_cash=None,
        llm=StubClient.from_file(selling),
    )
    (ai_exit,) = [p.id for p in store.get_proposals(1) if p.order.intent == "exit"]
    assert queries.pending_exit(store, "QVRN") == ai_exit  # live while run 1 is the latest

    run(store, clock=later(store), starting_cash=None)  # run 2: the stub says hold
    assert queries.proposal_view(store, ai_exit).expired
    assert queries.pending_exit(store, "QVRN") is None
    assert manual_exit(store).result is Result.EXIT_PROPOSED


# the page ------------------------------------------------------------------------------


def test_the_card_says_the_proposal_expired_and_offers_no_approve_button(two_runs):
    app = create_app(
        two_runs,
        limits=CONFIGS.limits,
        mode=TradingMode(file_live=False, env_live=False),
        account=SnapshotAccountProvider(two_runs, ZONE),
        clock=clock_after(two_runs),
        token=TOKEN,
    )
    with TestClient(app, base_url=BASE, headers={"Origin": BASE}, follow_redirects=False) as c:
        assert login(c).status_code == 303
        old = passing_entry(two_runs, 1)
        card = c.get(f"/proposals/{old}").text
        assert "This proposal has expired" in card
        assert "Run #2 has succeeded since" in card
        assert f'formaction="/proposals/{old}/approve"' not in card
        assert f'formaction="/proposals/{old}/reject"' in card
        refused = post(c, f"/proposals/{old}/approve")
        assert "expired" in refused.text and two_runs.trace(old).approval is None
