"""The proposer with exchange rates: it sizes an entry in another currency with the
gate's own conversion, skips one without a fresh rate, and takes an exit's currency from
the holding, never from anywhere else."""

from dataclasses import replace
from decimal import Decimal

from finaethrex.proposer.models import SkipReason
from finaethrex.risk import Decision, ExchangeRate, Position, equity_for_risk
from tests.proposer.helpers import LIMITS, NOW, account

D = Decimal
RATE = ExchangeRate("GBPUSD", D("1.25"), NOW.date())


def with_rate(acct, *rates):
    return replace(acct, fx_rates=tuple(rates))


def test_a_usd_entry_with_a_fresh_rate_is_sized_in_pounds_and_passes(scenario):
    scenario.account = with_rate(account(), RATE)
    scenario.buy("AMZN", currency="USD")
    summary = scenario.propose()
    (p,) = summary.proposals
    assert p.order.currency == "USD"
    assert p.verdict.decision is Decision.PASS, p.verdict.reasons
    assert p.verdict.fx_rate == RATE
    record = scenario.store.trace(p.proposal_id).risk_verdicts[-1]
    assert record.fx_rate == RATE


def test_one_more_share_would_not_pass(scenario):
    """Sizing gives the most the gate lets through."""
    from finaethrex.risk import evaluate

    scenario.account = with_rate(account(), RATE)
    scenario.buy("AMZN", currency="USD")
    (p,) = scenario.propose().proposals
    more = replace(p.order, qty=p.order.qty + 1)
    (v,) = evaluate([more], scenario.account, LIMITS, now=NOW)
    assert v.decision is Decision.BLOCK


def test_a_usd_entry_without_a_rate_is_skipped_with_the_reason(scenario):
    scenario.buy("AMZN", currency="USD")
    summary = scenario.propose()
    assert summary.proposals == ()
    (skip,) = summary.skipped
    assert skip.reason is SkipReason.FX_RATE_MISSING
    assert "no GBPUSD rate" in skip.detail


def test_a_usd_entry_with_an_expired_rate_is_skipped(scenario):
    old = ExchangeRate("GBPUSD", D("1.25"), NOW.date().replace(day=20))
    scenario.account = with_rate(account(), old)
    scenario.buy("AMZN", currency="USD")
    (skip,) = scenario.propose().skipped
    assert skip.reason is SkipReason.FX_RATE_MISSING and "expired" in skip.detail


def test_a_gbp_entry_is_sized_on_equity_that_counts_a_usd_holding(scenario):
    held = Position("SPY", 10, D(500), "USD")
    scenario.account = with_rate(account(positions=(held,)), RATE)
    scenario.buy("AAA")
    summary = scenario.propose()
    equity = equity_for_risk(scenario.account, LIMITS, NOW)
    assert equity > D(100000)  # the dollars count, at the least they would fetch
    stored = scenario.store.get_proposer_run(scenario.run.id).result["equity"]
    assert stored == equity
    assert summary.proposals[0].verdict.decision is Decision.PASS


def test_an_exit_takes_its_currency_from_the_holding(scenario):
    """A sell verdict on a dollar holding becomes a sell in dollars, rate or no rate."""
    held = Position("SPY", 10, D(500), "USD")
    scenario.account = account(positions=(held,))
    scenario.review("SPY", currency="USD")
    (p,) = scenario.propose().proposals
    assert (p.order.currency, p.order.qty, p.order.intent) == ("USD", 10, "exit")
    assert p.verdict.decision is Decision.PASS, p.verdict.reasons
    assert p.verdict.fx_rate is None
