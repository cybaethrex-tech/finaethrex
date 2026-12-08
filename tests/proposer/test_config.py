"""The proposer config: strict keys, value ranges, and the reward floor from the limits."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.proposer import ProposerConfigError, load_config
from finaethrex.risk import load_limits
from tests.proposer.helpers import FIXTURES, LIMITS

REPO = Path(__file__).resolve().parents[2]
TEXT = (FIXTURES / "proposer" / "proposer.toml").read_text()


def write(tmp_path, text: str) -> Path:
    path = tmp_path / "proposer.toml"
    path.write_text(text)
    return path


def test_the_production_config_loads_against_the_production_limits():
    limits = load_limits(REPO / "config" / "risk_limits.toml")
    cfg = load_config(REPO / "config" / "proposer.toml", limits)
    assert cfg.min_confidence == Decimal("0.6")
    assert cfg.max_entry_slippage_pct == Decimal("0.5")
    assert (cfg.atr_period, cfg.atr_multiple, cfg.reward_multiple) == (14, 2, 2)
    assert cfg.price_precision == 2
    assert cfg.max_reference_age_trading_days == 2
    assert cfg.market_timezone == "Europe/London"
    assert cfg.entry_markets == ("LSE", "US")  # the owner's decision 6: US entries on


def test_the_test_fixture_matches_the_production_config():
    assert TEXT == (REPO / "config" / "proposer.toml").read_text()


def test_a_reward_multiple_below_min_reward_risk_is_refused(tmp_path):
    path = write(tmp_path, TEXT.replace("reward_multiple = 2 ", "reward_multiple = 1.4 "))
    with pytest.raises(ProposerConfigError, match="below the risk limits' min_reward_risk 1.5"):
        load_config(path, LIMITS)


def test_a_reward_multiple_equal_to_the_minimum_is_allowed(tmp_path):
    path = write(tmp_path, TEXT.replace("reward_multiple = 2 ", "reward_multiple = 1.5 "))
    assert load_config(path, LIMITS).reward_multiple == Decimal("1.5")


def test_the_check_follows_the_limits(tmp_path):
    stricter = replace(LIMITS, min_reward_risk=Decimal("2.5"))
    with pytest.raises(ProposerConfigError, match="min_reward_risk 2.5"):
        load_config(write(tmp_path, TEXT), stricter)


def test_missing_and_unknown_keys(tmp_path):
    with pytest.raises(ProposerConfigError, match="missing keys: atr_period"):
        load_config(write(tmp_path, TEXT.replace("atr_period = 14", "")), LIMITS)
    with pytest.raises(ProposerConfigError, match="unknown keys: wilder"):
        load_config(write(tmp_path, TEXT + "\nwilder = true\n"), LIMITS)


@pytest.mark.parametrize(
    ("old", "new", "match"),
    [
        ("min_confidence = 0.6", "min_confidence = 1.1", "min_confidence must be <= 1"),
        ("min_confidence = 0.6", "min_confidence = -0.1", "min_confidence must be >= 0"),
        ("max_entry_slippage_pct = 0.5", "max_entry_slippage_pct = 6", "must be <= 5"),
        ("atr_period = 14", "atr_period = 0", "atr_period must be >= 1"),
        ("atr_period = 14", "atr_period = 14.0", "atr_period must be an integer"),
        ("atr_multiple = 2", "atr_multiple = 0", "atr_multiple must be > 0"),
        ("price_precision = 2", "price_precision = 7", "price_precision must be in 0..6"),
        (
            "max_reference_age_trading_days = 2",
            "max_reference_age_trading_days = -1",
            "must be >= 0",
        ),
        ('market_timezone = "Europe/London"', 'market_timezone = "Mars/Olympus"', "not a known"),
        ('market_timezone = "Europe/London"', 'market_timezone = ""', "IANA name"),
        ("atr_multiple = 2", 'atr_multiple = "2"', "atr_multiple must be a number"),
        ('entry_markets = ["LSE", "US"]', "entry_markets = []", "at least one market"),
        ('entry_markets = ["LSE", "US"]', 'entry_markets = ["LSE", "XETRA"]', "unknown market"),
        ('entry_markets = ["LSE", "US"]', 'entry_markets = ["lse"]', "unknown market 'lse'"),
        ('entry_markets = ["LSE", "US"]', 'entry_markets = ["US", "US"]', "more than once"),
        ('entry_markets = ["LSE", "US"]', 'entry_markets = "LSE"', "must be a list"),
        ('entry_markets = ["LSE", "US"]', "entry_markets = [1]", "unknown market 1"),
    ],
)
def test_invalid_values(tmp_path, old, new, match):
    assert old in TEXT
    with pytest.raises(ProposerConfigError, match=match):
        load_config(write(tmp_path, TEXT.replace(old, new)), LIMITS)


def test_missing_file_and_bad_toml(tmp_path):
    with pytest.raises(ProposerConfigError, match="not found"):
        load_config(tmp_path / "nope.toml", LIMITS)
    with pytest.raises(ProposerConfigError, match="not valid TOML"):
        load_config(write(tmp_path, "atr_period = "), LIMITS)


def test_the_hash_changes_with_any_value(tmp_path):
    base = load_config(write(tmp_path, TEXT), LIMITS)
    other = load_config(write(tmp_path, TEXT.replace("atr_period = 14", "atr_period = 20")), LIMITS)
    assert base.config_hash() != other.config_hash()
    assert base.config_hash() == load_config(write(tmp_path, TEXT), LIMITS).config_hash()


def test_the_hash_changes_with_the_entry_markets(tmp_path):
    both = load_config(write(tmp_path, TEXT), LIMITS)
    lse = TEXT.replace('entry_markets = ["LSE", "US"]', 'entry_markets = ["LSE"]')
    london_only = load_config(write(tmp_path, lse), LIMITS)
    assert london_only.entry_markets == ("LSE",)
    assert london_only.config_hash() != both.config_hash()


def test_entry_markets_is_required(tmp_path):
    text = TEXT.replace('entry_markets = ["LSE", "US"]', "")
    with pytest.raises(ProposerConfigError, match="missing keys: entry_markets"):
        load_config(write(tmp_path, text), LIMITS)


def test_the_order_of_entry_markets_does_not_change_the_hash(tmp_path):
    both = load_config(write(tmp_path, TEXT), LIMITS)
    flipped = TEXT.replace('entry_markets = ["LSE", "US"]', 'entry_markets = ["US", "LSE"]')
    other = load_config(write(tmp_path, flipped), LIMITS)
    assert other.entry_markets == both.entry_markets == ("LSE", "US")
    assert other.config_hash() == both.config_hash()


def test_entry_markets_given_in_code_as_a_list_is_kept_as_a_sorted_tuple():
    from tests.proposer.helpers import CONFIG

    assert replace(CONFIG, entry_markets=["US", "LSE"]).entry_markets == ("LSE", "US")
