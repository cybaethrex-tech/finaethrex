"""The analyst config: every key required, unknown keys and temperature rejected."""

import tomllib
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.analyst import AnalystConfig, AnalystConfigError, load_config
from tests.analyst.helpers import FIXTURES

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config" / "analyst.toml"


def write(tmp_path, text: str) -> Path:
    path = tmp_path / "analyst.toml"
    path.write_text(text)
    return path


def base_text() -> str:
    return (FIXTURES / "analyst.toml").read_text()


def test_the_production_config_loads():
    cfg = load_config(REPO_CONFIG)
    assert cfg.model.name == "claude-opus-5-5"
    assert cfg.model.effort == "high"
    assert cfg.retry.transport_retries == 1
    assert cfg.retry.validation_retries == 1
    assert cfg.pricing.input_per_mtok == Decimal("4.00")
    assert cfg.pricing.cache_read_per_mtok == Decimal("0.20")


def test_the_test_fixture_matches_the_production_config():
    assert load_config(FIXTURES / "analyst.toml") == load_config(REPO_CONFIG)


@pytest.mark.parametrize("key", ["temperature", "top_p", "top_k"])
def test_sampling_parameters_are_refused_with_an_explanation(tmp_path, key):
    text = base_text().replace('effort = "high"', f'effort = "high"\n{key} = 0.2')
    with pytest.raises(AnalystConfigError, match=f"model.{key} is not supported") as info:
        load_config(write(tmp_path, text))
    message = str(info.value)
    assert "reject temperature, top_p and top_k" in message
    assert "model.effort" in message


def test_a_missing_key_is_rejected(tmp_path):
    text = base_text().replace("transport_retries = 1", "")
    with pytest.raises(AnalystConfigError, match="retry: missing keys: transport_retries"):
        load_config(write(tmp_path, text))


def test_an_unknown_key_is_rejected(tmp_path):
    text = base_text().replace("[retry]", "[retry]\nbackoff = 2")
    with pytest.raises(AnalystConfigError, match="retry: unknown keys: backoff"):
        load_config(write(tmp_path, text))


def test_an_unknown_table_is_rejected(tmp_path):
    text = base_text() + "\n[tools]\nenabled = true\n"
    with pytest.raises(AnalystConfigError, match="config: unknown keys: tools"):
        load_config(write(tmp_path, text))


@pytest.mark.parametrize(
    ("old", "new", "match"),
    [
        ('name = "claude-opus-5-5"', 'name = ""', "model.name"),
        ("max_tokens = 16000", "max_tokens = 0", "model.max_tokens must be >= 1"),
        ("max_tokens = 16000", "max_tokens = 16000.0", "model.max_tokens must be an integer"),
        ('effort = "high"', 'effort = "extreme"', "model.effort must be one of"),
        ("timeout_seconds = 120", "timeout_seconds = 0", "timeout_seconds must be > 0"),
        ("max_symbols_per_run = 60", "max_symbols_per_run = 0", "max_symbols_per_run"),
        ("max_tokens_per_run = 3000000", "max_tokens_per_run = true", "max_tokens_per_run"),
        ("transport_retries = 1", "transport_retries = -1", "transport_retries must be >= 0"),
        ("validation_retries = 1", "validation_retries = -1", "validation_retries must be >= 0"),
        ("validation_retries = 1", "validation_retries = 1.5", "validation_retries"),
        ('currency = "USD"', 'currency = "usd"', "pricing.currency"),
        ("input_per_mtok = 4.00", "input_per_mtok = -1.0", "input_per_mtok must be >= 0"),
        ("cache_read_per_mtok = 0.20", 'cache_read_per_mtok = "0.20"', "cache_read_per_mtok"),
    ],
)
def test_invalid_values(tmp_path, old, new, match):
    text = base_text()
    assert old in text
    with pytest.raises(AnalystConfigError, match=match):
        load_config(write(tmp_path, text.replace(old, new)))


def test_zero_retries_is_allowed(tmp_path):
    text = base_text().replace("transport_retries = 1", "transport_retries = 0")
    assert load_config(write(tmp_path, text)).retry.transport_retries == 0


def test_integer_timeout_and_prices_become_decimal(tmp_path):
    text = base_text().replace("input_per_mtok = 4.00", "input_per_mtok = 4")
    cfg = load_config(write(tmp_path, text))
    assert cfg.pricing.input_per_mtok == Decimal(4)
    assert isinstance(cfg.model.timeout_seconds, Decimal)


def test_missing_file_and_bad_toml(tmp_path):
    with pytest.raises(AnalystConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")
    with pytest.raises(AnalystConfigError, match="not valid TOML"):
        load_config(write(tmp_path, "[model\n"))


def test_the_config_hash_changes_with_any_value():
    cfg = load_config(REPO_CONFIG)
    text = REPO_CONFIG.read_text().replace("max_symbols_per_run = 60", "max_symbols_per_run = 61")
    other = tomllib.loads(text, parse_float=Decimal)
    assert AnalystConfig.from_mapping(other).config_hash() != cfg.config_hash()
    assert cfg.config_hash() == load_config(REPO_CONFIG).config_hash()


def test_the_api_key_is_not_in_the_config():
    text = REPO_CONFIG.read_text().lower()
    assert "api_key" not in text.replace("anthropic_api_key", "")
    assert "sk-ant" not in text


def test_a_missing_validation_retries_is_rejected(tmp_path):
    text = base_text().replace("validation_retries = 1", "")
    with pytest.raises(AnalystConfigError, match="retry: missing keys: validation_retries"):
        load_config(write(tmp_path, text))


def test_zero_validation_retries_is_allowed(tmp_path):
    text = base_text().replace("validation_retries = 1", "validation_retries = 0")
    assert load_config(write(tmp_path, text)).retry.validation_retries == 0
