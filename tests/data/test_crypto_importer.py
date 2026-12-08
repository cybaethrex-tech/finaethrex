"""The crypto price fetcher, offline.

The fixtures in tests/fixtures/crypto/ have the exact shape of Coinbase Exchange's public
market-data responses (recorded once from the real endpoints into a scratch folder), but
every value in them is invented: the repository is public, and Coinbase's Market Data
Terms forbid redistributing its data. They are test inputs only and never shown on a page.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data import crypto
from finaethrex.data.crypto import FetchError, read_coin, refresh
from finaethrex.data.crypto_coinbase import BASE_URL, CoinbaseSource
from finaethrex.data.crypto_importer import SOURCES, main

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "crypto"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def responses(pair: str) -> dict[str, object]:
    out = {}
    for part, path in (
        ("product", f"/products/{pair}"),
        ("ticker", f"/products/{pair}/ticker"),
        ("stats", f"/products/{pair}/stats"),
        ("candles", f"/products/{pair}/candles?granularity=86400"),
    ):
        out[BASE_URL + path] = json.loads((FIXTURES / f"{pair}_{part}.json").read_text())
    return out


def offline(table: dict[str, object] | None = None, fail: str | None = None):
    """A ``get`` for CoinbaseSource that answers from the fixtures, or fails."""
    table = table if table is not None else {**responses("BTC-GBP"), **responses("ETH-GBP")}

    def get(url: str):
        if fail is not None:
            raise FetchError(fail)
        if url not in table:
            raise FetchError(f"HTTP 404 from {url}")
        return table[url]

    return get


def at(when: datetime):
    return lambda: when


def source(clock=None, **kw) -> CoinbaseSource:
    return CoinbaseSource(get=offline(**kw), pause=0, clock=clock or at(NOW))


def test_the_core_names_no_exchange():
    """The exchange lives in its adapter; the core module stays neutral."""
    text = Path(crypto.__file__).read_text().lower()
    assert "coinbase" not in text and "kraken" not in text


def test_the_coinbase_source_reads_price_24h_figures_and_daily_candles():
    snap = source().fetch("BTC-GBP", NOW)
    assert snap.price == Decimal("1600.00")
    # Coinbase sends nanoseconds; Python keeps microseconds.
    assert snap.price_time == datetime(2026, 12, 8, 11, 59, 30, 123456, tzinfo=UTC)
    assert snap.open_24h == Decimal("1500.00")
    assert snap.high_24h == Decimal("1700.00")
    assert snap.low_24h == Decimal("1450.00")
    assert snap.volume_24h == Decimal("123.45678901")
    assert snap.change_24h_pct == (Decimal("1600.00") / Decimal("1500.00") - 1) * 100
    # Oldest first; the fetch day's candle is still forming, so it is left out.
    days = [c.day for c in snap.candles]
    assert days == sorted(days) and len(days) == 59
    assert days[-1] == date(2026, 12, 7)
    first = snap.candles[0]
    assert (first.day, first.open, first.high, first.low, first.close) == (
        date(2026, 10, 10),
        Decimal("1000.0"),
        Decimal("1015.0"),
        Decimal("990.0"),
        Decimal("1005.0"),
    )
    assert first.volume == Decimal("14.5")


def edited(pair: str, part: str, change) -> dict[str, object]:
    table = responses(pair)
    suffix = {"product": "", "ticker": "/ticker", "stats": "/stats"}.get(
        part, "/candles?granularity=86400"
    )
    url = f"{BASE_URL}/products/{pair}{suffix}"
    table[url] = change(table[url])
    return table


@pytest.mark.parametrize(
    "table, words",
    [
        (edited("BTC-GBP", "product", lambda p: {**p, "quote_currency": "USD"}), "quoted in USD"),
        (edited("BTC-GBP", "ticker", lambda t: {**t, "price": None}), "price"),
        (edited("BTC-GBP", "ticker", lambda t: {**t, "price": "-1"}), "price"),
        (edited("BTC-GBP", "stats", lambda s: {**s, "open": "abc"}), "open"),
        (edited("BTC-GBP", "candles", lambda c: [[1, 2, 3]] + c), "candle"),
        (edited("BTC-GBP", "candles", lambda c: [[c[1][0], 5, 1, 2, 3, 1]] + c), "candle"),
        (edited("BTC-GBP", "candles", lambda c: {"message": "x"}), "candles"),
    ],
)
def test_a_response_of_the_wrong_shape_is_a_fetch_error_with_the_reason(table, words):
    with pytest.raises(FetchError, match=words):
        CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", NOW)


def test_refresh_writes_the_coin_s_file_with_time_source_and_listing(tmp_path):
    coin = refresh(source(), tmp_path, "BTC-GBP", NOW)
    assert coin.last_error is None
    again = read_coin(tmp_path, "BTC-GBP")
    assert again == coin
    assert again.fetched_at == NOW and again.last_attempt_at == NOW
    assert again.source == "Coinbase Exchange public market data"
    assert again.listed_on == "Coinbase"
    assert again.snapshot.price == Decimal("1600.00")
    assert len(again.snapshot.candles) == 59


def test_a_failed_fetch_keeps_the_last_good_data_and_records_the_reason(tmp_path):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    later = NOW + timedelta(days=3)
    coin = refresh(source(fail="HTTP 503 from the exchange"), tmp_path, "BTC-GBP", later)
    again = read_coin(tmp_path, "BTC-GBP")
    assert again == coin
    assert again.fetched_at == NOW  # the good data's time, unchanged
    assert again.last_attempt_at == later
    assert again.last_error == "HTTP 503 from the exchange"
    assert again.snapshot.price == Decimal("1600.00")
    assert len(again.snapshot.candles) == 59
    # The next good fetch clears the error.
    refresh(source(), tmp_path, "BTC-GBP", later + timedelta(hours=1))
    assert read_coin(tmp_path, "BTC-GBP").last_error is None


def test_a_failed_first_fetch_writes_the_reason_and_no_figures(tmp_path):
    coin = refresh(source(fail="network error: timed out"), tmp_path, "BTC-GBP", NOW)
    again = read_coin(tmp_path, "BTC-GBP")
    assert again == coin
    assert again.snapshot is None and again.fetched_at is None
    assert again.last_error == "network error: timed out"


def test_an_unreadable_old_file_is_replaced_by_a_good_fetch(tmp_path):
    (tmp_path / "BTC-GBP.json").write_text("{not json")
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    assert read_coin(tmp_path, "BTC-GBP").snapshot.price == Decimal("1600.00")


def test_a_missing_file_reads_as_none(tmp_path):
    assert read_coin(tmp_path, "BTC-GBP") is None
    assert read_coin(tmp_path / "absent", "BTC-GBP") is None


def test_the_command_writes_every_configured_coin_and_says_which_failed(tmp_path, capsys):
    config = tmp_path / "crypto.toml"
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\n'
        'pairs = ["BTC-GBP", "ETH-GBP", "SOL-GBP"]\nview_only = ["SOL-GBP"]\n'
    )
    out = tmp_path / "market_data"
    # SOL-GBP has no fixture: the offline source answers 404 for it.
    code = main(
        ["--out", str(out), "--config", str(config)],
        sources={"coinbase": lambda: source()},
        now=lambda: NOW,
    )
    assert code == 1
    printed = capsys.readouterr().out
    assert "BTC-GBP: ok" in printed and "ETH-GBP: ok" in printed
    assert "SOL-GBP: fetch failed: HTTP 404" in printed
    folder = out / "crypto"
    assert read_coin(folder, "ETH-GBP").snapshot.price == Decimal("160.00")
    assert read_coin(folder, "SOL-GBP").last_error.startswith("HTTP 404")


def test_coinbase_is_the_registered_source():
    assert set(SOURCES) == {"coinbase"}


# Review fixes: one unexpected error never stops the run or loses the reason. ---------


class Broken:
    name = "Coinbase Exchange public market data"
    listed_on = "Coinbase"

    def __init__(self, exc: Exception):
        self.exc = exc

    def fetch(self, pair, now):
        raise self.exc


@pytest.mark.parametrize(
    "exc, words",
    [
        (ValueError("bad time"), "ValueError: bad time"),
        (KeyError("price"), "KeyError"),
        (RuntimeError(""), "RuntimeError"),
    ],
)
def test_any_error_from_a_source_is_recorded_and_keeps_the_last_good_data(tmp_path, exc, words):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    coin = refresh(Broken(exc), tmp_path, "BTC-GBP", NOW + timedelta(hours=1))
    again = read_coin(tmp_path, "BTC-GBP")
    assert again == coin
    assert words in again.last_error
    assert again.snapshot.price == Decimal("1600.00") and again.fetched_at == NOW


def test_an_incomplete_read_is_a_fetch_error(monkeypatch):
    import http.client
    import urllib.request

    from finaethrex.data.crypto_coinbase import http_get

    def cut_short(*a, **kw):
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr(urllib.request, "urlopen", cut_short)
    with pytest.raises(FetchError, match="IncompleteRead"):
        http_get(BASE_URL + "/products/BTC-GBP")


def test_the_command_goes_on_after_a_pair_that_cannot_be_written(tmp_path, capsys):
    config = tmp_path / "crypto.toml"
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP"]\n'
    )
    out = tmp_path / "market_data"
    (out / "crypto" / "BTC-GBP.json").mkdir(parents=True)  # a directory where the file goes
    code = main(
        ["--out", str(out), "--config", str(config)],
        sources={"coinbase": lambda: source()},
        now=lambda: NOW,
    )
    assert code == 1
    printed = capsys.readouterr().out
    assert "BTC-GBP: fetched, but could not write its file:" in printed
    assert "ETH-GBP: ok" in printed
    assert read_coin(out / "crypto", "ETH-GBP").last_error is None


def test_a_failed_write_leaves_the_old_file_and_no_temporary_file(tmp_path, monkeypatch):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    before = (tmp_path / "BTC-GBP.json").read_bytes()

    def refuse(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(crypto.os, "replace", refuse)
    with pytest.raises(crypto.CoinWriteError) as caught:
        refresh(source(), tmp_path, "BTC-GBP", NOW + timedelta(hours=1))
    assert caught.value.fetch_reason is None and "disk full" in str(caught.value)
    assert (tmp_path / "BTC-GBP.json").read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["BTC-GBP.json"]


def test_a_thin_pair_keeps_its_finished_days():
    """The last trade was days ago, but the days since are over: their candles stay."""
    table = edited("BTC-GBP", "ticker", lambda t: {**t, "time": "2026-12-05T10:00:00Z"})
    snap = CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", NOW)
    assert snap.candles[-1].day == date(2026, 12, 7)


def test_a_last_trade_ahead_of_our_clock_counts_as_the_time():
    """Our clock is a minute slow: the exchange has already finished 8 December."""
    late = datetime(2026, 12, 8, 23, 59, tzinfo=UTC)
    table = edited("BTC-GBP", "ticker", lambda t: {**t, "time": "2026-12-09T00:00:30Z"})
    snap = CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", late)
    assert snap.candles[-1].day == date(2026, 12, 8)
    # Without the skew, 8 December is still forming at 23:59 and is left out.
    assert source().fetch("BTC-GBP", late).candles[-1].day == date(2026, 12, 7)


def test_a_day_sent_twice_is_a_fetch_error():
    table = edited("BTC-GBP", "candles", lambda c: [c[1], *c])
    with pytest.raises(FetchError, match="twice"):
        CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", NOW)


@pytest.mark.parametrize("key", ["price", "open_24h", "high_24h", "low_24h"])
def test_a_file_with_a_price_of_zero_is_refused(tmp_path, key):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    body["snapshot"][key] = "0"
    path.write_text(json.dumps(body))
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_a_file_with_a_candle_price_of_zero_is_refused(tmp_path):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    body["snapshot"]["candles"][0][4] = "0"
    path.write_text(json.dumps(body))
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_the_24h_change_is_none_without_a_positive_open():
    snap = source().fetch("BTC-GBP", NOW)
    from dataclasses import replace

    assert replace(snap, open_24h=Decimal(0)).change_24h_pct is None


# Round 2 ---------------------------------------------------------------------------------


def test_a_failed_fetch_whose_file_cannot_be_written_reports_both(tmp_path, capsys, monkeypatch):
    config = tmp_path / "crypto.toml"
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP"]\n'
    )
    out = tmp_path / "market_data"
    real = crypto.os.replace

    def refuse_btc(src, dst):
        if str(dst).endswith("BTC-GBP.json"):
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(crypto.os, "replace", refuse_btc)
    code = main(
        ["--out", str(out), "--config", str(config)],
        sources={"coinbase": lambda: source(fail="HTTP 503 from the exchange")},
        now=lambda: NOW,
    )
    assert code == 1
    printed = capsys.readouterr().out
    assert "BTC-GBP: fetch failed: HTTP 503 from the exchange; and could not write its file:" in (
        printed
    )
    assert "ETH-GBP: fetch failed: HTTP 503 from the exchange" in printed


def test_an_unexpected_error_is_reported_neutrally_and_the_run_goes_on(
    tmp_path, capsys, monkeypatch
):
    from finaethrex.data import crypto_importer

    config = tmp_path / "crypto.toml"
    config.write_text(
        'source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP", "ETH-GBP"]\n'
    )
    real = crypto_importer.refresh

    def flaky(src, folder, pair, now):
        if pair == "BTC-GBP":
            raise ValueError("boom")
        return real(src, folder, pair, now)

    monkeypatch.setattr(crypto_importer, "refresh", flaky)
    code = main(
        ["--out", str(tmp_path / "md"), "--config", str(config)],
        sources={"coinbase": lambda: source()},
        now=lambda: NOW,
    )
    assert code == 1
    printed = capsys.readouterr().out
    assert "BTC-GBP: failed: ValueError: boom" in printed and "ETH-GBP: ok" in printed


def test_deeply_nested_json_is_an_unreadable_file(tmp_path):
    (tmp_path / "BTC-GBP.json").write_text("[" * 100000 + "]" * 100000)
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_a_failed_fetch_never_overwrites_a_file_it_cannot_read(tmp_path, monkeypatch):
    """The old file may still hold good figures that this code cannot read (a newer
    format, a bug): a failed fetch leaves it as it is and says why."""
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    before = (tmp_path / "BTC-GBP.json").read_bytes()

    def explode(folder, pair):
        raise MemoryError()

    monkeypatch.setattr(crypto, "read_coin", explode)
    with pytest.raises(crypto.CoinKeptError) as caught:
        refresh(source(fail="HTTP 503 from the exchange"), tmp_path, "BTC-GBP", NOW)
    assert caught.value.fetch_reason == "HTTP 503 from the exchange"
    assert "MemoryError" in caught.value.read_reason
    assert (tmp_path / "BTC-GBP.json").read_bytes() == before


def test_the_command_reports_a_file_left_untouched_with_both_reasons(tmp_path, capsys):
    config = tmp_path / "crypto.toml"
    config.write_text('source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP"]\n')
    out = tmp_path / "market_data"
    (out / "crypto").mkdir(parents=True)
    (out / "crypto" / "BTC-GBP.json").write_text("{broken")
    code = main(
        ["--out", str(out), "--config", str(config)],
        sources={"coinbase": lambda: source(fail="HTTP 503 from the exchange")},
        now=lambda: NOW,
    )
    assert code == 1
    printed = capsys.readouterr().out
    assert "BTC-GBP: fetch failed: HTTP 503 from the exchange; its file was left as it is" in (
        printed
    )
    assert "could not be read" in printed
    assert (out / "crypto" / "BTC-GBP.json").read_text() == "{broken"


def test_the_file_is_readable_by_others_like_any_data_file(tmp_path):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    assert (tmp_path / "BTC-GBP.json").stat().st_mode & 0o777 == 0o644


def test_leftover_temporary_files_over_an_hour_old_are_swept(tmp_path):
    import os
    import time

    old = tmp_path / ".BTC-GBP.abc123.tmp"
    old.write_text("half")
    two_hours_ago = time.time() - 7200
    os.utime(old, (two_hours_ago, two_hours_ago))
    (tmp_path / ".BTC-GBP.fresh1.tmp").write_text("another run, still writing")
    (tmp_path / ".ETH-GBP.abc123.tmp").write_text("not ours")
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        ".BTC-GBP.fresh1.tmp",
        ".ETH-GBP.abc123.tmp",
        "BTC-GBP.json",
    ]


@pytest.mark.parametrize(
    "key, value",
    [
        ("fetched_at", "9999-12-31T23:59:59-05:00"),
        ("last_attempt_at", "0001-01-01T00:00:00+05:00"),
        ("price_time", "9999-12-31T23:59:59-05:00"),
    ],
)
def test_a_time_that_cannot_be_put_in_utc_is_an_unreadable_file(tmp_path, key, value):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    (body["snapshot"] if key == "price_time" else body)[key] = value
    path.write_text(json.dumps(body))
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_a_file_with_a_day_twice_is_refused(tmp_path):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    body["snapshot"]["candles"].append(body["snapshot"]["candles"][0])
    path.write_text(json.dumps(body))
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


# Round 4 ---------------------------------------------------------------------------------


def test_a_last_trade_far_ahead_of_our_clock_is_not_believed():
    """Only a few minutes of skew count; a trade dated days ahead is a bad time."""
    table = edited("BTC-GBP", "ticker", lambda t: {**t, "time": "2026-12-10T12:00:00Z"})
    snap = CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", NOW)
    assert snap.candles[-1].day == date(2026, 12, 7)


def test_the_cutoff_is_taken_after_the_candles_arrive():
    """The fetch began before midnight; the candles came after: 8 December is over."""
    began = datetime(2026, 12, 8, 23, 59, 59, tzinfo=UTC)
    after = datetime(2026, 12, 9, 0, 0, 5, tzinfo=UTC)
    snap = source(clock=at(after)).fetch("BTC-GBP", began)
    assert snap.candles[-1].day == date(2026, 12, 8)


@pytest.mark.parametrize(
    "change, words",
    [
        (lambda p: {**p, "status": "delisted"}, "delisted"),
        (lambda p: {**p, "trading_disabled": True}, "trading disabled"),
    ],
)
def test_a_product_that_is_not_online_is_a_fetch_error(change, words):
    table = edited("BTC-GBP", "product", change)
    with pytest.raises(FetchError, match=words):
        CoinbaseSource(get=offline(table), pause=0, clock=at(NOW)).fetch("BTC-GBP", NOW)


@pytest.mark.parametrize("key", ["source", "listed_on"])
def test_a_file_whose_source_is_not_text_is_refused(tmp_path, key):
    refresh(source(), tmp_path, "BTC-GBP", NOW)
    path = tmp_path / "BTC-GBP.json"
    body = json.loads(path.read_text())
    body[key] = {"name": "x"}
    path.write_text(json.dumps(body))
    with pytest.raises(crypto.CryptoFileError):
        read_coin(tmp_path, "BTC-GBP")


def test_an_adapter_that_cannot_start_is_reported(tmp_path, capsys):
    config = tmp_path / "crypto.toml"
    config.write_text('source = "coinbase"\nstale_after_hours = 36\npairs = ["BTC-GBP"]\n')

    def broken():
        raise RuntimeError("no network stack")

    code = main(
        ["--out", str(tmp_path / "md"), "--config", str(config)],
        sources={"coinbase": broken},
        now=lambda: NOW,
    )
    assert code == 1
    assert "RuntimeError: no network stack" in capsys.readouterr().err
