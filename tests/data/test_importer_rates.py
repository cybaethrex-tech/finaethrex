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

from finaethrex.data.files import FileDataProvider
from finaethrex.data.importer import __main__ as cli
from finaethrex.data.importer.checks import check_rate_moves
from finaethrex.data.importer.sources import RateDownload, SourceError
from finaethrex.data.importer.yahoo import convert_rates
from finaethrex.data.quality import read_quality, summary_line
from tests.data.test_importer import FETCHED, FIXTURES, Fake, run_cli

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


def test_a_rate_that_cannot_be_fetched_writes_nothing(monkeypatch, tmp_path):
    """Without the rate the dollar prices could not be valued, and a replaced directory
    would lose the rate the previous download had."""
    code, _, err = run_cli(monkeypatch, tmp_path, Dollars(fail_rates=True))
    assert code == cli.REFUSED and "GBPUSD=X: throttled" in err and "nothing written" in err
    assert not (tmp_path / "md").exists()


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
