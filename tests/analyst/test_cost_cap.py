"""The optional cost cap: a run never starts a call that could take its estimated cost
past ``max_cost``. It records the existing ``max_tokens_per_run`` reason (the store
allows no other) and says in its detail that the cost cap stopped it."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from finaethrex.analyst import (
    FailureReason,
    Mode,
    Outcome,
    TransportError,
    build_request,
    estimated_cost,
    run_analyst,
    worst_case_cost,
)
from tests.analyst.helpers import T0, FakeLLMClient, config, pack, saved, screened

CFG = config()


def subjects(store, run, names=("AAA", "BBB", "CCC")):
    xyz = pack("xyz")
    return [screened(store, run.id, replace(xyz, symbol=s)) for s in names]


def analyse(store, run, subs, *script, max_cost=None, cfg=CFG):
    client = FakeLLMClient(*script)
    summary = run_analyst(store, run.id, subs, client, cfg, clock=lambda: T0, max_cost=max_cost)
    return summary, client


def one_call():
    return worst_case_cost(build_request(pack("xyz"), Mode.NEW, CFG), CFG)


def spent(*names):
    usage = saved(names[0]).usage
    for n in names[1:]:
        usage = usage + saved(n).usage
    return estimated_cost(usage, CFG)


def long_thesis():
    good = saved("buy_08")
    answer = json.loads(good.text)
    answer["thesis"] = "One. Two. Three. Four."
    return replace(good, text=json.dumps(answer), request_id="req_long")


def outcome_detail(store, run, symbol):
    rows = [a for a in store.get_analyses(run.id) if a.kind == "outcome" and a.symbol == symbol]
    return json.loads(rows[0].response)


def test_the_worst_case_prices_every_input_token_at_the_dearest_input_rate():
    request = build_request(pack("xyz"), Mode.NEW, CFG)
    p = CFG.pricing
    dearest = max(p.input_per_mtok, p.cache_write_per_mtok, p.cache_read_per_mtok)
    reading = len(request.text.encode()) + 2_000
    expected = (reading * dearest + CFG.model.max_tokens * p.output_per_mtok) / Decimal(10**6)
    assert worst_case_cost(request, CFG) == expected


def test_without_a_cost_cap_nothing_changes(store, run):
    summary, client = analyse(store, run, subjects(store, run, ("AAA",)), "buy_08", "buy_06")
    assert summary.results[0].outcome is Outcome.AGREED and client.exhausted
    assert summary.cost_capped is False


def test_the_cost_cap_is_never_crossed(store, run):
    subs = subjects(store, run)
    # Room for the first symbol's worst case, but not for a second after it.
    cap = 2 * one_call() + spent("buy_08", "buy_06") - Decimal("0.000001")
    summary, client = analyse(store, run, subs, "buy_08", "buy_06", max_cost=cap)
    assert [r.outcome for r in summary.results] == [
        Outcome.AGREED,
        Outcome.BUDGET_EXHAUSTED,
        Outcome.BUDGET_EXHAUSTED,
    ]
    assert summary.estimated_cost <= cap and client.exhausted
    assert summary.stopped_by is FailureReason.MAX_TOKENS_PER_RUN
    assert summary.cost_capped is True
    assert store.get_analyst_run(run.id).stopped_by == "max_tokens_per_run"


def test_each_symbol_it_stopped_says_the_cost_cap_did(store, run):
    subs = subjects(store, run)
    cap = 2 * one_call() + spent("buy_08", "buy_06") - Decimal("0.000001")
    analyse(store, run, subs, "buy_08", "buy_06", max_cost=cap)
    for symbol in ("BBB", "CCC"):
        detail = outcome_detail(store, run, symbol)
        assert detail["reason"] == "max_tokens_per_run"
        assert detail["cost_cap"].startswith(f"cost cap {cap} USD")


def test_a_cap_too_small_for_one_symbol_calls_nothing(store, run):
    summary, client = analyse(store, run, subjects(store, run), max_cost=one_call())
    assert {r.outcome for r in summary.results} == {Outcome.BUDGET_EXHAUSTED}
    assert client.requests == [] and summary.estimated_cost == 0
    assert summary.cost_capped is True


def test_the_token_cap_still_applies_and_is_not_called_a_cost_cap(store, run):
    cfg = config(budget={"max_tokens_per_run": 1000})
    summary, _ = analyse(store, run, subjects(store, run), max_cost=Decimal(100), cfg=cfg)
    assert summary.stopped_by is FailureReason.MAX_TOKENS_PER_RUN
    assert summary.cost_capped is False
    assert "cost_cap" not in outcome_detail(store, run, "AAA")


def test_no_retry_of_a_long_answer_when_the_cost_cap_cannot_take_it(store, run):
    sub = subjects(store, run, ("AAA",))
    cap = 2 * one_call()  # exactly the symbol's two calls: no room for a third
    summary, client = analyse(store, run, sub, long_thesis(), "buy_08", max_cost=cap)
    assert summary.results[0].outcome is Outcome.FAILED
    assert summary.calls == 2 and client.exhausted
    assert summary.estimated_cost <= cap
    calls = outcome_detail(store, run, "AAA")["calls"]
    assert "cost cap" in calls[0]["retry_refused"]


def test_no_transport_retry_when_the_cost_cap_cannot_take_it(store, run):
    sub = subjects(store, run, ("AAA",))
    cap = 2 * one_call()
    timeout = TransportError("read timed out", timeout=True)
    summary, client = analyse(store, run, sub, timeout, "buy_08", max_cost=cap)
    # The timeout reported no usage, but a retry would be a third call: refused.
    assert summary.calls == 2 and client.exhausted
    assert summary.results[0].outcome is Outcome.FAILED
    assert "cost cap" in outcome_detail(store, run, "AAA")["calls"][0]["retry_refused"]


def test_a_transport_retry_within_the_cost_cap_is_made(store, run):
    sub = subjects(store, run, ("AAA",))
    timeout = TransportError("read timed out", timeout=True)
    summary, client = analyse(store, run, sub, timeout, "buy_08", "buy_06", max_cost=3 * one_call())
    assert summary.results[0].outcome is Outcome.AGREED and client.exhausted


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1), Decimal("NaN"), 3, 3.0, "3"])
def test_a_cost_cap_must_be_a_positive_decimal(store, run, bad):
    from finaethrex.analyst import AnalystError

    with pytest.raises(AnalystError, match="max_cost"):
        analyse(store, run, subjects(store, run, ("AAA",)), max_cost=bad)
