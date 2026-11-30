"""python -m finaethrex.pipeline: flags, refusals and exit codes. Offline."""

import io
import sqlite3
from datetime import UTC, datetime

import pytest

from finaethrex.pipeline import WeeklyRun
from finaethrex.pipeline.__main__ import main
from finaethrex.store import RunStatus, Store, connect
from tests.pipeline.helpers import SAMPLE, Ticker


def cli(*argv, environ=None, clock=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), environ=environ or {}, clock=clock or Ticker(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def weekly(db, *extra, environ=None, clock=None):
    return cli(
        "weekly", "--data", str(SAMPLE), "--db", str(db), *extra, environ=environ, clock=clock
    )


def open_store(db) -> Store:
    return Store(connect(db))


def test_stub_run_succeeds_and_says_it_is_a_stub(tmp_path):
    db = tmp_path / "w.db"
    code, out, err = weekly(
        db, "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "100000"
    )
    assert code == 0, err
    assert "as_of 2026-11-27" in out
    assert "run 1 succeeded  [STUB ANALYST: not real AI output]" in out
    assert "proposals 5: 4 passed the risk gate, 1 blocked" in out
    store = open_store(db)
    assert store.get_run(1).status is RunStatus.SUCCEEDED
    assert store.get_pipeline_run(1).analyst == "stub"


def test_analyst_flag_is_required(tmp_path):
    with pytest.raises(SystemExit) as info:
        weekly(tmp_path / "w.db", "--starting-cash", "100000")
    assert info.value.code == 2
    assert not (tmp_path / "w.db").exists()


def test_live_needs_the_api_key_and_writes_nothing(tmp_path):
    db = tmp_path / "w.db"
    code, _, err = weekly(db, "--analyst", "live", "--starting-cash", "100000", environ={})
    assert code == 2
    assert "needs ANTHROPIC_API_KEY" in err
    assert not db.exists()
    code, _, err = weekly(
        db, "--analyst", "live", "--starting-cash", "1", environ={"ANTHROPIC_API_KEY": "  "}
    )
    assert code == 2 and not db.exists()


def test_stub_needs_its_verdict_file(tmp_path):
    data = tmp_path / "empty"
    data.mkdir()
    code, _, err = cli(
        "weekly",
        "--analyst",
        "stub",
        "--data",
        str(data),
        "--db",
        str(tmp_path / "w.db"),
        "--starting-cash",
        "100000",
    )
    assert code == 2
    assert "stub_verdicts.json" in err


def test_starting_cash_is_required_while_there_is_no_snapshot(tmp_path):
    db = tmp_path / "w.db"
    code, _, err = weekly(db, "--analyst", "stub", "--as-of", "2026-11-27")
    assert code == 2
    assert "pass --starting-cash" in err
    assert open_store(db).open_runs() == ()
    assert open_store(db).conn.execute("SELECT count(*) FROM runs").fetchone() == (0,)


def test_starting_cash_is_ignored_once_there_is_a_snapshot(tmp_path):
    db = tmp_path / "w.db"
    clock = Ticker()
    assert (
        weekly(
            db,
            "--analyst",
            "stub",
            "--as-of",
            "2026-11-26",
            "--starting-cash",
            "100000",
            clock=clock,
        )[0]
        == 0
    )
    code, _, err = weekly(
        db, "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "5", clock=clock
    )
    assert code == 0, err
    assert "--starting-cash is ignored" in err
    snap = open_store(db).latest_snapshot()
    assert snap.cash == 100000  # from the first snapshot, not the ignored flag


@pytest.mark.parametrize("cash", ["0", "-5", "1e5", "abc"])
def test_starting_cash_must_be_a_positive_plain_amount(tmp_path, cash):
    with pytest.raises(SystemExit):
        weekly(tmp_path / "w.db", "--analyst", "stub", "--starting-cash", cash)


def test_second_run_for_the_same_as_of_is_refused_without_rerun(tmp_path):
    db = tmp_path / "w.db"
    clock = Ticker()
    args = ("--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "100000")
    assert weekly(db, *args, clock=clock)[0] == 0
    code, _, err = weekly(db, *args, clock=clock)
    assert code == 2
    assert "pass --rerun" in err
    assert weekly(db, *args, "--rerun", clock=clock)[0] == 0


def test_default_as_of_is_the_last_trading_day(tmp_path):
    sunday = Ticker(datetime(2026, 11, 29, 12, 0, tzinfo=UTC))
    code, out, err = weekly(
        tmp_path / "w.db", "--analyst", "stub", "--starting-cash", "100000", clock=sunday
    )
    assert code == 0, err
    assert "as_of 2026-11-27" in out


def test_a_failed_step_exits_1(tmp_path):
    data = tmp_path / "bad"
    data.mkdir()
    (data / "manifest.json").write_text('{"symbols": {}}')
    (data / "stub_verdicts.json").write_text("{}")
    db = tmp_path / "w.db"
    code, _, err = cli(
        "weekly",
        "--analyst",
        "stub",
        "--data",
        str(data),
        "--db",
        str(db),
        "--as-of",
        "2026-11-27",
        "--starting-cash",
        "100000",
    )
    assert code == 1
    assert "failed at step universe" in err
    store = open_store(db)
    assert store.get_run(1).status is RunStatus.FAILED
    assert store.get_run_failure(1).step == "universe"


def test_a_failure_to_record_a_failure_exits_1_with_both_errors(tmp_path, monkeypatch):
    def boom(self):
        raise RuntimeError("injected failure")

    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(WeeklyRun, "analyst", boom)
    monkeypatch.setattr(Store, "fail_run", locked)
    code, _, err = weekly(
        tmp_path / "w.db", "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "1000"
    )
    assert code == 1
    assert "injected failure" in err and "database is locked" in err
    assert "Traceback" not in err


def test_a_store_error_when_starting_exits_2_without_a_traceback(tmp_path, monkeypatch):
    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "start_run", locked)
    code, _, err = weekly(
        tmp_path / "w.db", "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "1000"
    )
    assert code == 2
    assert "refused" in err and "database is locked" in err
    assert open_store(tmp_path / "w.db").open_runs() == ()


def test_abandon_command(tmp_path):
    db = tmp_path / "w.db"
    clock = Ticker()
    weekly(
        db, "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "100000", clock=clock
    )
    store = open_store(db)
    store.start_run(clock())
    store.conn.close()

    code, out, _ = cli("abandon", "--run", "2", "--db", str(db), clock=clock)
    assert code == 0
    assert "run 2 closed as failed (abandoned)" in out
    assert open_store(db).get_run_failure(2).step == "abandoned"

    for run_id in ("1", "2"):  # succeeded, then already failed
        code, _, err = cli("abandon", "--run", run_id, "--db", str(db), clock=clock)
        assert code == 2
        assert "is not open" in err
    assert open_store(db).get_run(1).status is RunStatus.SUCCEEDED


def test_a_database_that_cannot_be_opened_exits_2_without_a_traceback(tmp_path):
    db = tmp_path / "no-such-dir" / "w.db"
    code, _, err = weekly(db, "--analyst", "stub", "--as-of", "2026-11-27", "--starting-cash", "1")
    assert code == 2
    assert "refused" in err and "Traceback" not in err


def test_live_without_the_anthropic_package_exits_2(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_anthropic(name, *args, **kwargs):
        if name == "finaethrex.analyst.anthropic_client":
            raise ImportError("No module named 'anthropic'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_anthropic)
    db = tmp_path / "w.db"
    code, _, err = weekly(
        db, "--analyst", "live", "--starting-cash", "1", environ={"ANTHROPIC_API_KEY": "k"}
    )
    assert code == 2
    assert "anthropic" in err and "Traceback" not in err
    assert not db.exists()


def test_abandon_with_a_database_that_cannot_be_opened_exits_2(tmp_path):
    code, _, err = cli("abandon", "--run", "1", "--db", str(tmp_path / "no-such-dir" / "w.db"))
    assert code == 2
    assert "refused" in err
