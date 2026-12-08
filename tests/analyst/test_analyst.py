"""The analyst run: agreement, fail-closed paths, retries, budget caps and logging."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from finaethrex.analyst import (
    AnalystError,
    FailureReason,
    LLMError,
    Mode,
    Outcome,
    Subject,
    TransportError,
    Usage,
    build_request,
    estimated_cost,
    held_candidate,
    run_analyst,
    worst_case_tokens,
)
from finaethrex.store import StoreError
from tests.analyst.helpers import T0, FakeLLMClient, config, held, pack, saved, screened

CFG = config()


def analyse(store, run, subjects, *script, cfg=CFG, clock=None):
    client = FakeLLMClient(*script)
    summary = run_analyst(store, run.id, subjects, client, cfg, clock=clock or (lambda: T0))
    return summary, client


def rows(store, run, kind=None):
    return [a for a in store.get_analyses(run.id) if kind is None or a.kind == kind]


# agreement ---------------------------------------------------------------------------


def test_two_agreeing_buys_give_a_buy_at_the_lower_confidence(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, client = analyse(store, run, [subject], "buy_08", "buy_06")
    (result,) = summary.results
    assert result.outcome is Outcome.AGREED
    assert result.reason is None and not result.needs_attention
    assert result.verdict.verdict == "buy"
    assert result.verdict.confidence == Decimal("0.6")
    # The rest of the verdict comes whole from the lower-confidence answer.
    assert result.verdict.evidence_ids == ("f1",)
    assert result.verdict.thesis.startswith("Steady trading")
    assert summary.buys == (result,)
    assert client.exhausted and len(client.requests) == 2


def test_both_calls_send_the_same_request(store, run):
    subject = screened(store, run.id, pack("xyz"))
    _, client = analyse(store, run, [subject], "buy_08", "buy_06")
    first, second = client.requests
    assert first == second == build_request(pack("xyz"), Mode.NEW, CFG)


def test_equal_confidence_takes_the_first_answer(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, _ = analyse(store, run, [subject], "buy_08", "buy_08")
    assert summary.results[0].verdict.evidence_ids == ("n1", "e1")


def test_two_agreeing_avoids_give_an_avoid(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, _ = analyse(store, run, [subject], "avoid_07", "avoid_07")
    assert summary.results[0].verdict.verdict == "avoid"
    assert summary.buys == ()


def test_a_held_position_with_two_sells_is_a_sell(store, run):
    subject = held(store, run.id, pack("held"))
    summary, _ = analyse(store, run, [subject], "sell_08", "sell_07")
    (result,) = summary.results
    assert (result.outcome, result.verdict.verdict) == (Outcome.AGREED, "sell")
    assert result.verdict.confidence == Decimal("0.7")
    assert not result.needs_attention
    assert summary.sells == (result,)


# disagreement ------------------------------------------------------------------------


def test_disagreement_gives_no_verdict(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, _ = analyse(store, run, [subject], "buy_08", "avoid_07")
    (result,) = summary.results
    assert (result.outcome, result.reason) == (Outcome.DISAGREED, FailureReason.DISAGREEMENT)
    assert result.verdict is None
    assert summary.buys == () and summary.agreed == ()
    assert not result.needs_attention  # a candidate that is not bought needs nobody


def test_disagreement_on_a_held_position_goes_to_a_human(store, run):
    subject = held(store, run.id, pack("held"))
    summary, _ = analyse(store, run, [subject], "hold_06", "sell_08")
    (result,) = summary.results
    assert result.outcome is Outcome.DISAGREED
    assert result.needs_attention
    assert summary.needs_attention == (result,)
    assert summary.sells == ()


def test_disagreement_is_logged_with_both_answers(store, run):
    subject = screened(store, run.id, pack("xyz"))
    analyse(store, run, [subject], "buy_08", "avoid_07")
    calls = rows(store, run, "call")
    assert [(c.call_index, c.verdict) for c in calls] == [(1, "buy"), (2, "avoid")]
    (outcome,) = rows(store, run, "outcome")
    assert (outcome.outcome, outcome.failure_reason) == ("disagreed", "disagreement")
    assert outcome.verdict is None and outcome.confidence is None
    detail = json.loads(outcome.response)
    assert [c["verdict"] for c in detail["calls"]] == ["buy", "avoid"]


# fail closed -------------------------------------------------------------------------

FAILURES = [
    ("refusal", FailureReason.REFUSAL),
    ("truncated", FailureReason.TRUNCATED),
    ("unparseable", FailureReason.UNPARSEABLE),
    ("empty", FailureReason.EMPTY_RESPONSE),
    ("trade_field", FailureReason.TRADE_FIELD),
    ("unknown_field", FailureReason.UNKNOWN_FIELD),
    ("unknown_id", FailureReason.UNKNOWN_EVIDENCE_ID),
]


@pytest.mark.parametrize(("bad", "reason"), FAILURES)
@pytest.mark.parametrize("bad_call", [1, 2])
def test_a_bad_answer_in_either_call_means_no_buy(store, run, bad, reason, bad_call):
    subject = screened(store, run.id, pack("xyz"))
    script = ["buy_08", "buy_08"]
    script[bad_call - 1] = bad
    summary, client = analyse(store, run, [subject], *script)
    (result,) = summary.results
    assert (result.outcome, result.reason) == (Outcome.FAILED, FailureReason.CALL_FAILED)
    assert result.verdict is None and summary.buys == ()
    assert client.exhausted  # answered once each: these answers are never retried
    failed = [c for c in rows(store, run, "call") if c.call_index == bad_call]
    assert [c.failure_reason for c in failed] == [reason.value]


# In review mode the held pack is used (ids n1 and e1). An answer that fails before
# its verdict is read fails the same way in both modes; the unknown-id case needs a
# "sell" answer, since a "buy" is refused first as a verdict outside the mode.
REVIEW_FAILURES = [(bad, reason) for bad, reason in FAILURES if bad != "unknown_id"] + [
    ("sell_unknown_id", FailureReason.UNKNOWN_EVIDENCE_ID)
]


@pytest.mark.parametrize(("bad", "reason"), REVIEW_FAILURES)
def test_a_bad_answer_on_a_held_position_flags_it_never_sells_or_holds(store, run, bad, reason):
    subject = held(store, run.id, pack("held"))
    summary, _ = analyse(store, run, [subject], bad, "sell_08")
    (result,) = summary.results
    assert result.outcome is Outcome.FAILED and result.verdict is None
    assert result.needs_attention
    assert summary.sells == () and summary.agreed == ()
    first = rows(store, run, "call")[0]
    assert first.failure_reason == reason.value


def test_a_buy_answer_for_a_held_position_is_not_allowed(store, run):
    subject = held(store, run.id, pack("held"))
    analyse(store, run, [subject], "buy_08", "sell_08")
    first = rows(store, run, "call")[0]
    assert first.failure_reason == "verdict_not_allowed"


def test_an_api_error_is_not_retried_and_fails_closed(store, run):
    subject = held(store, run.id, pack("held"))
    summary, client = analyse(store, run, [subject], LLMError("HTTP 400: bad"), "sell_08")
    assert summary.results[0].needs_attention
    assert client.exhausted
    call = rows(store, run, "call")[0]
    assert (call.failure_reason, call.attempt) == ("api_error", 1)
    assert "HTTP 400" in call.response


# retries: transport errors only ------------------------------------------------------


def test_a_transport_error_is_retried_and_the_answer_counts(store, run):
    subject = screened(store, run.id, pack("xyz"))
    script = [TransportError("connection reset"), "buy_08", "buy_06"]
    summary, client = analyse(store, run, [subject], *script)
    assert summary.results[0].outcome is Outcome.AGREED
    assert client.exhausted and summary.calls == 3
    calls = rows(store, run, "call")
    assert [(c.call_index, c.attempt, c.failure_reason) for c in calls] == [
        (1, 1, "transport_error"),
        (1, 2, None),
        (2, 1, None),
    ]


def test_a_timeout_on_every_attempt_fails_closed(store, run):
    subject = held(store, run.id, pack("held"))
    timeout = TransportError("read timed out", timeout=True)
    summary, client = analyse(store, run, [subject], timeout, timeout, "sell_08")
    (result,) = summary.results
    assert result.outcome is Outcome.FAILED and result.needs_attention
    assert client.exhausted
    calls = rows(store, run, "call")
    assert [(c.call_index, c.attempt, c.failure_reason) for c in calls] == [
        (1, 1, "timeout"),
        (1, 2, "timeout"),
        (2, 1, None),
    ]


def test_retries_come_from_the_config(store, run):
    subject = screened(store, run.id, pack("xyz"))
    cfg = config(retry={"transport_retries": 3})
    errors = [TransportError("x")] * 3
    summary, client = analyse(store, run, [subject], *errors, "buy_08", "buy_08", cfg=cfg)
    assert summary.results[0].outcome is Outcome.AGREED
    assert summary.calls == 5 and client.exhausted


def test_zero_retries_means_one_attempt(store, run):
    subject = screened(store, run.id, pack("xyz"))
    cfg = config(retry={"transport_retries": 0})
    summary, client = analyse(store, run, [subject], TransportError("x"), "buy_08", cfg=cfg)
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted and summary.calls == 2


def test_a_bad_answer_after_a_retry_is_not_retried_again(store, run):
    subject = screened(store, run.id, pack("xyz"))
    script = [TransportError("x"), "unparseable", "buy_08"]
    summary, client = analyse(store, run, [subject], *script)
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted


# invalid packs -----------------------------------------------------------------------


def test_an_invalid_pack_makes_no_call(store, run):
    p = pack("xyz")
    late = replace(p.evidence[0], published_at=p.evidence[0].published_at.replace(year=2027))
    subject = screened(store, run.id, replace(p, evidence=(late, *p.evidence[1:])))
    summary, client = analyse(store, run, [subject])
    (result,) = summary.results
    assert (result.outcome, result.reason) == (Outcome.INVALID_PACK, FailureReason.INVALID_PACK)
    assert client.requests == []
    (outcome,) = rows(store, run)
    assert outcome.prompt == "" and outcome.prompt_hash is None
    assert "after as_of" in json.loads(outcome.response)["detail"]


def test_an_invalid_pack_for_a_held_position_goes_to_a_human(store, run):
    subject = held(store, run.id, replace(pack("held"), evidence=()))
    summary, _ = analyse(store, run, [subject])
    assert summary.results[0].needs_attention


# budget caps -------------------------------------------------------------------------


def three_subjects(store, run):
    xyz = pack("xyz")
    return [screened(store, run.id, replace(xyz, symbol=s)) for s in ("AAA", "BBB", "CCC")]


def test_the_symbol_cap_stops_the_run_and_returns_what_was_done(store, run):
    subjects = three_subjects(store, run)
    cfg = config(budget={"max_symbols_per_run": 2})
    script = ["buy_08", "buy_06", "avoid_07", "avoid_07"]
    summary, client = analyse(store, run, subjects, *script, cfg=cfg)
    assert [r.outcome for r in summary.results] == [
        Outcome.AGREED,
        Outcome.AGREED,
        Outcome.BUDGET_EXHAUSTED,
    ]
    assert summary.results[2].reason is FailureReason.MAX_SYMBOLS_PER_RUN
    assert summary.stopped_by is FailureReason.MAX_SYMBOLS_PER_RUN
    assert summary.symbols_called == 2 and client.exhausted
    assert store.get_analyst_run(run.id).stopped_by == "max_symbols_per_run"


def test_the_token_cap_is_never_crossed(store, run):
    subjects = three_subjects(store, run)
    reserve = worst_case_tokens(build_request(subjects[0].pack, Mode.NEW, CFG), CFG)
    used_by_one = saved("buy_08").usage.total + saved("buy_06").usage.total
    # Room for the first symbol's worst case, but not for a second after it.
    cap = reserve + used_by_one - 1
    cfg = config(budget={"max_tokens_per_run": cap})
    summary, client = analyse(store, run, subjects, "buy_08", "buy_06", cfg=cfg)
    assert [r.outcome for r in summary.results] == [
        Outcome.AGREED,
        Outcome.BUDGET_EXHAUSTED,
        Outcome.BUDGET_EXHAUSTED,
    ]
    assert summary.stopped_by is FailureReason.MAX_TOKENS_PER_RUN
    assert summary.usage.total == used_by_one <= cap
    assert client.exhausted


def test_a_cap_too_small_for_one_symbol_calls_nothing(store, run):
    subjects = three_subjects(store, run)
    summary, client = analyse(store, run, subjects, cfg=config(budget={"max_tokens_per_run": 1000}))
    assert {r.outcome for r in summary.results} == {Outcome.BUDGET_EXHAUSTED}
    assert client.requests == [] and summary.usage.total == 0


def test_held_positions_skipped_by_the_budget_go_to_a_human(store, run):
    subjects = [screened(store, run.id, pack("xyz")), held(store, run.id, pack("held"))]
    cfg = config(budget={"max_symbols_per_run": 1})
    summary, _ = analyse(store, run, subjects, "buy_08", "buy_06", cfg=cfg)
    assert summary.results[1].outcome is Outcome.BUDGET_EXHAUSTED
    assert summary.needs_attention == (summary.results[1],)


def test_budget_skips_are_logged(store, run):
    subjects = three_subjects(store, run)
    cfg = config(budget={"max_symbols_per_run": 1})
    analyse(store, run, subjects, "buy_08", "buy_06", cfg=cfg)
    outcomes = rows(store, run, "outcome")
    assert [(o.symbol, o.outcome, o.failure_reason) for o in outcomes] == [
        ("AAA", "agreed", None),
        ("BBB", "budget_exhausted", "max_symbols_per_run"),
        ("CCC", "budget_exhausted", "max_symbols_per_run"),
    ]
    # The symbol that hit the cap had its prompt built; later ones did not.
    assert outcomes[1].prompt_hash is not None and outcomes[2].prompt == ""


def test_invalid_packs_do_not_count_against_the_symbol_cap(store, run):
    bad = screened(store, run.id, replace(pack("xyz"), symbol="BAD", evidence=()))
    good = screened(store, run.id, pack("xyz"))
    cfg = config(budget={"max_symbols_per_run": 1})
    summary, _ = analyse(store, run, [bad, good], "buy_08", "buy_06", cfg=cfg)
    assert [r.outcome for r in summary.results] == [Outcome.INVALID_PACK, Outcome.AGREED]


# logging -----------------------------------------------------------------------------


def test_every_call_is_logged_with_the_full_prompt_and_response(store, run):
    subject = screened(store, run.id, pack("xyz"))
    analyse(store, run, [subject], "buy_08", "buy_06")
    request = build_request(pack("xyz"), Mode.NEW, CFG)
    first, second, outcome = rows(store, run)
    for call, name in ((first, "buy_08"), (second, "buy_06")):
        assert call.kind == "call" and call.mode == "new"
        assert call.prompt == request.text and call.prompt_hash == request.sha256
        assert call.response == saved(name).raw  # the full saved response
        assert call.model == "claude-opus-5-5"
        assert call.request_id == f"req_{name}"
        assert call.stop_reason == "end_turn"
        usage = saved(name).usage
        assert (call.input_tokens, call.output_tokens) == (usage.input_tokens, usage.output_tokens)
        assert call.cache_creation_input_tokens == usage.cache_creation_input_tokens
        assert call.cache_read_input_tokens == usage.cache_read_input_tokens
    assert first.evidence_ids == ("n1", "e1") and first.key_risks[0] == "Contract execution"
    assert outcome.kind == "outcome" and outcome.outcome == "agreed"
    assert (outcome.verdict, outcome.confidence) == ("buy", Decimal("0.6"))
    assert outcome.prompt_hash == request.sha256
    assert outcome.input_tokens is None  # tokens are counted on the call rows


def test_a_failed_call_is_logged_with_its_full_response(store, run):
    subject = screened(store, run.id, pack("xyz"))
    analyse(store, run, [subject], "trade_field", "buy_08")
    bad = rows(store, run, "call")[0]
    assert bad.failure_reason == "trade_field" and bad.verdict is None
    assert '"quantity": 500' in json.loads(bad.response)["text"]


def test_the_run_summary_has_tokens_and_cost(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, _ = analyse(store, run, [subject], "buy_08", "buy_06")
    expected = saved("buy_08").usage + saved("buy_06").usage
    assert summary.usage == expected
    assert summary.estimated_cost == estimated_cost(expected, CFG)
    record = store.get_analyst_run(run.id)
    assert record.model == "claude-opus-5-5"
    assert (record.subjects, record.symbols_called, record.calls) == (1, 1, 2)
    assert record.input_tokens == expected.input_tokens
    assert record.output_tokens == expected.output_tokens
    assert record.cache_creation_input_tokens == expected.cache_creation_input_tokens
    assert record.cache_read_input_tokens == expected.cache_read_input_tokens
    assert record.total_tokens == expected.total
    assert record.estimated_cost == summary.estimated_cost
    assert record.cost_currency == "USD"
    assert record.config_hash == CFG.config_hash()
    assert record.config == CFG.canonical()


def test_cost_uses_the_configured_prices():
    usage = Usage(
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_creation_input_tokens=200_000,
        cache_read_input_tokens=500_000,
    )
    # 4.00 + 0.1 * 20.00 + 0.2 * 5.00 + 0.5 * 0.20
    assert estimated_cost(usage, CFG) == Decimal("7.100000")
    cheaper = config(pricing={"input_per_mtok": Decimal("2.00")})
    assert estimated_cost(usage, cheaper) == Decimal("5.100000")


def test_an_empty_run_is_still_summarised(store, run):
    summary, _ = analyse(store, run, [])
    assert summary.results == () and summary.estimated_cost == Decimal("0.000000")
    assert store.get_analyst_run(run.id).total_tokens == 0


# what the analyst refuses before calling anything ------------------------------------


def test_a_held_position_cannot_be_analysed_as_new(store, run):
    subject = held(store, run.id, pack("held"))
    with pytest.raises(AnalystError, match="can only be reviewed"):
        analyse(store, run, [replace(subject, mode=Mode.NEW)])


def test_the_pack_must_match_the_candidate(store, run):
    subject = screened(store, run.id, pack("xyz"))
    with pytest.raises(AnalystError, match="its pack is 'HELD'"):
        analyse(store, run, [replace(subject, pack=pack("held"))])


def test_a_candidate_from_another_run_is_refused(store, run):
    other = store.start_run(T0)
    subject = screened(store, other.id, pack("xyz"))
    with pytest.raises(AnalystError, match="belongs to run"):
        analyse(store, run, [subject])


def test_a_candidate_twice_is_refused(store, run):
    subject = screened(store, run.id, pack("xyz"))
    with pytest.raises(AnalystError, match="more than once"):
        analyse(store, run, [subject, subject])


def test_a_finished_run_is_refused(store, run):
    subject = screened(store, run.id, pack("xyz"))
    store.finish_run(run.id, "succeeded", T0)
    with pytest.raises(AnalystError, match="has finished"):
        analyse(store, run, [subject])


def test_a_string_mode_is_refused(store, run):
    subject = screened(store, run.id, pack("xyz"))
    with pytest.raises(AnalystError, match="must be a Mode"):
        analyse(store, run, [replace(subject, mode="new")])


def test_an_unknown_candidate_is_refused(store, run):
    with pytest.raises(StoreError, match="no row in candidates"):
        analyse(store, run, [Subject(999, Mode.NEW, pack("xyz"))])


def test_held_candidate_reuses_the_screeners_row(store, run):
    screened_row = store.add_candidate(run.id, "XYZ", "GBP", {"rank": 1}, T0, market="LSE")
    assert held_candidate(store, run.id, "XYZ", "GBP", T0, market="LSE") == screened_row
    new_row = held_candidate(store, run.id, "HELD", "GBP", T0, market="LSE")
    assert new_row.origin == "held" and new_row.scores == {}
    us_row = held_candidate(store, run.id, "AAPL.US", "USD", T0, market="US")
    assert (us_row.origin, us_row.market) == ("held", "US")


# retries: an answer over a length or count limit -------------------------------------


def long_thesis():
    """buy_08 with a four-sentence thesis: valid in every way but the sentence limit."""
    good = saved("buy_08")
    answer = json.loads(good.text)
    answer["thesis"] = "One. Two. Three. Four."
    return replace(good, text=json.dumps(answer), request_id="req_long")


def test_an_answer_over_the_thesis_limit_is_asked_again_once(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, client = analyse(store, run, [subject], long_thesis(), "buy_08", "buy_08")
    assert summary.results[0].outcome is Outcome.AGREED
    assert client.exhausted and summary.calls == 3
    calls = rows(store, run, "call")
    assert [(c.call_index, c.attempt, c.failure_reason) for c in calls] == [
        (1, 1, "thesis_too_long"),
        (1, 2, None),
        (2, 1, None),
    ]


def test_the_new_attempt_names_the_limit_and_not_the_rejected_answer(store, run):
    subject = screened(store, run.id, pack("xyz"))
    _, client = analyse(store, run, [subject], long_thesis(), "buy_08", "buy_08")
    first, again, other = client.requests
    assert first.sha256 == other.sha256  # the symbol's other call is unchanged
    prompt = again.body["messages"][-1]["content"]
    assert prompt.startswith(first.body["messages"][-1]["content"])
    assert "rejected: thesis has 4 sentences, max 3" in prompt
    assert "One. Two. Three. Four." not in prompt
    assert len(again.body["messages"]) == 1  # a fresh request, not a conversation
    logged = [c for c in rows(store, run, "call") if c.attempt == 2]
    assert logged[0].prompt_hash == again.sha256 and "was rejected" in logged[0].prompt


def test_an_answer_over_the_limit_twice_fails_closed(store, run):
    subject = screened(store, run.id, pack("xyz"))
    script = [long_thesis(), long_thesis(), "buy_08"]
    summary, client = analyse(store, run, [subject], *script)
    (result,) = summary.results
    assert (result.outcome, result.reason) == (Outcome.FAILED, FailureReason.CALL_FAILED)
    assert client.exhausted and summary.buys == ()


def test_zero_validation_retries_never_asks_again(store, run):
    subject = screened(store, run.id, pack("xyz"))
    cfg = config(retry={"transport_retries": 1, "validation_retries": 0})
    summary, client = analyse(store, run, [subject], long_thesis(), "buy_08", cfg=cfg)
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted and summary.calls == 2


def test_no_new_attempt_when_the_token_cap_cannot_take_a_whole_call(store, run):
    subject = screened(store, run.id, pack("xyz"))
    request = build_request(pack("xyz"), Mode.NEW, CFG)
    exactly_two_calls = worst_case_tokens(request, CFG)
    cfg = config(budget={"max_symbols_per_run": 10, "max_tokens_per_run": exactly_two_calls})
    summary, client = analyse(store, run, [subject], long_thesis(), "buy_08", cfg=cfg)
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted and summary.calls == 2
    assert summary.usage.total <= exactly_two_calls


def test_the_second_call_can_be_asked_again_when_the_cap_allows(store, run):
    subject = screened(store, run.id, pack("xyz"))
    summary, client = analyse(store, run, [subject], "buy_08", long_thesis(), "buy_08")
    assert summary.results[0].outcome is Outcome.AGREED and client.exhausted
    calls = rows(store, run, "call")
    assert [(c.call_index, c.attempt) for c in calls] == [(1, 1), (2, 1), (2, 2)]


@pytest.mark.parametrize("bad", ["trade_field", "unknown_id", "refusal", "unparseable"])
def test_other_bad_answers_are_still_never_asked_again(store, run, bad):
    subject = screened(store, run.id, pack("xyz"))
    summary, client = analyse(store, run, [subject], bad, "buy_08")
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted and summary.calls == 2


def with_answer(**changes):
    """buy_08 with fields of its answer replaced."""
    good = saved("buy_08")
    answer = {**json.loads(good.text), **changes}
    return replace(good, text=json.dumps(answer), request_id="req_changed")


@pytest.mark.parametrize(
    "hidden",
    [
        {"evidence_ids": ["n1", "zz"]},  # an id not in the pack
        {"evidence_ids": ["n1", "n1"]},
        {"invalidation": ""},
    ],
)
def test_a_long_thesis_hiding_another_fault_is_never_asked_again(store, run, hidden):
    subject = screened(store, run.id, pack("xyz"))
    bad = with_answer(thesis="One. Two. Three. Four.", **hidden)
    summary, client = analyse(store, run, [subject], bad, "buy_08")
    assert summary.results[0].outcome is Outcome.FAILED
    assert client.exhausted and summary.calls == 2
    outcome = json.loads(rows(store, run, "outcome")[0].response)
    assert len(outcome["calls"][0]["faults"]) == 2  # both faults are recorded


def test_several_length_faults_together_are_asked_again(store, run):
    subject = screened(store, run.id, pack("xyz"))
    bad = with_answer(thesis="One. Two. Three. Four.", key_risks=["r"] * 9)
    summary, client = analyse(store, run, [subject], bad, "buy_08", "buy_08")
    assert summary.results[0].outcome is Outcome.AGREED and client.exhausted
    prompt = client.requests[1].body["messages"][-1]["content"]
    assert "thesis has 4 sentences, max 3" in prompt and "9 key_risks, max 8" in prompt


def test_the_rejected_answer_and_the_retry_are_both_logged_in_full(store, run):
    subject = screened(store, run.id, pack("xyz"))
    rejected = long_thesis()
    _, client = analyse(store, run, [subject], rejected, "buy_08", "buy_08")
    first, again = [c for c in rows(store, run, "call") if c.call_index == 1]
    assert (first.attempt, again.attempt) == (1, 2)
    assert first.response == rejected.raw and first.prompt == client.requests[0].text
    assert first.failure_reason == "thesis_too_long"
    assert again.response == saved("buy_08").raw and again.prompt == client.requests[1].text
    assert again.failure_reason is None and again.prompt_hash == client.requests[1].sha256


def test_the_outcome_row_records_that_a_retry_happened(store, run):
    subject = screened(store, run.id, pack("xyz"))
    analyse(store, run, [subject], long_thesis(), "buy_08", "buy_08")
    outcome = json.loads(rows(store, run, "outcome")[0].response)
    assert outcome["retried"] is True
    (retry,) = outcome["calls"][0]["retries"]
    assert retry["attempt"] == 1
    assert retry["faults"] == ["thesis_too_long: thesis has 4 sentences, max 3"]
    assert outcome["calls"][1]["retries"] == []


def test_an_outcome_without_a_retry_says_so(store, run):
    subject = screened(store, run.id, pack("xyz"))
    analyse(store, run, [subject], "buy_08", "buy_08")
    assert json.loads(rows(store, run, "outcome")[0].response)["retried"] is False


def test_the_outcome_prompt_is_the_one_that_produced_the_chosen_verdict(store, run):
    """Call 1 is retried and its retry has the lower confidence, so it is chosen: the
    outcome row's prompt is the retry's, not the first request's."""
    subject = screened(store, run.id, pack("xyz"))
    _, client = analyse(store, run, [subject], long_thesis(), "buy_06", "buy_08")
    outcome = rows(store, run, "outcome")[0]
    assert outcome.confidence == Decimal("0.6")
    assert outcome.prompt_hash == client.requests[1].sha256


def test_a_retry_the_token_cap_refused_is_recorded(store, run):
    subject = screened(store, run.id, pack("xyz"))
    request = build_request(pack("xyz"), Mode.NEW, CFG)
    cap = worst_case_tokens(request, CFG)
    cfg = config(budget={"max_symbols_per_run": 10, "max_tokens_per_run": cap})
    analyse(store, run, [subject], long_thesis(), "buy_08", cfg=cfg)
    outcome = json.loads(rows(store, run, "outcome")[0].response)
    assert "token cap" in outcome["calls"][0]["retry_refused"]


def test_each_retry_is_built_from_the_original_request(store, run):
    subject = screened(store, run.id, pack("xyz"))
    cfg = config(retry={"transport_retries": 1, "validation_retries": 2})
    many_risks = with_answer(key_risks=["r"] * 9)
    script = [long_thesis(), many_risks, "buy_08", "buy_08"]
    _, client = analyse(store, run, [subject], *script, cfg=cfg)
    third = client.requests[2].body["messages"][-1]["content"]
    assert third.count("was rejected") == 1 and "9 key_risks" in third


def test_a_disagreed_outcome_records_the_prompt_each_call_was_answered_from(store, run):
    """Call 1 is asked again and its retry says buy; call 2 says avoid. The outcome row
    records which prompt each counted answer came from."""
    subject = screened(store, run.id, pack("xyz"))
    _, client = analyse(store, run, [subject], long_thesis(), "buy_08", "avoid_07")
    outcome = rows(store, run, "outcome")[0]
    assert outcome.outcome == "disagreed"
    calls = json.loads(outcome.response)["calls"]
    assert calls[0]["prompt_hash"] == client.requests[1].sha256  # the retry
    assert calls[1]["prompt_hash"] == client.requests[2].sha256  # the original
    assert calls[0]["prompt_hash"] != calls[1]["prompt_hash"]


def test_a_failed_outcome_records_the_prompt_each_call_was_answered_from(store, run):
    subject = screened(store, run.id, pack("xyz"))
    _, client = analyse(store, run, [subject], long_thesis(), "unparseable", "buy_08")
    calls = json.loads(rows(store, run, "outcome")[0].response)["calls"]
    assert calls[0]["prompt_hash"] == client.requests[1].sha256
