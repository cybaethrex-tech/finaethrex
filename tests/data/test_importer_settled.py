"""The last day's prices must be final: the daily bar agrees with the provider's own
regular-hours quote, or the symbol is asked for again and then skipped. Offline. The New
York numbers are Yahoo's for 15 Dec 2026, when its early bars held after-hours trades."""

from __future__ import annotations

import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from finaethrex.data.files import load_directory
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer import yahoo
from finaethrex.data.importer.sources import (
    SOURCES,
    Download,
    SourceError,
    UniverseEntry,
    Unsettled,
)
from finaethrex.data.importer.yahoo import YahooSource, check_settled
from tests.data.test_importer import CALENDARS, FETCHED, Fake, _fake_yfinance, raw

DAY = date(2026, 12, 15)
ADP = {"close": 300.71, "high": 309.76, "low": 300.64}  # regular trading
EARLY = {"close": "300.0057", "high": "309.76", "low": "300.0057"}  # with after-hours trades
FINAL = {"close": "300.71", "high": "309.76", "low": "300.64"}


def quote(prices=ADP, *, day=DAY, zone="America/New_York", **changes):
    closed = datetime(day.year, day.month, day.day, 16, 0, tzinfo=ZoneInfo(zone))
    return {"time": closed.timestamp(), "zone": zone, **prices, **changes}


def check(bar, q, currency="USD", fetched_on=date(2026, 12, 16)):
    row = {"date": DAY.isoformat(), "open": bar["high"], "adj_close": bar["close"], "volume": "1"}
    d = Download("ADP.US", "ADP", "US", "USD", bars=[row | bar])
    check_settled({"ticker": "ADP", "info": {"currency": currency}, "quote": q}, d, fetched_on)


def test_a_bar_that_agrees_with_regular_trading_is_final():
    check(FINAL, quote())


@pytest.mark.parametrize("name", ["close", "high", "low"])
def test_a_bar_far_from_regular_trading_is_not_final(name):
    with pytest.raises(Unsettled, match=f"the {name} for 2026-12-15 is not final"):
        check(FINAL | {name: "297.00"}, quote())


def test_a_bar_holding_after_hours_trades_is_not_final():
    with pytest.raises(Unsettled, match="300.0057 in the daily prices, 300.71 in regular"):
        check(EARLY, quote())


@pytest.mark.parametrize(
    ("symbol", "early", "final"),
    [("V", "416.07", 417.06), ("ADP", "300.0057", 300.71), ("ABNB", "179.2013", 180.12),
     ("COST", "1011.08", 1011.81)],
)  # fmt: skip
def test_the_close_alone_refuses_every_share_of_the_16_december_incident(symbol, early, final):
    same = {"high": final * 1.02, "low": final * 0.98}
    bar = {"close": early, **{k: str(v) for k, v in same.items()}}
    with pytest.raises(Unsettled, match="the close for"):
        check(bar, quote({"close": final, **same}))


@pytest.mark.parametrize(
    ("bar", "quoted"),
    [({"close": "104.93", "high": "105.62", "low": "103.2"},
      {"close": 104.93, "high": 105.61, "low": 103.58}),
     ({"close": "337.76", "high": "338.8", "low": "326.33"},
      {"close": 337.76, "high": 338.6, "low": 326.33})],
    ids=["ABT: the bar's low was right", "AAPL"],
)  # fmt: skip
def test_a_quote_whose_high_or_low_is_slightly_off_is_no_reason_to_refuse(bar, quoted):
    """Yahoo's figures for 18 Dec 2026, on the morning of 19 Dec."""
    check(bar, quote(quoted))


@pytest.mark.parametrize("name", ["high", "low"])
def test_a_high_or_low_is_refused_from_just_over_one_percent(name):
    q = quote({"close": 100.0, "high": 100.0, "low": 100.0})
    bar = {"close": "100", "high": "100", "low": "100"}
    for value in ("101", "99"):
        check(bar | {name: value}, q)
    for value in ("101.01", "98.99"):
        with pytest.raises(Unsettled, match=f"the {name}"):
            check(bar | {name: value}, q)


def test_rounding_is_not_a_difference():
    check(FINAL, quote(low=300.640015, close=300.709991))


def test_a_quote_in_pence_is_compared_in_pounds():
    pence = {"close": 2036.0, "high": 2044.0, "low": 2010.0}
    pounds = {"close": "20.36", "high": "20.44", "low": "20.1"}
    check(pounds, quote(pence), currency="GBp")
    with pytest.raises(Unsettled, match="the low"):
        check(pounds | {"low": "19.8"}, quote(pence), currency="GBp")


def test_once_the_next_session_has_opened_its_quote_says_nothing_about_the_bar():
    check(EARLY, quote(day=date(2026, 12, 16)))


def test_a_quote_one_day_ahead_of_the_fetch_day_passes():
    """A market east of London can already be on the next calendar day."""
    check(EARLY, quote(day=date(2026, 12, 17), zone="Asia/Tokyo"))


@pytest.mark.parametrize("ahead", [2, 3, 30])
def test_a_quote_more_than_a_day_ahead_of_the_fetch_day_is_refused(ahead):
    day = date.fromordinal(date(2026, 12, 16).toordinal() + ahead)
    with pytest.raises(Unsettled, match=f"the last quote is from {day}, more than a day after"):
        check(FINAL, quote(day=day))


def test_a_finished_session_without_a_usable_bar_is_not_final():
    with pytest.raises(Unsettled, match="no usable bar yet for 2026-12-16"):
        check(FINAL, quote(day=date(2026, 12, 16)), fetched_on=date(2026, 12, 17))


def test_a_bar_newer_than_the_last_quote_is_not_final():
    with pytest.raises(Unsettled, match="the last quote is from 2026-12-14"):
        check(FINAL, quote(day=date(2026, 12, 14)))


@pytest.mark.parametrize(
    "q",
    [
        None,
        {},
        quote(time=None),
        {**quote(), "zone": None},
        {**quote(), "zone": "No/Where"},
        quote(low=None),
    ],
    ids=["none", "empty", "no time", "no zone", "unknown zone", "no low"],
)
def test_a_bar_that_cannot_be_checked_is_not_taken_as_final(q):
    with pytest.raises(Unsettled, match="cannot be checked"):
        check(FINAL, q)


def test_the_yahoo_source_checks_what_it_fetched(monkeypatch):
    r = raw("vod")
    entry = UniverseEntry("VOD", "Vodafone Group", "LSE", {"yfinance": "VOD.L"})
    last = yahoo.convert(entry, r, FETCHED, CALENDARS).bars[-1]
    row = next(x for x in r["history"] if x["date"] == last["date"])
    day = date.fromisoformat(last["date"])
    prices = {k: row[k] for k in ("close", "high", "low")}
    monkeypatch.setattr(yahoo, "fetch_raw", lambda *a: r)
    source = YahooSource(CALENDARS, today=FETCHED)
    r["quote"] = quote(prices, day=day, zone="Europe/London")
    assert source.fetch(entry, date(2024, 1, 1), FETCHED).bars[-1] == last
    r["quote"]["close"] *= 1.001
    with pytest.raises(Unsettled):
        source.fetch(entry, date(2024, 1, 1), FETCHED)


def fake_yahoo(monkeypatch, info):
    """The fake yfinance with ``info``, and a count of the times its cache was cleared."""
    import sys
    import types

    _fake_yfinance(monkeypatch)
    yf = sys.modules["yfinance"]
    base, cleared = yf.Ticker, []
    cache_get = types.SimpleNamespace(cache_clear=lambda: cleared.append(1))
    data = types.SimpleNamespace(YfData=types.SimpleNamespace(cache_get=cache_get))
    ticker = type("T", (base,), {"info": info})
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=ticker, data=data))
    return cleared


def test_the_quote_is_read_from_yahoo_s_own_field_names(monkeypatch):
    info = {
        "currency": "USD",
        "regularMarketTime": 1797368401,
        "exchangeTimezoneName": "America/New_York",
        "regularMarketPrice": 300.71,
        "regularMarketDayHigh": 309.76,
        "regularMarketDayLow": 300.64,
        "postMarketPrice": 300.0057,
    }
    fake_yahoo(monkeypatch, info)
    got = yahoo.fetch_raw("ADP", date(2026, 1, 1), date(2026, 12, 16))["quote"]
    assert got == {"time": 1797368401, "zone": "America/New_York", **ADP}


def test_asking_again_never_gets_yfinance_s_kept_answer(monkeypatch):
    cleared = fake_yahoo(monkeypatch, {"currency": "USD"})
    for n in (1, 2):
        yahoo.fetch_raw("ADP", date(2026, 1, 1), date(2026, 12, 16))
        assert len(cleared) == n


def test_the_installed_yfinance_still_has_the_cache_that_is_cleared():
    yf = pytest.importorskip("yfinance")  # not in the dev install, so not in CI
    assert callable(yf.data.YfData.cache_get.cache_clear)


# the command -----------------------------------------------------------------------------


class Settling(Fake):
    """VOD is not final for its first ``times`` fetches."""

    def __init__(self, times, then=None):
        super().__init__()
        self.times, self.then, self.asked = times, then, []

    def fetch(self, entry, start, end):
        self.asked.append(entry.symbol)
        if entry.symbol == "VOD":
            if self.asked.count("VOD") <= self.times:
                raise Unsettled("VOD.L: the low for 2026-11-02 is not final")
            if self.then:
                raise self.then
        return super().fetch(entry, start, end)


def run(monkeypatch, tmp_path, fake, *extra):
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: fake, ()))
    universe = tmp_path / "u.csv"
    universe.write_text(
        "symbol,name,market,fake\nVOD,Vodafone Group,LSE,VOD.L\nCPG,Compass Group,LSE,CPG.L\n"
    )
    out, err, slept = io.StringIO(), io.StringIO(), []
    args = ["--provider", "fake", "--universe", str(universe), "--out", str(tmp_path / "md")]
    code = cli.main([*args, *extra], {}, out=out, err=err, sleep=slept.append)
    waits = [s for s in slept if s == cli.UNSETTLED_WAIT_SECONDS]
    return code, out.getvalue(), err.getvalue(), waits


def test_only_the_symbols_not_final_are_asked_for_again(monkeypatch, tmp_path):
    fake = Settling(2)
    code, out, err, waits = run(monkeypatch, tmp_path, fake)
    assert code == 0 and "2 downloaded, 0 failed" in out
    assert fake.asked == ["VOD", "CPG", "VOD", "VOD"] and len(waits) == 2
    assert "1 not final yet or not checkable: asking again in 10m 00s" in err
    assert list(load_directory(tmp_path / "md")) == ["CPG", "VOD"]


def test_prices_that_are_final_at_once_cost_no_wait(monkeypatch, tmp_path):
    code, _, _, waits = run(monkeypatch, tmp_path, Settling(0))
    assert code == 0 and waits == []


def test_prices_that_never_become_final_write_nothing(monkeypatch, tmp_path):
    fake = Settling(99)
    code, _, err, waits = run(monkeypatch, tmp_path, fake)
    assert code == cli.REFUSED and "1 of 2 symbols failed" in err
    assert len(waits) == cli.UNSETTLED_RETRIES
    assert fake.asked.count("VOD") == 1 + cli.UNSETTLED_RETRIES
    assert not (tmp_path / "md").exists()


def test_a_few_symbols_never_final_are_skipped_with_the_reason(monkeypatch, tmp_path):
    code, out, err, _ = run(monkeypatch, tmp_path, Settling(99), "--max-failed-pct", "50")
    assert code == 0 and "skipped 1: VOD" in out and "is not final" in err
    assert list(load_directory(tmp_path / "md")) == ["CPG"]


def test_another_failure_on_the_second_ask_is_not_asked_again(monkeypatch, tmp_path):
    fake = Settling(1, then=SourceError("VOD.L: gone"))
    code, _, err, waits = run(monkeypatch, tmp_path, fake, "--max-failed-pct", "50")
    assert code == 0 and len(waits) == 1 and "VOD: skipped: VOD.L: gone" in err
