from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.risk import RiskConfigError, RiskLimits, load_limits
from tests.risk.helpers import FIXTURES

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config" / "risk_limits.toml"
DEFAULT_TOML = (FIXTURES / "limits_default.toml").read_text()


def write(tmp_path, text):
    path = tmp_path / "limits.toml"
    path.write_text(text)
    return path


def without(key):
    return "\n".join(line for line in DEFAULT_TOML.splitlines() if not line.startswith(key))


def with_value(key, value):
    return "\n".join(
        f"{key} = {value}" if line.startswith(f"{key} ") else line
        for line in DEFAULT_TOML.splitlines()
    )


def test_defaults_load_as_decimal(limits):
    assert limits == RiskLimits(
        max_loss_per_trade_pct=Decimal("1.0"),
        max_position_pct=Decimal(10),
        max_open_positions=10,
        min_cash_buffer_pct=Decimal(20),
        max_new_trades_per_week=5,
        max_daily_loss_pct=Decimal(3),
        min_reward_risk=Decimal("1.5"),
        allow_short=False,
        allow_margin=False,
        allow_options=False,
    )
    assert isinstance(limits.max_loss_per_trade_pct, Decimal)


def test_repo_config_matches_fixture(limits):
    assert load_limits(REPO_CONFIG) == limits


def test_limits_are_frozen(limits):
    with pytest.raises(FrozenInstanceError):
        limits.max_position_pct = Decimal(50)


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(RiskConfigError, match="not found"):
        load_limits(tmp_path / "nope.toml")


def test_invalid_toml_is_rejected(tmp_path):
    with pytest.raises(RiskConfigError, match="not valid TOML"):
        load_limits(write(tmp_path, "max_position_pct = = 10"))


@pytest.mark.parametrize("key", ["max_loss_per_trade_pct", "max_open_positions", "allow_short"])
def test_missing_key_is_rejected_not_defaulted(tmp_path, key):
    with pytest.raises(RiskConfigError, match=f"missing keys: {key}"):
        load_limits(write(tmp_path, without(key)))


def test_unknown_key_is_rejected(tmp_path):
    with pytest.raises(RiskConfigError, match="unknown keys: max_lose_per_trade_pct"):
        load_limits(write(tmp_path, DEFAULT_TOML + "\nmax_lose_per_trade_pct = 5\n"))


BAD_VALUES = [
    ("max_loss_per_trade_pct", "-1.0", "must not be negative"),
    ("max_position_pct", "-10", "must not be negative"),
    ("max_open_positions", "-1", "must not be negative"),
    ("max_new_trades_per_week", "-5", "must not be negative"),
    ("min_reward_risk", "-1.5", "must not be negative"),
    ("max_position_pct", "100.5", "must not exceed 100"),
    ("min_cash_buffer_pct", "101", "must not exceed 100"),
    ("max_daily_loss_pct", "250", "must not exceed 100"),
    ("max_loss_per_trade_pct", "nan", "must be finite"),
    ("max_position_pct", "inf", "must be finite"),
    ("max_open_positions", "10.0", "must be an integer"),
    ("max_open_positions", "true", "must be an integer"),
    ("max_position_pct", '"10"', "must be a Decimal"),
    ("max_position_pct", "true", "must be a Decimal"),
    ("allow_short", '"false"', "must be true or false"),
    ("allow_margin", "0", "must be true or false"),
]


@pytest.mark.parametrize(("key", "value", "message"), BAD_VALUES)
def test_bad_value_is_rejected(tmp_path, key, value, message):
    with pytest.raises(RiskConfigError, match=f"{key} {message}"):
        load_limits(write(tmp_path, with_value(key, value)))


def test_boundary_values_are_accepted(tmp_path):
    text = with_value("max_position_pct", "100")
    text = text.replace("max_open_positions = 10", "max_open_positions = 0")
    loaded = load_limits(write(tmp_path, text))
    assert loaded.max_position_pct == Decimal(100)
    assert loaded.max_open_positions == 0


def test_direct_construction_is_validated(limits):
    with pytest.raises(RiskConfigError, match="must be a Decimal, got float"):
        replace(limits, max_position_pct=10.0)
    with pytest.raises(RiskConfigError, match="must not exceed 100"):
        replace(limits, max_position_pct=Decimal(150))


def test_every_error_is_reported_at_once(limits):
    with pytest.raises(RiskConfigError) as exc:
        replace(limits, max_position_pct=Decimal(-1), allow_short="yes")
    assert "max_position_pct" in str(exc.value)
    assert "allow_short" in str(exc.value)
