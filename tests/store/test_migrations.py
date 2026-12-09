import sqlite3

import pytest

from finaethrex.store import MigrationError, connect, load_migrations, migrate
from tests.store.helpers import T0

TABLES = {
    "runs",
    "candidates",
    "analyses",
    "proposals",
    "risk_verdicts",
    "approvals",
    "orders",
    "order_events",
    "fills",
    "account_snapshots",
    "screen_runs",
    "analyst_runs",
    "proposer_runs",
    "pipeline_runs",
    "run_failures",
    "markets",
    "holding_market_corrections",
    "holding_market_issues",
    "sign_ins",
    "schema_migrations",
}


def write(folder, files: dict[str, str]):
    for name, sql in files.items():
        (folder / name).write_text(sql)
    return folder


def tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_packaged_migrations_apply_to_an_empty_database():
    conn = connect()
    assert migrate(conn, T0) == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)
    assert tables(conn) == TABLES
    rows = conn.execute(
        "SELECT version, name, sha256, applied_at FROM schema_migrations ORDER BY version"
    ).fetchall()
    packaged = load_migrations()
    assert [r[:3] for r in rows] == [
        (1, "initial", packaged[0].sha256),
        (2, "screen_runs", packaged[1].sha256),
        (3, "closed_runs", packaged[2].sha256),
        (4, "analyst", packaged[3].sha256),
        (5, "proposer", packaged[4].sha256),
        (6, "pipeline", packaged[5].sha256),
        (7, "proposal_expiry", packaged[6].sha256),
        (8, "as_of_order", packaged[7].sha256),
        (9, "fx_rates", packaged[8].sha256),
        (10, "market_dates", packaged[9].sha256),
        (11, "markets", packaged[10].sha256),
        (12, "holding_markets", packaged[11].sha256),
        (13, "holding_issue_kinds", packaged[12].sha256),
        (14, "sign_ins", packaged[13].sha256),
        (15, "sign_in_setup", packaged[14].sha256),
    ]
    assert {r[3] for r in rows} == {"2026-11-23T09:00:00.000000+00:00"}


def test_migrate_is_idempotent(conn):
    assert migrate(conn, T0) == ()
    assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone() == (15,)


def test_connect_sets_the_pragmas(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert conn.execute("PRAGMA recursive_triggers").fetchone() == (1,)


def test_pending_migrations_apply_in_order(tmp_path):
    folder = write(tmp_path, {"0001_a.sql": "CREATE TABLE a (x);"})
    conn = connect()
    assert migrate(conn, T0, load_migrations(folder)) == (1,)
    write(folder, {"0002_b.sql": "CREATE TABLE b (x);", "0003_c.sql": "ALTER TABLE b ADD y;"})
    assert migrate(conn, T0, load_migrations(folder)) == (2, 3)
    assert {"a", "b"} <= tables(conn)


def test_edited_migration_is_detected(tmp_path):
    folder = write(tmp_path, {"0001_a.sql": "CREATE TABLE a (x);"})
    conn = connect()
    migrate(conn, T0, load_migrations(folder))
    write(folder, {"0001_a.sql": "CREATE TABLE a (x, y);"})
    with pytest.raises(MigrationError, match="0001_a was edited"):
        migrate(conn, T0, load_migrations(folder))


def test_database_newer_than_code_is_refused(tmp_path):
    folder = write(tmp_path, {"0001_a.sql": "CREATE TABLE a (x);", "0002_b.sql": "SELECT 1;"})
    conn = connect()
    migrate(conn, T0, load_migrations(folder))
    (folder / "0002_b.sql").unlink()
    with pytest.raises(MigrationError, match=r"does not know: \[2\]"):
        migrate(conn, T0, load_migrations(folder))


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"0001_a.sql": "", "0003_c.sql": ""}, "without gaps"),
        ({"0002_b.sql": ""}, "without gaps"),
        ({"0001_a.sql": "", "0001_b.sql": ""}, "two migration files have number 0001"),
        ({"1_a.sql": ""}, "not named NNNN_name.sql"),
        ({"0001_Bad-Name.sql": ""}, "not named NNNN_name.sql"),
    ],
)
def test_bad_migration_folders_are_refused(tmp_path, files, message):
    with pytest.raises(MigrationError, match=message):
        load_migrations(write(tmp_path, files))


def test_non_sql_files_are_ignored(tmp_path):
    folder = write(tmp_path, {"0001_a.sql": "SELECT 1;", "README.md": "notes"})
    assert [m.version for m in load_migrations(folder)] == [1]


def test_failed_migration_rolls_back_completely(tmp_path):
    folder = write(
        tmp_path,
        {
            "0001_a.sql": "CREATE TABLE a (x);",
            "0002_b.sql": "CREATE TABLE b (x);\nINSERT INTO missing VALUES (1);",
        },
    )
    conn = connect()
    with pytest.raises(MigrationError, match="0002_b failed: no such table: missing"):
        migrate(conn, T0, load_migrations(folder))
    assert "a" in tables(conn)
    assert "b" not in tables(conn)
    assert conn.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]
    assert not conn.in_transaction


def test_migrate_needs_an_aware_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        migrate(connect(), T0.replace(tzinfo=None))


def test_migrate_refuses_a_connection_without_the_pragmas():
    raw = sqlite3.connect(":memory:", isolation_level=None)
    with pytest.raises(MigrationError, match="foreign_keys"):
        migrate(raw, T0)


def test_migrate_refuses_to_run_inside_a_transaction():
    conn = connect()
    conn.execute("BEGIN")
    with pytest.raises(MigrationError, match="open transaction"):
        migrate(conn, T0)


def test_file_database(tmp_path):
    path = tmp_path / "store.db"
    conn = connect(path)
    migrate(conn, T0)
    conn.close()
    reopened = connect(path)
    assert migrate(reopened, T0) == ()
    assert tables(reopened) == TABLES
