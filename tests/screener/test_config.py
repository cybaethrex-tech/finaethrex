import tomllib
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pytest

from finaethrex.screener import ScreenerConfig, ScreenerConfigError, load_config
from finaethrex.screener.config import MarketRules, Thresholds
from tests.screener.build_universe import CONFIG
from tests.screener.helpers import config

REPO_CONFIG = CONFIG.parents[3] / "config" / "screener.toml"


def raw() -> dict:
    with open(CONFIG, "rb") as fh:
        return tomllib.load(fh, parse_float=Decimal)


def rules(**markets: dict[str, tuple[str, str]]) -> dict[str, MarketRules]:
    """``rules(LSE={"GBP": ("0.10", "500000")}, ...)``: price and traded value per currency."""
    return {
        market: MarketRules(
            {cur: Thresholds(Decimal(p), Decimal(v)) for cur, (p, v) in table.items()}
        )
        for market, table in markets.items()
    }


LONDON = {"GBP": ("0.10", "500000")}
US = {"USD": ("5.00", "1000000")}


def test_repo_config_loads():
    c = load_config(REPO_CONFIG)
    assert not hasattr(c, "base_currency")  # the account's base currency is the gate's
    assert c.top_n == 40
    assert c.min_per_market == 10
    assert c.min_eligible_per_market == 20
    assert not hasattr(c.eligibility, "min_price")
    assert not hasattr(c.eligibility, "min_median_traded_value")
    # London's thresholds are today's; the US's are decision 2's, in dollars.
    assert c.markets == rules(LSE=LONDON, US=US)
    assert c.thresholds("LSE", "GBP") == Thresholds(Decimal("0.10"), Decimal(500000))
    assert c.thresholds("US", "USD") == Thresholds(Decimal("5.00"), Decimal(1000000))
    # Decision 1: London lines priced in dollars or euros stay unscreened.
    assert c.thresholds("LSE", "USD") is None and c.thresholds("LSE", "EUR") is None
    assert c.thresholds("US", "GBP") is None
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
        (lambda d: d["eligibility"].update(min_price=1), "eligibility: unknown keys: min_price"),
        (lambda d: d.update(base_currency="GBP"), "config: unknown keys: base_currency"),
        (lambda d: d.pop("markets"), "config: missing keys: markets"),
        (lambda d: d.update(markets=3), "markets must be a table"),
        (lambda d: d["markets"].update(US=3), "markets.US must be a table"),
        (lambda d: d["markets"]["US"].update(USD=3), "markets.US.USD must be a table"),
        (
            lambda d: d["markets"]["LSE"]["GBP"].pop("min_price"),
            "markets.LSE.GBP: missing keys: min_price",
        ),
        (
            lambda d: d["markets"]["US"]["USD"].update(max_price=1),
            "markets.US.USD: unknown keys: max_price",
        ),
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
    data["markets"]["US"]["USD"]["min_price"] = 2
    c = ScreenerConfig.from_mapping(data)
    assert c.thresholds("US", "USD").min_price == Decimal(2)
    assert isinstance(c.thresholds("US", "USD").min_price, Decimal)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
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
        config(score_precision=-1, min_per_market=3)
    assert "score_precision must be in 0..12" in str(info.value)
    assert "min_per_market 3 for each of 2 markets is more than top_n 5" in str(info.value)


def test_config_hash_is_stable_and_sensitive():
    c = config()
    assert c.config_hash() == load_config(CONFIG).config_hash()
    assert len(c.config_hash()) == 64
    changed = [
        config(top_n=6),
        config(min_per_market=1),
        config(min_eligible_per_market=11),
        # the same value, with different digits
        config(markets=rules(LSE={"GBP": ("0.1", "500000")}, US=US)),
        config(markets=rules(LSE=LONDON, US={"USD": ("5", "1000000")})),
        config(markets=rules(LSE={**LONDON, "USD": ("0.10", "500000")}, US=US)),
        config(weights__trend=Decimal("0.26")),
        config(lse_holidays=c.lse_holidays[:-1]),
    ]
    hashes = {c.config_hash()} | {x.config_hash() for x in changed}
    assert len(hashes) == 1 + len(changed)


def test_config_is_frozen():
    with pytest.raises(AttributeError):
        config().top_n = 3  # type: ignore[misc]
    assert replace(config(), top_n=4).top_n == 4


# currency rules per market (PR 4.6) -----------------------------------------------------


@pytest.mark.parametrize(
    ("markets", "message"),
    [
        (rules(LSE=LONDON), "markets: no table for US"),
        (rules(US=US), "markets: no table for LSE"),
        (rules(LSE=LONDON, US=US, XETRA={"EUR": ("1", "1")}), "markets.XETRA: unknown market"),
        (rules(LSE=LONDON, US={}), "markets.US lists no currency"),
        (rules(LSE=LONDON, US={"GBP": ("5", "1")}), "US shares are priced only in USD"),
        (
            rules(LSE=LONDON, US={**US, "GBP": ("5", "1")}),
            "US shares are priced only in USD",
        ),
        (
            rules(LSE={"GBX": ("10", "1")}, US=US),
            "markets.LSE.GBX: GBX \\(pence\\) is not screened",
        ),
        (rules(LSE={"gbp": ("0.10", "1")}, US=US), "markets.LSE: 'gbp' is not a 3-letter"),
        (rules(LSE=LONDON, US={"USD": ("-1", "1")}), "markets.US.USD.min_price must be >= 0"),
        (
            rules(LSE=LONDON, US={"USD": ("5", "-1")}),
            "markets.US.USD.min_median_traded_value must be >= 0",
        ),
        (
            rules(LSE=LONDON, US={"USD": ("Infinity", "1")}),
            "markets.US.USD.min_price must be a finite Decimal",
        ),
    ],
)
def test_market_rules_errors(markets, message):
    with pytest.raises(ScreenerConfigError, match=message):
        config(markets=markets)


@pytest.mark.parametrize(
    ("markets", "message"),
    [
        # a typo would otherwise exclude every London share and leave the market thin
        (rules(LSE={"GPB": ("0.10", "500000")}, US=US), "'GPB' is not a known currency"),
        (
            rules(LSE={"GPB": ("0.10", "500000")}, US=US),
            "markets.LSE must list GBP, the currency LSE shares are priced in",
        ),
        (
            rules(LSE={"USD": ("0.10", "500000")}, US=US),
            "markets.LSE must list GBP, the currency LSE shares are priced in",
        ),
        (rules(LSE={**LONDON, "JPY": ("1", "1")}, US=US), "'JPY' is not a known currency"),
    ],
)
def test_each_market_lists_its_own_currency_and_only_known_ones(markets, message):
    with pytest.raises(ScreenerConfigError, match=message):
        config(markets=markets)


def test_london_with_pounds_and_dollars_is_accepted():
    c = config(markets=rules(LSE={**LONDON, "USD": ("1", "1000000")}, US=US))
    assert set(c.markets["LSE"].thresholds) == {"GBP", "USD"}


def test_a_float_threshold_is_refused():
    bad = {"LSE": rules(LSE=LONDON)["LSE"], "US": MarketRules({"USD": Thresholds(5.0, 1)})}
    with pytest.raises(ScreenerConfigError, match="markets.US.USD.min_price must be a finite"):
        config(markets=bad)


def test_markets_must_be_rules_tables():
    with pytest.raises(ScreenerConfigError, match="markets.US must be a table of currencies"):
        config(markets={"LSE": rules(LSE=LONDON)["LSE"], "US": {"USD": 1}})


def test_a_london_line_in_dollars_can_be_screened_by_config_alone():
    """Decision 1 keeps them out; adding [markets.LSE.USD] lets them in, no code change."""
    data = raw()
    data["markets"]["LSE"]["USD"] = {"min_price": Decimal("0.10"), "min_median_traded_value": 1}
    c = ScreenerConfig.from_mapping(data)
    assert c.thresholds("LSE", "USD") == Thresholds(Decimal("0.10"), Decimal(1))


def test_the_market_rules_are_logged_in_the_canonical_config():
    logged = config().canonical()["fields"]["markets"]["fields"]
    assert set(logged) == {"LSE", "US"}
    usd = logged["US"]["fields"]["thresholds"]["fields"]["USD"]["fields"]
    assert usd == {
        "min_price": {"decimal": "5.00"},
        "min_median_traded_value": {"decimal": "1000000"},
    }
