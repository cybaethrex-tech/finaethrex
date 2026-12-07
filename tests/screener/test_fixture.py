"""The saved universe is exactly what the generator builds, and covers every case."""

import json

from finaethrex.screener import load_config
from tests.screener.build_universe import CONFIG, SPECS, UNIVERSE, build, dumps
from tests.screener.helpers import calendar, universe

REPO_CONFIG = CONFIG.parents[3] / "config" / "screener.toml"


def test_saved_fixture_matches_the_generator():
    assert json.loads(UNIVERSE.read_text()) == build()
    assert UNIVERSE.read_text() == dumps(build())


def test_fixture_has_every_instrument_the_generator_describes():
    assert [i.symbol for i in universe()] == list(SPECS)


def test_fixture_bars_are_on_trading_days():
    cal = calendar()
    for instrument in universe():
        assert all(cal.is_trading_day(b.date) for b in instrument.bars), instrument.symbol


def test_test_config_matches_production_apart_from_top_n_and_holidays():
    prod, test = load_config(REPO_CONFIG), load_config(CONFIG)
    assert prod.eligibility == test.eligibility
    assert prod.scoring == test.scoring
    assert prod.weights == test.weights
    assert prod.base_currency == test.base_currency
    assert prod.max_bad_data_pct == test.max_bad_data_pct
    assert set(test.lse_holidays) <= set(prod.lse_holidays)
