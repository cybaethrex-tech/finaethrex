"""``finaethrex-correct-market``: writes one correction row, or refuses and writes none."""

from decimal import Decimal

import pytest

from finaethrex.store import Store, connect, migrate
from finaethrex.store.codec import encode_json
from finaethrex.store.correct_market import main
from tests.store.helpers import T0


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "f.db"
    conn = connect(path)
    migrate(conn, T0)
    item = {"symbol": "WNDL", "qty": 10, "last_price": Decimal("5"), "currency": "GBP"}
    conn.execute(
        "INSERT INTO account_snapshots (taken_at, currency, cash, equity, positions_json)"
        " VALUES (?, 'GBP', '1', '1', ?)",
        (T0.isoformat(timespec="microseconds"), encode_json([item | {"market": "US"}], "p")),
    )
    conn.close()
    return path


def rows(path):
    conn = connect(path)
    try:
        return Store(conn).get_market_corrections("WNDL")
    finally:
        conn.close()


def test_the_command_writes_one_correction_and_says_what_it_did(db, capsys):
    code = main(
        [
            "--db",
            str(db),
            "--symbol",
            "WNDL",
            "--market",
            "LSE",
            "--reason",
            "London line",
            "--who",
            "owner",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "WNDL" in out and "US -> LSE" in out and "London line" in out and "owner" in out
    (c,) = rows(db)
    assert (c.old_market, c.new_market, c.reason, c.who) == ("US", "LSE", "London line", "owner")


def test_the_command_refuses_a_market_that_does_not_fit(db, capsys):
    code = main(["--db", str(db), "--symbol", "WNDL", "--market", "US", "--reason", "x"])
    assert code != 0
    assert "refused" in capsys.readouterr().err
    assert rows(db) == ()


def test_the_command_needs_a_reason(db):
    with pytest.raises(SystemExit):
        main(["--db", str(db), "--symbol", "WNDL", "--market", "LSE"])
    assert rows(db) == ()


def test_the_command_does_not_create_a_database(tmp_path, capsys):
    missing = tmp_path / "none.db"
    code = main(["--db", str(missing), "--symbol", "X", "--market", "LSE", "--reason", "r"])
    assert code != 0 and not missing.exists()


def test_without_a_user_name_the_command_asks_for_who(db, capsys, monkeypatch):
    def no_user():
        raise OSError("no user name")

    monkeypatch.setattr("getpass.getuser", no_user)
    code = main(["--db", str(db), "--symbol", "WNDL", "--market", "LSE", "--reason", "r"])
    assert code == 2
    assert "--who" in capsys.readouterr().err
    assert rows(db) == ()


def test_the_command_refuses_cleanly_when_the_database_cannot_be_migrated(db, capsys):
    conn = connect(db)
    conn.execute("UPDATE schema_migrations SET sha256 = ? WHERE version = 1", ("0" * 64,))
    conn.close()
    code = main(["--db", str(db), "--symbol", "WNDL", "--market", "LSE", "--reason", "r"])
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("refused:") and "Traceback" not in err


def test_the_command_accepts_a_holding_bought_since_the_last_snapshot(db, capsys):
    from tests.store.helpers import build_full

    conn = connect(db)
    build_full(Store(conn))  # XYZ filled after the snapshot, which holds only WNDL
    conn.close()
    code = main(
        ["--db", str(db), "--symbol", "XYZ", "--market", "LSE", "--reason", "r", "--who", "owner"]
    )
    assert code == 0, capsys.readouterr().err
    assert "corrected XYZ (GBP): market LSE -> LSE" in capsys.readouterr().out
