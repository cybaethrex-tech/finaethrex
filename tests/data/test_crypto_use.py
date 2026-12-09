"""What each crypto price source's data may be used for (owner, 9 Dec 2026).

No Coinbase market data goes to the screen, the analyst or the server: its Market Data
Terms bar use related to the operation of AI, and display outside our organisation. So a
source says what its licence allows, every price file records it, and the one gate the
screen and the analyst read through (``analysis_coins``) refuses anything view only.
All offline, on the saved fixtures (invented values in Coinbase's response shapes).
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from finaethrex.data.crypto import (
    CryptoFileError,
    DataUse,
    NotForAnalysis,
    analysis_coins,
    load_crypto_config,
    read_coin,
    refresh,
)
from finaethrex.data.crypto_coinbase import CoinbaseSource
from finaethrex.data.crypto_importer import SOURCES, main
from tests.data.test_crypto_importer import NOW, offline


class LicensedFixtureSource:
    """A stand-in for a provider whose licence allows analysis: Coinbase's parser on the
    saved fixtures, under another name and marking."""

    name = "Example licensed crypto data"
    listed_on = "Example exchange"
    use = DataUse.ANALYSIS
    use_note = "licensed for analysis in our own tool (test stand-in)"

    def __init__(self) -> None:
        self._inner = CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW)

    def fetch(self, pair, now):
        return self._inner.fetch(pair, now)


SOURCES_WITH_LICENSED = {**SOURCES, "licensed": LicensedFixtureSource}


def config3(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "crypto3.toml"
    path.write_text(
        f'source = "{source}"\npairs = ["BTC-GBP", "ETH-GBP"]\nstale_after_hours = 36\n'
    )
    return path


def config(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "crypto.toml"
    path.write_text(
        f'source = "{source}"\npairs = ["BTC-GBP", "ETH-GBP"]\nview_only = ["ETH-GBP"]\n'
        "stale_after_hours = 36\n"
    )
    return path


def test_coinbase_is_marked_view_only_not_for_analysis():
    assert CoinbaseSource.use is DataUse.VIEW_ONLY
    assert "view only, not for analysis" in CoinbaseSource.use_note
    assert "Market Data Terms" in CoinbaseSource.use_note


def test_every_price_file_records_its_source_s_marking(tmp_path):
    coinbase = CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW)
    refresh(coinbase, tmp_path, "BTC-GBP", NOW)
    refresh(LicensedFixtureSource(), tmp_path, "ETH-GBP", NOW)
    assert json.loads((tmp_path / "BTC-GBP.json").read_text())["use"] == "view_only"
    assert read_coin(tmp_path, "BTC-GBP").use is DataUse.VIEW_ONLY
    assert read_coin(tmp_path, "ETH-GBP").use is DataUse.ANALYSIS


def test_a_file_from_before_the_marking_counts_as_view_only(tmp_path):
    refresh(CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    del body["use"]
    path.write_text(json.dumps(body))
    assert read_coin(tmp_path, "BTC-GBP").use is DataUse.VIEW_ONLY


def test_a_file_with_an_unknown_marking_is_refused(tmp_path):
    refresh(CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    path.write_text(path.read_text().replace('"view_only"', '"anything"'))
    with pytest.raises(CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_a_failed_fetch_keeps_the_marking_of_the_figures_it_keeps(tmp_path):
    refresh(CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW), tmp_path, "BTC-GBP", NOW)

    class Failing(LicensedFixtureSource):
        def fetch(self, pair, now):
            raise RuntimeError("down")

    coin = refresh(Failing(), tmp_path, "BTC-GBP", NOW)
    assert coin.last_error and coin.snapshot is not None
    assert coin.use is DataUse.VIEW_ONLY  # the kept figures are still Coinbase's


def gate(folder, cfg, sources, now=NOW):
    return analysis_coins(folder, cfg, sources, now)


def test_the_analysis_gate_refuses_a_view_only_source(tmp_path):
    folder = tmp_path / "crypto"
    refresh(CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW), folder, "BTC-GBP", NOW)
    cfg = load_crypto_config(config(tmp_path, "coinbase"), SOURCES)
    with pytest.raises(NotForAnalysis, match="view only, not for analysis"):
        gate(folder, cfg, SOURCES)


def test_a_file_a_view_only_source_left_is_left_out_not_laundered(tmp_path):
    """Switching to a licensed source does not let old Coinbase files through, and one
    left behind (say the new source does not list that pair) blocks only its own pair."""
    folder = tmp_path / "crypto"
    refresh(CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW), folder, "BTC-GBP", NOW)
    cfg = load_crypto_config(config3(tmp_path, "licensed"), SOURCES_WITH_LICENSED)
    refresh(LicensedFixtureSource(), folder, "ETH-GBP", NOW)
    got = gate(folder, cfg, SOURCES_WITH_LICENSED)
    assert sorted(got.coins) == ["ETH-GBP"]
    assert "view only, not for analysis" in got.left_out["BTC-GBP"]


def test_the_analysis_gate_gives_a_licensed_source_s_screen_pairs(tmp_path):
    folder = tmp_path / "crypto"
    for pair in ("BTC-GBP", "ETH-GBP"):
        refresh(LicensedFixtureSource(), folder, pair, NOW)
    cfg = load_crypto_config(config(tmp_path, "licensed"), SOURCES_WITH_LICENSED)
    got = gate(folder, cfg, SOURCES_WITH_LICENSED)
    assert sorted(got.coins) == ["BTC-GBP"]  # ETH-GBP is view only in the config
    assert got.coins["BTC-GBP"].snapshot.candles
    assert got.left_out == {}


def test_the_gate_reads_the_marking_from_the_built_source_not_the_factory(tmp_path):
    """The registry holds factories, as the fetcher uses them: a lambda has no marking of
    its own, the source it builds does."""
    folder = tmp_path / "crypto"
    refresh(LicensedFixtureSource(), folder, "BTC-GBP", NOW)
    sources = {**SOURCES, "licensed": lambda: LicensedFixtureSource()}
    cfg = load_crypto_config(config(tmp_path, "licensed"), sources)
    assert sorted(gate(folder, cfg, sources).coins) == ["BTC-GBP"]


def test_stale_or_failed_figures_are_left_out_with_the_reason(tmp_path):
    folder = tmp_path / "crypto"
    refresh(LicensedFixtureSource(), folder, "BTC-GBP", NOW)
    cfg = load_crypto_config(config(tmp_path, "licensed"), SOURCES_WITH_LICENSED)
    later = gate(folder, cfg, SOURCES_WITH_LICENSED, NOW + timedelta(hours=40))
    assert later.coins == {} and "older than 36 hours" in later.left_out["BTC-GBP"]

    class Failing(LicensedFixtureSource):
        def fetch(self, pair, now):
            raise RuntimeError("down")

    refresh(Failing(), folder, "BTC-GBP", NOW + timedelta(minutes=1))
    failed = gate(folder, cfg, SOURCES_WITH_LICENSED, NOW + timedelta(minutes=2))
    assert failed.coins == {} and "the last fetch failed" in failed.left_out["BTC-GBP"]


def test_a_pair_with_no_file_is_left_out_with_the_reason(tmp_path):
    cfg = load_crypto_config(config(tmp_path, "licensed"), SOURCES_WITH_LICENSED)
    got = gate(tmp_path / "crypto", cfg, SOURCES_WITH_LICENSED)
    assert got.coins == {} and "no figures yet" in got.left_out["BTC-GBP"]


def test_a_source_that_does_not_say_is_view_only(tmp_path):
    class Silent:
        name = "Unmarked"
        listed_on = "Somewhere"

    sources = {**SOURCES, "silent": Silent}
    cfg = load_crypto_config(config(tmp_path, "silent"), sources)
    with pytest.raises(NotForAnalysis):
        gate(tmp_path / "crypto", cfg, sources)


def test_a_source_that_cannot_start_is_view_only(tmp_path):
    def broken():
        raise RuntimeError("no key")

    sources = {**SOURCES, "broken": broken}
    cfg = load_crypto_config(config(tmp_path, "broken"), sources)
    with pytest.raises(NotForAnalysis, match="could not start"):
        gate(tmp_path / "crypto", cfg, sources)


def test_the_fetcher_says_how_the_source_may_be_used(tmp_path, capsys):
    cfg = config(tmp_path, "coinbase")
    sources = {"coinbase": lambda: CoinbaseSource(get=offline(), pause=0, clock=lambda: NOW)}
    main(["--out", str(tmp_path), "--config", str(cfg)], sources=sources, now=lambda: NOW)
    assert "marked view_only (view only, not for analysis" in capsys.readouterr().out


def test_the_fetcher_prints_the_marking_the_gate_uses(tmp_path, capsys):
    class NoNote(LicensedFixtureSource):
        use_note = None

    cfg = config(tmp_path, "licensed")
    main(
        ["--out", str(tmp_path), "--config", str(cfg)],
        sources={"licensed": NoNote},
        now=lambda: NOW,
    )
    assert "marked analysis" in capsys.readouterr().out


def test_figures_another_source_wrote_are_left_out(tmp_path):
    """A file marked for analysis by source A is not used once the config names source B:
    A's licence may have lapsed, and only the configured source's marking is current."""

    class OtherLicensed(LicensedFixtureSource):
        name = "Another licensed provider"

    folder = tmp_path / "crypto"
    refresh(OtherLicensed(), folder, "BTC-GBP", NOW)
    cfg = load_crypto_config(config(tmp_path, "licensed"), SOURCES_WITH_LICENSED)
    got = gate(folder, cfg, SOURCES_WITH_LICENSED)
    assert got.coins == {}
    assert "Another licensed provider" in got.left_out["BTC-GBP"]
    assert "not the configured source" in got.left_out["BTC-GBP"]
