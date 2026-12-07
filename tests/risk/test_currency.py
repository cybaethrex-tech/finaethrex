"""Currency rules without exchange rates in the account (with them: test_fx_gate.py).

An entry in another currency needs a fresh rate, so without one it is blocked. A foreign
holding without a rate counts as zero, like a stale price, and blocks nothing in pounds.
Exits pass in their position's currency, rate or no rate."""

from dataclasses import replace
from decimal import Decimal

import pytest

from finaethrex.risk import Code, Decision, Position
from tests.risk.helpers import entry, exit_order, run_gate

D = Decimal


@pytest.fixture
def with_usd(invested):
    """Invested GBP account plus a USD position: SPY 10 @ 500."""
    return replace(invested, positions=invested.positions + (Position("SPY", 10, D(500), "USD"),))


def only_code(verdict, code):
    assert verdict.decision is Decision.BLOCK
    assert verdict.codes == (code,), verdict.reasons


def test_gbp_entry_passes(flat, limits):
    [verdict] = run_gate([entry(currency="GBP")], flat, limits)
    assert verdict.passed, verdict.reasons


def test_usd_entry_without_a_rate_blocks(flat, limits):
    [verdict] = run_gate([entry(currency="USD")], flat, limits)
    only_code(verdict, Code.FX_RATE_MISSING)
    assert "no GBPUSD rate" in verdict.reasons[0].detail


def test_gbx_entry_blocks_with_pence_message(flat, limits):
    [verdict] = run_gate([entry(currency="GBX")], flat, limits)
    only_code(verdict, Code.CURRENCY_UNSUPPORTED)
    assert "pence" in verdict.reasons[0].detail
    assert "convert" in verdict.reasons[0].detail


def test_gbx_exit_blocks_with_pence_message(flat, limits):
    account = replace(flat, positions=(Position("LLOY", 1000, D(50), "GBX"),))
    [verdict] = run_gate([exit_order("LLOY", 1000, currency="GBX")], account, limits)
    only_code(verdict, Code.CURRENCY_UNSUPPORTED)
    assert "pence" in verdict.reasons[0].detail


def test_gbp_exit_passes_while_usd_position_held(with_usd, limits):
    [verdict] = run_gate([exit_order("AAPL", 100)], with_usd, limits)
    assert verdict.passed, verdict.reasons


def test_usd_positions_own_exit_passes(with_usd, limits):
    [verdict] = run_gate([exit_order("SPY", 10, currency="USD")], with_usd, limits)
    assert verdict.passed, verdict.reasons
    assert verdict.derived_intent == "exit"


def test_a_gbp_entry_passes_beside_a_usd_holding_without_a_rate(with_usd, limits):
    """The USD holding counts as zero in equity, like a stale price; nothing in pounds
    needs its rate."""
    gbp_exit, usd_exit, gbp_entry = run_gate(
        [exit_order("AAPL", 100), exit_order("SPY", 10, currency="USD"), entry("XYZ")],
        with_usd,
        limits,
    )
    assert gbp_exit.passed, gbp_exit.reasons
    assert usd_exit.passed, usd_exit.reasons
    assert gbp_entry.passed, gbp_entry.reasons


@pytest.mark.parametrize(("symbol", "currency"), [("AAPL", "USD"), ("SPY", "GBP"), ("SPY", "EUR")])
def test_exit_currency_must_match_its_position(with_usd, limits, symbol, currency):
    [verdict] = run_gate([exit_order(symbol, 1, currency=currency)], with_usd, limits)
    only_code(verdict, Code.MALFORMED)
    assert "does not match" in verdict.reasons[0].detail


def test_a_usd_order_placed_today_without_a_rate_blocks_entries_but_not_exits(invested, limits):
    """Its loss at the stop cannot be counted in pounds, so the daily loss budget is
    unknown."""
    usd_order = entry("SPY", currency="USD")
    account = replace(invested, placed_today=(usd_order,), placed_this_week=(usd_order,))
    gbp_exit, gbp_entry = run_gate([exit_order("MSFT", 50), entry("XYZ")], account, limits)
    assert gbp_exit.passed, gbp_exit.reasons
    only_code(gbp_entry, Code.FX_RATE_MISSING)
    assert "placed order SPY in USD" in gbp_entry.reasons[0].detail


def test_a_usd_order_placed_earlier_in_the_week_needs_no_rate(invested, limits):
    """It only counts towards the weekly entry cap."""
    account = replace(invested, placed_this_week=(entry("SPY", currency="USD"),))
    [verdict] = run_gate([entry("XYZ")], account, limits)
    assert verdict.passed, verdict.reasons


def test_exit_passes_when_only_foreign_holdings_and_no_cash(flat, limits):
    account = replace(flat, cash=D(0), positions=(Position("SPY", 10, D(500), "USD"),))
    exit_verdict, entry_verdict = run_gate(
        [exit_order("SPY", 10, currency="USD"), entry("XYZ")], account, limits
    )
    assert exit_verdict.passed, exit_verdict.reasons
    only_code(entry_verdict, Code.INVALID_ACCOUNT)  # no cash, and the USD counts as zero


@pytest.mark.parametrize("currency", ["gbp", "US", None, 826])
def test_position_with_invalid_currency_blocks_everything(invested, limits, currency):
    account = replace(invested, positions=(Position("SPY", 10, D(500), currency),))
    for verdict in run_gate([exit_order("SPY", 1), entry("XYZ")], account, limits):
        only_code(verdict, Code.INVALID_ACCOUNT)
