"""T2: the trial database, its budget, the key file and the runner. Offline: the stub
analyst on the committed sample data, and a fixed simulated account in place of T3's."""

from __future__ import annotations

import ast
import hashlib
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.account import day_window, week_window
from finaethrex.risk import AccountState
from finaethrex.store import Store, connect, migrate
from finaethrex.trial import runner as runner_module
from finaethrex.trial.__main__ import REFUSED
from finaethrex.trial.__main__ import main as trial_main
from finaethrex.trial.budget import check_budget, trial_spend
from finaethrex.trial.config import TrialConfig, TrialConfigError, load_trial_config
from finaethrex.trial.db import (
    TRIAL_APPLICATION_ID,
    TrialRefused,
    create_trial_db,
    marker_path,
    open_trial_db,
    read_marker,
    stop_path,
)
from finaethrex.trial.keyfile import KeyFileError, read_key
from finaethrex.trial.runner import run_trial
from tests.pipeline.helpers import AS_OF, CONFIGS, SAMPLE, ZONE, Ticker, run, stub_client

ROOT = Path(__file__).resolve().parent.parent.parent
TRIAL_SRC = ROOT / "src" / "finaethrex" / "trial"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)  # after the copied real run
CFG = TrialConfig(
    starting_cash=Decimal(1000),
    max_cost_per_run=Decimal("3.00"),
    approved_paid_runs=4,
    approved_total_cost=Decimal("12.00"),
    cost_currency="USD",
)
REAL_ONLY = ("orders", "approvals", "fills", "order_events", "account_snapshots")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(path: Path, tables=("orders", "approvals", "fills", "order_events")) -> dict:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    finally:
        conn.close()


@pytest.fixture
def real(tmp_path) -> Path:
    """A real database with one succeeded stub run on the sample data."""
    path = tmp_path / "real" / "finaethrex-real.db"
    path.parent.mkdir()
    conn = connect(str(path))
    migrate(conn, NOW)
    run(Store(conn))
    conn.close()
    return path


@pytest.fixture
def trial(real, tmp_path) -> Path:
    path = tmp_path / "trial" / "finaethrex-trial.db"
    create_trial_db(real, path, now=NOW)
    return path


class FixedAccount:
    """Stands in for T3's simulated account: £1,000 cash, nothing held."""

    def __init__(self, store, marker, config, configs):
        self.store, self.cash = store, config.starting_cash
        self.seen: list[datetime] = []

    def account_state(self, now):
        self.seen.append(now)
        return AccountState(
            cash=self.cash,
            positions=(),
            start_of_day_equity=self.cash,
            pnl_today=Decimal(0),
            placed_today=(),
            placed_this_week=(),
        )

    def describe(self):
        return "fixed £1,000 test account"


def trial_run(db, *, analyst="stub", factory=FixedAccount, client=None, imported=None, **kw):
    return run_trial(
        db,
        data_dir=SAMPLE,
        configs=CONFIGS,
        trial_config=CFG,
        analyst=analyst,
        client=client or (lambda: stub_client()),
        account_factory=factory,
        import_prices=imported or (lambda: None),
        clock=Ticker(NOW),
        as_of=AS_OF,
        rerun=True,  # the real database copied in already ran this as_of
        **kw,
    )


# making the trial database -------------------------------------------------------------


def test_the_copy_is_marked_and_private(real, trial):
    conn = sqlite3.connect(trial)
    assert conn.execute("PRAGMA application_id").fetchone()[0] == TRIAL_APPLICATION_ID
    conn.close()
    marker = read_marker(trial)
    assert marker.last_copied_run_id == 1
    assert marker.source == str(real.resolve())
    assert os.stat(trial).st_mode & 0o777 == 0o600
    assert os.stat(marker_path(trial)).st_mode & 0o777 == 0o600


def test_the_real_database_is_untouched_by_the_copy(real, tmp_path):
    before = sha(real)
    create_trial_db(real, tmp_path / "t.db", now=NOW)
    assert sha(real) == before
    conn = sqlite3.connect(real)
    assert conn.execute("PRAGMA application_id").fetchone()[0] == 0


def test_the_copy_includes_rows_still_in_the_write_ahead_log(tmp_path):
    path = tmp_path / "wal.db"
    writer = connect(str(path))
    migrate(writer, NOW)
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    Store(writer).start_run(NOW)  # committed, still in the -wal file
    assert (tmp_path / "wal.db-wal").stat().st_size > 0
    create_trial_db(path, tmp_path / "copy.db", now=NOW)
    writer.close()
    assert read_marker(tmp_path / "copy.db").last_copied_run_id == 1


def test_a_trial_database_is_never_overwritten(real, trial):
    before = sha(trial)
    with pytest.raises(TrialRefused, match="never overwritten"):
        create_trial_db(real, trial, now=NOW)
    assert sha(trial) == before


def test_a_trial_database_is_never_the_source_of_another(trial, tmp_path):
    with pytest.raises(TrialRefused, match="itself a trial database"):
        create_trial_db(trial, tmp_path / "again.db", now=NOW)


# refusing anything but a trial database -----------------------------------------------


def test_the_runner_refuses_the_real_database_and_writes_nothing(real):
    before, called = sha(real), []
    with pytest.raises(TrialRefused, match="no trial marker"):
        trial_run(real, client=lambda: called.append("client"), imported=lambda: called.append(1))
    assert sha(real) == before and called == []


def test_a_marker_beside_an_unmarked_database_is_refused(real, trial):
    marker_path(real).write_text(marker_path(trial).read_text())
    before = sha(real)
    with pytest.raises(TrialRefused, match="not marked as a trial database"):
        open_trial_db(real)
    assert sha(real) == before


def test_a_marked_database_without_its_marker_is_refused(trial):
    marker_path(trial).unlink()
    with pytest.raises(TrialRefused, match="no trial marker"):
        open_trial_db(trial)


def test_the_command_refuses_the_real_database(real, capsys):
    before = sha(real)
    code = trial_main(["run", "--db", str(real), "--data", str(SAMPLE), "--analyst", "stub"])
    assert code == REFUSED and "no trial marker" in capsys.readouterr().err
    assert sha(real) == before


# no order, approval or fill; no broker ---------------------------------------------------


def test_a_trial_run_writes_nothing_to_the_real_database(real, trial):
    before, rows = sha(real), counts(real)
    done = trial_run(trial)
    assert done.result.run.status.value == "succeeded"
    assert done.result.proposer.passed  # proposals passed the gate: the run did real work
    assert sha(real) == before and counts(real) == rows


def test_a_trial_run_writes_no_order_approval_or_fill_even_to_the_trial(trial):
    rows = counts(trial)
    trial_run(trial)
    assert counts(trial) == rows


def test_the_gate_sees_the_simulated_account_not_the_real_snapshots(trial):
    made = []

    def factory(*a):
        made.append(FixedAccount(*a))
        return made[0]

    done = trial_run(trial, factory=factory)
    assert made[0].seen
    snap = Store(connect(str(trial))).latest_snapshot()
    assert snap.run_id == done.result.run.id and snap.cash == Decimal(1000)


def test_without_a_simulated_account_the_run_is_refused(trial):
    before = sha(trial)
    with pytest.raises(TrialRefused, match="real account snapshots are never used"):
        trial_run(trial, factory=None)
    assert sha(trial) == before


def test_the_trial_code_imports_nothing_from_the_broker():
    for path in TRIAL_SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert not any(n.startswith("finaethrex.broker") for n in names), path


def test_loading_the_trial_loads_no_broker_module():
    code = (
        "import sys, finaethrex.trial.__main__, finaethrex.trial.runner;"
        "bad = [m for m in sys.modules if m.startswith('finaethrex.broker')];"
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)


# the stop file -------------------------------------------------------------------------


def test_after_an_early_stop_every_run_is_refused(trial):
    stop_path(trial).write_text("stopped: fell 15% below its high\n")
    before = sha(trial)
    for analyst in ("live", "stub"):
        with pytest.raises(TrialRefused, match="stopped early"):
            trial_run(trial, analyst=analyst)
    assert sha(trial) == before


# the budget ------------------------------------------------------------------------------


def add_run(store: Store, *, cost=None, failed_at=None, finish=True):
    clock = Ticker(NOW)
    r = store.start_run(clock())
    if cost is not None:
        store.add_analyst_run(
            r.id,
            model="m",
            config_hash="0" * 64,
            config={},
            subjects=0,
            symbols_called=0,
            calls=0,
            input_tokens=0,
            output_tokens=0,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
            estimated_cost=Decimal(cost),
            cost_currency="USD",
            stopped_by=None,
            created_at=clock(),
        )
    if failed_at:
        store.fail_run(r.id, step=failed_at, error="x", at=clock())
    elif finish:
        from finaethrex.store import RunStatus

        store.finish_run(r.id, RunStatus.SUCCEEDED, clock())
    return r


def test_each_run_counts_at_its_estimate_or_at_the_cap(trial):
    store, marker = open_trial_db(trial)
    add_run(store, cost="2.30")
    add_run(store, failed_at="screen")
    add_run(store, failed_at="analyst")
    add_run(store, failed_at="abandoned")
    add_run(store, finish=False)
    spend = trial_spend(store, marker, CFG)
    assert [r.cost for r in spend.runs] == [
        Decimal("2.30"),
        Decimal(0),
        Decimal("3.00"),
        Decimal("3.00"),
        Decimal("3.00"),
    ]
    assert spend.paid_runs == 4


def test_copied_runs_cost_the_trial_nothing(trial):
    store, marker = open_trial_db(trial)
    assert trial_spend(store, marker, CFG).runs == ()


def test_no_fifth_paid_run_without_the_owner(trial):
    store, marker = open_trial_db(trial)
    for _ in range(4):
        add_run(store, cost="0.50")
    with pytest.raises(TrialRefused, match="4 paid runs made, 4 approved: ask the owner"):
        check_budget(store, marker, CFG)


def test_no_run_that_could_pass_the_approved_total(trial):
    store, marker = open_trial_db(trial)
    for cost in ("2.95", "2.95", "2.95"):
        add_run(store, cost=cost)
    check_budget(store, marker, replace_cfg(approved_total_cost=Decimal("11.85")))
    with pytest.raises(TrialRefused, match="past the approved 11.84"):
        check_budget(store, marker, replace_cfg(approved_total_cost=Decimal("11.84")))


def replace_cfg(**kw):
    from dataclasses import replace

    return replace(CFG, **kw)


def test_a_live_run_over_budget_is_refused_before_the_key_is_read(trial):
    store, _ = open_trial_db(trial)
    for _ in range(4):
        add_run(store, cost="1.00")
    store.conn.close()
    read = []
    with pytest.raises(TrialRefused, match="ask the owner"):
        trial_run(trial, analyst="live", client=lambda: read.append("key"))
    assert read == []


def test_a_live_run_gets_the_cost_cap(trial, monkeypatch):
    seen = {}

    def fake_run_weekly(*a, **kw):
        seen.update(kw)
        raise TrialRefused("stop here")

    monkeypatch.setattr(runner_module, "run_weekly", fake_run_weekly)
    with pytest.raises(TrialRefused, match="stop here"):
        trial_run(trial, analyst="live", client=lambda: object())
    assert seen["max_cost"] == Decimal("3.00") and seen["analyst"] == "live"


def test_the_committed_trial_config_is_the_approved_budget():
    cfg = load_trial_config(ROOT / "config" / "trial.toml")
    assert cfg == CFG


@pytest.mark.parametrize(
    "line",
    ["max_cost_per_run = 3.5", 'max_cost_per_run = "-1"', "extra = 1", 'cost_currency = "usd"'],
)
def test_a_bad_trial_config_is_refused(tmp_path, line):
    text = (ROOT / "config" / "trial.toml").read_text()
    key = line.split(" =")[0]
    kept = [ln for ln in text.splitlines() if not ln.startswith(key + " ")]
    (tmp_path / "trial.toml").write_text("\n".join(kept + [line]) + "\n")
    with pytest.raises(TrialConfigError):
        load_trial_config(tmp_path / "trial.toml")


# the key file ---------------------------------------------------------------------------

SECRET = "sk-ant-test-not-a-real-key-0123456789"


def key_file(tmp_path, mode=0o600, text=SECRET + "\n"):
    path = tmp_path / "anthropic.key"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_a_private_key_file_is_read(tmp_path):
    assert read_key(key_file(tmp_path)) == SECRET


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_a_key_file_others_can_read_is_refused_without_showing_the_key(tmp_path, mode):
    with pytest.raises(KeyFileError, match="chmod 600") as info:
        read_key(key_file(tmp_path, mode))
    assert SECRET not in str(info.value)


def test_a_key_file_through_a_link_is_refused(tmp_path):
    target = key_file(tmp_path)
    link = tmp_path / "link.key"
    link.symlink_to(target)
    with pytest.raises(KeyFileError):
        read_key(link)


@pytest.mark.parametrize("text", ["", "\n", "two words\n", SECRET + "\n" + SECRET + "\n"])
def test_a_key_file_must_hold_one_key(tmp_path, text):
    with pytest.raises(KeyFileError, match="the key alone") as info:
        read_key(key_file(tmp_path, text=text))
    assert SECRET not in str(info.value)


def test_the_key_never_reaches_the_environment_or_the_command_line():
    source = (TRIAL_SRC / "__main__.py").read_text()
    assert "ANTHROPIC_API_KEY" not in source and "os.environ" not in source
    assert '"--key"' not in source and "--api-key" not in source


def test_the_timer_units_hold_no_key():
    for path in (ROOT / "deploy" / "trial").iterdir():
        text = path.read_text()
        assert "sk-ant" not in text and "ANTHROPIC_API_KEY" not in text
        assert "Environment=" not in text and "EnvironmentFile" not in text


# windows used by the fake account: imported so a rename breaks this file loudly
assert day_window and week_window and ZONE
