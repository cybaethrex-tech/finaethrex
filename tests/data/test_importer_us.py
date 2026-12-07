"""US shares in the importer: the market column, several universes in one download, the
US calendar and publication lag, the market in the manifest, and the download's time and
throttle count. Offline: saved responses and fake sources."""

from __future__ import annotations

import io
import json
from datetime import date

import pytest

from finaethrex.data.files import load_directory
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer.sources import SOURCES, SourceError, Throttled, UniverseEntry
from finaethrex.data.importer.yahoo import convert, convert_rates, known_from
from tests.data.test_importer import CALENDARS, FETCHED, raw

BOE = UniverseEntry("BOE.US", "Boeing Example", "US", {"yfinance": "BA"})


def write(path, text):
    path.write_text(text)
    return path


# the universe file -----------------------------------------------------------------------


def test_the_universe_file_names_each_symbol_s_market(tmp_path):
    u = write(
        tmp_path / "u.csv", "symbol,name,market,yfinance\nBA,BAE,LSE,BA.L\nBA.US,Boeing,US,BA\n"
    )
    entries = cli.load_universe(u)
    assert [(e.symbol, e.market, e.tickers["yfinance"]) for e in entries] == [
        ("BA", "LSE", "BA.L"),
        ("BA.US", "US", "BA"),
    ]


@pytest.mark.parametrize(
    "text, message",
    [
        ("symbol,name,yfinance\nBA,BAE,BA.L\n", "the first columns must be symbol,name,market"),
        (
            "symbol,name,market,yfinance\nBA,Boeing,US,BA\n",
            r"BA is a US symbol, so it must end in \.US",
        ),
        ("symbol,name,market,yfinance\nBA.US,BAE,LSE,BA.L\n", "its market must be US, not LSE"),
        ("symbol,name,market,yfinance\nBA,BAE,,BA.L\n", "symbol, name and market are required"),
        ("symbol,name,market,yfinance\nBA,BAE,XETRA,BA.L\n", "market 'XETRA' must be one of"),
    ],
)
def test_a_bad_universe_line_is_refused(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        cli.load_universe(write(tmp_path / "u.csv", text))


def test_the_us_universe_file_is_valid():
    entries = cli.load_universe(cli.ROOT / "config" / "universes" / "us.csv")
    assert 140 <= len(entries) <= 210
    assert all(e.market == "US" and e.symbol.endswith(".US") for e in entries)
    by = {e.symbol: e.tickers["yfinance"] for e in entries}
    assert by["BA.US"] == "BA" and by["AAPL.US"] == "AAPL"
    assert by["BRK.B.US"] == "BRK-B"  # Yahoo writes the class with a dash
    assert "GOOG.US" in by and "GOOGL.US" in by  # both share classes


def test_the_ftse100_universe_file_is_all_london():
    entries = cli.load_universe(cli.ROOT / "config" / "universes" / "ftse100.csv")
    assert len(entries) == 100 and {e.market for e in entries} == {"LSE"}


# conversion ------------------------------------------------------------------------------


def test_a_us_share_keeps_bars_on_uk_holidays_and_drops_us_ones():
    r = raw("cpg")  # a USD response; read here as a US share
    days = [row["date"] for row in r["history"]]
    d = convert(BOE, r, FETCHED, CALENDARS)
    kept = {b["date"] for b in d.bars}
    for day in days:
        is_us_holiday = date.fromisoformat(day) in CALENDARS["US"].holidays
        assert (day in kept) is not is_us_holiday or day >= FETCHED.isoformat()


def test_us_figures_are_known_90_days_after_the_period_ends():
    assert known_from(date(2025, 12, 31), "US") == date(2026, 3, 31)
    assert known_from(date(2025, 12, 31), "LSE") == date(2026, 5, 7)  # 4 months + 7 days


# the command -----------------------------------------------------------------------------


class Fake:
    name = "fake"

    def __init__(self, throttle=()):
        self.throttle = set(throttle)

    def fetch(self, entry, start, end):
        if entry.symbol in self.throttle:
            raise Throttled(f"{entry.symbol}: Yahoo throttled the request")
        name = "cpg" if entry.market == "US" else entry.symbol.lower()
        return convert(entry, raw(name), FETCHED, CALENDARS)

    def fetch_rates(self, pair, start, end):
        return convert_rates(pair, raw("gbpusd"), FETCHED)


def run(monkeypatch, tmp_path, fake, *extra, clock=None):
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: fake, ()))
    uk = write(tmp_path / "uk.csv", "symbol,name,market,fake\nVOD,Vodafone Group,LSE,VOD.L\n")
    us = write(
        tmp_path / "us.csv",
        "symbol,name,market,fake\nBOE.US,Boeing Example,US,BA\nCOMP.US,Comp Example,US,C\n",
    )
    out, err = io.StringIO(), io.StringIO()
    args = ["--provider", "fake", "--universe", str(uk), "--universe", str(us)]
    args += ["--out", str(tmp_path / "md"), *extra]
    ticks = iter(clock or [0.0, 185.0])
    code = cli.main(args, {}, out=out, err=err, sleep=lambda s: None, clock=lambda: next(ticks))
    return code, out.getvalue(), err.getvalue()


def test_two_universes_go_into_one_directory_with_their_markets(monkeypatch, tmp_path):
    code, out, err = run(monkeypatch, tmp_path, Fake())
    assert code == 0, err
    manifest = json.loads((tmp_path / "md" / "manifest.json").read_text())["symbols"]
    assert {s: e["market"] for s, e in manifest.items()} == {
        "VOD": "LSE",
        "BOE.US": "US",
        "COMP.US": "US",
    }
    assert {s.market for s in load_directory(tmp_path / "md").values()} == {"LSE", "US"}


def test_a_symbol_in_two_universes_is_refused(monkeypatch, tmp_path):
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: Fake(), ()))
    a = write(tmp_path / "a.csv", "symbol,name,market,fake\nVOD,Vodafone,LSE,VOD.L\n")
    out, err = io.StringIO(), io.StringIO()
    args = ["--provider", "fake", "--universe", str(a), "--universe", str(a)]
    code = cli.main(
        [*args, "--out", str(tmp_path / "md")], {}, out=out, err=err, sleep=lambda s: None
    )
    assert code == cli.REFUSED and "VOD appears in more than one universe" in err.getvalue()


def test_the_download_time_and_throttled_count_are_reported(monkeypatch, tmp_path):
    fake = Fake(throttle={"COMP.US"})
    code, out, err = run(monkeypatch, tmp_path, fake, "--max-failed-pct", "50")
    assert code == 0, err
    assert "3 symbols in 3m 05s: 2 downloaded, 0 failed, 1 throttled by fake (COMP.US)" in out
    assert "COMP.US: skipped: COMP.US: Yahoo throttled the request" in err


def test_no_throttling_is_reported_as_none(monkeypatch, tmp_path):
    code, out, _ = run(monkeypatch, tmp_path, Fake(), clock=[10.0, 52.4])
    assert code == 0 and "3 symbols in 42s: 3 downloaded, 0 failed, 0 throttled by fake" in out


def test_failed_and_throttled_are_counted_apart_and_never_as_downloaded(monkeypatch, tmp_path):
    class Mixed(Fake):
        def fetch(self, entry, start, end):
            if entry.symbol == "VOD":
                raise SourceError("VOD: not today")
            return super().fetch(entry, start, end)

    code, out, err = run(
        monkeypatch, tmp_path, Mixed(throttle={"COMP.US"}), "--max-failed-pct", "70"
    )
    assert code == 0, err
    assert "3 symbols in 3m 05s: 1 downloaded, 1 failed, 1 throttled by fake (COMP.US)" in out


def test_the_counts_are_printed_when_too_many_fail(monkeypatch, tmp_path):
    code, out, err = run(monkeypatch, tmp_path, Fake(throttle={"COMP.US", "BOE.US"}))
    assert code == cli.REFUSED and "nothing written" in err
    assert "3 symbols in 3m 05s: 1 downloaded, 0 failed, 2 throttled by fake" in out
