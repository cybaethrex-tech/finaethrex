"""Fetching the benchmark reference set into market_data/benchmarks/.

Offline: saved responses in tests/fixtures/benchmarks/, recorded once from a scratch
folder (Yahoo for VUKG.L and IVV, the Bank of England's database for IUDSOIA).
"""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path

import pytest

from finaethrex.data.benchmarks import BENCHMARKS_DIR, load_benchmarks
from finaethrex.data.importer import benchmarks as cli
from finaethrex.data.importer import writer
from finaethrex.data.importer.boe import SONIA_NOTICE, BoeSource, parse_series, series_url
from finaethrex.data.importer.nyfed import SOFR_NOTICE, NyFedSource, parse_rates, rates_url
from finaethrex.data.importer.sources import (
    CASH_SOURCES,
    SOURCES,
    SourceError,
    UniverseEntry,
)
from finaethrex.data.importer.writer import ImportLocked, data_lock, write_directory
from finaethrex.data.importer.yahoo import convert
from tests.data.test_importer import CALENDARS, downloads

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "benchmarks"
FETCHED = date(2026, 12, 2)
SONIA = UniverseEntry("SONIA", "SONIA", "LSE", {"boe": "IUDSOIA"})
VUKG = UniverseEntry("VUKG", "FTSE 100 tracker", "LSE", {"yfinance": "VUKG.L"})
SOFR = UniverseEntry("SOFR.US", "SOFR", "US", {"nyfed": "sofr"})
IVV = UniverseEntry("IVV.US", "S&P 500 tracker", "US", {"yfinance": "IVV"})


def boe_text() -> str:
    return (FIXTURES / "boe_iudsoia.csv").read_bytes().decode("utf-8")


def sofr_text() -> str:
    return (FIXTURES / "nyfed_sofr.csv").read_text()


def raw(name: str) -> dict:
    return json.loads((FIXTURES / f"yahoo_{name}.json").read_text())


# the Bank of England ------------------------------------------------------------------


def test_the_boe_csv_becomes_weekday_rates_in_percent():
    d = parse_series(SONIA, boe_text(), date(2026, 12, 1))
    assert d.rows[0] == {"date": "2026-10-01", "rate": "3.7331"}
    assert d.rows[-1]["date"] == "2026-11-30"  # 1 Dec is the fetch day: not yet final
    assert d.dropped == 1
    assert d.currency == "GBP" and d.symbol == "SONIA"
    assert all(date.fromisoformat(r["date"]).weekday() < 5 for r in d.rows)


def test_bad_rows_are_dropped_and_counted():
    text = "DATE,IUDSOIA\n01 Oct 2026,3.7\n03 Oct 2026,3.7\n02 Oct 2026,n/a\n05 Oct 2026,\n"
    text += "garbage\n06 Oct 2026,1e3\n07 Oct 2026,3.71\n07 Oct 2026,3.72\n"
    d = parse_series(SONIA, text, FETCHED)
    assert [r["date"] for r in d.rows] == ["2026-10-01", "2026-10-07"]
    assert d.dropped == 6  # a Saturday, n/a, blank, garbage, an exponent, a repeat


@pytest.mark.parametrize(
    "text",
    [
        "<html><body>Sorry, an error occurred</body></html>",
        "DATE,IUDSOIA\n",
        "DATE,XXXX\n01 Oct 2026,3.7\n",
    ],
)
def test_an_error_page_or_another_series_is_refused(text):
    with pytest.raises(SourceError, match="IUDSOIA"):
        parse_series(SONIA, text, FETCHED)


def test_the_request_is_for_the_one_series_and_dates_asked_for():
    url = series_url("IUDSOIA", date(2024, 12, 2), date(2026, 12, 2))
    assert url.startswith("https://www.bankofengland.co.uk/boeapps/database/")
    assert "SeriesCodes=IUDSOIA" in url
    assert "Datefrom=02/Dec/2024" in url and "Dateto=01/Dec/2026" in url  # end excluded


def test_the_boe_source_needs_its_series_code():
    with pytest.raises(SourceError, match="no boe series"):
        BoeSource(today=FETCHED).fetch_cash(UniverseEntry("X", "x", "LSE", {}), FETCHED, FETCHED)


# the New York Fed --------------------------------------------------------------------


def test_the_nyfed_csv_becomes_weekday_rates_in_percent_oldest_first():
    d = parse_rates(SOFR, sofr_text(), date(2026, 12, 1))
    assert d.rows[0]["date"] == "2026-10-01"
    assert d.rows[-1] == {"date": "2026-11-30", "rate": "4.03"}
    assert d.dropped == 1  # 1 Dec, the fetch day
    assert d.currency == "USD" and d.symbol == "SOFR.US"


def test_nyfed_rows_of_another_rate_or_unusable_are_dropped():
    head = sofr_text().splitlines()[0]
    text = "\n".join(
        [
            head,
            "11/30/2026,SOFR,4.03" + "," * 16,
            "11/27/2026,EFFR,3.88" + "," * 16,
            "11/26/2026,SOFR," + "," * 16,
            "bad,SOFR,4.0" + "," * 16,
        ]
    )
    d = parse_rates(SOFR, text, FETCHED)
    assert d.rows == [{"date": "2026-11-30", "rate": "4.03"}]
    assert d.dropped == 3


def test_a_nyfed_error_page_is_refused():
    with pytest.raises(SourceError, match="sofr"):
        parse_rates(SOFR, "<html>error</html>", FETCHED)


def test_the_nyfed_request_is_for_the_dates_asked_for():
    url = rates_url("sofr", date(2024, 12, 2), date(2026, 12, 2))
    assert url == (
        "https://markets.newyorkfed.org/api/rates/secured/sofr/search.csv"
        "?startDate=2024-12-02&endDate=2026-12-01"
    )
    with pytest.raises(SourceError, match="no nyfed"):
        NyFedSource(today=FETCHED).fetch_cash(
            UniverseEntry("X.US", "x", "US", {}), FETCHED, FETCHED
        )


# the trackers, through the screened importer's own Yahoo conversion -------------------


def test_the_recorded_trackers_convert_in_their_own_currencies():
    vukg = convert(VUKG, raw("vukg"), FETCHED, CALENDARS)
    ivv = convert(IVV, raw("ivv"), FETCHED, CALENDARS)
    assert vukg.currency == "GBP" and ivv.currency == "USD"
    assert vukg.bars[0]["date"] == "2026-10-01" and vukg.bars[0]["adj_close"] == "56.16"
    # accumulating: no distribution, so the adjusted close is the traded close
    assert all(b["adj_close"] == b["close"] for b in vukg.bars)


# the universe file --------------------------------------------------------------------


def test_the_committed_benchmarks_file_names_the_chosen_tickers():
    rows = cli.load_benchmark_universe(cli.UNIVERSE)
    entries = {r.entry.symbol: (r.entry, r.role) for r in rows}
    assert {r.entry.symbol: r.currency for r in rows} == {
        "VUKG": "GBP",
        "IVV.US": "USD",
        "SONIA": "GBP",
        "SOFR.US": "USD",
    }
    assert entries["VUKG"][0].tickers == {"yfinance": "VUKG.L"}
    assert entries["IVV.US"][0].tickers == {"yfinance": "IVV"}
    assert entries["SONIA"][0].tickers == {"boe": "IUDSOIA"}
    assert entries["SOFR.US"][0].tickers == {"nyfed": "sofr"}
    assert {s: r for s, (_, r) in entries.items()} == {
        "VUKG": "index",
        "IVV.US": "index",
        "SONIA": "cash",
        "SOFR.US": "cash",
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("symbol,name,market,yfinance\nX,x,LSE,X.L\n", "role"),
        ("symbol,name,market,role,currency,yfinance\nX,x,LSE,screened,GBP,X.L\n", "index or cash"),
        ("symbol,name,market,role,currency,yfinance\nX,x,US,index,USD,X\n", ".US"),
        (
            "symbol,name,market,role,currency,yfinance\nX,x,LSE,index,GBP,X.L\nX,x,LSE,index,GBP,X.L\n",
            "twice",
        ),
        ("symbol,name,market,role,currency,yfinance\nX,x,LSE,cash,GBP,X.L\n", "no cash source"),
        ("symbol,name,market,role,currency,yfinance\nX,x,LSE,index,GBX,X.L\n", "currency"),
    ],
)
def test_a_bad_benchmarks_file_is_refused(tmp_path, text, message):
    path = tmp_path / "b.csv"
    path.write_text(text)
    with pytest.raises(ValueError, match=message):
        cli.load_benchmark_universe(path)


# the command --------------------------------------------------------------------------


class FakeYahoo:
    name = "yfinance"

    def __init__(self, fail=()):
        self.fail = set(fail)

    def fetch(self, entry, start, end):
        if entry.symbol in self.fail:
            raise SourceError(f"{entry.symbol}: not today")
        return convert(
            entry, raw(entry.tickers["yfinance"].split(".")[0].lower()), FETCHED, CALENDARS
        )

    def fetch_rates(self, pair, start, end):
        raise AssertionError("benchmarks fetch no exchange rate: the platform's own is used")


class FakeBoe:
    name = "boe"

    def __init__(self, fail=False):
        self.fail = fail

    def fetch_cash(self, entry, start, end):
        if self.fail:
            raise SourceError("IUDSOIA: the Bank of England's database did not answer")
        return parse_series(entry, boe_text(), FETCHED)


class FakeNyFed:
    name = "nyfed"

    def fetch_cash(self, entry, start, end):
        return parse_rates(entry, sofr_text(), FETCHED)


def run(monkeypatch, tmp_path, yahoo=None, boe=None):
    monkeypatch.setitem(SOURCES, "yfinance", (lambda env, cal: yahoo or FakeYahoo(), ()))
    monkeypatch.setitem(CASH_SOURCES, "boe", (lambda env, cal: boe or FakeBoe(), ()))
    monkeypatch.setitem(CASH_SOURCES, "nyfed", (lambda env, cal: FakeNyFed(), ()))
    data = tmp_path / "market_data"
    data.mkdir(exist_ok=True)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["--data", str(data)], {}, out=out, err=err, sleep=lambda s: None)
    return code, out.getvalue(), err.getvalue(), data / BENCHMARKS_DIR


def test_the_command_writes_the_reference_set_the_reader_loads(monkeypatch, tmp_path):
    code, out, _, root = run(monkeypatch, tmp_path)
    assert code == 0
    bench = load_benchmarks(root)
    assert sorted(bench) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]
    assert bench["IVV.US"].currency == "USD" and bench["IVV.US"].role == "index"
    assert bench["SONIA"].rates[-1].date == date(2026, 12, 1)
    assert bench["SOFR.US"].currency == "USD"
    assert "wrote 4 benchmarks" in out
    # each cash rate's required notice is stored with its series, for the pages to show
    assert bench["SONIA"].notice == SONIA_NOTICE and bench["SOFR.US"].notice == SOFR_NOTICE
    assert bench["VUKG"].notice is None
    assert "newyorkfed.org" in SOFR_NOTICE and "DTCC Solutions" in SOFR_NOTICE
    # the publisher is the site's operator, configured outside the repo, never a default
    assert "{publisher}" in SOFR_NOTICE and "Finaethrex" not in SOFR_NOTICE
    assert "Open Government Licence v3.0" in SONIA_NOTICE


def test_a_source_in_another_currency_than_the_file_says_is_refused(monkeypatch, tmp_path):
    class Pence(FakeYahoo):
        def fetch(self, entry, start, end):
            from dataclasses import replace

            return replace(super().fetch(entry, start, end), currency="EUR")

    code, _, err, _ = run(monkeypatch, tmp_path, yahoo=Pence())
    assert code == cli.REFUSED and "EUR, not GBP" in err


@pytest.mark.parametrize("failure", ["yahoo", "boe"])
def test_any_failure_writes_nothing_and_keeps_the_last_good_set(monkeypatch, tmp_path, failure):
    _, _, _, root = run(monkeypatch, tmp_path)
    before = sorted(p.read_bytes() for p in root.rglob("*") if p.is_file())
    yahoo = FakeYahoo(fail={"IVV.US"}) if failure == "yahoo" else None
    boe = FakeBoe(fail=True) if failure == "boe" else None
    code, _, err, root = run(monkeypatch, tmp_path, yahoo, boe)
    assert code == cli.REFUSED and "nothing written" in err
    assert sorted(p.read_bytes() for p in root.rglob("*") if p.is_file()) == before


def test_a_missing_data_directory_is_refused(tmp_path):
    err = io.StringIO()
    code = cli.main(["--data", str(tmp_path / "nope")], {}, out=io.StringIO(), err=err)
    assert code == cli.REFUSED and "not a directory" in err.getvalue()


def test_replacing_the_screened_data_keeps_the_benchmarks(monkeypatch, tmp_path):
    _, _, _, root = run(monkeypatch, tmp_path)
    write_directory(downloads(), tmp_path / "market_data", replace=True)
    assert sorted(load_benchmarks(root)) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]


# one import at a time ---------------------------------------------------------------


def fetched_set():
    yahoo, boe, nyfed = FakeYahoo(), FakeBoe(), FakeNyFed()
    indexes = [yahoo.fetch(e, FETCHED, FETCHED) for e in (VUKG, IVV)]
    return indexes, [
        boe.fetch_cash(SONIA, FETCHED, FETCHED),
        nyfed.fetch_cash(SOFR, FETCHED, FETCHED),
    ]


def test_the_benchmarks_write_refuses_while_the_screened_import_is_swapping(monkeypatch, tmp_path):
    data = tmp_path / "market_data"
    data.mkdir()
    indexes, cash = fetched_set()
    refused, real = [], writer.load_directory

    def overlapping(root):  # the screened import's check, while it holds the lock
        try:
            cli.write_benchmarks(indexes, cash, data / BENCHMARKS_DIR)
        except ImportLocked as exc:
            refused.append(str(exc))
        return real(root)

    monkeypatch.setattr(writer, "load_directory", overlapping)
    write_directory(downloads(), data, replace=True)
    assert len(refused) == 1 and "another import is writing" in refused[0]
    assert not (data / BENCHMARKS_DIR).exists()
    monkeypatch.setattr(writer, "load_directory", real)
    cli.write_benchmarks(indexes, cash, data / BENCHMARKS_DIR)  # the lock was released
    assert sorted(load_benchmarks(data / BENCHMARKS_DIR)) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]


def test_the_screened_import_refuses_while_the_benchmarks_are_swapping(monkeypatch, tmp_path):
    data = tmp_path / "market_data"
    data.mkdir()
    indexes, cash = fetched_set()
    refused, real = [], cli.load_benchmarks

    def overlapping(root):
        try:
            write_directory(downloads(), data, replace=True)
        except ImportLocked as exc:
            refused.append(str(exc))
        return real(root)

    monkeypatch.setattr(cli, "load_benchmarks", overlapping)
    cli.write_benchmarks(indexes, cash, data / BENCHMARKS_DIR)
    assert len(refused) == 1 and not (data / "manifest.json").exists()
    assert (data / BENCHMARKS_DIR / "manifest.json").exists()


def test_both_commands_refuse_clearly_while_the_lock_is_held(monkeypatch, tmp_path):
    from finaethrex.data.importer import __main__ as screened
    from tests.data.test_importer import Fake

    data = tmp_path / "market_data"
    data.mkdir()
    with data_lock(data):
        code, _, err, _ = run(monkeypatch, tmp_path)
        assert code == cli.REFUSED and "another import is writing" in err
        monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: Fake(), ()))
        universe = tmp_path / "u.csv"
        universe.write_text("symbol,name,market,fake\nVOD,Vodafone Group,LSE,VOD.L\n")
        out, err = io.StringIO(), io.StringIO()
        args = ["--provider", "fake", "--universe", str(universe), "--out", str(data), "--replace"]
        code = screened.main(args, {}, out=out, err=err, sleep=lambda s: None)
        assert code == screened.REFUSED and "another import is writing" in err.getvalue()


def test_a_failed_clean_up_of_the_old_set_is_a_warning(monkeypatch, tmp_path):
    data = tmp_path / "market_data"
    data.mkdir()
    indexes, cash = fetched_set()
    cli.write_benchmarks(indexes, cash, data / BENCHMARKS_DIR)

    def fail(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(cli.shutil, "rmtree", fail)
    warnings = []
    cli.write_benchmarks(indexes, cash, data / BENCHMARKS_DIR, warn=warnings.append)
    assert len(warnings) == 1 and "could not be deleted" in warnings[0]
    assert sorted(load_benchmarks(data / BENCHMARKS_DIR)) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]


def test_zero_and_negative_cash_rates_are_kept():
    text = "DATE,IUDSOIA\n01 Oct 2026,0\n02 Oct 2026,-0.05\n05 Oct 2026,0.10\n"
    d = parse_series(SONIA, text, FETCHED)
    assert [r["rate"] for r in d.rows] == ["0", "-0.05", "0.10"]
    assert d.dropped == 0


def test_dot_and_a_symlink_take_the_same_lock_as_the_plain_path(monkeypatch, tmp_path):
    from finaethrex.data.importer import __main__ as screened
    from tests.data.test_importer import Fake

    data = tmp_path / "market_data"
    data.mkdir()
    link = tmp_path / "md-link"
    link.symlink_to(data, target_is_directory=True)
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: Fake(), ()))
    universe = tmp_path / "u.csv"
    universe.write_text("symbol,name,market,fake\nVOD,Vodafone Group,LSE,VOD.L\n")
    # the benchmarks import run as --data . from inside market_data, or through a link
    for held in (Path("."), link):
        monkeypatch.chdir(data)
        with data_lock(held):
            monkeypatch.chdir(tmp_path)
            out, err = io.StringIO(), io.StringIO()
            args = ["--provider", "fake", "--universe", str(universe), "--out", "market_data"]
            code = screened.main([*args, "--replace"], {}, out=out, err=err, sleep=lambda s: None)
            assert code == screened.REFUSED and "another import is writing" in err.getvalue()
    # and the other way round: the screened import holds it, --data . is refused
    monkeypatch.chdir(data)
    with data_lock(tmp_path / "market_data"):
        monkeypatch.setitem(SOURCES, "yfinance", (lambda env, cal: FakeYahoo(), ()))
        monkeypatch.setitem(CASH_SOURCES, "boe", (lambda env, cal: FakeBoe(), ()))
        monkeypatch.setitem(CASH_SOURCES, "nyfed", (lambda env, cal: FakeNyFed(), ()))
        err = io.StringIO()
        code = cli.main(["--data", "."], {}, out=io.StringIO(), err=err, sleep=lambda s: None)
        assert code == cli.REFUSED and "another import is writing" in err.getvalue()


def test_a_symlinked_data_directory_stays_a_link_and_its_target_is_written(tmp_path):
    data = tmp_path / "market_data"
    data.mkdir()
    link = tmp_path / "md-link"
    link.symlink_to(data, target_is_directory=True)
    indexes, cash = fetched_set()
    cli.write_benchmarks(indexes, cash, link / BENCHMARKS_DIR)
    write_directory(downloads(), link, replace=True)
    assert link.is_symlink() and link.resolve() == data.resolve()
    assert (data / "manifest.json").exists()
    assert sorted(load_benchmarks(data / BENCHMARKS_DIR)) == ["IVV.US", "SOFR.US", "SONIA", "VUKG"]
