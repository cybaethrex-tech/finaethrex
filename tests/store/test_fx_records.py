"""Exchange rates in the store: the rates a snapshot was taken with, and the rate a
verdict valued an entry at. The database refuses a verdict whose rate does not fit its
proposal, and a passed entry in another currency with no rate recorded."""

import sqlite3
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.risk import Decision, ExchangeRate, evaluate
from finaethrex.store import StoreError
from tests.store.helpers import FLAT, LIMITS, at, build_proposal, fixture_order

RATE = ExchangeRate("GBPUSD", Decimal("1.2701"), date(2026, 11, 23))


def snapshot(store, rates=(RATE,), currency="GBP"):
    return store.add_snapshot(
        taken_at=at(10),
        currency=currency,
        cash=Decimal(100000),
        equity=Decimal(100000),
        positions=(),
        markets={},
        fx_rates=rates,
    )


def usd_proposal(store):
    chain = build_proposal(store)
    order = fixture_order(currency="USD")
    return store.add_proposal(chain.analysis.id, order, at(190)), order


def usd_verdict(order):
    (v,) = evaluate([order], replace(FLAT, fx_rates=(RATE,)), LIMITS, now=at(200))
    assert v.decision is Decision.PASS and v.fx_rate == RATE, v.reasons
    return v


# snapshots ------------------------------------------------------------------------------


def test_a_snapshot_keeps_its_rates(store):
    snap = snapshot(store)
    assert snap.fx_rates == (RATE,)
    assert store.latest_snapshot().fx_rates == (RATE,)
    assert str(store.latest_snapshot().fx_rates[0].rate) == "1.2701"


def test_a_snapshot_without_rates_has_none(store):
    assert snapshot(store, rates=()).fx_rates == ()


@pytest.mark.parametrize("bad", ["GBPUSD 1.27", ExchangeRate("GBPUSD", 1.27, date(2026, 11, 23))])
def test_a_snapshot_refuses_a_rate_it_cannot_store_exactly(store, bad):
    with pytest.raises(StoreError, match="fx_rates"):
        snapshot(store, rates=(bad,))


def test_the_database_refuses_rates_that_are_not_a_list(store):
    snapshot(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO account_snapshots (taken_at, currency, cash, equity, positions_json,"
            " fx_rates_json) SELECT taken_at, currency, cash, equity, positions_json, '{}'"
            " FROM account_snapshots"
        )


# verdicts -------------------------------------------------------------------------------


def test_a_verdict_keeps_the_rate_it_valued_the_entry_at(store):
    snapshot(store)
    proposal, order = usd_proposal(store)
    record = store.add_risk_verdict(proposal.id, usd_verdict(order))
    assert record.fx_rate == RATE
    assert store.trace(proposal.id).risk_verdicts[-1].fx_rate == RATE


def test_a_verdict_in_pounds_has_no_rate(store):
    snapshot(store)
    chain = build_proposal(store)
    (v,) = evaluate([chain.proposal.order], FLAT, LIMITS, now=at(200))
    assert store.add_risk_verdict(chain.proposal.id, v).fx_rate is None


def test_a_passed_usd_entry_with_no_rate_is_refused(store):
    snapshot(store)
    proposal, order = usd_proposal(store)
    with pytest.raises(StoreError, match="needs the exchange rate"):
        store.add_risk_verdict(proposal.id, replace(usd_verdict(order), fx_rate=None))


def test_a_rate_for_another_currency_than_the_proposal_is_refused(store):
    snapshot(store)
    proposal, order = usd_proposal(store)
    eur = ExchangeRate("GBPEUR", Decimal("1.15"), date(2026, 11, 23))
    with pytest.raises(StoreError, match="not the proposal's currency"):
        store.add_risk_verdict(proposal.id, replace(usd_verdict(order), fx_rate=eur))


def test_a_rate_from_another_base_than_the_account_is_refused(store):
    snapshot(store)
    proposal, order = usd_proposal(store)
    eur = ExchangeRate("EURUSD", Decimal("1.08"), date(2026, 11, 23))
    with pytest.raises(StoreError, match="not the account's currency"):
        store.add_risk_verdict(proposal.id, replace(usd_verdict(order), fx_rate=eur))


@pytest.mark.parametrize(
    ("pair", "rate", "day"),
    [
        ("GBPUSD", None, "2026-11-23"),
        (None, "1.27", "2026-11-23"),
        ("GBPUSD", "1.27", None),
        ("GBPUSD", "0", "2026-11-23"),
        ("GBPUSD", "-1.27", "2026-11-23"),
        ("GBPUSD", "1e3", "2026-11-23"),
        ("gbpusd", "1.27", "2026-11-23"),
        ("GBPUSD", "1.27", "23/11/2026"),
    ],
)
def test_the_database_refuses_a_partial_or_malformed_rate(store, pair, rate, day):
    snapshot(store)
    proposal, order = usd_proposal(store)
    store.add_risk_verdict(proposal.id, usd_verdict(order))
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO risk_verdicts (proposal_id, decision, reasons_json, derived_intent,"
            " order_hash, limits_hash, account_hash, created_at, fx_pair, fx_rate,"
            ' fx_rate_date) SELECT proposal_id, \'BLOCK\', \'[{"code":"X","detail":"x"}]\','
            " derived_intent, order_hash, limits_hash, account_hash, created_at, ?, ?, ?"
            " FROM risk_verdicts",
            (pair, rate, day),
        )
