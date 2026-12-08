"""The data quality report on Home and its detail page."""

import json
from datetime import date

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.data.importer.writer import write_directory
from finaethrex.data.quality import QUALITY, QualityCounts, QualityReport, summary_line
from tests.api.helpers import NOW, login, make_client
from tests.data.test_importer import downloads

HOSTILE = '<script>alert("x")</script>'


def report(**changes) -> QualityReport:
    base = dict(
        provider="yfinance",
        downloaded_on=date(2026, 12, 6),
        universe=3,
        written=("CPG", "VOD"),
        skipped_symbols={"BAD": f"one day move {HOSTILE}"},
        totals=QualityCounts(2, 1, 3, 0, 1, 2, 1, 4),
        symbols={},
    )
    return QualityReport(**(base | changes))


@pytest.fixture
def data_dir(tmp_path):
    out = tmp_path / "md"
    write_directory(downloads(), out, replace=False, report=report().to_dict())
    return out


def client(store, root):
    c = make_client(store, FixedClock(NOW), data=DashboardDataSource(root))
    login(c)
    return c


def test_home_shows_the_summary_beside_the_data_date_with_a_link(store, data_dir):
    with client(store, data_dir) as c:
        text = c.get("/").text
    assert summary_line(report()) in text
    assert 'href="/data-quality"' in text


def test_the_detail_page_lists_skipped_symbols_with_their_reasons_escaped(store, data_dir):
    with client(store, data_dir) as c:
        page = c.get("/data-quality")
    assert page.status_code == 200
    assert "BAD" in page.text and HOSTILE not in page.text
    assert "&lt;script&gt;" in page.text


def test_a_download_without_a_report_says_so(store, tmp_path):
    out = tmp_path / "md"
    write_directory(downloads(), out, replace=False)
    with client(store, out) as c:
        assert "No data quality report" in c.get("/").text
        assert "No data quality report" in c.get("/data-quality").text


def test_an_unreadable_report_says_so_and_the_pages_still_load(store, data_dir):
    (data_dir / QUALITY).write_text(json.dumps({"provider": 1}))
    with client(store, data_dir) as c:
        home, detail = c.get("/"), c.get("/data-quality")
    assert home.status_code == detail.status_code == 200
    assert "could not be read" in home.text and "could not be read" in detail.text


def test_a_new_report_is_picked_up_without_a_restart(store, data_dir):
    with client(store, data_dir) as c:
        assert "2 of 3 symbols" in c.get("/").text
        data = json.loads((data_dir / QUALITY).read_text())
        data["universe"] = 5
        (data_dir / QUALITY).write_text(json.dumps(data))
        assert "2 of 5 symbols" in c.get("/").text


def test_the_dashboard_data_source_has_every_data_provider_method(tmp_path):
    """It forwards to a FileDataProvider; a method added to the protocol (such as
    market) must be forwarded too."""
    from finaethrex.data import DataProvider

    protocol = {
        n
        for n in vars(DataProvider)
        if not n.startswith("_") and callable(getattr(DataProvider, n))
    }
    assert {"market", "currency", "bars"} <= protocol
    source = DashboardDataSource(tmp_path)
    missing = sorted(n for n in protocol if not callable(getattr(source, n, None)))
    assert missing == []


def test_the_dashboard_data_source_forwards_market(tmp_path):
    from tests.data.test_markets import mixed

    source = DashboardDataSource(mixed(tmp_path))
    assert (source.market("AAA"), source.market("BOE.US")) == ("LSE", "US")
