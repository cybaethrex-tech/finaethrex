import re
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
        verdict_max_age_seconds=60,
        base_currency="GBP",
        max_rate_age_weekdays=3,
        fx_rate_margin_pct=Decimal(2),
        fx_conversion_cost_pct=Decimal("0.25"),
        max_foreign_exposure_pct=Decimal(30),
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
    ("max_loss_per_trade_pct", "-1.0", "-1.0 is below hard floor 0"),
    ("max_position_pct", "-10", "-10 is below hard floor 0"),
    ("max_daily_loss_pct", "-1", "-1 is below hard floor 0"),
    ("max_loss_per_trade_pct", "nan", "must be finite"),
    ("max_position_pct", "inf", "must be finite"),
    ("max_open_positions", "10.0", "must be an integer"),
    ("max_open_positions", "true", "must be an integer"),
    ("verdict_max_age_seconds", "60.0", "must be an integer"),
    ("max_position_pct", '"10"', "must be a Decimal"),
    ("max_position_pct", "true", "must be a Decimal"),
    ("allow_short", '"false"', "must be true or false"),
    ("allow_margin", "0", "must be true or false"),
]


@pytest.mark.parametrize(("key", "value", "message"), BAD_VALUES)
def test_bad_value_is_rejected(tmp_path, key, value, message):
    with pytest.raises(RiskConfigError, match=re.escape(f"{key} {message}")):
        load_limits(write(tmp_path, with_value(key, value)))


# (key, value at the hard bound, value just past it, expected message)
HARD_BOUND_CASES = [
    ("max_loss_per_trade_pct", "2", "2.01", "exceeds hard ceiling 2"),
    ("max_position_pct", "25", "25.5", "exceeds hard ceiling 25"),
    ("max_daily_loss_pct", "5", "5.1", "exceeds hard ceiling 5"),
    ("min_cash_buffer_pct", "5", "4.99", "is below hard floor 5"),
    ("min_cash_buffer_pct", "100", "101", "exceeds hard ceiling 100"),
    ("min_reward_risk", "1", "0.99", "is below hard floor 1"),
    ("max_open_positions", "1", "0", "is below hard floor 1"),
    ("max_open_positions", "50", "51", "exceeds hard ceiling 50"),
    ("max_new_trades_per_week", "1", "0", "is below hard floor 1"),
    ("max_new_trades_per_week", "50", "51", "exceeds hard ceiling 50"),
    ("verdict_max_age_seconds", "1", "0", "is below hard floor 1"),
    ("verdict_max_age_seconds", "300", "301", "exceeds hard ceiling 300"),
    ("fx_rate_margin_pct", "1", "0.99", "is below hard floor 1"),
    ("fx_rate_margin_pct", "10", "10.1", "exceeds hard ceiling 10"),
    ("fx_conversion_cost_pct", "0", "-0.01", "is below hard floor 0"),
    ("fx_conversion_cost_pct", "2", "2.01", "exceeds hard ceiling 2"),
    ("max_foreign_exposure_pct", "0", "-1", "is below hard floor 0"),
    ("max_foreign_exposure_pct", "60", "60.5", "exceeds hard ceiling 60"),
    ("max_rate_age_weekdays", "1", "0", "is below hard floor 1"),
    ("max_rate_age_weekdays", "10", "11", "exceeds hard ceiling 10"),
]


@pytest.mark.parametrize(("key", "at_bound", "past", "message"), HARD_BOUND_CASES)
def test_value_at_hard_bound_loads(tmp_path, key, at_bound, past, message):
    loaded = load_limits(write(tmp_path, with_value(key, at_bound)))
    assert getattr(loaded, key) == Decimal(at_bound)


@pytest.mark.parametrize(("key", "at_bound", "past", "message"), HARD_BOUND_CASES)
def test_value_past_hard_bound_is_rejected(tmp_path, key, at_bound, past, message):
    with pytest.raises(RiskConfigError, match=re.escape(f"{key} {past} {message}")):
        load_limits(write(tmp_path, with_value(key, past)))


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ('"GBX"', "base_currency cannot be GBX: GBX prices are in pence"),
        ('"gbp"', "base_currency must be a 3-letter uppercase code"),
        ('"POUND"', "base_currency must be a 3-letter uppercase code"),
        ("826", "base_currency must be a 3-letter uppercase code"),
    ],
)
def test_bad_base_currency_is_rejected(tmp_path, value, message):
    with pytest.raises(RiskConfigError, match=re.escape(message)):
        load_limits(write(tmp_path, with_value("base_currency", value)))


def test_missing_new_keys_are_rejected(tmp_path):
    for key in (
        "verdict_max_age_seconds",
        "base_currency",
        "max_rate_age_weekdays",
        "fx_rate_margin_pct",
        "fx_conversion_cost_pct",
        "max_foreign_exposure_pct",
    ):
        with pytest.raises(RiskConfigError, match=f"missing keys: {key}"):
            load_limits(write(tmp_path, without(key)))


def test_direct_construction_is_validated(limits):
    with pytest.raises(RiskConfigError, match="must be a Decimal, got float"):
        replace(limits, max_position_pct=10.0)
    with pytest.raises(RiskConfigError, match="max_position_pct 26 exceeds hard ceiling 25"):
        replace(limits, max_position_pct=Decimal(26))


def test_every_error_is_reported_at_once(limits):
    with pytest.raises(RiskConfigError) as exc:
        replace(limits, max_position_pct=Decimal(-1), allow_short="yes")
    assert "max_position_pct" in str(exc.value)
    assert "allow_short" in str(exc.value)
