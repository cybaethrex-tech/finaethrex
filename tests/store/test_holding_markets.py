"""Migration 0012: each holding carries its market, and an exit takes its holding's.

Decision 8: "an exit must always get its market, calendar and currency from the holding
itself, never from a blank field." A holding's market is stamped once, by the data
layer, and stored in the snapshot's positions_json. The store fills an exit's market
from the latest snapshot's holding (the one the account provider reads): no caller
passes one. The triggers refuse a snapshot position without a market key and an exit
whose market or currency is not its holding's.
"""

import json
import shutil
import sqlite3
from decimal import Decimal
from importlib import resources
from zoneinfo import ZoneInfo

import pytest

from finaethrex.account import SnapshotAccountProvider
from finaethrex.risk import AccountState, Position, account_hash, evaluate
from finaethrex.store import Store, StoreError, connect, load_migrations, migrate
from finaethrex.store.codec import encode_json
from tests.markets.helpers import add_third_market
from tests.risk.helpers import exit_order
from tests.store.helpers import LIMITS, T0, at, fixture_order
from tests.store.test_markets import add_analysis, insert, proposal_row

MIGRATION = 12
AAPL = Position("AAPL.US", 10, Decimal("190.00"), "USD")
XYZ = Position("XYZ", 100, Decimal("10.00"), "GBP")


def snapshot(store: Store, positions, markets, seconds: float = 0):
    return store.add_snapshot(
        taken_at=at(seconds),
        currency="GBP",
        cash=Decimal("50000"),
        equity=Decimal("50000"),
        positions=positions,
        markets=markets,
    )


def snapshot_row(positions_json: list, seconds: float = 0) -> dict:
    return {
        "taken_at": at(seconds).isoformat(timespec="microseconds"),
        "currency": "GBP",
        "cash": "50000",
        "equity": "50000",
        "positions_json": encode_json(positions_json, "positions"),
    }


def item(symbol: str = "AAPL.US", currency: str = "USD", **extra) -> dict:
    return {
        "symbol": symbol,
        "qty": 10,
        "last_price": Decimal("190.00"),
        "currency": currency,
    } | extra


def test_the_migration_is_number_12_and_follows_markets():
    names = [(m.version, m.name) for m in load_migrations()]
    assert names[MIGRATION - 2 : MIGRATION] == [(11, "markets"), (12, "holding_markets")]


# snapshots ---------------------------------------------------------------------------


def test_a_snapshot_stores_each_holdings_market_and_reads_it_back(store):
    snap = snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": None})
    assert snap.markets == {"AAPL.US": "US", "XYZ": None}
    assert store.latest_snapshot().markets == {"AAPL.US": "US", "XYZ": None}
    assert snap.positions == (AAPL, XYZ)  # Position itself is unchanged
    (raw,) = store.conn.execute("SELECT positions_json FROM account_snapshots").fetchone()
    assert [p["market"] for p in json.loads(raw)] == ["US", None]
    assert snap.without_market() == ("XYZ",)  # for Home's Action needed (PR 4.5a)


@pytest.mark.parametrize(
    ("markets", "message"),
    [
        ({}, r"markets has no entry for AAPL\.US"),
        ({"AAPL.US": "US", "XYZ": "LSE"}, r"markets names XYZ, which is not a position"),
        ({"AAPL.US": "NYSE"}, "must be one of LSE, US"),
        ({"AAPL.US": "LSE"}, r"ends in \.US, so its market must be US"),
        ({"AAPL.US": ""}, "must be one of LSE, US"),
    ],
)
def test_the_store_refuses_a_snapshot_without_a_fitting_market_for_each_position(
    store, markets, message
):
    with pytest.raises(StoreError, match=message):
        snapshot(store, (AAPL,), markets)
    assert store.latest_snapshot() is None


def test_add_snapshot_needs_the_markets_by_keyword(store):
    with pytest.raises(TypeError, match="markets"):
        store.add_snapshot(
            taken_at=at(0), currency="GBP", cash=Decimal(1), equity=Decimal(1), positions=()
        )


@pytest.mark.parametrize(
    "position",
    [item(), item(market="NYSE"), item(market="us"), item(market=""), item(market=1)],
)
def test_the_database_refuses_a_position_without_a_known_market(store, position):
    with pytest.raises(sqlite3.IntegrityError, match="every position needs a market key"):
        insert(
            store.conn,
            "account_snapshots",
            snapshot_row([item("XYZ", "GBP", market="LSE"), position]),
        )


@pytest.mark.parametrize("market", ["US", None])
def test_the_database_accepts_a_known_market_or_null(store, market):
    insert(store.conn, "account_snapshots", snapshot_row([item(market=market)]))
    assert store.latest_snapshot().markets == {"AAPL.US": market}


def test_the_gate_sees_the_same_account_and_hash_with_markets_stored(store):
    """Position gains no field: the account the gate checks, its hash and its verdicts
    are the same whether the snapshot was written before or after 0012."""
    store.conn.execute("DROP TRIGGER account_snapshots_position_markets")
    old_items = [item("XYZ", "GBP") | {"qty": 100, "last_price": Decimal("10.00")}]
    insert(store.conn, "account_snapshots", snapshot_row(old_items, 0))
    provider = SnapshotAccountProvider(store, ZoneInfo("Europe/London"))
    old = provider.snapshot()
    snapshot(store, (XYZ,), {"XYZ": "LSE"}, 1)
    new = provider.snapshot()
    assert (old.markets, new.markets) == ({"XYZ": None}, {"XYZ": "LSE"})
    assert old.positions == new.positions
    states = [AccountState(s.cash, s.positions, s.equity, Decimal(0)) for s in (old, new)]
    assert account_hash(states[0]) == account_hash(states[1])
    verdicts = [evaluate([exit_order("XYZ", 100)], s, LIMITS, now=at(2)) for s in states]
    assert verdicts[0] == verdicts[1]


# exits take the holding's market -------------------------------------------------------


def test_a_rule_exit_takes_the_holdings_market(store):
    snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": "LSE"})
    p = store.add_exit_proposal(exit_order("AAPL.US", 10, "USD"), at(5), source="rule", reason="r")
    assert p.market == "US"
    assert store.trace(p.id).proposal.market == "US"
    q = store.add_exit_proposal(exit_order("XYZ", 100), at(6), source="manual", reason="m")
    assert q.market == "LSE"


def test_an_exit_reads_the_latest_snapshot(store):
    """The same snapshot the account provider reads: newest taken_at, then newest id."""
    store.conn.execute("DROP TRIGGER account_snapshots_position_markets")
    insert(store.conn, "account_snapshots", snapshot_row([item("XYZ", "GBP")], 0))
    snapshot(store, (XYZ,), {"XYZ": "LSE"}, 1)
    p = store.add_exit_proposal(exit_order("XYZ", 100), at(5), source="rule", reason="r")
    assert p.market == "LSE"


def test_an_exit_of_a_holding_with_no_market_is_still_written_with_null(store):
    """A holding from an old snapshot that the data source does not list: exits are
    never blocked, so it is written without a market and Home lists the holding."""
    snap = snapshot(store, (XYZ,), {"XYZ": None})
    p = store.add_exit_proposal(exit_order("XYZ", 100), at(5), source="manual", reason="m")
    assert p.market is None
    assert snap.without_market() == ("XYZ",)


def test_an_exit_of_a_symbol_not_held_has_no_market(store):
    """The gate blocks it as not held; the store does not add a second refusal."""
    snapshot(store, (XYZ,), {"XYZ": "LSE"})
    p = store.add_exit_proposal(exit_order("NOPE", 1), at(5), source="manual", reason="m")
    assert p.market is None


@pytest.mark.parametrize(
    ("symbol", "currency", "market"),
    [
        ("AAPL.US", "USD", None),  # a blank field
        ("XYZ", "GBP", None),
        ("XYZ", "GBP", "US"),  # refused by the fit trigger too; dropped below
        ("AAPL.US", "GBP", "US"),  # the right market, the wrong currency
        ("XYZ", "USD", "LSE"),
    ],
)
@pytest.mark.parametrize("source", ["manual", "rule"])
def test_the_database_refuses_an_exit_whose_market_or_currency_is_not_the_holdings(
    store, symbol, currency, market, source
):
    snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": "LSE"})
    store.conn.execute("DROP TRIGGER proposals_market_fits")  # this trigger alone
    order = exit_order(symbol, 10, currency)
    row = proposal_row(store, order, source=source, reason="x", market=market)
    with pytest.raises(sqlite3.IntegrityError, match="takes its market and currency from the"):
        insert(store.conn, "proposals", row)


def test_the_database_accepts_an_exit_with_its_holdings_market_and_currency(store):
    snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": None})
    for symbol, currency, market in [("AAPL.US", "USD", "US"), ("XYZ", "GBP", None)]:
        row = proposal_row(
            store, exit_order(symbol, 10, currency), source="manual", reason="x", market=market
        )
        insert(store.conn, "proposals", row)


def test_an_entry_is_not_checked_against_the_holdings(store):
    snapshot(store, (XYZ,), {"XYZ": None})
    run = store.start_run(at(1))
    c = store.add_candidate(run.id, "XYZ", "GBP", {}, at(2), market="LSE")
    analysis = add_analysis(store, c.id)
    assert store.add_proposal(analysis.id, fixture_order(symbol="XYZ"), at(180)).market == "LSE"


# the proposer's exits ------------------------------------------------------------------


def held_review(store: Store, symbol: str, currency: str, market: str):
    run = store.start_run(at(1))
    c = store.add_candidate(run.id, symbol, currency, {}, at(2), market=market, origin="held")
    return add_analysis(store, c.id)


def test_a_proposer_exit_takes_the_holdings_market(store):
    snapshot(store, (AAPL,), {"AAPL.US": "US"})
    analysis = held_review(store, "AAPL.US", "USD", "US")
    p = store.add_proposal(analysis.id, exit_order("AAPL.US", 10, "USD"), at(180))
    assert p.market == "US"


def test_a_proposer_exit_whose_candidate_disagrees_with_the_holding_is_refused(store):
    """The holding's market wins; a candidate in another market means the review was
    built from somewhere other than the holding, so nothing is written."""
    snapshot(store, (XYZ,), {"XYZ": None})
    analysis = held_review(store, "XYZ", "GBP", "LSE")
    with pytest.raises(StoreError, match=r"XYZ is held with no market, but its candidate"):
        store.add_proposal(analysis.id, exit_order("XYZ", 100), at(180))
    assert store.conn.execute("SELECT count(*) FROM proposals").fetchone() == (0,)


# the migration on an old database ------------------------------------------------------


def test_the_migration_applies_to_a_copy_of_a_database_at_the_previous_number(tmp_path):
    old_path = tmp_path / "old.db"
    old = connect(old_path)
    migrate(old, T0, load_migrations()[: MIGRATION - 1])
    insert(old, "account_snapshots", snapshot_row([item("XYZ", "GBP")]))
    old.close()

    copy_path = tmp_path / "copy.db"
    shutil.copy(old_path, copy_path)
    conn = connect(copy_path)
    upto = load_migrations()[:MIGRATION]  # later migrations have their own tests
    assert migrate(conn, T0, upto) == (MIGRATION,)
    assert migrate(conn, T0, upto) == ()
    (sha,) = conn.execute(
        "SELECT sha256 FROM schema_migrations WHERE version = ?", (MIGRATION,)
    ).fetchone()
    assert sha == load_migrations()[MIGRATION - 1].sha256

    store = Store(conn)
    old_snap = store.latest_snapshot()  # old snapshots are still readable
    assert old_snap.markets == {"XYZ": None}
    assert old_snap.positions[0].symbol == "XYZ"
    # Its holding can still be exited: written with NULL.
    p = store.add_exit_proposal(exit_order("XYZ", 10), at(5), source="manual", reason="m")
    assert p.market is None
    # A new snapshot must carry the key.
    with pytest.raises(sqlite3.IntegrityError, match="every position needs a market key"):
        insert(conn, "account_snapshots", snapshot_row([item("XYZ", "GBP")], 10))
    conn.close()

    original = connect(old_path)
    assert original.execute("SELECT max(version) FROM schema_migrations").fetchone() == (11,)
    original.close()


def test_the_new_triggers_name_no_market():
    """Like 0011's: the codes come from the markets table."""
    sql = (
        resources.files("finaethrex.store") / "migrations" / "0012_holding_markets.sql"
    ).read_text()
    body = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
    assert "'LSE'" not in body and "'US'" not in body


# corrections: the auditable way to change a stored holding market ----------------------


def bad_snapshot(store: Store, symbol: str, currency: str, market: str, seconds: float = 0):
    """A stored market that disagrees with the data source, written past the store's
    checks (a bad row from elsewhere): the case a correction exists for."""
    insert(
        store.conn,
        "account_snapshots",
        snapshot_row([item(symbol, currency, market=market)], seconds),
    )


def test_a_correction_is_recorded_with_the_old_market_and_who(store):
    bad_snapshot(store, "XYZ", "GBP", "US")
    c = store.add_market_correction(
        "XYZ", "LSE", reason="London line, stored as US by mistake", who="owner", corrected_at=at(5)
    )
    assert (c.symbol, c.currency, c.old_market, c.new_market) == ("XYZ", "GBP", "US", "LSE")
    assert (c.reason, c.who, c.corrected_at) == (
        "London line, stored as US by mistake",
        "owner",
        at(5),
    )
    assert store.market_corrections() == {"XYZ": "LSE"}


def test_the_latest_correction_for_a_symbol_wins(store):
    snapshot(store, (XYZ,), {"XYZ": None})
    store.add_market_correction("XYZ", "LSE", reason="a", who="w", corrected_at=at(5))
    snapshot(store, (XYZ,), {"XYZ": "LSE"}, 6)
    store.add_market_correction("XYZ", "LSE", reason="b", who="w", corrected_at=at(7))
    assert store.market_corrections() == {"XYZ": "LSE"}
    assert [c.reason for c in store.get_market_corrections("XYZ")] == ["a", "b"]


@pytest.mark.parametrize(
    ("symbol", "market", "reason", "who", "message"),
    [
        ("XYZ", "US", "r", "w", r"must end in \.US"),  # does not fit the symbol
        ("AAPL.US", "LSE", "r", "w", r"ends in \.US, so its market must be US"),
        ("XYZ", "NYSE", "r", "w", "must be one of LSE, US"),
        ("XYZ", "LSE", "  ", "w", "needs a reason"),
        ("XYZ", "LSE", "r", "", "needs who"),
        ("NOPE", "LSE", "r", "w", "NOPE is not held in the account"),
    ],
)
def test_the_store_refuses_a_correction_that_does_not_fit(
    store, symbol, market, reason, who, message
):
    snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": "LSE"})
    with pytest.raises(StoreError, match=message):
        store.add_market_correction(symbol, market, reason=reason, who=who, corrected_at=at(5))
    assert store.market_corrections() == {}


def test_a_us_correction_needs_a_holding_in_dollars(store):
    bad_snapshot(store, "AAPL.US", "GBP", "LSE")  # held in GBP: no market fits it
    with pytest.raises(StoreError, match="US shares are priced in USD"):
        store.add_market_correction("AAPL.US", "US", reason="r", who="w", corrected_at=at(5))


def correction_row(**changes) -> dict:
    row = {
        "symbol": "XYZ",
        "currency": "GBP",
        "old_market": "US",
        "new_market": "LSE",
        "reason": "r",
        "corrected_at": at(5).isoformat(timespec="microseconds"),
        "who": "w",
    }
    return row | changes


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"new_market": "US"}, "does not fit the symbol or its currency"),
        ({"symbol": "AAPL.US", "currency": "USD", "new_market": "LSE"}, "does not fit"),
        ({"symbol": "AAPL.US", "currency": "GBP", "new_market": "US"}, "does not fit"),
        ({"new_market": "NYSE"}, "not in the markets table"),
        ({"new_market": None}, "NOT NULL"),
        ({"reason": " "}, "CHECK"),
        ({"who": ""}, "CHECK"),
    ],
)
def test_the_database_refuses_a_correction_that_does_not_fit(store, changes, message):
    with pytest.raises(sqlite3.IntegrityError, match=message):
        insert(store.conn, "holding_market_corrections", correction_row(**changes))


def test_the_database_accepts_a_fitting_correction(store):
    insert(store.conn, "holding_market_corrections", correction_row())
    insert(
        store.conn,
        "holding_market_corrections",
        correction_row(symbol="AAPL.US", currency="USD", new_market="US", old_market=None),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE holding_market_corrections SET new_market = 'US'",
        "UPDATE holding_market_corrections SET reason = 'other'",
        "DELETE FROM holding_market_corrections",
    ],
)
def test_corrections_are_append_only(store, sql):
    insert(store.conn, "holding_market_corrections", correction_row())
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.conn.execute(sql)


def test_a_snapshot_still_hashes(store):
    a = snapshot(store, (AAPL, XYZ), {"AAPL.US": "US", "XYZ": "LSE"})
    assert hash(a) == hash(store.latest_snapshot())
    assert a == store.latest_snapshot()


def test_a_second_correction_before_the_next_run_records_the_first_as_the_old_market(store):
    bad_snapshot(store, "XYZ", "GBP", "US")
    store.add_market_correction("XYZ", "LSE", reason="a", who="w", corrected_at=at(5))
    second = store.add_market_correction("XYZ", "LSE", reason="b", who="w", corrected_at=at(6))
    assert second.old_market == "LSE"  # the correction in force, newer than the snapshot


def test_a_correction_older_than_the_snapshot_is_not_the_old_market(store):
    snapshot(store, (XYZ,), {"XYZ": None})
    store.add_market_correction("XYZ", "LSE", reason="a", who="w", corrected_at=at(1))
    snapshot(store, (XYZ,), {"XYZ": None}, 2)  # e.g. a later snapshot that stored none
    c = store.add_market_correction("XYZ", "LSE", reason="b", who="w", corrected_at=at(3))
    assert c.old_market is None


def test_an_entry_does_not_read_the_holdings(store, monkeypatch):
    def refuse(symbol):
        raise AssertionError("an entry must not read the holdings")

    monkeypatch.setattr(store, "holding_market", refuse)
    run = store.start_run(at(1))
    c = store.add_candidate(run.id, "XYZ", "GBP", {}, at(2), market="LSE")
    assert (
        store.add_proposal(add_analysis(store, c.id).id, fixture_order(), at(180)).market == "LSE"
    )


# a holding bought through a proposal ------------------------------------------------------


def test_a_bought_holding_takes_the_market_of_the_proposal_it_was_bought_through(store):
    from tests.store.helpers import build_full

    assert store.bought_markets() == {}
    build_full(store)  # XYZ bought through an LSE proposal, filled 20 + 30
    assert store.bought_markets() == {"XYZ": "LSE"}


def test_a_holding_in_the_account_but_not_in_the_snapshot_can_be_corrected(store):
    """Bought (filled) since the last snapshot: it is in the account, so it can be
    corrected; currency and old market come from its proposal."""
    from tests.store.helpers import build_full

    snapshot(store, (AAPL,), {"AAPL.US": "US"})
    build_full(store)
    c = store.add_market_correction("XYZ", "LSE", reason="r", who="w", corrected_at=at(900))
    assert (c.currency, c.old_market, c.new_market) == ("GBP", "LSE", "LSE")
    with pytest.raises(StoreError, match="NOPE is not held"):
        store.add_market_correction("NOPE", "LSE", reason="r", who="w", corrected_at=at(901))


# corrections go by entry order, not the clock -----------------------------------------------


def test_the_latest_correction_is_the_last_entered_not_the_latest_timestamp(store, monkeypatch):
    other = add_third_market(store.conn, monkeypatch)
    snapshot(store, (XYZ,), {"XYZ": "LSE"}, 100)
    first = store.add_market_correction("XYZ", other, reason="a", who="w", corrected_at=at(50))
    assert first.old_market == "LSE"
    # Entered later, but the clock was behind: it is still the latest correction, and the
    # market in force before it was the first correction's.
    second = store.add_market_correction("XYZ", "LSE", reason="b", who="w", corrected_at=at(40))
    assert second.old_market == other
    assert store.market_corrections() == {"XYZ": "LSE"}


# holding market issues: what Home lists under Action needed ------------------------------


def test_a_runs_holding_market_issues_are_kept_append_only(store):
    run = store.start_run(at(0))
    assert store.holding_market_issues(run.id) == {}
    store.add_holding_market_issue(run.id, "XYZ", "XYZ is held in A but listed in B", at(1))
    assert store.holding_market_issues(run.id) == {"XYZ": "XYZ is held in A but listed in B"}
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.conn.execute("UPDATE holding_market_issues SET detail = 'x'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.conn.execute("DELETE FROM holding_market_issues")
    with pytest.raises(StoreError):
        store.add_holding_market_issue(run.id, "XYZ", "  ", at(2))


def test_0013_keeps_the_issues_noted_before_it_as_market_issues(tmp_path):
    conn = connect(tmp_path / "old.db")
    migrate(conn, T0, load_migrations()[:MIGRATION])
    store = Store(conn)
    run = store.start_run(at(0))
    conn.execute(
        "INSERT INTO holding_market_issues (run_id, symbol, detail, noted_at)"
        " VALUES (?, 'XYZ', 'XYZ is held in A but listed in B',"
        " '2026-11-23T09:00:00.000000+00:00')",
        (run.id,),
    )
    assert migrate(conn, T0) == (13, 14, 15)
    assert store.holding_market_issues(run.id) == {"XYZ": "XYZ is held in A but listed in B"}
    assert store.holding_market_issues(run.id, kind="currency") == {}
    conn.close()


def test_a_currency_issue_is_kept_apart_from_market_issues(store):
    """0013: a holding the data source prices in another currency is a "currency"
    issue; market issues, and rows written before 0013, are "market"."""
    run = store.start_run(at(0))
    store.add_holding_market_issue(run.id, "XYZ", "XYZ is held in A but listed in B", at(1))
    store.add_holding_market_issue(
        run.id,
        "ABC",
        "ABC is held in GBP but the data source prices it in USD",
        at(2),
        kind="currency",
    )
    assert store.holding_market_issues(run.id) == {"XYZ": "XYZ is held in A but listed in B"}
    assert store.holding_market_issues(run.id, kind="currency") == {
        "ABC": "ABC is held in GBP but the data source prices it in USD"
    }
    with pytest.raises(StoreError, match="kind"):
        store.add_holding_market_issue(run.id, "XYZ", "x", at(3), kind="other")
    with pytest.raises(StoreError, match="kind"):
        store.holding_market_issues(run.id, kind="other")
    with pytest.raises(StoreError, match="kind"):
        store.latest_holding_market_issues(kind="other")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        store.conn.execute(
            "INSERT INTO holding_market_issues (run_id, symbol, detail, noted_at, kind)"
            " VALUES (?, 'XYZ', 'x', '2026-11-23T09:00:00.000000+00:00', 'other')",
            (run.id,),
        )
