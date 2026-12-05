"""The market data importer, offline: saved Yahoo responses (tests/fixtures/importer/,
news replaced with invented text) and fake sources. Nothing here touches the network."""

from __future__ import annotations

import copy
import io
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data.files import FileDataProvider, load_directory
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer.sources import (
    SOURCES,
    Download,
    SourceError,
    UniverseEntry,
    make_source,
)
from finaethrex.data.importer.writer import write_directory
from finaethrex.data.importer.yahoo import convert
from finaethrex.data.provider import DataError
from finaethrex.screener import TradingCalendar

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "importer"
FETCHED = date(2026, 11, 3)
CALENDAR = TradingCalendar([date(2026, 12, 25)])
VOD = UniverseEntry("VOD", "Vodafone Group", {"yfinance": "VOD.L"})
CPG = UniverseEntry("CPG", "Compass Group", {"yfinance": "CPG.L"})


def raw(name: str) -> dict:
    return json.loads((FIXTURES / f"yahoo_{name}.json").read_text())


# conversion ------------------------------------------------------------------------------


def test_pence_are_converted_to_pounds():
    r = raw("vod")
    d = convert(VOD, r, FETCHED, CALENDAR)
    assert d.currency == "GBP"
    first = r["history"][0]
    bar = next(b for b in d.bars if b["date"] == first["date"])
    assert (
        Decimal(bar["close"])
        == (Decimal(str(first["close"])) / 100).quantize(Decimal("0.0001")).normalize()
    )
    assert Decimal(bar["close"]) < 5  # about 70p, not 70 pounds


def test_a_line_quoted_in_dollars_stays_in_dollars():
    r = raw("cpg")
    d = convert(CPG, r, FETCHED, CALENDAR)
    assert d.currency == "USD"
    first = r["history"][0]
    assert (
        Decimal(d.bars[0]["close"])
        == Decimal(str(first["close"])).quantize(Decimal("0.0001")).normalize()
    )


def test_prices_are_plain_decimal_text():
    d = convert(VOD, raw("vod"), FETCHED, CALENDAR)
    for b in d.bars:
        for k in ("open", "high", "low", "close"):
            assert "e" not in b[k].lower() and Decimal(b[k]) > 0
        assert b["volume"].isdigit()


def test_unusable_bars_are_dropped_and_counted():
    r = raw("vod")
    good = r["history"][0]  # the fixture starts on 2026-10-01
    r["history"] += [
        {**good, "date": "2026-11-03"},  # the fetch day: may be incomplete
        {**good, "date": "2026-09-26"},  # a Saturday
        {**good, "date": "2026-08-31"},  # a listed holiday
        {**good, "date": "2026-09-29", "close": None},
        {**good, "date": "2026-09-30", "high": good["low"] / 2},  # high below the close
        {**good, "date": "2026-09-28", "open": -1.0},
    ]
    calendar = TradingCalendar([date(2026, 8, 31)])
    d = convert(VOD, r, FETCHED, calendar)
    dates = [b["date"] for b in d.bars]
    for bad in ("2026-11-03", "2026-09-26", "2026-08-31", "2026-09-28", "2026-09-29", "2026-09-30"):
        assert bad not in dates
    assert d.dropped_bars == 6
    assert dates == sorted(set(dates)) and dates[0] == good["date"]


def test_fundamentals_are_dated_when_they_were_certainly_public():
    """period_end + 120 days, and never after the day they were downloaded."""
    d = convert(VOD, raw("vod"), FETCHED, CALENDAR)
    assert d.fundamentals
    for f in d.fundamentals:
        period_end = date.fromisoformat(f["period_end"])
        published = date.fromisoformat(f["published_on"])
        assert published > period_end
        assert published <= FETCHED
        assert (published - period_end).days <= 120
    r = raw("vod")  # a half-year that ended five weeks before the download
    r["balance_sheet"]["2026-09-30"] = r["balance_sheet"]["2026-03-31"]
    latest = convert(VOD, r, FETCHED, CALENDAR).fundamentals[-1]
    assert latest["period_end"] == "2026-09-30" and latest["published_on"] == "2026-11-03"


def test_fundamentals_are_ratios_from_the_statements():
    r = raw("vod")
    period = sorted(r["balance_sheet"])[-1]
    b, i = r["balance_sheet"][period], r["income_stmt"][period]
    f = next(
        x for x in convert(VOD, r, FETCHED, CALENDAR).fundamentals if x["period_end"] == period
    )
    equity = Decimal(str(b["Stockholders Equity"]))
    expected_de = Decimal(str(b["Total Debt"])) / equity
    expected_roe = Decimal(str(i["Net Income Common Stockholders"])) / equity
    assert abs(Decimal(f["debt_to_equity"]) - expected_de) < Decimal("0.0001")
    assert abs(Decimal(f["roe"]) - expected_roe) < Decimal("0.0001")


def test_market_cap_is_left_out_without_a_close_by_publication():
    d = convert(VOD, raw("vod"), FETCHED, CALENDAR)
    first_bar = d.bars[0]["date"]
    for f in d.fundamentals:
        if f["published_on"] < first_bar:
            assert f["market_cap"] is None


def test_news_becomes_dated_evidence_with_unique_ids():
    d = convert(VOD, raw("vod"), FETCHED, CALENDAR)
    assert len(d.evidence) == 3
    ids = [e["id"] for e in d.evidence]
    assert len(set(ids)) == 3 and all(i.startswith("VOD-yf-") for i in ids)
    for e in d.evidence:
        assert e["kind"] == "news" and e["source"] == "Test Wire"
        assert datetime.fromisoformat(e["published_at"]).utcoffset() is not None
        assert e["text"].startswith("Invented headline")


def test_news_after_the_fetch_day_or_without_a_date_is_left_out():
    r = raw("vod")
    r["news"][0]["published"] = "2026-11-04T09:00:00Z"
    r["news"][1]["published"] = None
    assert len(convert(VOD, r, FETCHED, CALENDAR).evidence) == 1


@pytest.mark.parametrize("currency", [None, "", "POUNDS"])
def test_a_response_without_a_usable_currency_is_refused(currency):
    r = raw("vod")
    r["info"]["currency"] = currency
    with pytest.raises(SourceError):
        convert(VOD, r, FETCHED, CALENDAR)


def test_a_response_with_no_usable_prices_is_refused():
    r = raw("vod")
    r["history"] = []
    with pytest.raises(SourceError, match="no usable daily prices"):
        convert(VOD, r, FETCHED, CALENDAR)


# writing ---------------------------------------------------------------------------------


def downloads() -> list[Download]:
    return [
        convert(VOD, raw("vod"), FETCHED, CALENDAR),
        convert(CPG, raw("cpg"), FETCHED, CALENDAR),
    ]


def test_the_written_directory_is_what_the_pipeline_reads(tmp_path):
    out = tmp_path / "market_data"
    assert write_directory(downloads(), out, replace=False) == 2
    data = load_directory(out)
    assert sorted(data) == ["CPG", "VOD"]
    assert data["VOD"].currency == "GBP" and data["CPG"].currency == "USD"
    provider = FileDataProvider(out)
    bars = provider.bars(["VOD"], date(2026, 10, 31))["VOD"]
    assert bars and bars[-1].date <= date(2026, 10, 31)


def test_an_existing_directory_is_kept_unless_replace_is_given(tmp_path):
    out = tmp_path / "market_data"
    out.mkdir()
    (out / "keep").write_text("x")
    with pytest.raises(FileExistsError):
        write_directory(downloads(), out, replace=False)
    assert (out / "keep").exists()
    write_directory(downloads(), out, replace=True)
    assert not (out / "keep").exists() and (out / "manifest.json").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["market_data"]  # no temp dirs left


def test_a_download_the_pipeline_would_refuse_leaves_the_old_directory(tmp_path):
    out = tmp_path / "market_data"
    write_directory(downloads(), out, replace=False)
    before = (out / "manifest.json").read_text()
    bad = copy.deepcopy(downloads())
    bad[0].bars.append(dict(bad[0].bars[0]))  # a duplicate date
    with pytest.raises(DataError):
        write_directory(bad, out, replace=True)
    assert (out / "manifest.json").read_text() == before
    assert [p.name for p in tmp_path.iterdir()] == ["market_data"]


# sources and the command -----------------------------------------------------------------


def test_an_unknown_provider_is_refused():
    with pytest.raises(SourceError, match="unknown provider"):
        make_source("nope", {}, CALENDAR)


def test_a_provider_without_its_key_is_refused_naming_the_variable(monkeypatch):
    monkeypatch.setitem(SOURCES, "paid", (lambda env, cal: object(), ("PAID_API_KEY",)))
    with pytest.raises(SourceError, match="PAID_API_KEY"):
        make_source("paid", {}, CALENDAR)
    assert make_source("paid", {"PAID_API_KEY": "k"}, CALENDAR) is not None


class Fake:
    """A source that serves the saved responses, and fails the symbols it is told to."""

    name = "fake"

    def __init__(self, fail=()):
        self.fail = set(fail)

    def fetch(self, entry, start, end):
        if entry.symbol in self.fail:
            raise SourceError(f"{entry.symbol}: not today")
        return convert(entry, raw(entry.symbol.lower()), FETCHED, CALENDAR)


def run_cli(monkeypatch, tmp_path, fake, *extra):
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: fake, ()))
    universe = tmp_path / "u.csv"
    universe.write_text("symbol,name,fake\nVOD,Vodafone Group,VOD.L\nCPG,Compass Group,CPG.L\n")
    out, err = io.StringIO(), io.StringIO()
    args = ["--provider", "fake", "--universe", str(universe), "--out", str(tmp_path / "md")]
    code = cli.main([*args, *extra], {}, out=out, err=err, sleep=lambda s: None)
    return code, out.getvalue(), err.getvalue()


def test_the_command_writes_the_universe(monkeypatch, tmp_path):
    code, out, _ = run_cli(monkeypatch, tmp_path, Fake())
    assert code == 0 and "wrote 2 symbols" in out
    assert sorted(load_directory(tmp_path / "md")) == ["CPG", "VOD"]


def test_too_few_symbols_writes_nothing(monkeypatch, tmp_path):
    code, _, err = run_cli(monkeypatch, tmp_path, Fake(fail={"CPG"}))
    assert code == cli.REFUSED and "1 of 2 symbols" in err and "nothing written" in err
    assert not (tmp_path / "md").exists()


def test_a_skipped_symbol_is_named_when_coverage_allows(monkeypatch, tmp_path):
    code, out, err = run_cli(monkeypatch, tmp_path, Fake(fail={"CPG"}), "--min-coverage", "50")
    assert code == 0 and "CPG: skipped" in err and "skipped 1: CPG" in out
    assert sorted(load_directory(tmp_path / "md")) == ["VOD"]


def test_the_command_will_not_overwrite_without_replace(monkeypatch, tmp_path):
    (tmp_path / "md").mkdir()
    code, _, err = run_cli(monkeypatch, tmp_path, Fake())
    assert code == cli.REFUSED and "--replace" in err


def test_the_ftse100_universe_file_is_complete_and_valid():
    entries = cli.load_universe(cli.ROOT / "config" / "universes" / "ftse100.csv")
    assert len(entries) == 100
    assert all(e.tickers.get("yfinance", "").endswith(".L") for e in entries)
    assert next(e for e in entries if e.symbol == "BT.A").tickers["yfinance"] == "BT-A.L"
