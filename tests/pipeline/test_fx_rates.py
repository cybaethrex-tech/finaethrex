"""The run marks an exchange rate for every currency other than the base that it meets
(GBPUSD for the sample data's USD company), cut at as_of and flagged stale after the
configured number of weekdays. The run report shows each rate and its date."""

import io
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.data import FileDataProvider
from finaethrex.data.fx import MissingRate, mark_rates
from finaethrex.pipeline import PipelineConfig, PipelineConfigError, load_pipeline_config
from finaethrex.pipeline.__main__ import _report_rates
from tests.data.helpers import RATES_HEADER, write_dir
from tests.pipeline.helpers import AS_OF, ROOT, SAMPLE, new_store, run
from tests.pipeline.test_cli import weekly


def test_the_committed_config_and_the_default_allow_3_weekdays(tmp_path):
    assert load_pipeline_config(ROOT / "config" / "pipeline.toml").max_rate_age_weekdays == 3
    assert PipelineConfig().max_rate_age_weekdays == 3


@pytest.mark.parametrize(
    "text",
    ["max_rate_age_weekdays = 0", "max_rate_age_weekdays = 11", "max_rate_age_weekdays = 2.5",
     "max_rate_age_weekdays = true", 'max_rate_age_weekdays = "3"'],
)  # fmt: skip
def test_a_bad_rate_age_is_refused(tmp_path, text):
    path = tmp_path / "pipeline.toml"
    path.write_text(text)
    with pytest.raises(PipelineConfigError, match="max_rate_age_weekdays"):
        load_pipeline_config(path)


def test_the_sample_data_has_a_gbpusd_rate_on_every_weekday():
    rows = FileDataProvider(SAMPLE).fx_rates("GBPUSD", AS_OF)
    assert rows[-1].date == AS_OF
    assert date(2025, 12, 25) in {r.date for r in rows}  # FX trades on UK holidays


def test_the_run_marks_the_rate_for_the_usd_company():
    store = new_store()
    result = run(store)
    rate = result.rates["USD"]
    assert (rate.pair, rate.date, rate.age, rate.stale) == ("GBPUSD", AS_OF, 0, False)
    assert set(result.rates) == {"USD"}  # the base currency needs no rate
    store.conn.close()


def _provider(tmp_path, rates):
    manifest = {"symbols": {"AAA": {"name": "Alpha", "currency": "USD"}}}
    return FileDataProvider(write_dir(tmp_path / "d", manifest=manifest, rates=rates))


def test_a_missing_rate_is_marked_missing_with_the_reason(tmp_path):
    p = _provider(tmp_path, None)
    rates = mark_rates(p, "GBP", ["USD", "GBP"], date(2026, 11, 27), max_age=3)
    assert rates == {"USD": MissingRate("GBPUSD", "no GBPUSD rate on or before 2026-11-27")}


def test_a_bad_rate_file_is_marked_missing_with_the_reason(tmp_path):
    p = _provider(tmp_path, {"GBPUSD": RATES_HEADER + "2026-11-20,0\n"})
    (rate,) = mark_rates(p, "GBP", ["USD"], date(2026, 11, 27), max_age=3).values()
    assert isinstance(rate, MissingRate) and "rate must be positive" in rate.reason


def test_the_report_says_why_a_rate_is_missing(tmp_path):
    from finaethrex.pipeline.weekly import WeeklyResult

    result = WeeklyResult(run=None, rates={"USD": MissingRate("GBPUSD", "no file")})
    out = io.StringIO()
    _report_rates(result, out)
    assert out.getvalue() == "  rate GBPUSD: missing (no file)\n"


def test_a_rate_past_the_limit_is_stale(tmp_path):
    p = _provider(tmp_path, {"GBPUSD": RATES_HEADER + "2026-11-20,1.2500\n"})
    rate = mark_rates(p, "GBP", ["USD"], date(2026, 11, 27), max_age=3)["USD"]
    assert rate.stale and rate.age == 5 and rate.rate == Decimal("1.2500")


def test_the_report_shows_the_rate_and_its_date(tmp_path):
    code, out, _ = weekly(
        tmp_path / "w.db", "--analyst", "stub", "--as-of", AS_OF.isoformat(),
        "--starting-cash", "100000",
    )  # fmt: skip
    assert code == 0
    rate = FileDataProvider(SAMPLE).fx_rates("GBPUSD", AS_OF)[-1].rate
    assert f"rate GBPUSD {rate} on 27 Nov 2026" in out
