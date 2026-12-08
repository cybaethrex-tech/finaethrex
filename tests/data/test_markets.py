"""The market of each symbol: required in the manifest, checked against the symbol and
currency, carried on the Instrument, and each market cut at its own date."""

import json
from datetime import date

import pytest

from finaethrex.data import DataError, FileDataProvider
from tests.data.helpers import HEADER, bar_rows, write_dir

AS_OF = date(2026, 11, 27)
US_DATE = date(2026, 11, 25)  # before Thanksgiving


def mixed(tmp_path, **changes):
    manifest = {
        "symbols": {
            "AAA": {"name": "Alpha Example", "currency": "GBP", "market": "LSE"},
            "BOE.US": {"name": "Boeing Example", "currency": "USD", "market": "US"},
        }
    }
    manifest["symbols"]["BOE.US"].update(changes)
    return write_dir(tmp_path, manifest=manifest, fundamentals={})


def test_each_instrument_carries_its_market(tmp_path):
    universe = FileDataProvider(mixed(tmp_path)).universe(AS_OF)
    assert {i.symbol: i.market for i in universe} == {"AAA": "LSE", "BOE.US": "US"}


def test_the_market_is_required(tmp_path):
    root = mixed(tmp_path)
    data = json.loads((root / "manifest.json").read_text())
    del data["symbols"]["AAA"]["market"]
    (root / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(DataError, match="AAA is missing market"):
        FileDataProvider(root).universe(AS_OF)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"market": "LSE"}, "BOE.US ends in .US, so its market must be US, not LSE"),
        ({"currency": "GBP"}, "US shares are priced in USD, not GBP"),
        ({"market": "NYSE"}, "market 'NYSE' must be one of LSE, US"),
    ],
)
def test_a_listing_that_does_not_add_up_is_refused(tmp_path, change, message):
    with pytest.raises(DataError, match=message.replace(".", r"\.")):
        FileDataProvider(mixed(tmp_path, **change)).universe(AS_OF)


def test_a_us_symbol_without_the_suffix_is_refused(tmp_path):
    manifest = {"symbols": {"BOE": {"name": "Boeing Example", "currency": "USD", "market": "US"}}}
    root = write_dir(tmp_path, manifest=manifest, fundamentals={})
    with pytest.raises(DataError, match=r"BOE is a US symbol, so it must end in \.US"):
        FileDataProvider(root).universe(AS_OF)


def test_each_market_is_cut_at_its_own_date(tmp_path):
    root = mixed(tmp_path)
    rows = HEADER + "\n".join(bar_rows(date(2026, 11, 2), 20)) + "\n"  # to 27 Nov
    (root / "bars" / "BOE.US.csv").write_text(rows)
    universe = FileDataProvider(root).universe(AS_OF, market_dates={"US": US_DATE})
    last = {i.symbol: i.bars[-1].date for i in universe}
    assert last == {"AAA": AS_OF, "BOE.US": US_DATE}


def test_a_market_date_after_the_run_date_is_refused(tmp_path):
    with pytest.raises(DataError, match="after the run's as_of"):
        FileDataProvider(mixed(tmp_path)).universe(AS_OF, market_dates={"US": date(2026, 11, 30)})


def test_the_provider_answers_each_symbols_market_from_the_manifest(tmp_path):
    provider = FileDataProvider(mixed(tmp_path))
    assert (provider.market("AAA"), provider.market("BOE.US")) == ("LSE", "US")


def test_the_market_of_an_unknown_symbol_is_an_error(tmp_path):
    provider = FileDataProvider(mixed(tmp_path))
    with pytest.raises(DataError, match="ZZZ is not in"):
        provider.market("ZZZ")
