"""Each instrument is checked against its own market's calendar and data date.

US shares in dollars are screened (PR 4.6); these tests make sure they are measured on
their own calendar and date, and never count as bad data or break a London run."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from finaethrex.screener import Instrument, ScreenerInputError, record_screen, screen
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import ExclusionCode
from finaethrex.store import Store, connect, migrate
from tests.screener.helpers import AS_OF, config, flat_bar, universe

THANKSGIVING = date(2026, 11, 26)


def us_days(end: date, count: int) -> list[date]:
    cal = TradingCalendar(config().us_holidays)
    days, day = [], end
    while len(days) < count:
        if cal.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def us_instrument(end: date = AS_OF, symbol: str = "BOE.US", count: int = 300) -> Instrument:
    closes = [Decimal(100) + Decimal(i) / 10 for i in range(count)]
    bars = tuple(
        flat_bar(d, c, 5_000_000) for d, c in zip(us_days(end, count), closes, strict=True)
    )
    return Instrument(symbol, "USD", bars, market="US")


def test_the_config_has_a_holiday_list_for_each_market():
    c = config()
    assert c.lse_holidays and c.us_holidays
    assert THANKSGIVING in c.us_holidays and THANKSGIVING not in c.lse_holidays
    assert c.calendar_for("US").holidays == frozenset(c.us_holidays)
    assert c.calendar_for("LSE").holidays == frozenset(c.lse_holidays)
    with pytest.raises(KeyError):
        c.calendar_for("XETRA")


def test_a_us_share_trading_on_a_uk_bank_holiday_is_not_bad_data():
    # 31 Aug 2026 is a UK bank holiday and a normal US session.
    inst = us_instrument()
    assert date(2026, 8, 31) in {b.date for b in inst.bars}
    result = screen((*universe(), inst), AS_OF, config())
    assert "BOE.US" in {s.symbol for s in result.scored}
    assert "BOE.US" not in {e.symbol for e in result.excluded}


def test_a_us_share_is_measured_on_its_own_calendar_and_date():
    # The US share is screened: its last bar is the US date
    # (Wednesday, before Thanksgiving), a day before the run's date, and that is not stale
    # or a gap, though London traded on Thanksgiving.
    us_date = date(2026, 11, 25)
    inst = us_instrument(end=us_date)
    usd = config(eligibility__max_stale_trading_days=0)
    result = screen((*universe(), inst), date(2026, 11, 26), usd, market_dates={"US": us_date})
    assert "BOE.US" in {s.symbol for s in result.scored}


def test_without_its_market_date_a_us_share_is_read_at_the_run_date():
    inst = us_instrument(end=date(2026, 11, 25))
    usd = config(eligibility__max_stale_trading_days=0)
    result = screen((*universe(), inst), date(2026, 11, 27), usd)
    (ex,) = [e for e in result.excluded if e.symbol == "BOE.US"]
    assert ex.code is ExclusionCode.STALE  # Wed to Fri, Thanksgiving not counted: 1 day


def test_a_market_date_after_the_run_date_is_refused():
    with pytest.raises(ScreenerInputError, match="after the run's as_of"):
        screen(universe(), AS_OF, config(), market_dates={"US": AS_OF + timedelta(days=1)})


def test_an_unknown_market_is_bad_data():
    (first, *rest) = universe()
    odd = replace(first, market="XETRA")
    result = screen((odd, *rest), AS_OF, config(max_bad_data_pct=Decimal(50)))
    (ex,) = [e for e in result.excluded if e.symbol == first.symbol]
    assert ex.code is ExclusionCode.BAD_DATA and "XETRA" in ex.detail


def test_us_holidays_must_cover_the_window_when_a_us_share_is_in_the_universe():
    c = config(us_holidays=tuple(d for d in config().us_holidays if d.year != 2026))
    screen(universe(), AS_OF, c)  # no US share: the US list is not needed
    with pytest.raises(ScreenerInputError, match="no US holidays are listed for 2026"):
        screen((*universe(), us_instrument()), AS_OF, c)


# the market carried through the result (PR 4.1) ----------------------------------------


def test_every_exclusion_and_score_carries_its_instruments_market():
    in_pounds = replace(us_instrument(symbol="GBP.US"), currency="GBP")
    result = screen((*universe(), us_instrument(), in_pounds), AS_OF, config())
    markets = {e.symbol: e.market for e in result.excluded}
    assert markets.pop("GBP.US") == "US"  # a US line in pounds is excluded for currency
    assert set(markets.values()) == {"LSE"}
    assert {s.symbol: s.market for s in result.scored}["BOE.US"] == "US"
    assert {s.market for s in result.scored} == {"LSE", "US"}
    data = result.to_dict()
    assert {e["symbol"]: e["market"] for e in data["excluded"]}["GBP.US"] == "US"
    assert {s["symbol"]: s["market"] for s in data["scored"]}["BOE.US"] == "US"


def test_a_scored_us_share_carries_its_market_to_its_candidate_row():
    us_date = date(2026, 11, 25)
    usd = config(eligibility__max_stale_trading_days=0)
    result = screen(
        (
            *universe(),
            us_instrument(end=us_date),
            # nine more, so the US is not a thin market (min_eligible_per_market)
            *(us_instrument(end=us_date, symbol=f"U{i}.US") for i in range(9)),
        ),
        date(2026, 11, 26),
        usd,
        market_dates={"US": us_date},
    )
    (scored,) = [s for s in result.scored if s.symbol == "BOE.US"]
    assert (scored.market, scored.to_dict()["market"]) == ("US", "US")

    now = datetime(2026, 11, 27, 7, 0, tzinfo=UTC)
    conn = connect()
    migrate(conn, now)
    store = Store(conn)
    run = store.start_run(now)
    _, candidates = record_screen(store, run.id, result, now)
    assert {c.symbol: c.market for c in candidates} == {s.symbol: s.market for s in result.selected}
    assert {c.symbol: c.market for c in candidates}["BOE.US"] == "US"
    conn.close()


def test_an_unknown_market_is_kept_on_its_exclusion():
    (first, *rest) = universe()
    odd = replace(first, market="XETRA")
    result = screen((odd, *rest), AS_OF, config(max_bad_data_pct=Decimal(50)))
    (ex,) = [e for e in result.excluded if e.symbol == first.symbol]
    assert (ex.market, ex.to_dict()["market"]) == ("XETRA", "XETRA")


def test_a_market_that_is_not_a_string_is_none_on_its_exclusion():
    (first, *rest) = universe()
    odd = replace(first, market=None)
    result = screen((odd, *rest), AS_OF, config(max_bad_data_pct=Decimal(50)))
    (ex,) = [e for e in result.excluded if e.symbol == first.symbol]
    assert (ex.code, ex.market, ex.to_dict()["market"]) == (ExclusionCode.BAD_DATA, None, None)
    assert "None" in ex.detail  # the repr stays in the detail
