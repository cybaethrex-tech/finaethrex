"""The market data importer, offline: saved Yahoo responses (tests/fixtures/importer/,
news replaced with invented text) and fake sources. Nothing here touches the network."""

from __future__ import annotations

import copy
import io
import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data.files import FileDataProvider, load_directory
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer.checks import check_moves
from finaethrex.data.importer.sources import (
    SOURCES,
    Download,
    SourceError,
    UniverseEntry,
    make_source,
)
from finaethrex.data.importer.writer import write_directory
from finaethrex.data.importer.yahoo import convert, convert_rates
from finaethrex.data.provider import DataError
from finaethrex.data.quality import QualityCounts, QualityReport, read_quality, summary_line
from finaethrex.screener import TradingCalendar
from finaethrex.screener import load_config as load_screener_config

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "importer"
FETCHED = date(2026, 11, 3)
CALENDAR = TradingCalendar([date(2026, 12, 25)])
US_CALENDAR = TradingCalendar(
    load_screener_config(
        Path(__file__).parents[1] / "fixtures" / "screener" / "screener.toml"
    ).us_holidays
)
CALENDARS = {"LSE": CALENDAR, "US": US_CALENDAR}
VOD = UniverseEntry("VOD", "Vodafone Group", "LSE", {"yfinance": "VOD.L"})
CPG = UniverseEntry("CPG", "Compass Group", "LSE", {"yfinance": "CPG.L"})


def raw(name: str) -> dict:
    return json.loads((FIXTURES / f"yahoo_{name}.json").read_text())


# conversion ------------------------------------------------------------------------------


def test_pence_are_converted_to_pounds():
    r = raw("vod")
    d = convert(VOD, r, FETCHED, CALENDARS)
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
    d = convert(CPG, r, FETCHED, CALENDARS)
    assert d.currency == "USD"
    first = r["history"][0]
    assert (
        Decimal(d.bars[0]["close"])
        == Decimal(str(first["close"])).quantize(Decimal("0.0001")).normalize()
    )


def test_prices_are_plain_decimal_text():
    d = convert(VOD, raw("vod"), FETCHED, CALENDARS)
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
    d = convert(VOD, r, FETCHED, {"LSE": calendar})
    dates = [b["date"] for b in d.bars]
    for bad in ("2026-11-03", "2026-09-26", "2026-08-31", "2026-09-28", "2026-09-29", "2026-09-30"):
        assert bad not in dates
    assert d.dropped_bars == 6
    assert dates == sorted(set(dates)) and dates[0] == good["date"]


def test_fundamentals_become_known_four_months_and_seven_days_after_the_period():
    """No publication date from Yahoo: period_end + 4 calendar months + 7 days, and never
    after the day they were downloaded."""
    r = raw("vod")
    d = convert(VOD, r, FETCHED, CALENDARS)
    by_period = {f["period_end"]: f["published_on"] for f in d.fundamentals}
    assert by_period["2025-03-31"] == "2025-08-07"  # 31 Jul + 7 days
    r["balance_sheet"]["2025-09-30"] = r["balance_sheet"]["2025-03-31"]
    r["balance_sheet"]["2024-10-31"] = r["balance_sheet"]["2025-03-31"]
    by_period = {
        f["period_end"]: f["published_on"] for f in convert(VOD, r, FETCHED, CALENDARS).fundamentals
    }
    assert by_period["2025-09-30"] == "2026-02-06"  # 30 Jan + 7 days
    assert by_period["2024-10-31"] == "2025-03-07"  # 28 Feb (no 31st) + 7 days


def test_fundamentals_downloaded_before_the_rule_date_are_dated_the_download_day():
    r = raw("vod")  # a half-year that ended five weeks before the download
    r["balance_sheet"]["2026-09-30"] = r["balance_sheet"]["2026-03-31"]
    latest = convert(VOD, r, FETCHED, CALENDARS).fundamentals[-1]
    assert latest["period_end"] == "2026-09-30" and latest["published_on"] == "2026-11-03"


def test_a_real_publication_date_from_the_source_is_used():
    r = raw("vod")
    r["published"] = {"2025-03-31": "2025-05-20"}
    by_period = {
        f["period_end"]: f["published_on"] for f in convert(VOD, r, FETCHED, CALENDARS).fundamentals
    }
    assert by_period["2025-03-31"] == "2025-05-20"


def test_fundamentals_are_ratios_from_the_statements():
    r = raw("vod")
    period = sorted(r["balance_sheet"])[-1]
    b, i = r["balance_sheet"][period], r["income_stmt"][period]
    f = next(
        x for x in convert(VOD, r, FETCHED, CALENDARS).fundamentals if x["period_end"] == period
    )
    equity = Decimal(str(b["Stockholders Equity"]))
    expected_de = Decimal(str(b["Total Debt"])) / equity
    expected_roe = Decimal(str(i["Net Income Common Stockholders"])) / equity
    assert abs(Decimal(f["debt_to_equity"]) - expected_de) < Decimal("0.0001")
    assert abs(Decimal(f["roe"]) - expected_roe) < Decimal("0.0001")


def test_market_cap_is_left_out_without_a_close_by_publication():
    d = convert(VOD, raw("vod"), FETCHED, CALENDARS)
    first_bar = d.bars[0]["date"]
    for f in d.fundamentals:
        if f["published_on"] < first_bar:
            assert f["market_cap"] is None


def test_news_becomes_dated_evidence_with_unique_ids():
    d = convert(VOD, raw("vod"), FETCHED, CALENDARS)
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
    assert len(convert(VOD, r, FETCHED, CALENDARS).evidence) == 1


@pytest.mark.parametrize("currency", [None, "", "POUNDS"])
def test_a_response_without_a_usable_currency_is_refused(currency):
    r = raw("vod")
    r["info"]["currency"] = currency
    with pytest.raises(SourceError):
        convert(VOD, r, FETCHED, CALENDARS)


def test_a_response_with_no_usable_prices_is_refused():
    r = raw("vod")
    r["history"] = []
    with pytest.raises(SourceError, match="no usable daily prices"):
        convert(VOD, r, FETCHED, CALENDARS)


# writing ---------------------------------------------------------------------------------


def downloads() -> list[Download]:
    return [
        convert(VOD, raw("vod"), FETCHED, CALENDARS),
        convert(CPG, raw("cpg"), FETCHED, CALENDARS),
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
    assert beside(tmp_path) == ["market_data"]  # no temp dirs left


def test_a_download_the_pipeline_would_refuse_leaves_the_old_directory(tmp_path):
    out = tmp_path / "market_data"
    write_directory(downloads(), out, replace=False)
    before = (out / "manifest.json").read_text()
    bad = copy.deepcopy(downloads())
    bad[0].bars.append(dict(bad[0].bars[0]))  # a duplicate date
    with pytest.raises(DataError):
        write_directory(bad, out, replace=True)
    assert (out / "manifest.json").read_text() == before
    assert beside(tmp_path) == ["market_data"]


def beside(folder: Path) -> list[str]:
    """What is in ``folder``, less the import lock file (kept on purpose: see data_lock)."""
    return sorted(p.name for p in folder.iterdir() if not p.name.endswith(".import-lock"))


def _fail_moving_into_place(monkeypatch, out: Path, exc: BaseException) -> None:
    """Make the step that moves the new directory onto ``out`` raise ``exc``."""
    real = Path.rename

    def rename(self, target):
        if Path(target) == out and self.name.startswith(f".{out.name}.new-"):
            raise exc
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


@pytest.mark.parametrize("exc", [OSError("disk full"), KeyboardInterrupt()])
def test_a_failure_while_swapping_puts_the_old_directory_back(monkeypatch, tmp_path, exc):
    out = tmp_path / "market_data"
    write_directory(downloads()[:1], out, replace=False)
    before = sorted(p.name for p in (out / "bars").iterdir())
    _fail_moving_into_place(monkeypatch, out, exc)
    with pytest.raises(type(exc)):
        write_directory(downloads(), out, replace=True)
    assert sorted(p.name for p in (out / "bars").iterdir()) == before == ["VOD.csv"]
    assert beside(tmp_path) == ["market_data"]  # nothing left beside it


def test_a_failed_cleanup_is_a_warning_and_the_new_data_stays(monkeypatch, tmp_path):
    from finaethrex.data.importer import writer

    out = tmp_path / "market_data"
    write_directory(downloads()[:1], out, replace=False)
    real = writer.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name.startswith(".market_data.old-"):
            raise PermissionError("busy")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(writer.shutil, "rmtree", rmtree)
    warnings: list[str] = []
    assert write_directory(downloads(), out, replace=True, warn=warnings.append) == 2
    assert sorted(load_directory(out)) == ["CPG", "VOD"]
    (left,) = [tmp_path / n for n in beside(tmp_path) if n != "market_data"]
    assert len(warnings) == 1 and str(left) in warnings[0] and "busy" in warnings[0]


def test_an_earlier_runs_leftover_copy_is_never_deleted(tmp_path):
    """A copy left beside the data by an interrupted run may be the only good one."""
    out = tmp_path / "market_data"
    write_directory(downloads(), out, replace=False)
    leftover = tmp_path / ".market_data-old"
    leftover.mkdir()
    (leftover / "manifest.json").write_text("{}")
    write_directory(downloads(), out, replace=True)
    assert (leftover / "manifest.json").read_text() == "{}"


# sources and the command -----------------------------------------------------------------


def test_an_unknown_provider_is_refused():
    with pytest.raises(SourceError, match="unknown provider"):
        make_source("nope", {}, CALENDARS)


def test_a_provider_without_its_key_is_refused_naming_the_variable(monkeypatch):
    monkeypatch.setitem(SOURCES, "paid", (lambda env, cal: object(), ("PAID_API_KEY",)))
    with pytest.raises(SourceError, match="PAID_API_KEY"):
        make_source("paid", {}, CALENDARS)
    assert make_source("paid", {"PAID_API_KEY": "k"}, CALENDARS) is not None


class Fake:
    """A source that serves the saved responses, and fails the symbols it is told to."""

    name = "fake"

    def __init__(self, fail=()):
        self.fail = set(fail)

    def fetch(self, entry, start, end):
        if entry.symbol in self.fail:
            raise SourceError(f"{entry.symbol}: not today")
        return convert(entry, raw(entry.symbol.lower()), FETCHED, CALENDARS)

    def fetch_rates(self, pair, start, end):  # the CPG fixture is priced in USD
        return convert_rates(pair, raw("gbpusd"), FETCHED)


def run_cli(monkeypatch, tmp_path, fake, *extra):
    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: fake, ()))
    universe = tmp_path / "u.csv"
    universe.write_text(
        "symbol,name,market,fake\nVOD,Vodafone Group,LSE,VOD.L\nCPG,Compass Group,LSE,CPG.L\n"
    )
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
    assert code == cli.REFUSED and "1 of 2 symbols failed" in err and "nothing written" in err
    assert not (tmp_path / "md").exists()


def test_a_skipped_symbol_is_named_when_coverage_allows(monkeypatch, tmp_path):
    code, out, err = run_cli(monkeypatch, tmp_path, Fake(fail={"CPG"}), "--max-failed-pct", "50")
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


# two price series ---------------------------------------------------------------------------


def test_bars_carry_the_traded_close_and_the_dividend_adjusted_close_in_pounds():
    r = raw("vod")
    first = r["history"][0]
    assert first["adj_close"] != first["close"]  # Yahoo's Adj Close, recorded beside Close
    bar = next(b for b in convert(VOD, r, FETCHED, CALENDARS).bars if b["date"] == first["date"])
    pounds = lambda x: (Decimal(str(x)) / 100).quantize(Decimal("0.0001")).normalize()  # noqa: E731
    assert Decimal(bar["close"]) == pounds(first["close"])
    assert Decimal(bar["adj_close"]) == pounds(first["adj_close"])


def test_a_bar_without_a_usable_adjusted_close_is_dropped():
    r = raw("vod")
    r["history"][0]["adj_close"] = None
    r["history"][1]["adj_close"] = -1.0
    d = convert(VOD, r, FETCHED, CALENDARS)
    assert r["history"][0]["date"] not in [b["date"] for b in d.bars]
    assert d.dropped_bars == 2


# negative equity ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("debt", "net", "de"),
    [(0.0, -100.0, None), (None, 50.0, None), (250.0, -100.0, "-0.5")],
)
def test_negative_equity_never_gives_a_quality_figure(debt, net, de):
    """ROE is never written for equity at or below zero; debt-to-equity only as its true
    negative value, which the screener reads as negative equity (quality missing)."""
    r = raw("vod")
    period = sorted(r["balance_sheet"])[-1]
    r["balance_sheet"][period].update({"Stockholders Equity": -500.0, "Total Debt": debt})
    r["income_stmt"][period] = {"Net Income Common Stockholders": net}
    rows = [
        x for x in convert(VOD, r, FETCHED, CALENDARS).fundamentals if x["period_end"] == period
    ]
    if de is None:  # nothing to write but a market cap, and no close by then: no row at all
        assert all(x["roe"] is None and x["debt_to_equity"] is None for x in rows)
    else:
        (f,) = rows
        assert f["roe"] is None and f["debt_to_equity"] == de


def test_zero_equity_gives_no_ratios():
    r = raw("vod")
    period = sorted(r["balance_sheet"])[-1]
    r["balance_sheet"][period]["Stockholders Equity"] = 0.0
    f = [x for x in convert(VOD, r, FETCHED, CALENDARS).fundamentals if x["period_end"] == period]
    assert not f or (f[0]["roe"] is None and f[0]["debt_to_equity"] is None)


def _latest(r, period):
    (f,) = [
        x for x in convert(VOD, r, FETCHED, CALENDARS).fundamentals if x["period_end"] == period
    ]
    return f


def _close_on(r, day: str) -> Decimal:
    bars = convert(VOD, r, FETCHED, CALENDARS).bars
    return Decimal([b for b in bars if b["date"] <= day][-1]["close"])


@pytest.mark.parametrize(
    ("splits", "factor"),
    [
        ({}, "1"),
        ({"2025-06-02": 2.0}, "1"),  # before the period end: already in the share count
        ({"2026-05-01": 0.1}, "0.1"),  # 1-for-10 between period end and publication
        ({"2026-10-20": 0.1}, "0.1"),  # after publication: Yahoo's close is rescaled by it
        ({"2026-05-01": 0.1, "2026-10-01": 3.0}, "0.3"),
    ],
)
def test_market_cap_puts_the_share_count_in_the_units_of_the_split_adjusted_close(splits, factor):
    """Yahoo divides every close by each later split; the share count is as reported at
    the period end. Scaling the shares by every split after the period end gives the true
    value on the publication day, wherever the split falls."""
    r = raw("vod")
    period = "2026-03-31"
    r["balance_sheet"][period]["Ordinary Shares Number"] = 1000.0
    r["published"] = {period: "2026-10-05"}  # inside the saved bars
    r["splits"] = splits
    f = _latest(r, period)
    assert f["published_on"] == "2026-10-05"
    expected = (1000 * Decimal(factor) * _close_on(r, f["published_on"])).quantize(Decimal(1))
    assert Decimal(f["market_cap"]) == expected


@pytest.mark.parametrize("splits", [None, {"2026-05-01": 0.0}, {"2026-05-01": None}, "x"])
def test_market_cap_is_left_out_when_the_splits_are_unknown(splits):
    r = raw("vod")
    r["published"] = {"2026-03-31": "2026-10-05"}
    if splits is None:
        del r["splits"]
    else:
        r["splits"] = splits
    assert _latest(r, "2026-03-31")["market_cap"] is None


def test_a_split_before_the_period_with_an_unusable_ratio_does_not_matter():
    r = raw("vod")
    r["published"] = {"2026-03-31": "2026-10-05"}
    r["splits"] = {"2020-01-02": None}
    assert _latest(r, "2026-03-31")["market_cap"] is not None


def _no_debt_row(sector):
    r = raw("vod")
    period = "2026-03-31"
    del r["balance_sheet"][period]["Total Debt"]
    if sector is None:
        r["info"].pop("sector", None)
    else:
        r["info"]["sector"] = sector
    return r, period


def test_no_debt_row_counts_as_no_debt_and_says_so():
    r, period = _no_debt_row("Communication Services")
    f = _latest(r, period)
    assert f["debt_to_equity"] == "0" and f["debt_assumed_zero"] is True
    assert f["roe"] is not None


@pytest.mark.parametrize("sector", ["Financial Services", None, "", 7])
def test_no_debt_row_is_missing_for_a_bank_or_an_unknown_sector(sector):
    """Banks, insurers and asset managers: their balance sheets do not fit the ratio, so
    a missing debt row stays missing. An unknown sector might be one of them."""
    r, period = _no_debt_row(sector)
    f = _latest(r, period)
    assert f["debt_to_equity"] is None and "debt_assumed_zero" not in f


def test_a_debt_row_with_no_value_is_missing_not_zero():
    r = raw("vod")
    r["info"]["sector"] = "Communication Services"
    r["balance_sheet"]["2026-03-31"]["Total Debt"] = None
    f = _latest(r, "2026-03-31")
    assert f["debt_to_equity"] is None and "debt_assumed_zero" not in f


@pytest.mark.parametrize("equity", [None, 0.0, -500.0])
def test_no_debt_is_never_assumed_without_positive_equity(equity):
    r, period = _no_debt_row("Communication Services")
    r["balance_sheet"][period]["Stockholders Equity"] = equity
    rows = [x for x in convert(VOD, r, FETCHED, CALENDARS).fundamentals
            if x["period_end"] == period]  # fmt: skip
    assert all(x["debt_to_equity"] is None and "debt_assumed_zero" not in x for x in rows)


def test_the_assumption_is_written_and_read_back(tmp_path):
    r, period = _no_debt_row("Communication Services")
    d = convert(VOD, r, FETCHED, CALENDARS)
    write_directory([d], tmp_path / "md", replace=False)
    provider = FileDataProvider(tmp_path / "md")
    as_of = date(2026, 10, 30)
    snapshots = provider.fundamentals("VOD", as_of)
    latest = next(f for f in snapshots if f.period_end.isoformat() == period)
    assert latest.debt_assumed_zero is True and latest.values["debt_to_equity"] == Decimal(0)
    assert provider.universe(as_of)[0].fundamentals[-1].debt_assumed_zero is True


class _Frame:
    """Just enough of a pandas DataFrame for fetch_raw's statements."""

    def __init__(self, rows: dict[str, dict[datetime, float]]):
        self.index = list(rows)
        self.columns = sorted({c for v in rows.values() for c in v}, reverse=True)
        self.at = {(r, c): v for r, cols in rows.items() for c, v in cols.items()}
        self.empty = not rows


def _fake_modules(monkeypatch, yfinance) -> None:
    """yfinance, and the two packages its price repair needs (not in the dev install)."""
    import sys
    import types

    monkeypatch.setitem(sys.modules, "yfinance", yfinance)
    monkeypatch.setitem(sys.modules, "scipy", types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "sklearn", types.SimpleNamespace())


@pytest.mark.parametrize("missing", ["yfinance", "scipy", "sklearn"])
def test_a_missing_package_is_named_before_any_request(monkeypatch, missing):
    import sys
    import types

    from finaethrex.data.importer.yahoo import fetch_raw

    _fake_modules(monkeypatch, types.SimpleNamespace(Ticker=None))
    monkeypatch.setitem(sys.modules, missing, None)  # import raises ImportError
    with pytest.raises(SourceError, match=rf"{missing} is not installed.*\[yfinance\]"):
        fetch_raw("X.L", date(2026, 1, 1), date(2026, 6, 1))


class _History:
    """Just enough of the frame ``Ticker.history`` returns."""

    def __init__(self, rows: list[tuple[datetime, dict]]):
        self.rows = rows

    def iterrows(self):
        return iter(self.rows)

    def __getitem__(self, column):
        return {day: row[column] for day, row in self.rows}


def _yf_row(close, *, split=0.0, repaired=False):
    return {"Open": close, "High": close, "Low": close, "Close": close, "Adj Close": close,
            "Volume": 5, "Stock Splits": split, "Repaired?": repaired}  # fmt: skip


def _fake_yfinance(monkeypatch, *, history=None, balance=None, fail=None):
    """A yfinance whose Ticker records each history call's arguments."""
    import types

    calls: list[dict] = []
    period = datetime(2024, 3, 31)

    class T:
        def __init__(self, ticker):
            pass

        def history(self, **kw):
            calls.append(kw)
            if fail is not None:
                raise fail
            return _History(history or [])

        info = {"currency": "GBp", "sector": "Industrials"}
        balance_sheet = _Frame(balance or {"Stockholders Equity": {period: 10.0}})
        income_stmt = _Frame({})
        news = []

        @property
        def splits(self):  # the second, quietly failing request the importer must not make
            raise AssertionError("splits come from the checked history request")

    _fake_modules(monkeypatch, types.SimpleNamespace(Ticker=T))
    return calls


def test_fetch_raw_keeps_a_missing_debt_row_missing_and_reads_the_sector(monkeypatch):
    from finaethrex.data.importer.yahoo import fetch_raw

    _fake_yfinance(monkeypatch, balance={
        "Stockholders Equity": {datetime(2026, 3, 31): 10.0},
        "Long Term Debt": {datetime(2026, 3, 31): 3.0},
    })  # fmt: skip
    r = fetch_raw("X.L", date(2026, 1, 1), date(2026, 6, 1))
    assert r["balance_sheet"] == {
        "2026-03-31": {"Stockholders Equity": 10.0, "Long Term Debt": 3.0}
    }
    assert r["info"]["sector"] == "Industrials"


def test_splits_and_repairs_come_from_one_checked_history_request(monkeypatch):
    """One request, with errors raised (a throttled request must not read as "no
    splits"), repair on, and back to the earliest balance sheet, so every split after a
    period end is in it. Only the requested window becomes bars."""
    from finaethrex.data.importer.yahoo import fetch_raw

    calls = _fake_yfinance(monkeypatch, history=[
        (datetime(2024, 6, 3), _yf_row(5.0, split=0.1)),
        (datetime(2026, 1, 5), _yf_row(1.0)),
        (datetime(2026, 1, 6), _yf_row(1.0, repaired=True)),
    ])  # fmt: skip
    r = fetch_raw("X.L", date(2026, 1, 1), date(2026, 6, 1))
    (kw,) = calls
    assert kw["raise_errors"] is True and kw["repair"] is True and kw["actions"] is True
    assert kw["auto_adjust"] is False and kw["start"] <= "2024-03-31"
    assert r["splits"] == {"2024-06-03": 0.1}
    assert [(h["date"], h["repaired"]) for h in r["history"]] == [
        ("2026-01-05", False), ("2026-01-06", True)
    ]  # fmt: skip


def test_a_failed_history_request_is_a_source_error(monkeypatch):
    from finaethrex.data.importer.yahoo import fetch_raw

    _fake_yfinance(monkeypatch, fail=RuntimeError("Too Many Requests"))
    with pytest.raises(SourceError, match="Too Many Requests"):
        fetch_raw("X.L", date(2026, 1, 1), date(2026, 6, 1))


@pytest.mark.parametrize(
    "row",
    [
        "Long Term Debt",
        "Current Debt",
        "Long Term Debt And Capital Lease Obligation",
        "Current Debt And Capital Lease Obligation",
        "Capital Lease Obligations",
    ],
)
@pytest.mark.parametrize("value", [3e9, 0.0, None])
def test_no_debt_is_assumed_when_any_other_debt_row_is_filed(row, value):
    r, period = _no_debt_row("Communication Services")
    r["balance_sheet"][period][row] = value
    f = _latest(r, period)
    assert f["debt_to_equity"] is None and "debt_assumed_zero" not in f


def test_repaired_bars_are_counted():
    r = raw("vod")
    r["history"][3]["repaired"] = True
    r["history"][5]["repaired"] = True
    assert convert(VOD, r, FETCHED, CALENDARS).repaired_bars == 2
    assert convert(VOD, raw("vod"), FETCHED, CALENDARS).repaired_bars == 0


# one bad item never fails the download -----------------------------------------------------


def test_a_story_with_a_blank_source_gets_the_providers_name():
    r = raw("vod")
    r["news"][0]["source"] = "   "
    d = convert(VOD, r, FETCHED, CALENDARS)
    assert {e["source"] for e in d.evidence} == {"Test Wire", "Yahoo Finance"}


@pytest.mark.parametrize(
    "bad", ["a string", None, {"id": "x"}, {"title": "T", "published": "soon"}]
)
def test_a_malformed_story_is_skipped_with_its_reason(bad):
    r = raw("vod")
    r["news"].append(bad)
    d = convert(VOD, r, FETCHED, CALENDARS)
    assert len(d.evidence) == 3
    assert len(d.skipped) == 1 and d.skipped[0].startswith("news item 4:")


def test_a_yfinance_response_of_an_unexpected_shape_is_a_source_error(monkeypatch):
    """Anything odd in what yfinance returns becomes a SourceError for that symbol."""
    import types

    from finaethrex.data.importer.yahoo import fetch_raw

    class Odd:
        def __init__(self, ticker):
            pass

        def history(self, **kw):
            return "not a frame"

        info = {}
        balance_sheet = income_stmt = None
        news = ["a string"]

    _fake_modules(monkeypatch, types.SimpleNamespace(Ticker=Odd))
    with pytest.raises(SourceError):
        fetch_raw("VOD.L", date(2026, 1, 1), date(2026, 2, 1))


class Explodes(Fake):
    def fetch(self, entry, start, end):
        if entry.symbol == "CPG":
            raise KeyError("a bug nobody planned for")
        return super().fetch(entry, start, end)


def test_an_unexpected_error_for_one_symbol_skips_only_that_symbol(monkeypatch, tmp_path):
    code, out, err = run_cli(monkeypatch, tmp_path, Explodes(), "--max-failed-pct", "50")
    assert code == 0 and "CPG: skipped" in err and "KeyError" in err
    assert sorted(load_directory(tmp_path / "md")) == ["VOD"]


def test_a_symbol_whose_data_fails_the_checks_is_skipped_not_the_download(monkeypatch, tmp_path):
    class BadBars(Fake):
        def fetch(self, entry, start, end):
            d = super().fetch(entry, start, end)
            if entry.symbol == "CPG":
                d.bars.append(dict(d.bars[0]))  # a duplicate date: the loader refuses it
            return d

    code, out, err = run_cli(monkeypatch, tmp_path, BadBars(), "--max-failed-pct", "50")
    assert code == 0 and "CPG: skipped: DataError" in err and "not in date order" in err
    assert sorted(load_directory(tmp_path / "md")) == ["VOD"]


def test_the_report_records_every_skipped_symbol_and_item(monkeypatch, tmp_path):
    class OneBadStory(Fake):
        def fetch(self, entry, start, end):
            r = raw(entry.symbol.lower())
            r["news"].append("a string")
            return convert(entry, r, FETCHED, CALENDARS)

    universe = tmp_path / "u.csv"
    universe.write_text(
        "symbol,name,market,fake\n"
        "VOD,Vodafone Group,LSE,VOD.L\nCPG,Compass Group,LSE,CPG.L\nXXX,Nobody,LSE,X.L\n"
    )

    class Missing(OneBadStory):
        def fetch(self, entry, start, end):
            if entry.symbol == "XXX":
                raise SourceError("XXX.L: no data")
            return super().fetch(entry, start, end)

    monkeypatch.setitem(SOURCES, "fake", (lambda env, cal: Missing(), ()))
    args = ["--provider", "fake", "--universe", str(universe), "--out", str(tmp_path / "md")]
    code = cli.main([*args, "--max-failed-pct", "50"], {}, out=io.StringIO(), err=io.StringIO(),
                    sleep=lambda s: None)  # fmt: skip
    assert code == 0
    report = json.loads((tmp_path / "md" / "quality.json").read_text())
    assert report["provider"] == "fake" and report["written"] == ["CPG", "VOD"]
    assert report["skipped_symbols"] == {"XXX": "XXX.L: no data"}
    assert report["symbols"]["VOD"]["skipped_items"][0].startswith("news item 4:")
    assert report["totals"]["news_skipped"] == 2
    assert sorted(load_directory(tmp_path / "md")) == ["CPG", "VOD"]


def test_the_failure_share_is_strictly_more_than_the_limit(monkeypatch, tmp_path):
    """1 of 2 failed is 50%: allowed at --max-failed-pct 50, refused at 49."""
    code, _, _ = run_cli(monkeypatch, tmp_path, Fake(fail={"CPG"}), "--max-failed-pct", "49")
    assert code == cli.REFUSED


# one-day moves -----------------------------------------------------------------------------


def _move(d: Download, i: int, factor: str) -> Download:
    """``d`` with bar i and every later bar scaled by ``factor``: one jump at bar i."""
    bars = copy.deepcopy(d.bars)
    for b in bars[i:]:
        for k in ("open", "high", "low", "close", "adj_close"):
            b[k] = str(Decimal(b[k]) * Decimal(factor))
    return replace(d, bars=bars)


@pytest.mark.parametrize(
    ("factor", "ok"),
    [("1.5", True), ("1.7", False), ("0.45", True), ("0.35", False), ("0.01", False)],
)
def test_a_one_day_move_over_the_limit_fails_the_symbol(factor, ok):
    """Bar 10 jumps by ``factor`` on top of its own day's move (about 1-2%)."""
    d = _move(convert(VOD, raw("vod"), FETCHED, CALENDARS), 10, factor)
    if ok:
        check_moves(d, Decimal(60))
    else:
        with pytest.raises(SourceError, match=rf"one day on {d.bars[10]['date']}"):
            check_moves(d, Decimal(60))


def test_a_jump_on_a_split_date_means_the_split_adjustment_is_missing():
    """Yahoo's history is already split-adjusted, so a correct split leaves no jump on its
    date. A jump over the limit there means every earlier bar is in the wrong units."""
    d = _move(convert(VOD, raw("vod"), FETCHED, CALENDARS), 10, "0.1")
    on_split = replace(d, split_dates=[d.bars[10]["date"]])
    with pytest.raises(SourceError, match=r"on a split date: the split adjustment is missing"):
        check_moves(on_split, Decimal(60))
    with pytest.raises(SourceError, match=r"with no split that day"):
        check_moves(replace(d, split_dates=[d.bars[11]["date"]]), Decimal(60))


def test_an_adjusted_split_passes():
    """A split Yahoo adjusted for: no jump in the bars, so nothing to refuse."""
    d = convert(VOD, raw("vod"), FETCHED, CALENDARS)
    check_moves(replace(d, split_dates=[d.bars[10]["date"]]), Decimal(60))


class Jumpy(Fake):
    def __init__(self, factor):
        super().__init__()
        self.factor = factor

    def fetch(self, entry, start, end):
        d = super().fetch(entry, start, end)
        return _move(d, 10, self.factor) if entry.symbol == "VOD" else d


def test_the_command_skips_a_symbol_with_a_bad_jump_and_says_why(monkeypatch, tmp_path):
    """The whole symbol is skipped, not the bar: a dropped bar is a quiet gap."""
    code, _, err = run_cli(monkeypatch, tmp_path, Jumpy("0.01"), "--max-failed-pct", "50")
    assert code == 0 and "VOD: skipped" in err and "one day" in err
    assert sorted(load_directory(tmp_path / "md")) == ["CPG"]
    report = json.loads((tmp_path / "md" / "quality.json").read_text())
    assert "one day" in report["skipped_symbols"]["VOD"]


def test_the_move_limit_is_configurable(monkeypatch, tmp_path):
    code, _, _ = run_cli(monkeypatch, tmp_path, Jumpy("1.65"), "--max-daily-move-pct", "75")
    assert code == 0 and sorted(load_directory(tmp_path / "md")) == ["CPG", "VOD"]
    (tmp_path / "b").mkdir()
    code, _, err = run_cli(monkeypatch, tmp_path / "b", Jumpy("1.65"))
    assert code == cli.REFUSED and "VOD: skipped" in err  # 1 of 2 is over the default 10%


@pytest.mark.parametrize("bad", ["-1", "0", "nan", "x"])
def test_a_bad_move_limit_is_refused(monkeypatch, tmp_path, bad):
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, tmp_path, Fake(), "--max-daily-move-pct", bad)


@pytest.mark.parametrize("bad", ["-1", "101", "nan", "inf", "x"])
def test_a_bad_failed_pct_is_refused(monkeypatch, tmp_path, bad):
    """nan would turn the failure guard off without a word: failed_pct > nan is never true."""
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, tmp_path, Fake(), "--max-failed-pct", bad)


@pytest.mark.parametrize("ok", ["0", "100"])
def test_the_failed_pct_bounds_are_accepted(monkeypatch, tmp_path, ok):
    code, _, _ = run_cli(monkeypatch, tmp_path, Fake(), "--max-failed-pct", ok)
    assert code == 0


# news the analyst would refuse ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"id": "abc/def=ghi"}, "id"),
        ({"id": "résumé-story"}, "id"),
        ({"source": "S" * 201}, "source"),
    ],
)
def test_a_story_the_analyst_would_refuse_is_skipped_at_import(change, reason):
    r = raw("vod")
    r["news"][0].update(change)
    d = convert(VOD, r, FETCHED, CALENDARS)
    assert len(d.evidence) == 2
    (skip,) = d.skipped
    assert skip.startswith("news item 1:") and reason in skip


def test_only_the_newest_stories_the_analyst_accepts_are_kept():
    from finaethrex.analyst.validate import MAX_EVIDENCE_ITEMS

    r = raw("vod")
    template = r["news"][0]
    r["news"] = [
        dict(template, id=f"story{i:03d}", published=f"2026-10-{1 + i // 2:02d}T0{i % 2}:00:00Z")
        for i in range(MAX_EVIDENCE_ITEMS + 5)
    ]
    d = convert(VOD, r, FETCHED, CALENDARS)
    assert len(d.evidence) == MAX_EVIDENCE_ITEMS
    assert min(e["published_at"] for e in d.evidence) > "2026-10-03"
    assert len(d.skipped) == 5 and all("more than" in x for x in d.skipped)


def test_every_story_written_passes_the_analysts_pack_check(tmp_path):
    from finaethrex.analyst.validate import evidence_item_fault

    write_directory(downloads(), tmp_path / "md", replace=False)
    provider = FileDataProvider(tmp_path / "md")
    items = provider.evidence("VOD", date(2026, 11, 2))
    assert items and all(evidence_item_fault(e) is None for e in items)


# the quality report --------------------------------------------------------------------------


def test_the_quality_report_counts_every_kind_of_problem(monkeypatch, tmp_path):
    class Busy(Fake):
        def fetch(self, entry, start, end):
            r = raw(entry.symbol.lower())
            if entry.symbol == "VOD":
                r["history"][2]["repaired"] = True
                r["news"].append("not a story")
                r["splits"] = {"2026-05-01": 0.5}
                r["published"] = {"2026-03-31": "2026-10-05"}
                del r["balance_sheet"]["2025-03-31"]["Total Debt"]
                r["balance_sheet"]["2025-03-31"]["Stockholders Equity"] = 1.0e10
            else:
                r["splits"] = None  # unknown: a market cap that had a close is left out
                r["published"] = {"2025-09-30": "2026-10-05"}
            return convert(entry, r, FETCHED, CALENDARS)

    code, out, _ = run_cli(monkeypatch, tmp_path, Busy())
    assert code == 0
    report = read_quality(tmp_path / "md")
    t = report.totals
    assert (t.symbols_downloaded, t.symbols_skipped, t.bars_repaired, t.news_skipped) == (
        2,
        0,
        1,
        1,
    )
    assert t.splits_applied == 1 and t.debt_assumed_zero == 1 and t.market_caps_left_out == 1
    assert report.symbols["CPG"].market_caps_left_out == 1
    assert report.symbols["VOD"].splits_applied == 1
    assert summary_line(report) in out


def test_the_summary_line():
    report = QualityReport(
        provider="yfinance",
        downloaded_on=date(2026, 12, 6),
        universe=100,
        written=("A",) * 97,
        skipped_symbols={"X": "x", "Y": "y", "Z": "z"},
        totals=QualityCounts(97, 3, 12, 0, 1, 4, 6, 2),
        symbols={},
    )
    assert summary_line(report) == (
        "yfinance, downloaded 2026-12-06: 97 of 100 symbols, 3 skipped; "
        "12 bars with any repair (mostly rebuilt dividend adjustments), 1 split applied, "
        "4 market caps left out, 6 with debt assumed zero, "
        "2 news items skipped"
    )


@pytest.mark.parametrize(
    "text",
    ["[]", "{}", '{"provider": "x"}', "not json"],
)
def test_an_unreadable_quality_report_is_a_data_error(tmp_path, text):
    (tmp_path / "quality.json").write_text(text)
    with pytest.raises(DataError, match="quality.json"):
        read_quality(tmp_path)


def test_no_quality_report_reads_as_none(tmp_path):
    assert read_quality(tmp_path) is None
