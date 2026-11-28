"""Verdicts are bound to the account state and to the caller-supplied time."""

import re
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.risk import Position, account_hash, evaluate
from tests.risk.helpers import NOW, entry, run_gate

D = Decimal
RISK_SRC = Path(__file__).resolve().parents[2] / "src" / "finaethrex" / "risk"


def passed_verdict(account, limits, order=None, now=NOW):
    order = order or entry()
    [verdict] = run_gate([order], account, limits, now=now)
    assert verdict.passed, verdict.reasons
    return order, verdict


def test_verdict_records_account_hash_and_creation_time(invested, limits):
    _, verdict = passed_verdict(invested, limits)
    assert verdict.created_at == NOW
    assert verdict.account_hash == account_hash(invested)


def test_permits_same_account_at_creation_time(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    assert verdict.permits(order, limits, invested, NOW)


def test_permits_exactly_at_max_age(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    assert verdict.permits(order, limits, invested, NOW + timedelta(seconds=60))


def test_refuses_one_second_past_max_age(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    assert not verdict.permits(order, limits, invested, NOW + timedelta(seconds=61))


def test_refuses_when_clock_is_before_creation(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    assert not verdict.permits(order, limits, invested, NOW - timedelta(microseconds=1))


@pytest.mark.parametrize("bad_now", [NOW.replace(tzinfo=None), NOW.isoformat(), None, 0])
def test_refuses_naive_or_non_datetime_now(invested, limits, bad_now):
    order, verdict = passed_verdict(invested, limits)
    assert not verdict.permits(order, limits, invested, bad_now)


def test_same_instant_in_another_timezone_is_accepted(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    later_elsewhere = (NOW + timedelta(seconds=30)).astimezone(timezone(timedelta(hours=5)))
    assert verdict.permits(order, limits, invested, later_elsewhere)


def test_max_age_comes_from_limits(invested, limits):
    limits = replace(limits, verdict_max_age_seconds=300)
    order, verdict = passed_verdict(invested, limits)
    assert verdict.permits(order, limits, invested, NOW + timedelta(seconds=300))
    assert not verdict.permits(order, limits, invested, NOW + timedelta(seconds=301))


ACCOUNT_CHANGES = {
    "cash": lambda a: replace(a, cash=a.cash - 1),
    "position qty": lambda a: replace(
        a, positions=(replace(a.positions[0], qty=a.positions[0].qty + 1),) + a.positions[1:]
    ),
    "position price": lambda a: replace(
        a,
        positions=(replace(a.positions[0], last_price=D("200.01")),) + a.positions[1:],
    ),
    "position removed": lambda a: replace(a, positions=a.positions[1:]),
    "position added": lambda a: replace(
        a, positions=a.positions + (Position("VOD", 10, D(1), "GBP"),)
    ),
    "pnl today": lambda a: replace(a, pnl_today=D("-0.01")),
    "start of day equity": lambda a: replace(a, start_of_day_equity=D(100001)),
    "order placed": lambda a: replace(
        a, placed_today=(entry("ABC"),), placed_this_week=(entry("ABC"),)
    ),
}


@pytest.mark.parametrize("change", ACCOUNT_CHANGES.values(), ids=ACCOUNT_CHANGES.keys())
def test_any_account_change_invalidates_verdict(invested, limits, change):
    order, verdict = passed_verdict(invested, limits)
    changed = change(invested)
    assert not verdict.permits(order, limits, changed, NOW)
    assert not verdict.matches(order, limits, changed)


def test_equal_copy_of_account_is_accepted(invested, limits):
    order, verdict = passed_verdict(invested, limits)
    assert verdict.permits(order, limits, replace(invested), NOW)


@pytest.mark.parametrize("bad_now", [NOW.replace(tzinfo=None), NOW.isoformat(), None])
def test_evaluate_requires_timezone_aware_now(flat, limits, bad_now):
    with pytest.raises(TypeError, match="timezone-aware"):
        evaluate([entry()], flat, limits, now=bad_now)


def test_evaluate_requires_now_argument(flat, limits):
    with pytest.raises(TypeError):
        evaluate([entry()], flat, limits)  # type: ignore[call-arg]


def test_risk_module_never_reads_the_system_clock():
    clock_calls = re.compile(r"\b(now|utcnow|today|time|monotonic|perf_counter)\(\)")
    for path in RISK_SRC.glob("*.py"):
        assert not clock_calls.search(path.read_text()), path.name
