"""Live needs both keys; anything else is paper, and a disagreement is reported."""

import pytest

from finaethrex.trading_mode import TradingModeError, load_trading_mode


def write(tmp_path, text):
    path = tmp_path / "trading.toml"
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    "file_live, env, live, disagree",
    [
        ("false", {}, False, False),
        ("false", {"LIVE_TRADING_ENABLED": "true"}, False, True),
        ("true", {}, False, True),
        ("true", {"LIVE_TRADING_ENABLED": "true"}, True, False),
    ],
)
def test_the_four_combinations(tmp_path, file_live, env, live, disagree):
    mode = load_trading_mode(write(tmp_path, f"live_trading = {file_live}\n"), env)
    assert mode.live is live
    assert mode.disagree is disagree
    assert mode.label == ("LIVE" if live else "PAPER")
    assert ("disagree" in mode.explanation) is disagree


@pytest.mark.parametrize("value", ["True", "TRUE", "1", "yes", "on", " true", "true ", ""])
def test_only_the_exact_value_true_turns_the_environment_on(tmp_path, value):
    mode = load_trading_mode(
        write(tmp_path, "live_trading = true\n"), {"LIVE_TRADING_ENABLED": value}
    )
    assert not mode.live and mode.disagree


@pytest.mark.parametrize(
    "text",
    [
        "",
        'live_trading = "true"\n',
        "live_trading = 1\n",
        "live = true\n",
        "live_trading = false\nextra = 1\n",
        "live_trading = \n",
    ],
)
def test_a_bad_file_is_refused(tmp_path, text):
    with pytest.raises(TradingModeError):
        load_trading_mode(write(tmp_path, text), {})


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(TradingModeError):
        load_trading_mode(tmp_path / "nope.toml", {})


def test_the_shipped_config_is_paper():
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "config" / "trading.toml"
    mode = load_trading_mode(path, {"LIVE_TRADING_ENABLED": "true"})
    assert mode.file_live is False and not mode.live
