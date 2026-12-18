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
from tests.data.test_importer import CALENDARS, FETCHED, Fake, raw

DAY = date(2026, 12, 15)
ADP = {"close": 300.71, "high": 309.76, "low": 300.64}  # regular trading
EARLY = {"close": "300.0057", "high": "309.76", "low": "300.0057"}  # with after-hours trades
FINAL = {"close": "300.71", "high": "309.76", "low": "300.64"}


def quote(prices=ADP, *, day=DAY, zone="America/New_York", **changes):
    closed = datetime(day.year, day.month, day.day, 16, 0, tzinfo=ZoneInfo(zone))
    return {"time": closed.timestamp(), "zone": zone, **prices, **changes}


def check(bar, q, currency="USD"):
    row = {"date": DAY.isoformat(), "open": bar["high"], "adj_close": bar["close"], "volume": "1"}
    d = Download("ADP.US", "ADP", "US", "USD", bars=[row | bar])
    check_settled({"ticker": "ADP", "info": {"currency": currency}, "quote": q}, d)


def test_a_bar_that_agrees_with_regular_trading_is_final():
    check(FINAL, quote())


@pytest.mark.parametrize("name", ["close", "high", "low"])
def test_a_bar_holding_after_hours_trades_is_not_final(name):
    with pytest.raises(Unsettled, match=f"the {name} for 2026-12-15 is not final"):
        check(FINAL | {name: "300.0057"}, quote())
    with pytest.raises(Unsettled, match="300.0057 in the daily prices, 300.71 in regular"):
        check(EARLY, quote())


def test_rounding_is_not_a_difference():
    check(FINAL, quote(low=300.640015, close=300.709991))


def test_a_quote_in_pence_is_compared_in_pounds():
    pence = {"close": 2036.0, "high": 2044.0, "low": 2010.0}
    pounds = {"close": "20.36", "high": "20.44", "low": "20.1"}
    check(pounds, quote(pence), currency="GBp")
    with pytest.raises(Unsettled, match="the low"):
        check(pounds | {"low": "20"}, quote(pence), currency="GBp")


def test_a_quote_for_a_later_day_leaves_an_older_bar_alone():
    check(EARLY, quote(day=date(2026, 12, 16)))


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
    r["quote"]["low"] *= 1.01
    with pytest.raises(Unsettled):
        source.fetch(entry, date(2024, 1, 1), FETCHED)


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
    assert "1 symbols' last prices are not final yet: asking again in 10m 00s" in err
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
