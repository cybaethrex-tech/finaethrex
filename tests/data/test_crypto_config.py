"""config/crypto.toml: the coins the Crypto section shows, checked when it is loaded."""

from pathlib import Path

import pytest

from finaethrex.data.crypto import CryptoConfigError, load_crypto_config
from finaethrex.data.crypto_importer import SOURCES

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config" / "crypto.toml"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "crypto.toml"
    path.write_text(text)
    return path


GOOD = """
source = "coinbase"
stale_after_hours = 36
pairs = ["BTC-GBP", "ETH-GBP", "SOL-GBP"]
view_only = ["SOL-GBP"]
"""


def test_the_committed_config_lists_the_design_s_coins_and_marks_sol_view_only():
    config = load_crypto_config(REPO_CONFIG, SOURCES)
    assert config.pairs == ("BTC-GBP", "ETH-GBP", "SOL-GBP")
    assert config.view_only == ("SOL-GBP",)
    assert config.screen_pairs == ("BTC-GBP", "ETH-GBP")
    assert config.source == "coinbase"
    assert config.stale_after_hours == 36


def test_a_good_file_loads(tmp_path):
    config = load_crypto_config(write(tmp_path, GOOD), SOURCES)
    assert config.pairs == ("BTC-GBP", "ETH-GBP", "SOL-GBP")
    assert config.is_view_only("SOL-GBP") and not config.is_view_only("BTC-GBP")


@pytest.mark.parametrize(
    "text, words",
    [
        (GOOD.replace('"ETH-GBP", ', '"SOL-USD", '), "GBP"),
        (GOOD.replace('"ETH-GBP", ', '"SOL-USDC", '), "GBP"),
        (GOOD.replace('"ETH-GBP", ', '"btc-gbp", '), "GBP"),
        (GOOD.replace('"ETH-GBP", ', '"BTC-GBP", '), "twice"),
        (GOOD.replace('pairs = ["BTC-GBP", "ETH-GBP", "SOL-GBP"]', "pairs = []"), "at least one"),
        (GOOD.replace('view_only = ["SOL-GBP"]', 'view_only = ["XRP-GBP"]'), "not in pairs"),
        (GOOD.replace("stale_after_hours = 36", "stale_after_hours = 0"), "stale_after_hours"),
        (GOOD.replace("stale_after_hours = 36", 'stale_after_hours = "36"'), "stale_after_hours"),
        (GOOD.replace("stale_after_hours = 36", "stale_after_hours = 9999"), "stale_after_hours"),
        (GOOD.replace('source = "coinbase"', 'source = "nowhere"'), "source"),
        (GOOD + "\nextra = 1\n", "extra"),
        ("pairs = [", "TOML"),
    ],
)
def test_a_bad_file_is_refused_with_the_reason(tmp_path, text, words):
    with pytest.raises(CryptoConfigError, match=words):
        load_crypto_config(write(tmp_path, text), SOURCES)


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(CryptoConfigError, match="could not be read"):
        load_crypto_config(tmp_path / "nope.toml", SOURCES)


def test_a_file_that_is_not_utf8_is_refused(tmp_path):
    path = tmp_path / "crypto.toml"
    path.write_bytes(b'source = "\xff"\n')
    with pytest.raises(CryptoConfigError, match="UTF-8"):
        load_crypto_config(path, SOURCES)
