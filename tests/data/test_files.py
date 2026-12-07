"""FileDataProvider: strict reading, and the one as_of cut."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finaethrex.data import DataError, FileDataProvider
from tests.data.helpers import HEADER, bar_rows, write_dir

AS_OF = date(2026, 11, 27)


def provider(tmp_path, **kwargs) -> FileDataProvider:
    return FileDataProvider(write_dir(tmp_path / "data", **kwargs))


def refused(tmp_path, match: str, **kwargs) -> None:
    p = provider(tmp_path, **kwargs)
    with pytest.raises(DataError, match=match):
        p.universe(AS_OF)


def bars_text(*rows: str) -> str:
    return HEADER + "\n".join(rows) + "\n"


# reading a valid directory -------------------------------------------------------------


def test_reads_a_valid_directory(tmp_path):
    p = provider(tmp_path)
    universe = p.universe(AS_OF)
    assert [i.symbol for i in universe] == ["AAA", "BBB"]
    aaa = universe[0]
    assert aaa.currency == "GBP"
    assert aaa.bars[-1].date <= AS_OF
    assert isinstance(aaa.bars[0].close, Decimal) and aaa.bars[0].close == Decimal("10.00")
    assert isinstance(aaa.bars[0].volume, int)
    assert [f.roe for f in aaa.fundamentals] == [Decimal("0.15")]
    assert p.name("AAA") == "Alpha Example"
    assert p.fundamentals("AAA", AS_OF)[0].values == {
        "roe": Decimal("0.15"),
        "debt_to_equity": Decimal("0.40"),
        "market_cap": Decimal("1000000000"),
    }
    assert p.fundamentals("BBB", AS_OF) == ()  # fundamentals are optional per symbol


def test_bad_directory_fails_on_first_use_not_on_construction(tmp_path):
    p = FileDataProvider(tmp_path / "missing")
    with pytest.raises(DataError, match="not a directory"):
        p.universe(AS_OF)


# the as_of cut -------------------------------------------------------------------------


def test_nothing_returned_is_dated_after_as_of(tmp_path):
    p = provider(tmp_path)
    cutoff = datetime(2026, 11, 28, tzinfo=UTC)
    for instrument in p.universe(AS_OF):
        assert all(b.date <= AS_OF for b in instrument.bars)
        assert all(f.published_on <= AS_OF for f in instrument.fundamentals)
    for symbol in ("AAA", "BBB"):
        assert all(b.date <= AS_OF for b in p.bars([symbol], AS_OF)[symbol])
        assert all(f.published_on <= AS_OF for f in p.fundamentals(symbol, AS_OF))
        items = p.evidence(symbol, AS_OF)
        assert [e.id for e in items] == [f"{symbol}-n1"]  # n2 is at midnight UTC after
        assert all(e.published_at < cutoff for e in items)


def test_later_rows_are_dropped_not_rejected_so_earlier_as_of_can_rerun(tmp_path):
    p = provider(tmp_path)
    full = p.bars(["AAA"], AS_OF)["AAA"]
    earlier = p.bars(["AAA"], date(2026, 11, 13))["AAA"]
    assert earlier == tuple(b for b in full if b.date <= date(2026, 11, 13))
    assert len(earlier) < len(full)
    # and the later as_of is unaffected by having asked for an earlier one
    assert p.bars(["AAA"], AS_OF)["AAA"] == full


def test_evidence_on_as_of_is_kept_by_utc_day(tmp_path):
    late = {
        "id": "AAA-late",
        "kind": "filing",
        "source": "Test",
        "published_at": "2026-11-27T23:59:59+00:00",
        "text": "Late on as_of.",
    }
    p = provider(tmp_path, evidence={"AAA": [late], "BBB": []})
    assert [e.id for e in p.evidence("AAA", AS_OF)] == ["AAA-late"]
    assert p.evidence("AAA", date(2026, 11, 26)) == ()


def test_as_of_must_be_a_date(tmp_path):
    p = provider(tmp_path)
    with pytest.raises(DataError, match="as_of must be a date"):
        p.universe(datetime(2026, 11, 27, tzinfo=UTC))


def test_unknown_symbol(tmp_path):
    with pytest.raises(DataError, match="ZZZ is not in"):
        provider(tmp_path).evidence("ZZZ", AS_OF)


# currency ------------------------------------------------------------------------------


@pytest.mark.parametrize("currency", ["GBX", "GBp", "gbx"])
def test_pence_is_rejected(tmp_path, currency):
    manifest = {"symbols": {"AAA": {"name": "Alpha", "currency": currency, "market": "LSE"}}}
    refused(tmp_path, "pence", manifest=manifest, fundamentals={})


def test_currency_must_be_a_code(tmp_path):
    manifest = {"symbols": {"AAA": {"name": "Alpha", "currency": "pounds", "market": "LSE"}}}
    refused(tmp_path, "3-letter currency code", manifest=manifest, fundamentals={})


# floats where a Decimal is required ----------------------------------------------------


def fund(**changes):
    base = {
        "published_on": "2026-03-12",
        "period_end": "2025-12-31",
        "roe": "0.15",
        "debt_to_equity": "0.40",
        "market_cap": "1000",
    }
    return base | changes


def test_json_float_is_rejected(tmp_path):
    raw = json.dumps({"AAA": [fund()]}).replace('"0.15"', "0.15")
    refused(tmp_path, "JSON number 0.15 must be written as a string", raw_fundamentals=raw)


def test_json_integer_is_rejected_where_a_decimal_is_required(tmp_path):
    refused(tmp_path, "must be a decimal written as a string", fundamentals={"AAA": [fund(roe=0)]})


@pytest.mark.parametrize("value", ["1e-1", "NaN", "Infinity", "0,15", " 0.15", ".15"])
def test_fundamental_must_be_plain_decimal_text(tmp_path, value):
    refused(tmp_path, "plain decimal text", fundamentals={"AAA": [fund(roe=value)]})


def test_negative_market_cap_is_rejected_but_negative_ratios_are_allowed(tmp_path):
    ok = provider(tmp_path, fundamentals={"AAA": [fund(roe="-0.05", debt_to_equity="-1.2")]})
    assert ok.fundamentals("AAA", AS_OF)[0].values["roe"] == Decimal("-0.05")
    refused(tmp_path / "x", "plain decimal text", fundamentals={"AAA": [fund(market_cap="-1")]})


def test_debt_assumed_zero_is_an_optional_true_or_false(tmp_path):
    ok = provider(
        tmp_path, fundamentals={"AAA": [fund(debt_to_equity="0", debt_assumed_zero=True)]}
    )
    assert ok.fundamentals("AAA", AS_OF)[0].debt_assumed_zero is True
    assert ok.universe(AS_OF)[0].fundamentals[0].debt_assumed_zero is True
    plain = provider(tmp_path / "p", fundamentals={"AAA": [fund()]})
    assert plain.fundamentals("AAA", AS_OF)[0].debt_assumed_zero is False
    for bad in ("yes", 1, None):
        row = fund(debt_to_equity="0", debt_assumed_zero=bad)
        refused(tmp_path / f"x{bad}", "debt_assumed_zero must be true or false",
                fundamentals={"AAA": [row]})  # fmt: skip


def test_debt_assumed_zero_needs_a_zero_debt_to_equity(tmp_path):
    refused(tmp_path, "debt_assumed_zero needs debt_to_equity 0",
            fundamentals={"AAA": [fund(debt_assumed_zero=True)]})  # fmt: skip


@pytest.mark.parametrize("price", ["1e1", "nan", "inf", "-10.00", "10.0.0", "ten"])
def test_csv_price_must_be_plain_decimal_text(tmp_path, price):
    rows = bar_rows(date(2026, 11, 2), 3)
    rows[1] = f"2026-11-03,{price},10.00,10.00,10.00,10.00,100"
    refused(tmp_path, "plain decimal text", bars={"AAA": bars_text(*rows), "BBB": bars_text(*rows)})


@pytest.mark.parametrize("volume", ["1.5", "1e3", "-1", ""])
def test_volume_must_be_a_whole_number(tmp_path, volume):
    rows = [f"2026-11-02,10.00,10.00,10.00,10.00,10.00,{volume}"]
    refused(tmp_path, "volume must be a whole number", bars={"AAA": bars_text(*rows)})


def test_zero_price_is_rejected(tmp_path):
    rows = ["2026-11-02,0.00,0.00,0.00,0.00,0.00,100"]
    refused(tmp_path, "prices must be positive", bars={"AAA": bars_text(*rows)})


def test_high_and_low_must_contain_open_and_close(tmp_path):
    rows = ["2026-11-02,10.00,10.50,9.90,10.60,10.60,100"]
    refused(tmp_path, "high and low must contain", bars={"AAA": bars_text(*rows)})


# dates ---------------------------------------------------------------------------------


def test_unsorted_bars_are_rejected(tmp_path):
    rows = bar_rows(date(2026, 11, 2), 3)
    rows[0], rows[1] = rows[1], rows[0]
    refused(tmp_path, "not in date order", bars={"AAA": bars_text(*rows)})


def test_duplicate_bar_dates_are_rejected(tmp_path):
    rows = bar_rows(date(2026, 11, 2), 3)
    rows.insert(1, rows[0])
    refused(tmp_path, "appears more than once", bars={"AAA": bars_text(*rows)})


def test_unsorted_fundamentals_are_rejected(tmp_path):
    later = fund(published_on="2026-09-10", period_end="2026-06-30")
    refused(tmp_path, "not in date order", fundamentals={"AAA": [later, fund()]})


def test_duplicate_fundamentals_dates_are_rejected(tmp_path):
    refused(tmp_path, "appears more than once", fundamentals={"AAA": [fund(), fund()]})


def test_period_end_after_published_on_is_rejected(tmp_path):
    bad = fund(published_on="2026-03-12", period_end="2026-03-31")
    refused(tmp_path, "period_end .* is after published_on", fundamentals={"AAA": [bad]})


def test_bad_date_is_rejected(tmp_path):
    rows = ["2026-02-30,10.00,10.00,10.00,10.00,10.00,100"]
    refused(tmp_path, "not a real date", bars={"AAA": bars_text(*rows)})


def test_naive_evidence_timestamp_is_rejected(tmp_path):
    item = {
        "id": "AAA-n1",
        "kind": "news",
        "source": "Test",
        "published_at": "2026-11-20T08:00:00",
        "text": "x",
    }
    refused(tmp_path, "must include a UTC offset", evidence={"AAA": [item], "BBB": []})


# structure -----------------------------------------------------------------------------


def test_bars_header_must_be_exact(tmp_path):
    text = "Date,Open,High,Low,Close,Volume\n2026-11-02,10.00,10.00,10.00,10.00,100\n"
    refused(tmp_path, "the header must be", bars={"AAA": text})


def test_missing_bars_file(tmp_path):
    root = write_dir(tmp_path / "data")
    (root / "bars" / "BBB.csv").unlink()
    with pytest.raises(DataError, match="BBB.csv: file not found"):
        FileDataProvider(root).universe(AS_OF)


def test_missing_evidence_file(tmp_path):
    root = write_dir(tmp_path / "data")
    (root / "evidence" / "AAA.json").unlink()
    with pytest.raises(DataError, match="AAA.json: file not found"):
        FileDataProvider(root).universe(AS_OF)


def test_file_for_a_symbol_not_in_the_manifest(tmp_path):
    root = write_dir(tmp_path / "data")
    (root / "bars" / "ZZZ.csv").write_text(bars_text("2026-11-02,1.00,1.00,1.00,1.00,1"))
    with pytest.raises(DataError, match="ZZZ.csv: not a symbol in the manifest"):
        FileDataProvider(root).universe(AS_OF)


def test_fundamentals_for_a_symbol_not_in_the_manifest(tmp_path):
    refused(tmp_path, "symbols not in the manifest: ZZZ", fundamentals={"ZZZ": [fund()]})


def test_unknown_key_is_rejected(tmp_path):
    refused(tmp_path, "unknown keys: eps", fundamentals={"AAA": [fund(eps="1.2")]})


def test_missing_key_is_rejected(tmp_path):
    item = fund()
    del item["market_cap"]
    refused(tmp_path, "missing market_cap", fundamentals={"AAA": [item]})


def test_duplicate_evidence_ids_are_rejected(tmp_path):
    item = {
        "id": "AAA-n1",
        "kind": "news",
        "source": "Test",
        "published_at": "2026-11-20T08:00:00+00:00",
        "text": "x",
    }
    refused(tmp_path, "appears more than once", evidence={"AAA": [item, item], "BBB": []})


def test_unknown_evidence_kind_is_rejected(tmp_path):
    item = {
        "id": "AAA-n1",
        "kind": "tweet",
        "source": "Test",
        "published_at": "2026-11-20T08:00:00+00:00",
        "text": "x",
    }
    refused(tmp_path, "kind must be news, filing or earnings", evidence={"AAA": [item], "BBB": []})


def test_invalid_symbol_in_manifest(tmp_path):
    manifest = {"symbols": {"bad symbol": {"name": "Bad", "currency": "GBP", "market": "LSE"}}}
    root = write_dir(tmp_path / "data", manifest=manifest, fundamentals={})
    with pytest.raises(DataError, match="not a valid symbol"):
        FileDataProvider(root).universe(AS_OF)


def test_empty_bars_file_is_rejected(tmp_path):
    refused(tmp_path, "no bars", bars={"AAA": HEADER})


# two price series: traded (split-adjusted) and dividend-adjusted -------------------------


def test_bars_carry_the_dividend_adjusted_close_beside_the_traded_close(tmp_path):
    text = HEADER + "2026-11-02,10.00,10.50,9.50,10.00,9.40,100\n"
    root = write_dir(tmp_path / "data", bars={"AAA": text, "BBB": text})
    (bar,) = FileDataProvider(root).bars(["AAA"], date(2026, 11, 30))["AAA"]
    assert bar.close == Decimal("10.00") and bar.adj_close == Decimal("9.40")


def test_a_bars_file_without_adj_close_is_refused(tmp_path):
    text = "date,open,high,low,close,volume\n2026-11-02,10.00,10.00,10.00,10.00,100\n"
    refused(
        tmp_path, "the header must be date,open,high,low,close,adj_close,volume", bars={"AAA": text}
    )


@pytest.mark.parametrize("adj", ["0", "-1.00", "1e2", ""])
def test_a_bad_adj_close_is_refused(tmp_path, adj):
    text = HEADER + f"2026-11-02,10.00,10.00,10.00,10.00,{adj},100\n"
    refused(tmp_path, "adj_close", bars={"AAA": text})
