"""What the database enforces for the analyst (migration 0004).

The analyst's guarantees do not rest on the Python code alone: the database refuses a
row whose columns do not fit its kind, a verdict outside its mode, a held position
analysed as a new buy, and a proposal backed by anything but an agreed verdict that
matches its intent.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.analyst.models import FailureReason, Outcome
from finaethrex.store import StoreError
from tests.risk.helpers import exit_order
from tests.store.helpers import T0, at, fixture_order

HASH = "cd" * 32


@pytest.fixture
def run(store):
    return store.start_run(T0)


@pytest.fixture
def candidate(store, run):
    return store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")


def call(store, candidate_id, **changes):
    values = {
        "model": "claude-opus-5-5",
        "prompt": "{}",
        "response": "{}",
        "verdict": "buy",
        "confidence": Decimal("0.8"),
        "thesis": "Margins are rising.",
        "invalidation": "Guidance is cut.",
        "created_at": at(2),
        "mode": "new",
        "kind": "call",
        "call_index": 1,
        "attempt": 1,
        "prompt_hash": HASH,
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "stop_reason": "end_turn",
        "request_id": "req_1",
        "failure_reason": None,
        "key_risks": ["Execution"],
        "evidence_ids": ["n1"],
    }
    values.update(changes)
    return store.add_analysis(candidate_id, **values)


def outcome(store, candidate_id, **changes):
    values = {
        "model": "claude-opus-5-5",
        "prompt": "{}",
        "response": "{}",
        "verdict": "buy",
        "confidence": Decimal("0.6"),
        "thesis": "Margins are rising.",
        "invalidation": "Guidance is cut.",
        "created_at": at(3),
        "mode": "new",
        "kind": "outcome",
        "prompt_hash": HASH,
        "outcome": "agreed",
        "key_risks": ["Execution"],
        "evidence_ids": ["n1"],
    }
    values.update(changes)
    return store.add_analysis(candidate_id, **values)


# An entry from an analyst outcome must carry the proposer's details (migration 0005).
PRICED = {
    "reference_price": Decimal("99.50"),
    "reference_date": date(2026, 11, 20),
    "atr": Decimal("10"),
    "proposer_config_hash": "ef" * 32,
}
FAILED = {"verdict": None, "confidence": None, "thesis": None, "invalidation": None}


def test_a_call_row_round_trips(store, candidate):
    row = call(store, candidate.id)
    assert store.get_analysis(row.id) == row
    assert (row.kind, row.mode, row.call_index, row.attempt) == ("call", "new", 1, 1)
    assert (row.input_tokens, row.output_tokens) == (100, 50)
    assert row.key_risks == ("Execution",) and row.evidence_ids == ("n1",)
    assert store.get_analyses(candidate.run_id) == (row,)


def test_an_outcome_row_round_trips(store, candidate):
    row = outcome(store, candidate.id)
    assert (row.kind, row.outcome, row.verdict) == ("outcome", "agreed", "buy")
    assert row.input_tokens is None


@pytest.mark.parametrize("reason", list(FailureReason))
def test_every_failure_reason_can_be_stored(store, candidate, reason):
    row = call(store, candidate.id, failure_reason=reason.value, **FAILED)
    assert row.failure_reason == reason.value


@pytest.mark.parametrize("value", [o.value for o in Outcome if o is not Outcome.AGREED])
def test_every_outcome_without_a_verdict_can_be_stored(store, candidate, value):
    no_prompt = {"prompt_hash": None} if value in ("invalid_pack", "budget_exhausted") else {}
    row = outcome(
        store, candidate.id, outcome=value, failure_reason="call_failed", **FAILED, **no_prompt
    )
    assert row.outcome == value


@pytest.mark.parametrize(
    "changes",
    [
        {"prompt_hash": None},
        {"call_index": None},
        {"attempt": None},
        {"mode": None},
        {"outcome": "agreed"},
        {"failure_reason": "unparseable"},  # a failure reason and a verdict
        {**FAILED},  # no verdict and no failure reason
    ],
)
def test_a_call_row_must_have_the_call_shape(store, candidate, changes):
    with pytest.raises(StoreError, match="do not fit the kind of row"):
        call(store, candidate.id, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"call_index": 1},
        {"attempt": 1},
        {"input_tokens": 10},
        {"outcome": None},
        {"outcome": "agreed", **FAILED},  # agreed without a verdict
        {"outcome": "disagreed"},  # a verdict without agreement
        {"outcome": "failed", "failure_reason": "call_failed"},
        {"failure_reason": "disagreement"},  # agreed with a failure reason
        {"prompt_hash": None},  # agreed: the prompt was built
        {"outcome": "disagreed", "failure_reason": "disagreement", "prompt_hash": None, **FAILED},
    ],
)
def test_an_outcome_row_must_have_the_outcome_shape(store, candidate, changes):
    with pytest.raises(StoreError, match="do not fit the kind of row"):
        outcome(store, candidate.id, **changes)


@pytest.mark.parametrize("column", ["mode", "prompt_hash", "failure_reason", "outcome"])
def test_a_legacy_row_keeps_the_new_columns_empty(store, candidate, column):
    value = {"mode": "new", "prompt_hash": HASH, "failure_reason": "timeout", "outcome": "agreed"}
    with pytest.raises(StoreError, match="do not fit the kind of row"):
        store.add_analysis(
            candidate.id,
            model="m",
            prompt="p",
            response="r",
            verdict=None,
            confidence=None,
            thesis=None,
            invalidation=None,
            created_at=at(2),
            **{column: value[column]},
        )


@pytest.mark.parametrize(("mode", "verdict"), [("new", "sell"), ("new", "hold"), ("review", "buy")])
def test_a_verdict_must_fit_its_mode(store, candidate, mode, verdict):
    with pytest.raises(StoreError, match="not allowed in this mode"):
        call(store, candidate.id, mode=mode, verdict=verdict)


@pytest.mark.parametrize(
    ("column", "value", "match"),
    [
        ("call_index", 3, "CHECK"),
        ("attempt", 0, "CHECK"),
        ("input_tokens", -1, "CHECK"),
        ("prompt_hash", "XYZ", "CHECK"),
        ("failure_reason", "felt_wrong", "CHECK"),
        # A trigger runs before the CHECK and refuses these first; refused either way.
        ("mode", "maybe", "CHECK|not allowed"),
        ("kind", "guess", "CHECK|do not fit"),
    ],
)
def test_column_checks(store, candidate, column, value, match):
    changes = {column: value}
    if column == "failure_reason":
        changes.update(FAILED)
    with pytest.raises(StoreError, match=match):
        call(store, candidate.id, **changes)


def test_a_string_is_not_a_list_of_risks(store, candidate):
    with pytest.raises(StoreError, match="not a string"):
        call(store, candidate.id, key_risks="Execution")


# held positions ------------------------------------------------------------------------


def test_candidates_are_screener_candidates_by_default(store, run):
    assert store.add_candidate(run.id, "AAA", "GBP", {}, at(1), market="LSE").origin == "screener"


def test_a_held_candidate_can_only_be_reviewed(store, run):
    held = store.add_candidate(run.id, "HELD", "GBP", {}, at(1), origin="held", market="LSE")
    assert store.find_candidate(run.id, "HELD") == held
    call(store, held.id, mode="review", verdict="sell")
    with pytest.raises(StoreError, match="can only be reviewed"):
        call(store, held.id, mode="new", verdict="buy")


def test_an_unknown_origin_is_refused(store, run):
    with pytest.raises(StoreError, match="CHECK"):
        store.add_candidate(run.id, "AAA", "GBP", {}, at(1), origin="tip", market="LSE")


# proposals need an agreed verdict that fits ---------------------------------------------


def test_an_agreed_buy_can_back_an_entry(store, candidate):
    row = outcome(store, candidate.id)
    proposal = store.add_proposal(row.id, fixture_order(symbol="XYZ"), at(10), **PRICED)
    assert proposal.analysis_id == row.id


@pytest.mark.parametrize(
    "make",
    [
        lambda store, c: call(store, c.id),  # a single call, even a valid buy
        lambda store, c: outcome(store, c.id, verdict="avoid"),
        lambda store, c: outcome(
            store, c.id, outcome="disagreed", failure_reason="disagreement", **FAILED
        ),
        lambda store, c: outcome(
            store, c.id, outcome="failed", failure_reason="call_failed", **FAILED
        ),
    ],
)
def test_nothing_else_can_back_an_entry(store, candidate, make):
    row = make(store, candidate)
    with pytest.raises(StoreError, match="needs an agreed analyst verdict"):
        store.add_proposal(row.id, fixture_order(symbol="XYZ"), at(10), **PRICED)


def test_an_agreed_sell_backs_an_exit_but_not_an_entry(store, run):
    held = store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), origin="held", market="LSE")
    sell = outcome(store, held.id, mode="review", verdict="sell")
    assert store.add_proposal(sell.id, exit_order("XYZ", 10), at(10)).order.intent == "exit"
    with pytest.raises(StoreError, match="needs an agreed analyst verdict"):
        store.add_proposal(sell.id, fixture_order(symbol="XYZ"), at(11), **PRICED)


def test_an_agreed_hold_backs_nothing(store, run):
    held = store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), origin="held", market="LSE")
    hold = outcome(store, held.id, mode="review", verdict="hold")
    with pytest.raises(StoreError, match="needs an agreed analyst verdict"):
        store.add_proposal(hold.id, exit_order("XYZ", 10), at(10))


def test_an_agreed_buy_cannot_back_an_exit(store, candidate):
    row = outcome(store, candidate.id)
    with pytest.raises(StoreError, match="needs an agreed analyst verdict"):
        store.add_proposal(row.id, exit_order("XYZ", 10), at(10))


# analyst_runs --------------------------------------------------------------------------


def summary(store, run_id, **changes):
    values = {
        "model": "claude-opus-5-5",
        "config_hash": HASH,
        "config": {"fields": {}},
        "subjects": 3,
        "symbols_called": 2,
        "calls": 5,
        "input_tokens": 400,
        "output_tokens": 1800,
        "cache_creation_input_tokens": 3900,
        "cache_read_input_tokens": 3900,
        "estimated_cost": Decimal("0.059880"),
        "cost_currency": "USD",
        "stopped_by": None,
        "created_at": at(20),
    }
    values.update(changes)
    return store.add_analyst_run(run_id, **values)


def test_an_analyst_run_round_trips(store, run):
    record = summary(store, run.id)
    assert store.get_analyst_run(run.id) == record
    assert record.total_tokens == 400 + 1800 + 3900 + 3900
    assert record.estimated_cost == Decimal("0.059880")


def test_one_analyst_run_per_run(store, run):
    summary(store, run.id)
    with pytest.raises(StoreError, match="UNIQUE"):
        summary(store, run.id)


def test_analyst_runs_are_append_only(store, run):
    summary(store, run.id)
    with pytest.raises(Exception, match="append-only"):
        store.conn.execute("UPDATE analyst_runs SET calls = 0")
    with pytest.raises(Exception, match="append-only"):
        store.conn.execute("DELETE FROM analyst_runs")


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"symbols_called": 4}, "CHECK"),  # more than the subjects
        ({"stopped_by": "boredom"}, "CHECK"),
        ({"cost_currency": "usd"}, "CHECK"),
        ({"estimated_cost": Decimal("-1")}, "CHECK"),
    ],
)
def test_analyst_run_checks(store, run, changes, match):
    with pytest.raises(StoreError, match=match):
        summary(store, run.id, **changes)


def test_no_analyst_run_after_the_run_finished(store, run):
    store.finish_run(run.id, "succeeded", T0 + timedelta(hours=1))
    with pytest.raises(StoreError, match="analyst_runs: the run has finished"):
        summary(store, run.id)


def test_a_missing_analyst_run(store, run):
    with pytest.raises(StoreError, match="no analyst run"):
        store.get_analyst_run(run.id)
