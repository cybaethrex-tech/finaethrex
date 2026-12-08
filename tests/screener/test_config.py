import tomllib
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pytest

from finaethrex.screener import ScreenerConfig, ScreenerConfigError, load_config
from tests.screener.build_universe import CONFIG
from tests.screener.helpers import config

REPO_CONFIG = CONFIG.parents[3] / "config" / "screener.toml"


def raw() -> dict:
    with open(CONFIG, "rb") as fh:
        return tomllib.load(fh, parse_float=Decimal)


def test_repo_config_loads():
    c = load_config(REPO_CONFIG)
    assert c.base_currency == "GBP"
    assert c.top_n == 40
    assert c.min_per_market == 10
    assert c.min_eligible_per_market == 20
    assert c.eligibility.min_price == Decimal("0.10")
    assert c.eligibility.min_median_traded_value == Decimal(500000)
    assert c.lse_holidays == tuple(sorted(c.lse_holidays))
    assert all(type(d) is date for d in c.lse_holidays)


def test_weights_are_normalised():
    w = config().weights.normalised()
    assert w == {"momentum": 0.35, "trend": 0.25, "quality": 0.2, "volatility": 0.2}
    doubled = config(
        weights__momentum=Decimal("0.70"),
        weights__trend=Decimal("0.50"),
        weights__quality=Decimal("0.40"),
        weights__volatility=Decimal("0.40"),
    )
    assert doubled.weights.normalised() == w


def test_missing_file():
    with pytest.raises(ScreenerConfigError, match="not found"):
        load_config(CONFIG.parent / "nope.toml")


def test_invalid_toml(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("top_n = = 3")
    with pytest.raises(ScreenerConfigError, match="not valid TOML"):
        load_config(path)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.pop("top_n"), "config: missing keys: top_n"),
        (lambda d: d.pop("min_per_market"), "config: missing keys: min_per_market"),
        (
            lambda d: d.pop("min_eligible_per_market"),
            "config: missing keys: min_eligible_per_market",
        ),
        (lambda d: d.update(extra=1), "config: unknown keys: extra"),
        (lambda d: d["eligibility"].pop("min_price"), "eligibility: missing keys: min_price"),
        (lambda d: d["weights"].update(value=1), "weights: unknown keys: value"),
        (lambda d: d["calendar"].update(lse_holidays="2026-12-25"), "list of dates"),
        (lambda d: d.update(eligibility=3), "eligibility must be a table"),
    ],
)
def test_structure_errors(mutate, message):
    data = raw()
    mutate(data)
    with pytest.raises(ScreenerConfigError, match=message):
        ScreenerConfig.from_mapping(data)


def test_integer_money_values_become_decimal():
    data = raw()
    data["eligibility"]["min_price"] = 2
    c = ScreenerConfig.from_mapping(data)
    assert c.eligibility.min_price == Decimal(2)
    assert isinstance(c.eligibility.min_price, Decimal)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"base_currency": "GBX"}, "cannot be GBX"),
        ({"base_currency": "gbp"}, "3-letter code"),
        ({"top_n": 0}, "top_n must be >= 1"),
        ({"top_n": True}, "top_n must be an integer"),
        ({"min_per_market": -1}, "min_per_market must be >= 0"),
        ({"min_per_market": True}, "min_per_market must be an integer"),
        ({"min_per_market": 3}, "min_per_market 3 for each of 2 markets is more than top_n 5"),
        ({"top_n": 3}, "min_per_market 2 for each of 2 markets is more than top_n 3"),
        ({"min_eligible_per_market": 9}, "min_eligible_per_market must be >= 10"),
        ({"min_eligible_per_market": True}, "min_eligible_per_market must be an integer"),
        (
            {"top_n": 40, "min_per_market": 15, "min_eligible_per_market": 12},
            "min_eligible_per_market 12 is below min_per_market 15",
        ),
        ({"score_precision": 13}, "score_precision must be in 0..12"),
        ({"max_bad_data_pct": Decimal(101)}, "max_bad_data_pct must be in 0..100"),
        ({"max_bad_data_pct": 5.0}, "max_bad_data_pct must be a finite Decimal"),
        ({"eligibility__min_price": Decimal(-1)}, "min_price must be >= 0"),
        ({"eligibility__min_price": 1.5}, "min_price must be a finite Decimal"),
        ({"eligibility__max_stale_trading_days": -1}, "max_stale_trading_days must be >= 0"),
        ({"weights__trend": Decimal(-1)}, "trend must be >= 0"),
        ({"weights__momentum": Decimal("NaN")}, "momentum must be a finite Decimal"),
        ({"scoring__sma_short": 200}, "sma_short must be less than sma_long"),
        ({"scoring__momentum_skip": 251}, "momentum_skip must be less than"),
        ({"eligibility__min_history_bars": 200}, "below momentum_lookback"),
        ({"scoring__vol_window": 252}, r"below vol_window \+ 1"),
        ({"lse_holidays": (date(2026, 12, 26),)}, "2026-12-26 is a weekend day"),
        ({"lse_holidays": (date(2026, 12, 25),) * 2}, "duplicates"),
        ({"lse_holidays": (datetime(2026, 12, 25),)}, "must be a date"),
    ],
)
def test_value_errors(changes, message):
    with pytest.raises(ScreenerConfigError, match=message):
        config(**changes)


def test_all_zero_weights_are_refused():
    zero = Decimal(0)
    with pytest.raises(ScreenerConfigError, match="must not all be zero"):
        config(
            weights__momentum=zero,
            weights__trend=zero,
            weights__quality=zero,
            weights__volatility=zero,
        )


def test_every_problem_is_reported_at_once():
    with pytest.raises(ScreenerConfigError) as info:
        config(top_n=0, score_precision=-1)
    assert "top_n" in str(info.value) and "score_precision" in str(info.value)


def test_min_eligible_below_min_per_market_is_reported_alongside_a_bad_top_n():
    with pytest.raises(ScreenerConfigError) as info:
        config(top_n=0, min_per_market=15, min_eligible_per_market=12)
    assert "top_n must be >= 1" in str(info.value)
    assert "min_eligible_per_market 12 is below min_per_market 15" in str(info.value)


def test_the_minimum_per_market_is_reported_alongside_unrelated_errors():
    with pytest.raises(ScreenerConfigError) as info:
        config(base_currency="gbp", min_per_market=3)
    assert "3-letter code" in str(info.value)
    assert "min_per_market 3 for each of 2 markets is more than top_n 5" in str(info.value)


def test_config_hash_is_stable_and_sensitive():
    c = config()
    assert c.config_hash() == load_config(CONFIG).config_hash()
    assert len(c.config_hash()) == 64
    changed = [
        config(top_n=6),
        config(min_per_market=1),
        config(min_eligible_per_market=11),
        config(eligibility__min_price=Decimal("0.1")),  # same value, different digits
        config(weights__trend=Decimal("0.26")),
        config(lse_holidays=c.lse_holidays[:-1]),
    ]
    hashes = {c.config_hash()} | {x.config_hash() for x in changed}
    assert len(hashes) == 1 + len(changed)


def test_config_is_frozen():
    with pytest.raises(AttributeError):
        config().top_n = 3  # type: ignore[misc]
    assert replace(config(), top_n=4).top_n == 4
