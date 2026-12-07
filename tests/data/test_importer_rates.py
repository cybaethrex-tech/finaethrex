"""The importer fetches an exchange rate for every currency other than the base that a
written symbol is priced in (GBPUSD for a USD symbol), checks it, and writes
fx/<pair>.csv. Offline: a saved GBPUSD=X response (tests/fixtures/importer)."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.data.files import FileDataProvider, load_directory
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer.checks import check_rate_moves
from finaethrex.data.importer.sources import RateDownload, SourceError
from finaethrex.data.importer.yahoo import convert_rates
from finaethrex.data.quality import build_report, read_quality, summary_line
from tests.data.test_importer import CPG, FETCHED, FIXTURES, Fake, run_cli

PAIR = "GBPUSD"


def raw_rates() -> dict:
    return json.loads((FIXTURES / "yahoo_gbpusd.json").read_text())


class Dollars(Fake):
    """The CPG fixture is priced in dollars; rates from the saved response, or a failure."""

    def __init__(self, fail_rates=False, **kwargs):
        super().__init__(**kwargs)
        self.fail_rates = fail_rates
        self.pairs: list[str] = []

    def fetch_rates(self, pair, start, end):
        self.pairs.append(pair)
        if self.fail_rates:
            raise SourceError(f"{pair}=X: throttled")
        return super().fetch_rates(pair, start, end)


class Pounds(Fake):
    def fetch(self, entry, start, end):
        return replace(super().fetch(entry, start, end), currency="GBP")

    def fetch_rates(self, pair, start, end):
        raise AssertionError("a universe all in pounds needs no rate")


# converting -----------------------------------------------------------------------------


def test_rates_are_converted_to_six_places_up_to_the_day_before_fetching():
    d = convert_rates(PAIR, raw_rates(), FETCHED)
    assert d.rows[0] == {"date": "2026-10-01", "rate": "1.326436"}
    assert d.rows[-1]["date"] == "2026-11-02"  # 3 Nov is the fetch day: not yet closed
    assert d.dropped == 1


def test_a_weekend_bad_or_repeated_rate_is_dropped_and_counted():
    r = raw_rates()
    h = r["history"]
    h += [{"date": "2026-10-03", "close": 1.3}, {"date": "2026-10-06", "close": 1.4}]
    h[0]["close"], h[1]["close"] = None, -1.0
    h.append({"date": "garbage", "close": 1.3})
    d = convert_rates(PAIR, r, FETCHED)
    dates = [row["date"] for row in d.rows]
    assert "2026-10-03" not in dates and dates == sorted(set(dates))
    assert "2026-10-01" not in dates and "2026-10-02" not in dates
    assert d.dropped == 1 + 5  # the fetch day, then a Saturday, a repeat, two bad, garbage


def test_no_usable_rate_is_an_error():
    with pytest.raises(SourceError, match="no usable daily rates"):
        convert_rates(PAIR, {"ticker": "GBPUSD=X", "history": []}, FETCHED)


# checking -------------------------------------------------------------------------------


def _jump(factor: str) -> RateDownload:
    d = convert_rates(PAIR, raw_rates(), FETCHED)
    rows = copy.deepcopy(d.rows)
    for row in rows[10:]:
        row["rate"] = str(Decimal(row["rate"]) * Decimal(factor))
    return replace(d, rows=rows)


@pytest.mark.parametrize(("factor", "ok"), [("1.09", True), ("1.12", False), ("0.88", False)])
def test_a_rate_that_moves_more_than_10_percent_in_a_day_is_refused(factor, ok):
    if ok:
        check_rate_moves(_jump(factor))
    else:
        with pytest.raises(SourceError, match="moved .* in one day"):
            check_rate_moves(_jump(factor))


# the command ----------------------------------------------------------------------------


def test_a_dollar_symbol_brings_its_rate_into_the_data(monkeypatch, tmp_path):
    fake = Dollars()
    code, out, _ = run_cli(monkeypatch, tmp_path, fake)
    assert code == 0 and fake.pairs == [PAIR]
    assert "GBPUSD: 23 daily rates to 2026-11-02" in out
    rows = FileDataProvider(tmp_path / "md").fx_rates(PAIR, date(2026, 11, 2))
    assert rows[-1].rate == Decimal("1.338563")


def test_the_quality_report_records_the_rates(monkeypatch, tmp_path):
    run_cli(monkeypatch, tmp_path, Dollars())
    report = read_quality(tmp_path / "md")
    assert report.rates[PAIR].rows == 23 and report.rates[PAIR].dropped == 1
    assert report.rates[PAIR].last == date(2026, 11, 2)
    assert "rates: GBPUSD to 2026-11-02" in summary_line(report)


def test_a_failed_rate_skips_every_symbol_in_that_currency(monkeypatch, tmp_path):
    """A rate is treated like a symbol: what it values is skipped with the reason, and
    --max-failed-pct decides whether the rest is written."""
    code, _, err = run_cli(
        monkeypatch, tmp_path, Dollars(fail_rates=True), "--max-failed-pct", "50"
    )
    assert code == 0 and "CPG: skipped: no GBPUSD rate" in err and "throttled" in err
    assert sorted(load_directory(tmp_path / "md")) == ["VOD"]
    assert not (tmp_path / "md" / "fx").exists()
    report = read_quality(tmp_path / "md")
    assert "no GBPUSD rate" in report.skipped_symbols["CPG"]
    assert report.totals.symbols_skipped == 1


def test_symbols_skipped_for_a_rate_count_against_the_failure_limit(monkeypatch, tmp_path):
    code, _, err = run_cli(monkeypatch, tmp_path, Dollars(fail_rates=True))
    assert code == cli.REFUSED and "1 of 2 symbols failed" in err  # 50% > the default 10%
    assert not (tmp_path / "md").exists()


def test_a_rate_refused_as_bad_data_skips_its_symbols_too(monkeypatch, tmp_path):
    class Jumpy(Dollars):
        def fetch_rates(self, pair, start, end):
            return _jump("1.5")

    code, _, err = run_cli(monkeypatch, tmp_path, Jumpy(), "--max-failed-pct", "50")
    assert code == 0 and "CPG: skipped: no GBPUSD rate" in err and "in one day" in err
    assert sorted(load_directory(tmp_path / "md")) == ["VOD"]


# a rate that ends before the prices -------------------------------------------------------


def _report_with_rates_to(last: str):
    rates = convert_rates(PAIR, raw_rates(), FETCHED)
    rates = replace(rates, rows=[r for r in rates.rows if r["date"] <= last])
    usd = Dollars().fetch(CPG, None, None)  # USD bars to 2026-11-02, a Monday
    return build_report("fake", FETCHED, 1, [usd], {}, [rates])


def test_a_rate_more_than_one_weekday_behind_its_prices_is_a_warning():
    report = _report_with_rates_to("2026-10-29")  # Thu: 2 weekdays before Mon 2 Nov
    warning = report.rates[PAIR].warning
    assert warning == "ends 2026-10-29, 2 weekdays before the newest USD price (2026-11-02)"
    assert f"warning: {PAIR} {warning}" in summary_line(report)


def test_a_rate_one_weekday_behind_is_not_a_warning():
    assert _report_with_rates_to("2026-10-30").rates[PAIR].warning is None  # Fri before Mon
    assert _report_with_rates_to("2026-11-02").rates[PAIR].warning is None


def test_the_command_prints_the_warning(monkeypatch, tmp_path):
    class Lagging(Dollars):
        def fetch_rates(self, pair, start, end):
            r = super().fetch_rates(pair, start, end)
            return replace(r, rows=[x for x in r.rows if x["date"] <= "2026-10-28"])

    code, _, err = run_cli(monkeypatch, tmp_path, Lagging())
    assert code == 0 and "warning: GBPUSD ends 2026-10-28, 3 weekdays before" in err
    assert read_quality(tmp_path / "md").rates[PAIR].warning.startswith("ends 2026-10-28")


def test_a_universe_in_pounds_fetches_no_rate(monkeypatch, tmp_path):
    code, _, _ = run_cli(monkeypatch, tmp_path, Pounds())
    assert code == 0 and not (tmp_path / "md" / "fx").exists()
    assert read_quality(tmp_path / "md").rates == {}


def test_a_report_written_before_rates_still_reads(monkeypatch, tmp_path):
    run_cli(monkeypatch, tmp_path, Pounds())
    path = tmp_path / "md" / "quality.json"
    data = json.loads(path.read_text())
    del data["rates"]
    path.write_text(json.dumps(data))
    assert read_quality(tmp_path / "md").rates == {}
