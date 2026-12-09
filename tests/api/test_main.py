"""Startup: the bind check, the token, and the mode wired into the store."""

import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.main import build, main
from finaethrex.api.security import DashboardConfigError, check_bind
from finaethrex.screener.calendar import TradingCalendar
from tests.api.helpers import NOW, TOKEN

CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "::1", "[::1]"])
def test_loopback_needs_no_token(host):
    check_bind(host, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "example.com"])
def test_a_non_loopback_address_needs_the_token(host):
    with pytest.raises(DashboardConfigError):
        check_bind(host, None)
    check_bind(host, TOKEN)


def test_a_short_token_is_refused():
    with pytest.raises(DashboardConfigError):
        check_bind("127.0.0.1", "short")


def test_main_refuses_to_start_on_a_public_address_without_a_token(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("FINAETHREX_DASHBOARD_TOKEN", raising=False)
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append(a))
    db = tmp_path / "x.db"
    code = main(["--host", "0.0.0.0", "--db", str(db), "--config-dir", str(CONFIG)])
    assert code == 2 and started == []
    assert not db.exists()
    err = capsys.readouterr().err
    assert "FINAETHREX_DASHBOARD_TOKEN" in err


def test_main_refuses_a_bad_trading_config(monkeypatch, tmp_path):
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "trading.toml").write_text("live_trading = maybe\n")
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("started"))
    assert main(["--db", str(tmp_path / "x.db"), "--config-dir", str(config)]) == 2


def test_main_starts_on_loopback(monkeypatch, tmp_path):
    started = {}
    monkeypatch.delenv("FINAETHREX_DASHBOARD_TOKEN", raising=False)
    monkeypatch.setattr("uvicorn.run", lambda app, **k: started.update(k))
    assert main(["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG)]) == 0
    assert started["host"] == "127.0.0.1"


@pytest.mark.parametrize(
    "file_live, env, live",
    [
        ("false", {}, False),
        ("false", {"LIVE_TRADING_ENABLED": "true"}, False),
        ("true", {}, False),
        ("true", {"LIVE_TRADING_ENABLED": "true"}, True),
    ],
)
def test_the_store_gets_allow_live_from_the_trading_mode(tmp_path, file_live, env, live):
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "trading.toml").write_text(f"live_trading = {file_live}\n")
    app = build(
        db=str(tmp_path / "x.db"),
        host="127.0.0.1",
        config_dir=config,
        environ=env,
        clock=FixedClock(NOW),
    )
    assert app.state.deps.mode.live is live
    assert app.state.deps.store.allow_live is live
    app.state.deps.store.conn.close()


def test_the_ledger_is_set_up_from_the_committed_config(tmp_path):
    from finaethrex.api.main import ledger_setup
    from finaethrex.risk import load_limits

    config = Path(__file__).resolve().parents[2] / "config"
    limits = load_limits(config / "risk_limits.toml")
    calendars = {"LSE": TradingCalendar([]), "US": TradingCalendar([])}
    env = {"FINAETHREX_PUBLISHER": " Example Operator Ltd ", "SECRET_API_KEY": "sk-not-kept"}
    setup = ledger_setup(config, limits, calendars, tmp_path, env)
    assert setup.rules.entry_window_sessions == 5
    assert setup.costs.uk_stamp_duty_pct == Decimal("0.5")
    assert setup.fx_conversion_cost_pct == limits.fx_conversion_cost_pct
    assert setup.benchmarks_dir == tmp_path / "benchmarks"
    # Only the named value it needs, never the whole environment (CLAUDE.md: no keys in
    # logs, and a dataclass repr prints every field).
    assert setup.publisher == "Example Operator Ltd"
    assert setup.private_benchmarks is False  # the safe default: the public site
    shown = ledger_setup(config, limits, calendars, tmp_path, env, private_benchmarks=True)
    assert shown.private_benchmarks is True
    assert not hasattr(setup, "environ")
    assert "sk-not-kept" not in repr(setup) and "SECRET_API_KEY" not in repr(setup)
    assert ledger_setup(config, limits, calendars, tmp_path, {}).publisher is None
    assert (
        ledger_setup(config, limits, calendars, tmp_path, {"FINAETHREX_PUBLISHER": " "}).publisher
        is None
    )
    assert ledger_setup(config, limits, None, tmp_path, env) is None
    assert ledger_setup(config, limits, calendars, None, env) is None
    assert ledger_setup(tmp_path, limits, calendars, tmp_path, env) is None  # no ledger.toml


def test_private_benchmarks_is_off_unless_asked_for():
    from finaethrex.api.main import parser

    assert parser().parse_args([]).private_benchmarks is False
    assert parser().parse_args(["--private-benchmarks"]).private_benchmarks is True
