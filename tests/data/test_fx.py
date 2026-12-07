"""Exchange rates: reading fx/<pair>.csv, the as_of cut, staleness and the direction."""

from datetime import date
from decimal import Decimal

import pytest

from finaethrex.data import DataError, FileDataProvider
from finaethrex.data.fx import FxRate, RateRow, check_pair, mark_rate, weekdays_after
from tests.data.helpers import RATES_HEADER, rate_rows, write_dir

AS_OF = date(2026, 11, 27)  # a Friday


def rates_text(*rows: str) -> str:
    return RATES_HEADER + "\n".join(rows) + "\n"


def provider(tmp_path, rates) -> FileDataProvider:
    return FileDataProvider(write_dir(tmp_path / "data", rates=rates))


def refused(tmp_path, rates, match: str) -> None:
    """The pair's rates are refused; the rest of the directory still loads."""
    p = provider(tmp_path, rates)
    p.universe(AS_OF)
    for pair in rates:
        with pytest.raises(DataError, match=match):
            p.fx_rates(pair, AS_OF)


# the direction -------------------------------------------------------------------------


def test_a_quote_amount_is_divided_by_the_rate():
    """GBPUSD 1.25 means one pound buys 1.25 dollars, so $125 is worth 100 pounds."""
    r = FxRate("GBPUSD", Decimal("1.25"), date(2026, 11, 27), age=0, stale=False)
    assert (r.base, r.quote) == ("GBP", "USD")
    assert r.to_base(Decimal(125)) == Decimal(100)


# reading -------------------------------------------------------------------------------


def test_reads_a_rate_series(tmp_path):
    p = provider(tmp_path, {"GBPUSD": rates_text(*rate_rows(date(2026, 11, 2), 20))})
    rows = p.fx_rates("GBPUSD", AS_OF)
    assert rows[0] == RateRow(date(2026, 11, 2), Decimal("1.2700"))
    assert all(isinstance(r.rate, Decimal) for r in rows)


def test_a_directory_without_rates_has_none(tmp_path):
    p = provider(tmp_path, None)
    assert p.fx_rates("GBPUSD", AS_OF) == ()


def test_an_unknown_pair_has_no_rates(tmp_path):
    p = provider(tmp_path, {"GBPUSD": rates_text(*rate_rows(date(2026, 11, 2), 5))})
    assert p.fx_rates("GBPEUR", AS_OF) == ()


@pytest.mark.parametrize(
    ("row", "match"),
    [
        ("2026-11-02,0", "must be positive"),
        ("2026-11-02,-1.27", "plain decimal text"),
        ("2026-11-02,1e0", "plain decimal text"),
        ("2026-11-02,NaN", "plain decimal text"),
        ("2026-11-02,", "plain decimal text"),
        ("2026-11-02", "expected 2 fields"),
        ("2026-11-31,1.27", "not a real date"),
        ("2026-11-01,1.27", "a Sunday"),
    ],
)
def test_a_bad_rate_is_refused(tmp_path, row, match):
    refused(tmp_path, {"GBPUSD": rates_text(row)}, match)


def test_a_bad_rate_file_fails_only_that_pair(tmp_path):
    """The prices and every other pair still load; asking for the bad pair names it."""
    p = provider(
        tmp_path, {"GBPUSD": rates_text("2026-11-02,0"), "GBPEUR": rates_text("2026-11-02,1.15")}
    )
    assert [i.symbol for i in p.universe(AS_OF)] == ["AAA", "BBB"]
    assert p.fx_rates("GBPEUR", AS_OF)[0].rate == Decimal("1.15")
    with pytest.raises(DataError, match=r"GBPUSD.csv line 2 rate must be positive"):
        p.fx_rates("GBPUSD", AS_OF)


def test_rates_out_of_order_or_repeated_are_refused(tmp_path):
    backwards = rates_text("2026-11-03,1.27", "2026-11-02,1.27")
    refused(tmp_path, {"GBPUSD": backwards}, "date order")
    repeated = rates_text("2026-11-03,1.27", "2026-11-03,1.28")
    refused(tmp_path, {"GBPUSD": repeated}, "more than once")


def test_a_bad_header_or_an_empty_file_is_refused(tmp_path):
    refused(tmp_path, {"GBPUSD": "day,rate\n2026-11-02,1.27\n"}, "header must be date,rate")
    refused(tmp_path, {"GBPUSD": RATES_HEADER}, "no rates")


@pytest.mark.parametrize("name", ["GBPUS", "gbpusd", "GBPGBP", "GBPGBX", "GBXUSD"])
def test_a_file_not_named_for_a_pair_is_ignored(tmp_path, name):
    p = provider(tmp_path, {name: "anything", "GBPUSD": rates_text("2026-11-02,1.27")})
    assert len(p.universe(AS_OF)) == 2 and len(p.fx_rates("GBPUSD", AS_OF)) == 1


@pytest.mark.parametrize("name", ["notes.txt", ".DS_Store", ".gitkeep", "GBPUSD.csv.bak"])
def test_a_stray_file_in_the_rates_folder_is_ignored(tmp_path, name):
    root = write_dir(tmp_path / "data", rates={"GBPUSD": rates_text("2026-11-02,1.27")})
    (root / "fx" / name).write_text("x")
    p = FileDataProvider(root)
    assert len(p.universe(AS_OF)) == 2 and len(p.fx_rates("GBPUSD", AS_OF)) == 1


@pytest.mark.parametrize("pair", ["GBPUS", "GBXUSD", "GBPGBP"])
def test_asking_for_a_malformed_pair_is_an_error(tmp_path, pair):
    p = provider(tmp_path, None)
    with pytest.raises(DataError):
        p.fx_rates(pair, AS_OF)


def test_check_pair_splits_a_pair():
    assert check_pair("GBPUSD", "x") == ("GBP", "USD")


# the as_of cut -------------------------------------------------------------------------


def test_rates_after_as_of_are_not_returned(tmp_path):
    rows = rate_rows(date(2026, 11, 23), 10)  # 23 Nov to 4 Dec
    p = provider(tmp_path, {"GBPUSD": rates_text(*rows)})
    assert p.fx_rates("GBPUSD", AS_OF)[-1].date == AS_OF
    assert p.fx_rates("GBPUSD", date(2026, 11, 24))[-1].date == date(2026, 11, 24)
    assert p.fx_rates("GBPUSD", date(2026, 11, 20)) == ()


def test_the_rates_cut_is_the_same_cut_as_the_prices(tmp_path):
    """One cut per as_of, holding symbols and rates together."""
    p = provider(tmp_path, {"GBPUSD": rates_text(*rate_rows(date(2026, 11, 2), 30))})
    p.universe(AS_OF)
    p.fx_rates("GBPUSD", AS_OF)
    assert list(p._cuts) == [AS_OF]


# staleness -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("earlier", "later", "n"),
    [
        (date(2026, 11, 27), date(2026, 11, 27), 0),
        (date(2026, 11, 26), date(2026, 11, 27), 1),
        (date(2026, 11, 27), date(2026, 11, 30), 1),  # Fri to Mon: the weekend is not counted
        (date(2026, 11, 27), date(2026, 12, 2), 3),
        (date(2026, 12, 24), date(2026, 12, 29), 3),  # a UK holiday counts: FX trades on it
    ],
)
def test_weekdays_after(earlier, later, n):
    assert weekdays_after(earlier, later) == n


def _rows(*days: date) -> tuple[RateRow, ...]:
    return tuple(RateRow(d, Decimal("1.27")) for d in days)


def test_the_latest_rate_on_or_before_as_of_is_marked():
    r = mark_rate(_rows(date(2026, 11, 26), date(2026, 11, 27)), "GBPUSD", AS_OF, max_age=3)
    assert r == FxRate("GBPUSD", Decimal("1.27"), AS_OF, age=0, stale=False)


def test_a_rate_is_stale_after_the_limit_in_weekdays():
    rows = _rows(date(2026, 11, 27))
    assert not mark_rate(rows, "GBPUSD", date(2026, 12, 2), max_age=3).stale  # 3 weekdays
    late = mark_rate(rows, "GBPUSD", date(2026, 12, 3), max_age=3)  # 4 weekdays
    assert late.stale and late.age == 4 and late.date == date(2026, 11, 27)


def test_a_rate_dated_after_as_of_is_never_marked():
    rows = [RateRow(date(2026, 11, 26), Decimal("1.26")), RateRow(date(2026, 11, 30), Decimal("9"))]
    rate = mark_rate(rows, "GBPUSD", date(2026, 11, 27), max_age=3)
    assert (rate.date, rate.rate) == (date(2026, 11, 26), Decimal("1.26"))
    assert mark_rate(rows[1:], "GBPUSD", date(2026, 11, 27), max_age=3) is None


def test_no_rate_on_or_before_as_of_is_none():
    assert mark_rate((), "GBPUSD", AS_OF, max_age=3) is None
    assert mark_rate(_rows(date(2026, 11, 30)), "GBPUSD", AS_OF, max_age=3) is None
