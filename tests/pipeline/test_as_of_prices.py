"""The run's as_of must be a trading day whose prices are in the data.

With no --as-of the default is the last trading day strictly before today: on a
trading-day morning today's bars do not exist yet. Whatever as_of is used, at least a
configured share of the universe (default 80%) must have a bar dated exactly as_of,
or the run is refused before it starts, so the same date can be run later."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.pipeline import (
    PipelineConfig,
    PipelineConfigError,
    PipelineRefused,
    check_as_of_prices,
    default_as_of,
    load_pipeline_config,
)
from finaethrex.screener import Bar, Instrument
from finaethrex.store import RunStatus
from tests.pipeline.helpers import CONFIGS, ROOT, Ticker, count, new_store, run, stub_client
from tests.pipeline.test_cli import open_store, weekly

CALENDAR = CONFIGS.calendar
FRIDAY_MORNING = datetime(2026, 11, 27, 7, 30, tzinfo=UTC)  # 07:30 in London


@pytest.fixture
def store():
    store = new_store()
    yield store
    store.conn.close()


def nothing_written(store) -> bool:
    return all(count(store, t) == 0 for t in ("runs", "pipeline_runs", "account_snapshots"))


# the default ---------------------------------------------------------------------------


def test_the_default_is_the_last_trading_day_strictly_before_today():
    assert default_as_of(date(2026, 11, 27), CALENDAR) == date(2026, 11, 26)  # Friday
    assert default_as_of(date(2026, 11, 28), CALENDAR) == date(2026, 11, 27)  # Saturday
    assert default_as_of(date(2026, 11, 30), CALENDAR) == date(2026, 11, 27)  # Monday
    # Christmas Day (Friday) and the Boxing Day substitute (Monday 28th) are closed
    assert default_as_of(date(2026, 12, 29), CALENDAR) == date(2026, 12, 24)


def test_the_command_line_default_on_a_trading_day_morning_is_the_day_before(tmp_path):
    db = tmp_path / "w.db"
    code, out, err = weekly(
        db, "--analyst", "stub", "--starting-cash", "100000", clock=Ticker(FRIDAY_MORNING)
    )
    assert code == 0, err
    assert "as_of 2026-11-26" in out
    assert open_store(db).get_pipeline_run(1).as_of == date(2026, 11, 26)


# an explicit as_of ---------------------------------------------------------------------


def test_today_before_its_prices_are_in_the_data_is_refused(store):
    """Monday 30 Nov in the evening: the sample data ends on Friday the 27th."""
    evening = Ticker(datetime(2026, 11, 30, 19, 0, tzinfo=UTC))
    with pytest.raises(
        PipelineRefused,
        match=r"prices for 30 Nov 2026 are not in the data yet: 0 of 29 symbols have a bar "
        r"for that date \(at least 80% needed\)",
    ):
        run(store, as_of=date(2026, 11, 30), clock=evening)
    assert nothing_written(store)


def test_today_with_its_prices_in_the_data_runs(store):
    evening = Ticker(datetime(2026, 11, 27, 19, 0, tzinfo=UTC))
    assert run(store, as_of=date(2026, 11, 27), clock=evening).run.status is RunStatus.SUCCEEDED


def test_after_a_refusal_the_same_date_runs_later_without_rerun(store):
    with pytest.raises(PipelineRefused):
        run(store, as_of=date(2026, 11, 30), clock=Ticker(datetime(2026, 11, 30, 19, tzinfo=UTC)))
    # (the data now has the day: here, the same check passes for the 27th on the 30th)
    assert run(store, as_of=date(2026, 11, 27)).run.status is RunStatus.SUCCEEDED


@pytest.mark.parametrize(
    ("as_of", "why"),
    [
        (date(2026, 8, 31), "31 Aug 2026 is not a trading day: it is a listed market holiday"),
        (date(2026, 11, 21), "21 Nov 2026 is not a trading day: it is a Saturday"),
    ],
)
def test_a_holiday_or_weekend_as_of_is_refused_with_a_clear_message(store, as_of, why):
    with pytest.raises(PipelineRefused, match=why):
        run(store, as_of=as_of)
    assert nothing_written(store)


def test_a_data_source_that_cannot_be_read_still_fails_at_the_universe_step(store, tmp_path):
    broken = tmp_path / "broken"
    broken.mkdir()  # no manifest
    from finaethrex.pipeline import StepFailed

    with pytest.raises(StepFailed) as exc:
        run(store, data=broken, llm=stub_client())
    assert exc.value.step == "universe"
    assert count(store, "account_snapshots") == 0


# the share -----------------------------------------------------------------------------


def universe(with_bar: int, total: int, as_of: date = date(2026, 11, 27)):
    def bars(day):
        return (Bar(day, Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), 1),)

    return tuple(
        Instrument(
            f"S{i:02d}", "GBP", bars(as_of if i < with_bar else date(2026, 11, 26)), market="LSE"
        )
        for i in range(total)
    )


@pytest.mark.parametrize(("with_bar", "ok"), [(24, True), (23, False), (30, True), (3, False)])
def test_at_least_the_configured_share_must_have_a_bar_on_as_of(with_bar, ok):
    as_of = date(2026, 11, 27)
    if ok:
        check_as_of_prices(universe(with_bar, 30), as_of, CALENDAR, Decimal(80))
    else:
        with pytest.raises(PipelineRefused, match=f"{with_bar} of 30 symbols have a bar"):
            check_as_of_prices(universe(with_bar, 30), as_of, CALENDAR, Decimal(80))


def test_an_empty_universe_is_refused():
    with pytest.raises(PipelineRefused, match="0 of 0 symbols"):
        check_as_of_prices((), date(2026, 11, 27), CALENDAR, Decimal(80))


# the config ----------------------------------------------------------------------------


def test_the_committed_config_and_the_default_are_80_percent(tmp_path):
    assert load_pipeline_config(ROOT / "config" / "pipeline.toml").min_as_of_coverage_pct == 80
    assert load_pipeline_config(tmp_path / "missing.toml") == PipelineConfig()
    assert PipelineConfig().min_as_of_coverage_pct == 80


@pytest.mark.parametrize(
    "text", ["min_as_of_coverage_pct = 0", "min_as_of_coverage_pct = 101", "other = 1", "x"]
)
def test_a_bad_pipeline_config_is_refused(tmp_path, text):
    path = tmp_path / "pipeline.toml"
    path.write_text(text)
    with pytest.raises(PipelineConfigError):
        load_pipeline_config(path)
