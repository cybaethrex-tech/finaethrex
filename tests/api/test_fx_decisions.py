"""Approving with exchange rates. The re-check at Approve uses the run's stored rate, so
the figures match what was shown, but ages it to the time of the click: past
max_rate_age_weekdays the entry is blocked and a fresh run or data refresh is needed.
Exits never need a rate, and an exit's currency always comes from the holding."""

from datetime import timedelta
from decimal import Decimal

from finaethrex.risk import Code, Decision, ExchangeRate, Position
from finaethrex.store import ApprovalDecision
from tests.api.helpers import NOW, add_entry, login, post
from tests.markets.helpers import markets_for

RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date())  # a Friday
SPY = Position("SPY", 10, Decimal("500"), "USD")


def snapshot_with(store, at, rates=(RATE,)):
    held = {p.symbol: p for p in store.latest_snapshot().positions}
    held["SPY"] = SPY
    return store.add_snapshot(
        taken_at=at,
        currency="GBP",
        cash=Decimal(100000),
        equity=Decimal(100000),
        positions=tuple(held.values()),
        markets=markets_for(tuple(held.values())),
        fx_rates=rates,
    )


def later(client, clock, days):
    """Days later: the session has expired, so log in again."""
    clock.set(NOW + timedelta(days=days))
    assert login(client).status_code == 303


def usd_entry(store):
    return add_entry(store, "AMZN", NOW - timedelta(minutes=10), currency="USD", fx_rates=(RATE,))


def test_a_usd_entry_is_approved_while_the_stored_rate_is_fresh(client, store, clock):
    pid = usd_entry(store)
    snapshot_with(store, NOW - timedelta(minutes=1))
    later(client, clock, 3)  # Monday: 1 weekday old, within 3
    post(client, f"/proposals/{pid}/approve")
    t = store.trace(pid)
    assert t.approval.decision is ApprovalDecision.APPROVE
    assert t.risk_verdicts[-1].fx_rate == RATE


def test_a_usd_entry_is_blocked_at_approve_once_the_stored_rate_has_expired(client, store, clock):
    pid = usd_entry(store)
    snapshot_with(store, NOW - timedelta(minutes=1))
    later(client, clock, 6)  # Thursday: 4 weekdays old, more than 3
    page = post(client, f"/proposals/{pid}/approve").text
    t = store.trace(pid)
    assert t.approval is None
    latest = t.risk_verdicts[-1]
    assert latest.decision is Decision.BLOCK
    (reason,) = [r for r in latest.reasons if r.code is Code.FX_RATE_MISSING]
    assert "expired" in reason.detail and "a fresh run or a data refresh" in reason.detail
    assert "fresh run or a data refresh" in page


def test_an_exit_of_a_usd_holding_passes_with_the_rate_expired(client, store, clock):
    snapshot_with(store, NOW - timedelta(minutes=1))
    later(client, clock, 6)
    made = post(client, "/attention/exit", {"symbol": "SPY", "reason": "Out."}, follow=False)
    pid = int(made.headers["location"].split("/")[2].split("?")[0])
    post(client, f"/proposals/{pid}/approve")
    t = store.trace(pid)
    assert t.approval.decision is ApprovalDecision.APPROVE
    assert all(v.decision is Decision.PASS and v.fx_rate is None for v in t.risk_verdicts)


def test_a_manual_exit_takes_the_currency_from_the_holding(client, store):
    """Whatever the form says, the order is in the holding's currency, so a person can
    never make an exit whose currency does not match what is held."""
    snapshot_with(store, NOW - timedelta(minutes=1), rates=())
    made = post(
        client,
        "/attention/exit",
        {"symbol": "SPY", "reason": "Out.", "currency": "GBP", "qty": "1"},
        follow=False,
    )
    pid = int(made.headers["location"].split("/")[2].split("?")[0])
    order = store.trace(pid).proposal.order
    assert (order.currency, order.qty) == ("USD", 10)
    assert store.trace(pid).risk_verdicts[-1].decision is Decision.PASS
