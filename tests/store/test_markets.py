"""Migration 0011: the market of each candidate and proposal, and its triggers.

The market is set once by the data layer and copied; the store never works it out from
the symbol. The markets table lists each market's suffix and required currency; the
triggers look a row's market up there and only check that the symbol and currency agree.
Adding a market is one INSERT in a new migration plus the matching markets.MARKETS entry
in the same PR (the screener and data layer check manifests without the database);
test_the_markets_table_equals_the_python_markets enforces that.
"""

import shutil
import sqlite3
from decimal import Decimal
from importlib import resources

import pytest

from finaethrex.markets import MARKETS
from finaethrex.store import Store, StoreError, connect, load_migrations, migrate
from tests.store.helpers import CHAIN, T0, at, build_proposal, exit_order, fixture_order

MIGRATION = "0011_markets.sql"
PREVIOUS = 10  # the last migration before this one


def migration_sql() -> str:
    return (resources.files("finaethrex.store") / "migrations" / MIGRATION).read_text()


def insert(conn: sqlite3.Connection, table: str, values: dict) -> None:
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values()))


def candidate_row(run_id: int, symbol: str, currency: str, market) -> dict:
    return {
        "run_id": run_id,
        "symbol": symbol,
        "currency": currency,
        "scores_json": "{}",
        "created_at": "2026-11-23T09:01:00.000000+00:00",
        "market": market,
    }


def add_analysis(store: Store, candidate_id: int):
    a = CHAIN["analysis"]
    return store.add_analysis(
        candidate_id,
        model=a["model"],
        prompt=a["prompt"],
        response=a["response"],
        verdict=a["verdict"],
        confidence=Decimal(a["confidence"]),
        thesis=a["thesis"],
        invalidation=a["invalidation"],
        created_at=at(120),
    )


def proposal_row(store: Store, order, **values) -> dict:
    row = store._proposal_values(order, at(180))
    row.update(values)
    return row


# the migration -----------------------------------------------------------------------


def test_the_migration_is_number_11_and_follows_market_dates():
    names = [(m.version, m.name) for m in load_migrations()]
    assert names[PREVIOUS - 1 : PREVIOUS + 1] == [(10, "market_dates"), (11, "markets")]


def test_the_markets_table_equals_the_python_markets(conn):
    """markets.MARKETS (the store's own check) and the table (the triggers') must not
    drift: adding a market to one fails here until the other has it too."""
    rows = conn.execute(
        "SELECT code, suffix, required_currency, name FROM markets ORDER BY code"
    ).fetchall()
    assert [r[:3] for r in rows] == [
        (m.code, m.suffix, m.currency if m.currency_required else "")
        for m in sorted(MARKETS.values(), key=lambda m: m.code)
    ]
    assert all(r[3] for r in rows)  # every market has a name


def test_the_new_columns_have_no_hard_coded_market_list():
    assert "IN ('LSE'" not in migration_sql()


# the markets table -------------------------------------------------------------------

XETRA = {"code": "XETRA", "suffix": ".DE", "required_currency": "EUR", "name": "Xetra"}


def test_a_market_name_may_change(conn):
    conn.execute("UPDATE markets SET name = 'London' WHERE code = 'LSE'")
    assert conn.execute("SELECT name FROM markets WHERE code = 'LSE'").fetchone() == ("London",)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE markets SET code = 'LON' WHERE code = 'LSE'",
        "UPDATE markets SET suffix = '.L' WHERE code = 'LSE'",
        "UPDATE markets SET required_currency = 'GBP' WHERE code = 'LSE'",
        "UPDATE markets SET suffix = '' WHERE code = 'US'",
        "DELETE FROM markets WHERE code = 'US'",
        "INSERT OR REPLACE INTO markets VALUES ('US', '.US', '', 'US')",
    ],
)
def test_a_markets_code_suffix_and_currency_are_append_only(conn, sql):
    with pytest.raises(sqlite3.IntegrityError, match="markets: "):
        conn.execute(sql)


@pytest.mark.parametrize(
    "changes",
    [
        {"code": "LSE"},  # the primary key
        {"code": ""},
        {"code": "xetra"},
        {"code": None},
        {"suffix": ".US"},  # another market's suffix
        {"suffix": "DE"},
        {"suffix": "."},
        {"suffix": ".de"},
        {"suffix": None},
        {"required_currency": "eur"},
        {"required_currency": "EURO"},
        {"name": ""},
    ],
)
def test_a_bad_market_row_is_refused(conn, changes):
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn, "markets", XETRA | changes)


def test_a_second_market_without_a_suffix_is_allowed(conn):
    insert(conn, "markets", XETRA | {"suffix": "", "required_currency": ""})


def test_a_new_market_row_is_accepted_with_no_other_schema_change(store):
    insert(store.conn, "markets", XETRA)
    run, analysis = analysis_chain(store)
    insert(store.conn, "candidates", candidate_row(run.id, "SAP.DE", "EUR", "XETRA"))
    exit_row = proposal_row(
        store, exit_order("SAP.DE", 10, "EUR"), source="manual", reason="x", market="XETRA"
    )
    insert(store.conn, "proposals", exit_row)
    # a proposal from its analysis takes XETRA from the candidate, through the store
    (sap,) = [c for c in store.get_candidates(run.id) if c.symbol == "SAP.DE"]
    sap_analysis = add_analysis(store, sap.id)
    order = fixture_order(symbol="SAP.DE", currency="EUR")
    assert store.add_proposal(sap_analysis.id, order, at(180)).market == "XETRA"
    # its rules hold: a .DE symbol is not London's, and Xetra needs EUR and its suffix
    for symbol, currency, market in [
        ("SAP.DE", "EUR", "LSE"),
        ("SAP", "EUR", "XETRA"),
        ("BMW.DE", "GBP", "XETRA"),
        ("BMW.US", "USD", "XETRA"),
    ]:
        with pytest.raises(sqlite3.IntegrityError, match="does not fit"):
            insert(store.conn, "candidates", candidate_row(run.id, symbol, currency, market))


def test_the_migration_applies_to_a_copy_of_a_database_at_the_previous_number(tmp_path):
    """Old rows keep NULL (append-only, not backfilled); the migration is recorded with
    its hash and checked on the next start."""
    old_path = tmp_path / "old.db"
    old = connect(old_path)
    migrate(old, T0, load_migrations()[:PREVIOUS])
    store = Store(old)
    run = store.start_run(at(0))
    old.execute(
        "INSERT INTO candidates (run_id, symbol, currency, scores_json, created_at)"
        " VALUES (?, 'XYZ', 'GBP', '{}', '2026-11-23T09:01:00.000000+00:00')",
        (run.id,),
    )
    candidate_id = old.execute("SELECT id FROM candidates").fetchone()[0]
    analysis = add_analysis(store, candidate_id)
    assert "market" not in {r[1] for r in old.execute("PRAGMA table_info(candidates)")}
    # The code of today cannot read a proposal back from the old schema, so the old
    # manual exit is written as the old code wrote it: every column but market.
    insert(
        old, "proposals", proposal_row(store, exit_order("AAPL", 10), source="manual", reason="x")
    )
    (exit_id,) = old.execute("SELECT id FROM proposals").fetchone()
    old.close()

    copy_path = tmp_path / "copy.db"
    shutil.copy(old_path, copy_path)
    conn = connect(copy_path)
    assert migrate(conn, T0, load_migrations()[: PREVIOUS + 1]) == (11,)
    assert migrate(conn, T0, load_migrations()[: PREVIOUS + 1]) == ()  # applied once, checked
    (sha,) = conn.execute("SELECT sha256 FROM schema_migrations WHERE version = 11").fetchone()
    assert sha == load_migrations()[10].sha256

    store = Store(conn)
    assert store.get_candidate(candidate_id).market is None
    assert store.trace(exit_id).proposal.market is None  # an exit outside any run

    # An old candidate has no market, so a new proposal from its analysis is refused:
    # the store copies the candidate's market and the trigger wants one.
    with pytest.raises(StoreError, match=r"candidate \d+ \(XYZ\) predates markets"):
        store.add_proposal(analysis.id, fixture_order(), at(300))

    # the copied original is untouched
    original = connect(old_path)
    assert original.execute("SELECT max(version) FROM schema_migrations").fetchone() == (10,)
    original.close()
    conn.close()


# candidates --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("symbol", "currency", "market"),
    [("XYZ", "GBP", "LSE"), ("CPG", "USD", "LSE"), ("AAPL.US", "USD", "US")],
)
def test_a_candidate_that_fits_its_market_is_written(store, symbol, currency, market):
    run = store.start_run(T0)
    c = store.add_candidate(run.id, symbol, currency, {}, at(1), market=market)
    assert c.market == market
    assert store.get_candidate(c.id).market == market
    assert store.get_candidates(run.id) == (c,)


@pytest.mark.parametrize(
    ("symbol", "currency", "market", "message"),
    [
        ("XYZ", "GBP", None, "candidates: market is required"),
        ("BA.US", "USD", "LSE", "candidates: the market does not fit"),
        ("AAPL", "USD", "US", "candidates: the market does not fit"),
        ("AAPL.US", "GBP", "US", "candidates: the market does not fit"),
        ("XYZ", "GBP", "NYSE", "candidates: the market is not in the markets table"),
        ("XYZ", "GBP", "lse", "candidates: the market is not in the markets table"),
        ("XYZ", "GBP", "", "candidates: the market is not in the markets table"),
        ("X.US.L", "GBP", "LSE", None),  # ends in neither: London, as Python agrees
        ("x.us", "USD", "LSE", None),  # suffixes are compared exactly, not like LIKE
        ("XUS", "USD", "LSE", None),  # "US" without the dot is not the suffix
    ],
)
def test_the_database_refuses_a_candidate_that_does_not_fit(
    store, symbol, currency, market, message
):
    """Written straight to the database, past the store's own checks. A None message
    means the row fits and is written."""
    run = store.start_run(T0)
    row = candidate_row(run.id, symbol, currency, market)
    if message is None:
        insert(store.conn, "candidates", row)
        return
    with pytest.raises(sqlite3.IntegrityError, match=message):
        insert(store.conn, "candidates", row)


@pytest.mark.parametrize(
    ("symbol", "currency", "market", "message"),
    [
        ("XYZ", "GBP", None, "market"),
        ("XYZ", "GBP", "", "market"),
        ("BA.US", "USD", "LSE", r"ends in \.US, so its market must be US"),
        ("AAPL", "USD", "US", r"must end in \.US"),
        ("AAPL.US", "GBP", "US", "US shares are priced in USD"),
        ("XYZ", "GBP", "NYSE", "must be one of LSE, US"),
    ],
)
def test_the_store_refuses_a_candidate_that_does_not_fit(store, symbol, currency, market, message):
    run = store.start_run(T0)
    with pytest.raises(StoreError, match=message):
        store.add_candidate(run.id, symbol, currency, {}, at(1), market=market)
    assert store.get_candidates(run.id) == ()


def test_add_candidate_needs_the_market_by_keyword(store):
    run = store.start_run(T0)
    with pytest.raises(TypeError, match="market"):
        store.add_candidate(run.id, "XYZ", "GBP", {}, at(1))


# proposals ---------------------------------------------------------------------------


def test_a_proposal_from_an_analysis_takes_its_candidates_market(store):
    chain = build_proposal(store)
    assert chain.candidate.market == "LSE"
    assert chain.proposal.market == "LSE"
    assert store.get_proposals(chain.run.id)[0].market == "LSE"
    assert store.trace(chain.proposal.id).proposal.market == "LSE"


def test_a_us_proposal_takes_the_us_market(store):
    run = store.start_run(T0)
    candidate = store.add_candidate(run.id, "AAPL.US", "USD", {}, at(60), market="US")
    analysis = add_analysis(store, candidate.id)
    order = fixture_order(symbol="AAPL.US", currency="USD")
    assert store.add_proposal(analysis.id, order, at(180)).market == "US"


def analysis_chain(store: Store):
    run = store.start_run(T0)
    candidate = store.add_candidate(run.id, "XYZ", "GBP", {}, at(60), market="LSE")
    return run, add_analysis(store, candidate.id)


@pytest.mark.parametrize("market", [None, "US"])
def test_the_database_refuses_an_analysis_proposal_without_its_candidates_market(store, market):
    """The candidate is LSE. The fits trigger is dropped here so that this test shows the
    analysis trigger refuses a forged market on its own."""
    run, analysis = analysis_chain(store)
    store.conn.execute("DROP TRIGGER proposals_market_fits")
    row = proposal_row(
        store,
        fixture_order(),
        run_id=run.id,
        analysis_id=analysis.id,
        source="analysis",
        market=market,
    )
    with pytest.raises(sqlite3.IntegrityError, match="has its candidate's market"):
        insert(store.conn, "proposals", row)


def test_an_analysis_proposal_with_an_unknown_analysis_names_the_foreign_key(store):
    """The market trigger leaves a missing or unknown analysis_id to the CHECK and the
    foreign key, so their errors name the real fault."""
    run, _ = analysis_chain(store)
    row = proposal_row(
        store, fixture_order(), run_id=run.id, analysis_id=999, source="analysis", market="LSE"
    )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert(store.conn, "proposals", row)


def test_the_database_accepts_an_analysis_proposal_with_its_candidates_market(store):
    run, analysis = analysis_chain(store)
    row = proposal_row(
        store, fixture_order(), run_id=run.id, analysis_id=analysis.id, source="analysis"
    )
    insert(store.conn, "proposals", row | {"market": "LSE"})
    assert store.get_proposals(run.id)[0].market == "LSE"


@pytest.mark.parametrize(
    ("symbol", "currency", "market"),
    [("BA.US", "USD", "LSE"), ("AAPL", "USD", "US"), ("AAPL.US", "GBP", "US")],
)
def test_the_database_refuses_an_exit_whose_market_does_not_fit(store, symbol, currency, market):
    row = proposal_row(
        store,
        exit_order(symbol, 10, currency),
        source="manual",
        reason="x",
        market=market,
    )
    with pytest.raises(sqlite3.IntegrityError, match="proposals: the market does not fit"):
        insert(store.conn, "proposals", row)


@pytest.mark.parametrize("market", ["NYSE", "lse", ""])
def test_the_database_refuses_a_proposal_in_a_market_not_in_the_table(store, market):
    row = proposal_row(store, exit_order("AAPL", 10), source="manual", reason="x", market=market)
    with pytest.raises(sqlite3.IntegrityError, match="proposals: the market is not in the markets"):
        insert(store.conn, "proposals", row)


@pytest.mark.parametrize(
    ("symbol", "currency", "market"),
    [("AAPL", "GBP", "LSE"), ("AAPL.US", "USD", "US"), ("AAPL", "GBP", None)],
)
def test_the_database_accepts_an_exit_whose_market_fits_or_is_unknown(
    store, symbol, currency, market
):
    order = exit_order(symbol, 10, currency)
    row = proposal_row(store, order, source="manual", reason="x", market=market)
    insert(store.conn, "proposals", row)


def test_an_exit_of_a_symbol_no_snapshot_holds_has_no_market(store):
    """From 0012 the store fills an exit's market from its holding
    (tests/store/test_holding_markets.py); with no snapshot there is none."""
    p = store.add_exit_proposal(exit_order("AAPL", 10), at(0), source="manual", reason="x")
    assert p.market is None


# the existing guards still hold ------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE candidates SET market = 'US'",
        "UPDATE candidates SET market = NULL",
        "DELETE FROM candidates",
        "UPDATE proposals SET market = 'US'",
        "UPDATE proposals SET market = NULL",
        "DELETE FROM proposals",
    ],
)
def test_the_market_columns_are_append_only(store, sql):
    build_proposal(store)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.conn.execute(sql)


def test_a_finished_run_takes_no_more_candidates(store):
    run = store.start_run(T0)
    store.finish_run(run.id, "failed", at(10))
    with pytest.raises(StoreError, match="candidates: the run has finished"):
        store.add_candidate(run.id, "XYZ", "GBP", {}, at(20), market="LSE")
