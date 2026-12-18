"""T2: the trial database, its budget, the key file and the runner. Offline: the stub
analyst on the committed sample data, and a fixed simulated account in place of T3's."""

from __future__ import annotations

import ast
import hashlib
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.account import day_window, week_window
from finaethrex.risk import AccountState
from finaethrex.store import Store, connect, migrate
from finaethrex.trial import runner as runner_module
from finaethrex.trial.__main__ import REFUSED
from finaethrex.trial.__main__ import main as trial_main
from finaethrex.trial.budget import BudgetSpent, check_budget, trial_spend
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
LEDGER = ROOT / "config" / "ledger.toml"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)  # the day after the copied real run
SAME_DAY = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)  # the copied run's own day
CFG = TrialConfig(
    starting_cash=Decimal(1000),
    max_cost_per_run=Decimal("3.00"),
    approved_paid_runs=4,
    approved_total_cost=Decimal("12.00"),
    cost_currency="USD",
    paid_run_dates=(NOW.date(),),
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

    def __init__(self, store, marker, setup, provider):
        self.store, self.cash = store, setup.starting_cash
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


def trial_run(
    db,
    *,
    analyst="stub",
    factory=FixedAccount,
    client=None,
    imported=None,
    clock=None,
    cfg=CFG,
    **kw,
):
    return run_trial(
        db,
        data_dir=SAMPLE,
        configs=CONFIGS,
        trial_config=cfg,
        analyst=analyst,
        client=client or (lambda: stub_client()),
        account_factory=factory,
        import_prices=imported or (lambda: None),
        clock=clock or Ticker(NOW),
        ledger_config=LEDGER,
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


def add_run(store: Store, *, cost=None, failed_at=None, finish=True, calls=1):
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
            calls=calls,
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


WEEKLY = (date(2026, 12, 22), date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12))


def test_the_committed_trial_config_is_the_approved_budget():
    """Trial 2 (owner, 11 Dec 2026): £10,000, and the first trial's budget less run 1's
    $2.241232: 3 paid runs and $9.758768. Then (owner, 13 Dec 2026) 4 weekly runs on
    Tuesdays and $12 more."""
    cfg = load_trial_config(ROOT / "config" / "trial.toml")
    assert cfg == TrialConfig(
        starting_cash=Decimal(10000),
        max_cost_per_run=Decimal("3.00"),
        approved_paid_runs=3 + 4,
        approved_total_cost=Decimal("21.758768"),
        cost_currency="USD",
        paid_run_dates=WEEKLY,
    )
    assert Decimal(12) - Decimal("2.241232") + Decimal(12) == cfg.approved_total_cost
    assert all(d.weekday() == 1 for d in cfg.paid_run_dates)


@pytest.mark.parametrize(
    ("dates", "message"),
    [
        ((date(2026, 12, 1),), "29 Nov 2026 is not an approved paid-run date; the next is 1 Dec"),
        ((date(2026, 11, 24),), "no approved paid-run date is left: ask the owner"),
        ((), "no approved paid-run date is left"),
    ],
)
def test_a_live_run_on_another_day_is_refused_before_the_key_is_read(trial, dates, message):
    read = []
    with pytest.raises(BudgetSpent, match=message):
        trial_run(
            trial,
            analyst="live",
            client=lambda: read.append("key"),
            cfg=replace_cfg(paid_run_dates=dates),
        )
    assert read == []


def test_an_approved_date_has_one_paid_run_only(trial):
    store, _ = open_trial_db(trial)
    run_id = add_run(store, cost="0.50")
    store.conn.close()
    read = []
    with pytest.raises(BudgetSpent, match="was already today's paid run"):
        trial_run(trial, analyst="live", client=lambda: read.append("key"))
    assert read == [], run_id


@pytest.mark.parametrize(
    "dates", ['["2026-12-22"]', "[2026-12-29, 2026-12-22]", "[2026-12-22, 2026-12-22]", "4"]
)
def test_paid_run_dates_must_be_dates_in_order(tmp_path, dates):
    text = (ROOT / "config" / "trial.toml").read_text()
    path = tmp_path / "trial.toml"
    path.write_text(text[: text.index("paid_run_dates")] + f"paid_run_dates = {dates}\n")
    with pytest.raises(TrialConfigError, match="paid_run_dates"):
        load_trial_config(path)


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


def live_args(tmp_path, key):
    from finaethrex.trial.__main__ import parser

    return parser().parse_args(
        ["run", "--db", "x", "--data", "y", "--analyst", "live", "--key-file", str(key)]
    )


def test_the_key_comes_from_the_file_not_the_environment(tmp_path, monkeypatch):
    from finaethrex.trial.__main__ import ANTHROPIC_API, _client_factory

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-the-wrong-one")
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_LOG"):
        monkeypatch.delenv(name, raising=False)
    client = _client_factory(live_args(tmp_path, key_file(tmp_path)), CONFIGS)()
    sdk = client._client
    assert sdk.api_key == SECRET
    assert str(sdk.base_url).rstrip("/") == ANTHROPIC_API


@pytest.mark.parametrize("name", ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_LOG"])
def test_sdk_settings_in_the_environment_are_refused_before_the_key_is_read(
    tmp_path, monkeypatch, name
):
    from finaethrex.trial.__main__ import _client_factory

    monkeypatch.setenv(name, "https://elsewhere.example")
    with pytest.raises(TrialRefused, match=f"{name} is set"):
        _client_factory(live_args(tmp_path, tmp_path / "absent.key"), CONFIGS)()


def test_there_is_no_option_to_give_the_key_itself():
    from finaethrex.trial.__main__ import parser

    with pytest.raises(SystemExit):
        parser().parse_args(["run", "--db", "x", "--data", "y", "--analyst", "live", "--key", "k"])
    # Not taken as an abbreviation of --key-file, either: the key would be read as a
    # path and shown in the error.


def test_the_timer_runs_at_0630_london_tuesday_to_saturday():
    timer = (ROOT / "deploy" / "trial" / "finaethrex-trial.timer").read_text().splitlines()
    assert "OnCalendar=Tue..Sat *-*-* 06:30:00 Europe/London" in timer
    assert "Persistent=true" in timer
    service = (ROOT / "deploy" / "trial" / "finaethrex-trial.service").read_text()
    assert "--key-file %h/.config/finaethrex/anthropic.key" in service
    assert "Restart=no" in service


def test_the_timer_units_hold_no_key():
    for path in (ROOT / "deploy" / "trial").iterdir():
        text = path.read_text()
        assert "sk-ant" not in text and "ANTHROPIC_API_KEY" not in text
        assert "Environment=" not in text and "EnvironmentFile" not in text


# windows used by the fake account: imported so a rename breaks this file loudly
assert day_window and week_window and ZONE


# round 1 review --------------------------------------------------------------------------


class AlwaysTimesOut:
    def complete(self, request):
        from finaethrex.analyst import TransportError

        raise TransportError("read timed out", timeout=True)


def test_a_run_whose_calls_all_timed_out_counts_at_the_cap(trial):
    done = trial_run(trial, analyst="live", client=lambda: AlwaysTimesOut())
    assert done.result.analyst.estimated_cost == 0  # no usage was reported
    store, marker = open_trial_db(trial)
    (only,) = trial_spend(store, marker, CFG).runs
    assert only.paid and only.cost == Decimal("3.00") and "transport" in only.why


def test_a_run_that_made_calls_is_paid_even_at_no_cost(trial):
    store, marker = open_trial_db(trial)
    add_run(store, cost="0", calls=2)
    add_run(store, cost="0", calls=0)
    assert [r.paid for r in trial_spend(store, marker, CFG).runs] == [True, False]


@pytest.mark.parametrize("step", ["snapshot", "proposer"])
def test_a_run_failing_after_the_analyst_counts_at_its_estimate(trial, step):
    store, marker = open_trial_db(trial)
    add_run(store, cost="2.10", failed_at=step)
    (only,) = trial_spend(store, marker, CFG).runs
    assert only.cost == Decimal("2.10") and only.paid


def test_the_trial_never_reads_the_real_accounts_holdings(trial, monkeypatch):
    real_markets = {"WNDL": "US"}
    snap = Store(connect(str(trial))).latest_snapshot()
    from dataclasses import replace

    copied = replace(snap, markets=real_markets)  # the real account's, run 1
    monkeypatch.setattr(Store, "latest_snapshot", lambda self: copied)
    monkeypatch.setattr(Store, "bought_markets", lambda self: real_markets)
    monkeypatch.setattr(Store, "market_corrections", lambda self: real_markets)
    result = trial_run(trial).result
    assert result.stored_markets == {}
    assert result.bought_markets == {} and result.corrections == {}


def test_a_second_run_at_the_same_time_is_refused(trial):
    import fcntl

    lock = trial.with_name(trial.name + ".trial-lock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        with pytest.raises(TrialRefused, match="another trial run is in progress"):
            trial_run(trial)
    finally:
        os.close(fd)


def test_a_budget_in_another_currency_is_refused(trial):
    with pytest.raises(TrialRefused, match="prices are in USD"):
        run_trial(
            trial,
            data_dir=SAMPLE,
            configs=CONFIGS,
            trial_config=replace_cfg(cost_currency="GBP"),
            analyst="stub",
            client=lambda: stub_client(),
            account_factory=FixedAccount,
            import_prices=lambda: None,
            clock=Ticker(NOW),
            ledger_config=LEDGER,
        )


def test_a_failed_copy_leaves_nothing_behind(real, tmp_path, monkeypatch):
    dest = tmp_path / "t" / "trial.db"

    from finaethrex.trial import db as trial_db

    # Fails after the backup, while marking the copy.
    monkeypatch.setattr(trial_db, "TRIAL_APPLICATION_ID", "not a number")
    with pytest.raises(sqlite3.OperationalError):
        create_trial_db(real, dest, now=NOW)
    assert list(dest.parent.iterdir()) == []


def test_a_database_error_is_a_refusal_not_a_traceback(tmp_path, capsys):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database at all" * 100)
    code = trial_main(["create", "--real", str(bad), "--db", str(tmp_path / "t.db")])
    assert code == REFUSED and "refused:" in capsys.readouterr().err


# the owner's check (9 Dec 2026): the real database as before; half a mark is refused ----


def dump(path: Path) -> list:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return [(t, conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()) for t in tables]
    finally:
        conn.close()


def real_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(str(path))
    migrate(conn, NOW)
    run(Store(conn))  # the pipeline exactly as the real database runs it
    conn.close()
    return path


def _universe_before_t2(self) -> None:
    """The pipeline's universe step as it was on main before T2, verbatim."""
    from finaethrex.pipeline.weekly import apply_holding_markets, own_markets

    if self.preloaded is not None:
        universe = self.preloaded
    else:
        universe = self.provider.universe(self.as_of, market_dates=self.market_dates)
    previous = self.store.latest_snapshot()
    self.result.corrections = self.store.market_corrections()
    self.result.stored_markets = {} if previous is None else dict(previous.markets)
    self.result.bought_markets = self.store.bought_markets()
    own = own_markets(
        set(self.result.stored_markets) | set(self.result.bought_markets),
        self.result.stored_markets,
        self.result.corrections,
        self.result.bought_markets,
    )
    self.result.universe, notes = apply_holding_markets(universe, own)
    self.result.notes += notes


def test_a_real_database_runs_exactly_as_before(tmp_path, monkeypatch):
    """Runs on a real database, with the pipeline as it is now and with its universe
    step as it was before T2, write the same rows in every table. The second run of
    each holds a share: the latest snapshot, the fills and the corrections all name
    WNDL in the US market. That market does not fit a pound-priced share, so the run
    keeps WNDL in London and notes why (in the result, not the database). The test
    checks that the note is there, so the holdings path is really exercised, and
    compares the run's result as well as every table. The real pipeline never sets the trial option,
    and the database stays unmarked."""
    from dataclasses import replace

    from finaethrex.pipeline import weekly

    held = {"WNDL": "US"}
    seen = []
    original = weekly.WeeklyRun.__init__

    def spy(self, *a, **kw):
        seen.append(kw.get("own_runs_after"))
        original(self, *a, **kw)

    results = {}

    def two_runs(path: Path, *, holding: bool) -> Path:
        real_db(path)
        store = Store(connect(str(path)))
        if holding:
            snap = replace(store.latest_snapshot(), markets=held)
            with monkeypatch.context() as m:
                m.setattr(Store, "latest_snapshot", lambda self: snap)
                m.setattr(Store, "bought_markets", lambda self: held)
                m.setattr(Store, "market_corrections", lambda self: held)
                result = run(store, rerun=True, clock=Ticker(NOW))
            assert result.stored_markets == held  # the holding was read
            results[path.parent.name] = (
                result.notes,
                tuple((i.symbol, i.market) for i in result.universe),
                result.stored_markets,
                result.bought_markets,
                result.corrections,
            )
        else:
            run(store, rerun=True, clock=Ticker(NOW))
        store.conn.close()
        return path

    monkeypatch.setattr(weekly.WeeklyRun, "__init__", spy)
    now = two_runs(tmp_path / "now" / "real.db", holding=True)
    assert seen == [None] * 2
    assert any(n.startswith("WNDL: its recorded market is not applied") for n in results["now"][0])
    monkeypatch.setattr(weekly.WeeklyRun, "universe", _universe_before_t2)
    before = two_runs(tmp_path / "before" / "real.db", holding=True)
    assert results["now"] == results["before"]
    assert dump(now) == dump(before)
    for path in (now, before):
        conn = sqlite3.connect(path)
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 0
        conn.close()
        assert not marker_path(path).exists()


def test_a_real_database_still_reads_its_own_holdings(tmp_path, monkeypatch):
    """On a real database the latest snapshot, the fills and the market corrections are
    read as before; only a trial database leaves the copied ones out."""
    path = real_db(tmp_path / "real.db")
    store = Store(connect(str(path)))
    from dataclasses import replace

    held = {"WNDL": "US"}
    snap = replace(store.latest_snapshot(), markets=held)
    monkeypatch.setattr(Store, "latest_snapshot", lambda self: snap)
    monkeypatch.setattr(Store, "bought_markets", lambda self: held)
    monkeypatch.setattr(Store, "market_corrections", lambda self: held)
    result = run(store, rerun=True, clock=Ticker(NOW))
    assert result.stored_markets == held
    assert result.bought_markets == held and result.corrections == held


def test_the_real_pipeline_command_never_passes_the_trial_option():
    source = (ROOT / "src" / "finaethrex" / "pipeline" / "__main__.py").read_text()
    assert "own_runs_after" not in source


def half_marked(trial: Path, keep: str) -> Path:
    if keep == "id only":
        marker_path(trial).unlink()
    else:  # the marker only: the ID set back to a real database's
        conn = sqlite3.connect(trial)
        conn.execute("PRAGMA application_id = 0")
        conn.commit()
        conn.close()
    return trial


@pytest.mark.parametrize("keep", ["id only", "marker only"])
def test_half_a_trial_mark_is_refused_not_guessed(trial, keep, capsys):
    db = half_marked(trial, keep)
    before = sha(db)
    expected = "no trial marker" if keep == "id only" else "not marked as a trial database"
    with pytest.raises(TrialRefused, match=expected):
        open_trial_db(db)
    with pytest.raises(TrialRefused, match=expected):
        trial_run(db)
    code = trial_main(["run", "--db", str(db), "--data", str(SAMPLE), "--analyst", "stub"])
    assert code == REFUSED and expected in capsys.readouterr().err
    code = trial_main(["status", "--db", str(db)])
    assert code == REFUSED
    assert sha(db) == before  # nothing written, nothing repaired
    assert marker_path(db).exists() is (keep == "marker only")


# round 2 review --------------------------------------------------------------------------


def test_no_trial_run_on_the_day_the_real_runs_proposed_entries(trial):
    before = sha(trial)
    with pytest.raises(TrialRefused, match=r"proposed entries today \(.*WNDL.*\)"):
        run_trial(
            trial,
            data_dir=SAMPLE,
            configs=CONFIGS,
            trial_config=CFG,
            analyst="stub",
            client=lambda: stub_client(),
            account_factory=FixedAccount,
            import_prices=lambda: None,
            clock=Ticker(SAME_DAY),
            ledger_config=LEDGER,
            as_of=AS_OF,
            rerun=True,
        )
    assert sha(trial) == before


def test_the_next_day_the_trial_proposes_what_the_real_run_did(trial):
    done = trial_run(trial)
    entries = [p.symbol for p in done.result.proposer.proposals if p.prices is not None]
    assert "WNDL" in entries  # not skipped as already proposed today


def test_a_stub_run_uses_none_of_the_approved_paid_runs(trial):
    trial_run(trial)
    store, marker = open_trial_db(trial)
    (only,) = trial_spend(store, marker, CFG).runs
    assert not only.paid and only.cost == 0 and "stub" in only.why


def test_no_lock_file_is_left_beside_a_refused_database(real):
    with pytest.raises(TrialRefused):
        trial_run(real)
    assert sorted(p.name for p in real.parent.iterdir() if "trial" in p.name) == []


def test_a_failed_marker_write_leaves_nothing_behind(real, tmp_path, monkeypatch):
    from finaethrex.trial import db as trial_db

    dest = tmp_path / "t" / "trial.db"

    def broken(path):
        raise OSError("disk full")

    monkeypatch.setattr(trial_db, "_sha256", broken)
    with pytest.raises(OSError, match="disk full"):
        create_trial_db(real, dest, now=NOW)
    assert list(dest.parent.iterdir()) == []
