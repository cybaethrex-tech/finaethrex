"""The dashboard's data source: it runs for days, so it must notice when the data directory
is refreshed, and must not keep a copy of the data for every date it is asked about."""

import os
from datetime import date

from finaethrex.api import FixedClock
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.data.files import FileDataProvider
from tests.api.helpers import NOW, login, make_client
from tests.data.helpers import HEADER, bar_rows, write_dir

LATER = date(2026, 12, 31)


def bump(path):
    """Move the file's modification time on, as a later write would."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def test_a_refreshed_directory_is_read_again(tmp_path):
    root = write_dir(tmp_path / "data")
    source = DashboardDataSource(root)
    source.refresh()
    before = source.bars(["AAA"], LATER)["AAA"][-1].date

    rows = bar_rows(date(2026, 11, 2), 21)  # one more trading day
    (root / "bars" / "AAA.csv").write_text(HEADER + "\n".join(rows) + "\n")
    bump(root / "bars" / "AAA.csv")
    source.refresh()
    after = source.bars(["AAA"], LATER)["AAA"][-1].date
    assert after > before


def test_an_unchanged_directory_is_not_read_again(tmp_path):
    source = DashboardDataSource(write_dir(tmp_path / "data"))
    source.refresh()
    first = source.current
    source.refresh()
    assert source.current is first


def test_the_cut_cache_is_bounded():
    provider = FileDataProvider("unused", max_cuts=3)
    provider._all = {}
    for day in range(1, 11):
        provider.universe(date(2026, 11, day))
    assert len(provider._cuts) == 3


def test_every_page_refreshes_the_data_source_first(store):
    class Counting:
        calls = 0

        def refresh(self):
            Counting.calls += 1

        def name(self, symbol):
            return symbol

        def bars(self, symbols, as_of):
            return {}

    with make_client(store, FixedClock(NOW), data=Counting()) as client:
        login(client)
        for page in ("/", "/proposals", "/research", "/symbols/ACME", "/portfolio"):
            before = Counting.calls
            assert client.get(page).status_code == 200, page
            assert Counting.calls > before, page
