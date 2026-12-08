"""Each market's data date in a run: worked out at the start, never after the run's
as_of, used to read and screen that market's shares, checked for prices per market,
kept with the run, and reused by a rerun so it reads exactly the same data."""

import shutil
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.pipeline import PipelineRefused
from finaethrex.pipeline.weekly import check_prices_by_market
from finaethrex.screener.models import Bar, Instrument
from finaethrex.store import StoreError
from tests.pipeline.helpers import AS_OF, CONFIGS, SAMPLE, T0, Ticker, new_store, run

US = "QXDL.US"
WEDNESDAY = date(2026, 11, 25)  # the US session before Thanksgiving


def test_a_run_keeps_each_market_s_date():
    store = new_store()
    result = run(store)
    assert store.get_pipeline_run(result.run.id).market_dates == {"US": AS_OF}
    store.conn.close()


def test_a_us_session_still_trading_is_not_used():
    # Friday 27 Nov, 20:00 UK: London has closed, New York has not; Thursday was
    # Thanksgiving, so the US share is read as of Wednesday.
    store = new_store()
    result = run(store, clock=Ticker(datetime(2026, 11, 27, 20, 0, tzinfo=UTC)))
    assert store.get_pipeline_run(result.run.id).market_dates == {"US": WEDNESDAY}
    (us,) = [i for i in result.universe if i.symbol == US]
    assert us.bars[-1].date == WEDNESDAY
    lse = [i for i in result.universe if i.market == "LSE" and i.bars]
    assert max(i.bars[-1].date for i in lse) == AS_OF
    store.conn.close()


def test_a_rerun_reads_the_same_us_date_as_the_run_it_repeats():
    store = new_store()
    run(store, clock=Ticker(datetime(2026, 11, 27, 20, 0, tzinfo=UTC)))
    again = run(store, rerun=True, clock=Ticker(T0))  # Saturday: Friday's session is done
    assert store.get_pipeline_run(again.run.id).market_dates == {"US": WEDNESDAY}
    store.conn.close()


def test_missing_us_prices_refuse_the_run_and_name_the_market(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(SAMPLE, data)
    bars = data / "bars" / f"{US}.csv"
    lines = bars.read_text().splitlines()
    bars.write_text("\n".join(lines[:-1]) + "\n")  # no bar for Friday
    store = new_store()
    with pytest.raises(PipelineRefused, match=r"US prices for 27 Nov 2026 are not in the data"):
        run(store, data=data)
    store.conn.close()


def _instruments(market, symbols, day):
    bar = Bar(day, Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), 1)
    return [Instrument(s, "GBP", (bar,), market=market) for s in symbols]


def test_prices_are_counted_per_market():
    calendars = {m: CONFIGS.screener.calendar_for(m) for m in ("LSE", "US")}
    lse = _instruments("LSE", [f"L{i}" for i in range(10)], AS_OF)
    us_late = _instruments("US", [f"U{i}.US" for i in range(40)], WEDNESDAY)
    dates = {"LSE": AS_OF, "US": AS_OF}
    with pytest.raises(PipelineRefused, match="US prices for 27 Nov 2026.*0 of 40 symbols"):
        check_prices_by_market([*lse, *us_late], dates, calendars, Decimal(80))
    # The same US prices read at their own date: both markets pass, though the US
    # shares outnumber the London ones four to one.
    check_prices_by_market(
        [*lse, *us_late], {"LSE": AS_OF, "US": WEDNESDAY}, calendars, Decimal(80)
    )


def test_the_store_checks_the_market_dates():
    store = new_store()
    r = store.start_run(T0)
    kwargs = dict(as_of=AS_OF, analyst="stub", data_dir="d", rerun=False, created_at=T0)
    with pytest.raises(StoreError, match="unknown market"):
        store.add_pipeline_run(r.id, market_dates={"XETRA": AS_OF}, **kwargs)
    with pytest.raises(StoreError, match="after the run's as_of"):
        store.add_pipeline_run(r.id, market_dates={"US": date(2026, 11, 30)}, **kwargs)
    store.add_pipeline_run(r.id, market_dates={"US": WEDNESDAY}, **kwargs)
    assert store.get_pipeline_run(r.id).market_dates == {"US": WEDNESDAY}
    store.conn.close()


def test_a_run_recorded_before_markets_reads_as_london_only():
    store = new_store()
    r = store.start_run(T0)
    store.add_pipeline_run(
        r.id, as_of=AS_OF, analyst="stub", data_dir="d", rerun=False, created_at=T0
    )
    assert store.get_pipeline_run(r.id).market_dates == {}
    store.conn.close()


def _old_run(store):
    """A succeeded run for AS_OF as one recorded before markets had their own dates
    (migration 0010) reads back: no market dates."""
    from finaethrex.store import RunStatus

    r = store.start_run(T0)
    store.add_pipeline_run(
        r.id, as_of=AS_OF, analyst="stub", data_dir="d", rerun=False, created_at=T0
    )
    store.finish_run(r.id, RunStatus.SUCCEEDED, T0)


def test_a_rerun_of_a_run_recorded_before_markets_reads_london_dates_only():
    store = new_store()
    _old_run(store)
    again = run(store, rerun=True)
    assert store.get_pipeline_run(again.run.id).market_dates == {}  # nothing new picked up
    assert again.market_dates == {}
    assert again.notes[:1] == (  # then the screen's note on the thin US market
        f"rerun of a run recorded before markets had their own dates: London's date only "
        f"({AS_OF:%d %b %Y}), as the original read",
    )
    store.conn.close()


def test_the_command_prints_the_market_dates_and_the_note():
    import io

    from finaethrex.pipeline.__main__ import _report

    store = new_store()
    first = run(store)
    out = io.StringIO()
    _report(first, "stub", out)
    assert "  dates: London 27 Nov 2026, US 27 Nov 2026" in out.getvalue()
    store.conn.close()
    store = new_store()
    _old_run(store)
    again = run(store, rerun=True)
    out = io.StringIO()
    _report(again, "stub", out)
    text = out.getvalue()
    assert "  dates: London 27 Nov 2026" in text and "US 27" not in text
    assert "  note: rerun of a run recorded before markets had their own dates" in text
    store.conn.close()
