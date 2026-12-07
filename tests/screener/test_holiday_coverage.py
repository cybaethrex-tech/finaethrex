"""The screen refuses to run on a stale holiday list.

A year with no listed holidays means the list was not kept up to date, not that the
market never closed, so ``as_of`` and the start of the lookback window must both fall
in years that have at least one listed holiday. The test config lists 2025 and 2026.
"""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from finaethrex.screener import ScreenerInputError, TradingCalendar, load_config, screen
from finaethrex.screener.screen import lookback_start
from tests.screener.helpers import AS_OF, config, universe
from tests.screener.test_fixture import REPO_CONFIG


def with_holidays(*extra: date):
    return config(lse_holidays=(*config().lse_holidays, *extra))


def previous_trading_day(cal: TradingCalendar, day: date) -> date:
    day -= timedelta(days=1)
    while not cal.is_trading_day(day):
        day -= timedelta(days=1)
    return day


def as_of_with_lookback_start(cfg, first: date) -> date:
    """The as_of whose lookback window starts exactly on ``first``."""
    cal = TradingCalendar(cfg.lse_holidays)
    day = first
    while lookback_start(cal, day, cfg) < first:
        day += timedelta(days=1)
    assert lookback_start(cal, day, cfg) == first
    return day


def test_covered_years_run():
    assert screen(universe(), AS_OF, config()).scored


# as_of end -------------------------------------------------------------------------


def test_as_of_in_a_year_with_no_holidays_raises():
    with pytest.raises(
        ScreenerInputError, match=r"no LSE holidays are listed for 2027, the year of as_of"
    ):
        screen(universe(), date(2027, 1, 4), config())


def test_as_of_on_the_last_day_of_a_covered_year_runs():
    screen(universe(), date(2026, 12, 31), config())  # 2026 is covered
    with pytest.raises(ScreenerInputError, match="2027"):
        screen(universe(), date(2027, 1, 1), config())  # the next day is not


def test_listing_the_as_of_year_lets_the_screen_run():
    screen(universe(), date(2027, 1, 4), with_holidays(date(2027, 1, 1)))


# lookback-window end ---------------------------------------------------------------


def test_lookback_start_in_a_year_with_no_holidays_raises():
    # as_of in mid 2025 is covered, but its 252-day window starts in 2024.
    with pytest.raises(
        ScreenerInputError,
        match=r"no LSE holidays are listed for 2024, the year of the start of the lookback window",
    ):
        screen(universe(), date(2025, 6, 30), config())


def test_lookback_start_boundary():
    cfg = config()
    cal = TradingCalendar(cfg.lse_holidays)
    first_of_2025 = date(2025, 1, 2)  # 1 January is a holiday
    as_of = as_of_with_lookback_start(cfg, first_of_2025)
    screen(universe(), as_of, cfg)  # window starts on the first trading day of 2025

    one_day_earlier = previous_trading_day(cal, as_of)
    assert lookback_start(cal, one_day_earlier, cfg).year == 2024
    with pytest.raises(ScreenerInputError, match="2024, the year of the start of the lookback"):
        screen(universe(), one_day_earlier, cfg)


def test_listing_the_lookback_year_lets_the_screen_run():
    screen(universe(), date(2025, 6, 30), with_holidays(date(2024, 12, 25)))


def test_lookback_uses_the_longest_window():
    """A longer gap lookback pushes the window start, and the check, further back."""
    cfg = config(eligibility__gap_lookback_trading_days=600)
    with pytest.raises(ScreenerInputError, match="2024"):
        screen(universe(), AS_OF, cfg)


def test_checked_before_the_universe():
    """A stale list is reported even when the universe is also unusable."""
    with pytest.raises(ScreenerInputError, match="no LSE holidays are listed for 2027"):
        screen([], date(2027, 1, 4), config())


def test_production_config_covers_a_screen_today():
    prod = load_config(REPO_CONFIG)
    cal = TradingCalendar(prod.lse_holidays)
    start = lookback_start(cal, AS_OF, prod)
    assert set(range(start.year, AS_OF.year + 1)) <= cal.years_covered


# years in between -----------------------------------------------------------------------


def test_a_year_inside_the_window_with_no_holidays_raises():
    """Both ends covered is not enough when the window spans three calendar years."""
    base = config(eligibility__gap_lookback_trading_days=600)
    cfg = replace(
        base, lse_holidays=(*(d for d in base.lse_holidays if d.year != 2025), date(2024, 12, 25))
    )
    cal = TradingCalendar(cfg.lse_holidays)
    assert {AS_OF.year, lookback_start(cal, AS_OF, cfg).year} == {2026, 2024}
    with pytest.raises(
        ScreenerInputError,
        match=r"no LSE holidays are listed for 2025, a year inside the lookback window",
    ):
        screen(universe(), AS_OF, cfg)
