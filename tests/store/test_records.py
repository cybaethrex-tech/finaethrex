"""Input validation on each add_* method, links between records, and account snapshots."""

import sqlite3
from decimal import Decimal

import pytest

from finaethrex.risk import Order, Position
from finaethrex.store import StoreError
from tests.markets.helpers import markets_for
from tests.store.helpers import CHAIN, T0, at, build_proposal, fixture_order


def test_analysis_with_unparsed_response_is_still_logged(store):
    run = store.start_run(T0)
    candidate = store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")
    analysis = store.add_analysis(
        candidate.id,
        model="m",
        prompt="p",
        response="not json at all",
        verdict=None,
        confidence=None,
        thesis=None,
        invalidation=None,
        created_at=at(2),
    )
    assert analysis.response == "not json at all"
    assert analysis.verdict is None
    assert analysis.confidence is None


@pytest.mark.parametrize("confidence", [Decimal("1.01"), Decimal("-0.1"), 0.5])
def test_confidence_must_be_a_decimal_between_0_and_1(store, confidence):
    run = store.start_run(T0)
    candidate = store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")
    with pytest.raises(StoreError):
        store.add_analysis(
            candidate.id,
            model="m",
            prompt="p",
            response="r",
            verdict="buy",
            confidence=confidence,
            thesis="t",
            invalidation="i",
            created_at=at(2),
        )


def test_candidate_symbol_is_unique_per_run(store):
    run = store.start_run(T0)
    store.add_candidate(run.id, "XYZ", "GBP", {}, at(1), market="LSE")
    with pytest.raises(StoreError, match="candidates.run_id, candidates.symbol"):
        store.add_candidate(run.id, "XYZ", "GBP", {}, at(2), market="LSE")


def test_candidate_needs_an_existing_run(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.add_candidate(99, "XYZ", "GBP", {}, at(1), market="LSE")


@pytest.mark.parametrize("currency", ["gbp", "GBPX", "GB"])
def test_currency_must_be_three_capitals(store, currency):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match="CHECK"):
        store.add_candidate(run.id, "XYZ", currency, {}, at(1), market="LSE")


def test_analysis_must_match_its_candidate_run_and_symbol(store, conn):
    """The composite foreign key stops an analysis claiming another symbol or run."""
    chain = build_proposal(store)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute(
            "INSERT INTO analyses (run_id, candidate_id, symbol, model, prompt, response,"
            " created_at) VALUES (?, ?, 'OTHER', 'm', 'p', 'r', ?)",
            (chain.run.id, chain.candidate.id, "2026-11-23T09:05:00.000000+00:00"),
        )


def test_proposal_symbol_must_match_the_analysis(store):
    chain = build_proposal(store)
    with pytest.raises(StoreError, match="does not match the analysis symbol"):
        store.add_proposal(chain.analysis.id, fixture_order(symbol="ABC"), at(200))


@pytest.mark.parametrize(
    "changes",
    [
        {"entry_price": 100},
        {"stop": 80.0},
        {"qty": "50"},
        {"qty": True},
        {"qty": 0},
        {"side": "short"},
        {"intent": "hedge"},
        {"instrument": "future"},
        {"currency": "gbp"},
        {"target": Decimal("-1")},
    ],
)
def test_malformed_proposals_are_refused(store, changes):
    chain = build_proposal(store)
    with pytest.raises(StoreError):
        store.add_proposal(chain.analysis.id, fixture_order(**changes), at(200))


def test_proposal_must_be_an_order(store):
    chain = build_proposal(store)
    with pytest.raises(StoreError, match="risk.Order"):
        store.add_proposal(chain.analysis.id, dict(CHAIN["order"]), at(200))  # type: ignore[arg-type]


def test_exit_proposal_without_prices(store):
    chain = build_proposal(store)
    exit_order = Order("XYZ", "sell", "exit", 50, "equity", "GBP")
    proposal = store.add_proposal(chain.analysis.id, exit_order, at(200))
    assert proposal.order == exit_order


def test_naive_timestamps_are_refused_everywhere(store):
    with pytest.raises(StoreError, match="timezone-aware"):
        store.start_run(T0.replace(tzinfo=None))


def test_snapshot_round_trip(store):
    run = store.start_run(T0)
    positions = [
        Position("XYZ", 50, Decimal("100.05"), "GBP"),
        Position("AAPL", 10, Decimal("201.10"), "USD"),
    ]
    snap = store.add_snapshot(
        taken_at=at(10),
        currency="GBP",
        cash=Decimal("94998.75"),
        equity=Decimal("100001.25"),
        positions=positions,
        markets=markets_for(positions),
        run_id=run.id,
    )
    assert snap.positions == tuple(positions)
    assert str(snap.positions[1].last_price) == "201.10"
    assert (str(snap.cash), str(snap.equity)) == ("94998.75", "100001.25")
    assert snap.run_id == run.id


def test_snapshot_round_trip_keeps_the_stale_flag_and_price_date(store):
    from datetime import date

    stale = Position(
        "VELK", 100, Decimal("6.91"), "GBP", stale=True, price_date=date(2026, 11, 13), price_age=10
    )
    fresh = Position(
        "XYZ", 50, Decimal("100.05"), "GBP", price_date=date(2026, 11, 27), price_age=0
    )
    snap = store.add_snapshot(
        taken_at=at(10),
        currency="GBP",
        cash=Decimal("1000"),
        equity=Decimal("6002.50"),  # cash and the fresh position only
        positions=[stale, fresh],
        markets=markets_for([stale, fresh]),
    )
    assert snap.positions == (stale, fresh)
    raw = store.conn.execute("SELECT positions_json FROM account_snapshots").fetchone()[0]
    assert '"stale":true' in raw and '"price_date":"2026-11-13"' in raw


def test_a_snapshot_written_without_the_stale_keys_reads_back_as_fresh(store):
    """Snapshots from before the flag existed have no stale or price_date keys (nor a
    market key: they predate 0012 too, so its trigger is dropped here)."""
    store.conn.execute("DROP TRIGGER account_snapshots_position_markets")
    store.conn.execute(
        "INSERT INTO account_snapshots (taken_at, currency, cash, equity, positions_json)"
        " VALUES (?, 'GBP', '1', '11', ?)",
        (
            "2026-11-01T00:00:00.000000+00:00",
            '[{"symbol": "XYZ", "qty": 1, "last_price": "10", "currency": "GBP"}]',
        ),
    )
    (p,) = store.latest_snapshot().positions
    assert (p.stale, p.price_date, p.price_age) == (False, None, None)


@pytest.mark.parametrize(
    "changes",
    [{"stale": 1}, {"price_date": "2026-11-13"}, {"price_age": -1}, {"price_age": True}],
)
def test_snapshot_refuses_a_malformed_stale_flag_or_price_date(store, changes):
    from dataclasses import replace

    position = replace(Position("XYZ", 50, Decimal("1"), "GBP"), **changes)
    with pytest.raises(StoreError, match="positions"):
        store.add_snapshot(
            taken_at=at(0),
            currency="GBP",
            cash=Decimal("1"),
            equity=Decimal("1"),
            positions=[position],
            markets={"XYZ": "LSE"},
        )


def test_latest_snapshot(store):
    assert store.latest_snapshot() is None
    for seconds, cash in [(20, "2"), (10, "1"), (30, "3")]:
        store.add_snapshot(
            taken_at=at(seconds),
            currency="GBP",
            cash=Decimal(cash),
            equity=Decimal(cash),
            positions=(),
            markets={},
        )
    assert store.latest_snapshot().cash == Decimal("3")


@pytest.mark.parametrize(
    "position",
    [
        Position("XYZ", 50, 100.05, "GBP"),  # type: ignore[arg-type]
        Position("XYZ", 50.0, Decimal("1"), "GBP"),  # type: ignore[arg-type]
        ("XYZ", 50, Decimal("1"), "GBP"),
    ],
)
def test_snapshot_refuses_malformed_positions(store, position):
    with pytest.raises(StoreError, match="positions"):
        store.add_snapshot(
            taken_at=at(0),
            currency="GBP",
            cash=Decimal("1"),
            equity=Decimal("1"),
            positions=[position],
            markets={"XYZ": "LSE"},
        )
