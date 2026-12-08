"""The weekly run on the sample data with the stub analyst, checked through trace()."""

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.analyst import Mode
from finaethrex.analyst.stub import STUB_MODEL
from finaethrex.data import FileDataProvider
from finaethrex.pipeline import (
    STEPS,
    FailureNotRecorded,
    PipelineAccount,
    PipelineRefused,
    StepFailed,
    WeeklyRun,
    abandon,
    run_weekly,
)
from finaethrex.risk import Code, Decision, Position
from finaethrex.store import RunStatus, Store, StoreError
from tests.pipeline.helpers import (
    AS_OF,
    CASH,
    CONFIGS,
    EXPECTED_ENTRIES,
    SAMPLE,
    ZONE,
    Ticker,
    count,
    new_store,
    run,
    stub_client,
)


@pytest.fixture
def store():
    store = new_store()
    yield store
    store.conn.close()


# a full run ----------------------------------------------------------------------------


def test_full_weekly_run_on_the_sample_data(store):
    result = run(store)
    r = result.run
    assert r.status is RunStatus.SUCCEEDED

    # how it was started
    pipeline = store.get_pipeline_run(r.id)
    assert (pipeline.as_of, pipeline.analyst, pipeline.rerun) == (AS_OF, "stub", False)
    assert store.get_run_failure(r.id) is None

    # screen: every invented company, with the ones built to be excluded
    screen = store.get_screen_run(r.id)
    assert screen.as_of == AS_OF
    assert screen.result["universe_size"] == 30
    excluded = {e["symbol"]: e["code"] for e in screen.result["excluded"]}
    assert excluded == {
        "NEWQ": "insufficient_history",
        "VELK": "stale",
        "ZOMB": "illiquid",
    }

    # analyst: stub everywhere, and ORBX (no stub verdict) failed closed
    assert store.get_analyst_run(r.id).model == STUB_MODEL
    analyses = store.get_analyses(r.id)
    assert {a.model for a in analyses} == {STUB_MODEL}
    outcomes = {a.symbol: a for a in analyses if a.kind == "outcome"}
    assert len(outcomes) == 26
    assert outcomes["ORBX"].outcome == "failed"
    assert outcomes["ORBX"].verdict is None

    # snapshot for the run, before the proposer
    snap = store.latest_snapshot()
    assert (snap.run_id, snap.cash, snap.equity, snap.positions) == (r.id, CASH, CASH, ())

    # proposals, each traced back through the whole chain
    proposals = store.get_proposals(r.id)
    assert [p.order.symbol for p in proposals] == EXPECTED_ENTRIES

    # every candidate and proposal carries the market the data layer set: London only,
    # since the one US share, screened in dollars, is alone in a thin market
    candidates = store.get_candidates(r.id)
    selected = [s["symbol"] for s in screen.result["scored"] if s["selected"]]
    assert [c.symbol for c in candidates] == selected
    assert {c.market for c in candidates} == {"LSE"}
    assert {p.market for p in proposals} == {"LSE"}
    for p in proposals:
        t = store.trace(p.id)
        assert t.candidate.run_id == r.id
        assert t.candidate.origin == "screener"
        assert t.analysis.candidate_id == t.candidate.id
        assert (t.analysis.kind, t.analysis.outcome, t.analysis.verdict) == (
            "outcome",
            "agreed",
            "buy",
        )
        assert t.analysis.model == STUB_MODEL
        assert t.proposal.order.intent == "entry"
        assert t.proposal.reference_date == AS_OF
        # The fifth entry would take the day's open risk past the 3% daily loss budget.
        blocked = p.order.symbol == EXPECTED_ENTRIES[-1]
        assert [v.decision for v in t.risk_verdicts] == [
            Decision.BLOCK if blocked else Decision.PASS
        ]
        if blocked:
            assert [r.code for r in t.risk_verdicts[0].reasons] == [Code.DAILY_LOSS]
        assert (t.approval, t.order, t.fills) == (None, None, ())
        assert snap.taken_at < t.proposal.created_at  # snapshot first, then the proposer


def test_the_run_is_deterministic():
    a, b = new_store(), new_store()
    ra, rb = run(a), run(b)
    rows = "SELECT symbol, qty, entry_price, stop, target, order_hash FROM proposals ORDER BY id"
    assert a.conn.execute(rows).fetchall() == b.conn.execute(rows).fetchall()
    assert ra.screen.to_dict() == rb.screen.to_dict()


def test_held_positions_are_reviewed_and_marked_to_market(store):
    clock = Ticker()
    store.add_snapshot(
        taken_at=clock(),
        currency="GBP",
        cash=Decimal("90000"),
        equity=Decimal("91000"),
        positions=[Position("QVRN", 100, Decimal("10.00"), "GBP")],
        markets={"QVRN": "LSE"},
    )
    result = run(store, clock=clock, starting_cash=None)
    review = [s for s in result.subjects if s.mode is Mode.REVIEW]
    assert [s.pack.symbol for s in review] == ["QVRN"]
    outcome = next(
        a for a in store.get_analyses(result.run.id) if a.symbol == "QVRN" and a.kind == "outcome"
    )
    assert (outcome.mode, outcome.verdict) == ("review", "hold")
    snap = store.latest_snapshot()
    held_row = store.find_candidate(result.run.id, "QVRN")
    assert held_row.market == "LSE"  # from the data source's listing
    (position,) = snap.positions
    last_close = FileDataProvider(SAMPLE).bars(["QVRN"], AS_OF)["QVRN"][-1].close
    assert position.last_price == last_close
    assert snap.cash == Decimal("90000")
    assert snap.equity == Decimal("90000") + last_close * 100
    assert "QVRN" not in [p.order.symbol for p in store.get_proposals(result.run.id)]


# failures ------------------------------------------------------------------------------


def boom(self):
    raise RuntimeError("injected failure")


@pytest.mark.parametrize("step", STEPS)
def test_a_failing_step_fails_the_run_and_nothing_later_runs(store, monkeypatch, step):
    called = []
    for later in STEPS[STEPS.index(step) + 1 :]:
        original = getattr(WeeklyRun, later)

        def spy(self, _name=later, _original=original):
            called.append(_name)
            return _original(self)

        monkeypatch.setattr(WeeklyRun, later, spy)
    monkeypatch.setattr(WeeklyRun, step, boom)

    with pytest.raises(StepFailed) as info:
        run(store)
    assert called == []
    assert (info.value.step, info.value.error) == (step, "RuntimeError: injected failure")

    (r,) = (store.get_run(1),)
    assert r.status is RunStatus.FAILED
    failure = store.get_run_failure(r.id)
    assert (failure.step, failure.error) == (step, "RuntimeError: injected failure")
    assert store.open_runs() == ()
    if step != "finish":
        assert store.get_proposals(r.id) == ()
        assert count(store, "proposals") == 0


def test_a_failure_to_record_the_failure_keeps_both_errors(store, monkeypatch, caplog):
    """If fail_run itself raises (a lock timeout, say), the step's error is not lost."""

    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(WeeklyRun, "analyst", boom)
    monkeypatch.setattr(Store, "fail_run", locked)
    with pytest.raises(FailureNotRecorded) as info:
        run(store)
    e = info.value
    assert (e.run_id, e.step, e.error) == (1, "analyst", "RuntimeError: injected failure")
    assert e.record_error == "OperationalError: database is locked"
    message = str(e)
    assert "RuntimeError: injected failure" in message
    assert "database is locked" in message
    assert "abandon --run 1" in message
    assert "RuntimeError: injected failure" in caplog.text
    assert store.get_run(1).status is RunStatus.RUNNING  # still open: abandon closes it


def test_a_failure_to_finish_leaves_proposals_that_cannot_be_approved(store, monkeypatch):
    """Only the finish step comes after the proposer. If it fails, the proposals are
    already written, so the database refuses to approve any of them."""
    monkeypatch.setattr(WeeklyRun, "finish", boom)
    with pytest.raises(StepFailed):
        run(store)
    proposals = store.get_proposals(1)
    assert proposals  # written by the proposer before finish failed
    for p in proposals:
        verdict = store.trace(p.id).risk_verdicts[-1]
        with pytest.raises(StoreError, match="needs its run to have succeeded"):
            store.add_approval(verdict.id, "approve", Ticker(store.get_run(1).finished_at)())


def test_bad_data_fails_the_run_at_the_universe_step(store, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "manifest.json").write_text(
        '{"symbols": {"AAA": {"name": "A", "currency": "GBX", "market": "LSE"}}}'
    )
    (data / "stub_verdicts.json").write_text("{}")
    with pytest.raises(StepFailed) as info:
        run(store, data=data)
    assert info.value.step == "universe"
    assert "pence" in store.get_run_failure(1).error
    assert store.get_run(1).status is RunStatus.FAILED


def test_no_account_fails_the_run_at_the_packs_step(store):
    with pytest.raises(StepFailed) as info:
        run(store, starting_cash=None)
    assert info.value.step == "packs"
    assert "no starting cash" in info.value.error


def test_a_holding_in_another_currency_than_its_listing_is_skipped_not_failed(store):
    """QXDL.US is listed in USD. Held in GBP, it is left unpriced (counted as zero) and
    not reviewed, with a note and a currency issue for Home; the run succeeds (owner,
    2026-12-08: the rule of PR #13). No review row is written for it."""
    clock = Ticker()
    store.add_snapshot(
        taken_at=clock(),
        currency="GBP",
        cash=Decimal("90000"),
        equity=Decimal("91000"),
        positions=[Position("QXDL.US", 10, Decimal("10.00"), "GBP")],
        markets={"QXDL.US": None},  # never stamped: the data source's listing is used
    )
    result = run(store, clock=clock, starting_cash=None)
    assert result.run.status is RunStatus.SUCCEEDED
    reason = "QXDL.US is held in GBP but the data source prices it in USD"
    assert any(n.startswith(reason) for n in result.notes)
    assert store.holding_market_issues(result.run.id, kind="currency")["QXDL.US"].startswith(reason)
    snap = store.snapshot_for_run(result.run.id)
    (p,) = snap.positions
    assert (p.currency, p.stale, p.price_date) == ("GBP", True, None)
    assert snap.equity == Decimal("90000")  # counted as zero
    # Not reviewed: no held candidate row; and a US market cannot be stored for it in GBP.
    held_rows = [
        c
        for c in store.get_candidates(result.run.id)
        if c.symbol == "QXDL.US" and c.origin == "held"
    ]
    assert held_rows == []
    assert snap.markets == {"QXDL.US": None}
    assert "QXDL.US" not in store.holding_market_issues(result.run.id)  # currency only
    assert [a for a in store.get_analyses(result.run.id) if a.symbol == "QXDL.US"] == []


def test_after_a_failed_run_the_same_as_of_can_run_again(store, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(WeeklyRun, "analyst", boom)
        with pytest.raises(StepFailed):
            run(store)
    assert run(store).run.status is RunStatus.SUCCEEDED


# refusals ------------------------------------------------------------------------------


def test_refuses_while_another_run_is_open(store):
    store.start_run(Ticker()())
    before = count(store, "runs")
    with pytest.raises(PipelineRefused, match="run 1 is still open"):
        run(store)
    assert count(store, "runs") == before
    assert count(store, "pipeline_runs") == 0


def test_rerun_does_not_override_an_open_run(store):
    store.start_run(Ticker()())
    with pytest.raises(PipelineRefused, match="still open"):
        run(store, rerun=True)


def test_refuses_a_second_run_for_an_as_of_that_succeeded(store):
    run(store)
    before = (count(store, "runs"), count(store, "proposals"))
    with pytest.raises(PipelineRefused, match="already succeeded for as_of 2026-11-27"):
        run(store, clock=Ticker(store.get_run(1).finished_at))
    assert (count(store, "runs"), count(store, "proposals")) == before


def test_rerun_allows_a_second_run_for_the_same_as_of(store):
    run(store)
    second = run(store, rerun=True, clock=Ticker(store.get_run(1).finished_at))
    assert second.run.status is RunStatus.SUCCEEDED
    assert store.get_pipeline_run(second.run.id).rerun is True
    assert [r.id for r in store.succeeded_runs_for(AS_OF)] == [1, 2]


def test_a_later_as_of_needs_no_rerun(store):
    run(store, as_of=date(2026, 11, 26))
    later = run(store, clock=Ticker(store.get_run(1).finished_at))
    assert later.run.status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("rerun", [False, True])
def test_refuses_an_as_of_earlier_than_the_latest_success(store, rerun):
    """A backdated run would price proposals and the snapshot from old data."""
    run(store)
    before = (count(store, "runs"), count(store, "account_snapshots"), count(store, "proposals"))
    with pytest.raises(PipelineRefused, match="earlier than 2026-11-27, the as_of of run 1"):
        run(
            store, as_of=date(2026, 11, 26), rerun=rerun, clock=Ticker(store.get_run(1).finished_at)
        )
    after = (count(store, "runs"), count(store, "account_snapshots"), count(store, "proposals"))
    assert after == before


def test_a_failed_run_that_wrote_a_snapshot_blocks_an_earlier_as_of(store, monkeypatch):
    """The snapshot step ran, so the latest account is priced at that as_of."""
    with monkeypatch.context() as m:
        m.setattr(WeeklyRun, "proposer", boom)
        with pytest.raises(StepFailed):
            run(store)
    assert store.snapshot_for_run(1) is not None
    with pytest.raises(PipelineRefused, match="earlier than 2026-11-27, the as_of of run 1"):
        run(store, as_of=date(2026, 11, 26), clock=Ticker(store.get_run(1).finished_at))


@pytest.mark.parametrize("rerun", [False, True])
def test_refuses_an_as_of_after_today_before_anything_is_written(store, rerun):
    """A future as_of used to run up to the proposer, write a snapshot and fail there.
    That snapshot then set the floor for every later run, so no run could start until
    the future date arrived. It must be refused at start, with nothing written."""
    with pytest.raises(PipelineRefused, match="2026-12-04 is after today, 2026-11-28"):
        run(store, as_of=date(2026, 12, 4), rerun=rerun)  # T0 is Saturday 2026-11-28
    for table in ("runs", "pipeline_runs", "account_snapshots", "proposals", "analyses"):
        assert count(store, table) == 0, table
    assert run(store).run.status is RunStatus.SUCCEEDED  # nothing was left behind


def test_an_as_of_of_today_in_the_market_zone_is_allowed(store):
    """'Today' is the market day in the proposer's zone (London): 23:30 UTC on the
    27th is still the 27th there, so an as_of of the 27th is today, not the future."""
    late = Ticker(datetime(2026, 11, 27, 23, 30, tzinfo=UTC))
    assert run(store, as_of=AS_OF, clock=late).run.status is RunStatus.SUCCEEDED


def test_a_failed_later_run_does_not_block_an_earlier_as_of(store):
    """Only a run that succeeded sets the floor."""
    clock = Ticker()
    r = store.start_run(clock())
    store.add_pipeline_run(
        r.id, as_of=AS_OF, analyst="stub", data_dir="x", rerun=False, created_at=clock()
    )
    store.fail_run(r.id, step="universe", error="boom", at=clock())
    earlier = run(store, as_of=date(2026, 11, 26), clock=clock)
    assert earlier.run.status is RunStatus.SUCCEEDED


def test_analyst_kind_must_match_the_client(store):
    class FakeLive:
        def complete(self, request):  # pragma: no cover - never called
            raise AssertionError

    with pytest.raises(PipelineRefused, match="does not match the client"):
        run(store, analyst="stub", llm=FakeLive())
    with pytest.raises(PipelineRefused, match="does not match the client"):
        run(store, analyst="live", llm=stub_client())
    with pytest.raises(PipelineRefused, match="analyst must be one of"):
        run(store, analyst="fake")
    assert count(store, "runs") == 0


# abandon -------------------------------------------------------------------------------


def test_abandon_closes_an_open_run_as_failed(store):
    clock = Ticker()
    open_run = store.start_run(clock())
    closed = abandon(store, open_run.id, reason="crashed", clock=clock)
    assert closed.status is RunStatus.FAILED
    failure = store.get_run_failure(open_run.id)
    assert (failure.step, failure.error) == ("abandoned", "crashed")
    assert run(store, clock=clock).run.status is RunStatus.SUCCEEDED  # unblocked


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_abandon_refuses_a_run_that_is_not_open(store, status):
    clock = Ticker()
    r = store.start_run(clock())
    store.finish_run(r.id, status, clock())
    before = store.conn.execute("SELECT * FROM runs").fetchall()
    with pytest.raises(StoreError, match="is not open"):
        abandon(store, r.id, reason="x", clock=clock)
    assert store.conn.execute("SELECT * FROM runs").fetchall() == before
    assert store.get_run_failure(r.id) is None


def test_abandon_never_touches_a_succeeded_pipeline_run(store):
    result = run(store)
    before = store.conn.execute("SELECT * FROM runs").fetchall()
    with pytest.raises(StoreError, match="has succeeded"):
        abandon(store, result.run.id, reason="x", clock=Ticker(result.run.finished_at))
    assert store.conn.execute("SELECT * FROM runs").fetchall() == before


def test_run_weekly_refuses_a_datetime_as_of(store):
    from datetime import datetime

    with pytest.raises(PipelineRefused, match="as_of must be a date"):
        run_weekly(
            store,
            FileDataProvider(SAMPLE),
            stub_client(),
            CONFIGS,
            PipelineAccount(store, ZONE, CASH),
            as_of=datetime(2026, 11, 27),
            analyst="stub",
            data_dir="sample_data",
            clock=Ticker(),
        )
