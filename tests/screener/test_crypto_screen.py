"""The crypto screen (C2; owner, 9 Dec 2026): an eligibility check plus scores for the
allowed GBP pairs, read only through ``analysis_coins``.

* A liquidity floor: the average daily traded value in GBP over the last 30 complete
  days, at least ``min_avg_daily_volume_gbp`` (a named setting in config/crypto.toml,
  default 10,000,000).
* Scores, as in the crypto design (section 2.4): momentum from 180 days ago to 7 days
  ago, close against its 50- and 200-day averages, and the 30-day realised volatility
  annualised with 365 days (crypto trades every day).
* It refuses to run on a view-only source (Coinbase), so it is built and tested on
  fixtures only: a stand-in licensed source with hand-made candles.
"""

import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from finaethrex.data.crypto import (
    Candle,
    CryptoConfigError,
    DataUse,
    NotForAnalysis,
    Snapshot,
    load_crypto_config,
    refresh,
)
from finaethrex.data.crypto_importer import SOURCES
from finaethrex.screener.crypto import (
    DEFAULT_MIN_AVG_DAILY_VOLUME_GBP,
    HISTORY_DAYS,
    main,
    screen_crypto,
)

NOW = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
LAST_DAY = date(2026, 12, 8)  # the last complete UTC day at NOW


def candles(closes, volume=Decimal(1000), last=LAST_DAY):
    """Daily candles ending on ``last``, oldest first; volume in the coin."""
    n = len(closes)
    out = []
    for i, close in enumerate(closes):
        c = Decimal(close)
        day = last - timedelta(days=n - 1 - i)
        vol = volume[i] if isinstance(volume, list) else volume
        out.append(Candle(day, c, c, c, c, Decimal(vol)))
    return tuple(out)


class Licensed:
    """A source whose licence allows analysis, serving the candles it is given."""

    name = "Example licensed crypto data"
    listed_on = "Example exchange"
    use = DataUse.ANALYSIS
    use_note = "licensed for analysis in our own tool (test stand-in)"
    series: dict = {}

    def fetch(self, pair, now):
        bars = self.series[pair]
        last = bars[-1].close
        return Snapshot(
            price=last,
            price_time=now - timedelta(minutes=1),
            open_24h=last,
            high_24h=last,
            low_24h=last,
            volume_24h=bars[-1].volume,
            candles=bars,
        )


SOURCES_WITH_LICENSED = {**SOURCES, "licensed": Licensed}


def setup(tmp_path, series, *, source="licensed", extra=""):
    Licensed.series = series
    config = tmp_path / "crypto.toml"
    pairs = ", ".join(f'"{p}"' for p in series)
    config.write_text(f'source = "{source}"\npairs = [{pairs}]\nstale_after_hours = 36\n{extra}')
    folder = tmp_path / "crypto"
    if source == "licensed":
        for pair in series:
            refresh(Licensed(), folder, pair, NOW)
    return load_crypto_config(config, SOURCES_WITH_LICENSED), folder


def rising(n=200, start=100):
    return [start + i for i in range(n)]  # 100, 101, ... 299


# the scores ---------------------------------------------------------------------------


def test_the_scores_match_hand_worked_numbers(tmp_path):
    # Closes 100..299 over 200 days; 1,000,000 coins a day keeps it above the floor.
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising(), Decimal(1_000_000))})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert btc.eligible and btc.reason is None
    assert btc.last_day == LAST_DAY
    # Momentum: the close 7 days before the last (292) over the close 180 days before it (119).
    assert btc.momentum == pytest.approx(292 / 119 - 1)
    # Trend: the last close (299) against the 50-day average (274.5) and 200-day (199.5).
    assert btc.trend_50 == pytest.approx(299 / 274.5 - 1)
    assert btc.trend_200 == pytest.approx(299 / 199.5 - 1)
    # Volatility: sample stdev of the last 30 daily log returns, times sqrt(365).
    tail = rising()[-31:]
    returns = [math.log(tail[i] / tail[i - 1]) for i in range(1, 31)]
    mean = sum(returns) / 30
    stdev = math.sqrt(sum((r - mean) ** 2 for r in returns) / 29)
    assert btc.volatility_30d == pytest.approx(stdev * math.sqrt(365))
    # Average daily traded value: mean of close * volume over the last 30 days.
    expected = sum(Decimal(c) * 1_000_000 for c in rising()[-30:]) / 30
    assert btc.avg_daily_volume_gbp == expected


def test_volatility_uses_a_365_day_year_not_252(tmp_path):
    closes = [100 * (1.01 if i % 2 else 0.99) ** (i % 2) for i in range(200)]
    closes = [f"{c:.4f}" for c in closes]
    config, folder = setup(tmp_path, {"BTC-GBP": candles(closes, Decimal(1_000_000))})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    tail = [float(c) for c in closes[-31:]]
    returns = [math.log(tail[i] / tail[i - 1]) for i in range(1, 31)]
    mean = sum(returns) / 30
    stdev = math.sqrt(sum((r - mean) ** 2 for r in returns) / 29)
    assert btc.volatility_30d == pytest.approx(stdev * math.sqrt(365))
    assert btc.volatility_30d != pytest.approx(stdev * math.sqrt(252))


# the liquidity floor --------------------------------------------------------------------


def test_the_floor_defaults_to_ten_million_pounds(tmp_path):
    config, _ = setup(tmp_path, {"BTC-GBP": candles(rising())})
    assert config.min_avg_daily_volume_gbp == Decimal(10_000_000)
    assert Decimal(10_000_000) == DEFAULT_MIN_AVG_DAILY_VOLUME_GBP


def test_a_pair_below_the_floor_is_excluded_with_its_reason(tmp_path):
    # 299 at most * 1000 coins a day: far below 10,000,000.
    config, folder = setup(tmp_path, {"ETH-GBP": candles(rising())})
    (eth,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert not eth.eligible
    assert "below the floor" in eth.reason and "10,000,000" in eth.reason
    assert "30 days" in eth.reason
    assert eth.momentum is not None  # scores are still given, for the record


def test_the_floor_is_the_average_not_the_median(tmp_path):
    """One very busy day lifts the average over the floor though most days are quiet."""
    volume = [Decimal(1)] * 199 + [Decimal(31_000_000)]
    closes = [10] * 200
    config, folder = setup(tmp_path, {"BTC-GBP": candles(closes, volume)})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert btc.avg_daily_volume_gbp == (Decimal(310_000_000) + 29 * 10) / 30
    assert btc.eligible


def test_the_floor_is_exactly_inclusive(tmp_path):
    closes = [10] * 200
    config, folder = setup(tmp_path, {"BTC-GBP": candles(closes, Decimal(1_000_000))})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert btc.avg_daily_volume_gbp == Decimal(10_000_000) and btc.eligible


def test_the_floor_is_a_named_setting(tmp_path):
    extra = "\n[screen]\nmin_avg_daily_volume_gbp = 1000\n"
    config, folder = setup(tmp_path, {"ETH-GBP": candles(rising())}, extra=extra)
    assert config.min_avg_daily_volume_gbp == Decimal(1000)
    (eth,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert eth.eligible


@pytest.mark.parametrize(
    "value", ["0", "-5", '"ten million"', "true", "1e400", "nan", "inf", "1.5"]
)
def test_a_bad_floor_is_refused(tmp_path, value):
    path = tmp_path / "crypto.toml"
    path.write_text(
        'source = "coinbase"\npairs = ["BTC-GBP"]\nstale_after_hours = 36\n'
        f"[screen]\nmin_avg_daily_volume_gbp = {value}\n"
    )
    with pytest.raises(CryptoConfigError, match="min_avg_daily_volume_gbp"):
        load_crypto_config(path, SOURCES)


def test_an_unknown_screen_setting_is_refused(tmp_path):
    path = tmp_path / "crypto.toml"
    path.write_text(
        'source = "coinbase"\npairs = ["BTC-GBP"]\nstale_after_hours = 36\n'
        "[screen]\nmin_avg_daily_volume = 5\n"
    )
    with pytest.raises(CryptoConfigError, match="unknown"):
        load_crypto_config(path, SOURCES)


def test_the_shipped_config_sets_the_floor_by_name():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "config" / "crypto.toml").read_text()
    assert "min_avg_daily_volume_gbp = 10_000_000" in text


# history ---------------------------------------------------------------------------------


def test_too_little_history_is_excluded_with_its_reason(tmp_path):
    short = candles(rising(HISTORY_DAYS - 1), Decimal(1_000_000))
    config, folder = setup(tmp_path, {"BTC-GBP": short})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert not btc.eligible and f"{HISTORY_DAYS} days" in btc.reason
    assert btc.momentum is None and btc.avg_daily_volume_gbp is None


def test_a_missing_day_inside_the_history_is_excluded(tmp_path):
    bars = list(candles(rising(201), Decimal(1_000_000)))
    del bars[150]  # a day the source left out
    config, folder = setup(tmp_path, {"BTC-GBP": tuple(bars)})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert not btc.eligible and "missing" in btc.reason


def test_history_that_ends_before_yesterday_is_excluded(tmp_path):
    old = candles(rising(), Decimal(1_000_000), last=LAST_DAY - timedelta(days=2))
    config, folder = setup(tmp_path, {"BTC-GBP": old})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert not btc.eligible and str(LAST_DAY) in btc.reason


def test_a_candle_for_today_or_later_is_never_used(tmp_path):
    """No look-ahead: a bar for the day still forming (or a future day) is dropped."""
    bars = candles(rising(201), Decimal(1_000_000), last=NOW.date())
    config, folder = setup(tmp_path, {"BTC-GBP": bars})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert btc.last_day == LAST_DAY
    assert btc.trend_200 == pytest.approx(299 / 199.5 - 1)  # the same as without it


# the gate --------------------------------------------------------------------------------


def test_it_refuses_to_run_on_a_view_only_source(tmp_path):
    """Coinbase is view only (its terms bar AI use): the screen does not run at all."""
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising())}, source="coinbase")
    with pytest.raises(NotForAnalysis, match="coinbase"):
        screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW)


def test_view_only_pairs_are_never_screened(tmp_path):
    series = {
        "BTC-GBP": candles(rising(), Decimal(1_000_000)),
        "SOL-GBP": candles(rising(), Decimal(1_000_000)),
    }
    config, folder = setup(tmp_path, series, extra="")
    config = type(config)(
        config.source, config.pairs, ("SOL-GBP",), config.stale_after_hours,
        config.min_avg_daily_volume_gbp,
    )  # fmt: skip
    result = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW)
    assert [p.pair for p in result.pairs] == ["BTC-GBP"]


def test_a_pair_the_gate_leaves_out_is_listed_with_the_gate_s_reason(tmp_path):
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising(), Decimal(1_000_000))})
    later = NOW + timedelta(hours=37)  # stale by stale_after_hours
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, later).pairs
    assert not btc.eligible and btc.reason.startswith("left out: stale")


def test_the_result_names_its_source_and_time(tmp_path):
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising(), Decimal(1_000_000))})
    result = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW)
    assert result.source == "licensed" and result.at == NOW


# the command -----------------------------------------------------------------------------


def test_the_command_prints_each_pair_and_refuses_coinbase(tmp_path, capsys):
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising())}, source="coinbase")
    status = main(
        ["--config", str(tmp_path / "crypto.toml"), "--data", str(folder)],
        now=lambda: NOW,
        sources=SOURCES_WITH_LICENSED,
    )
    out = capsys.readouterr().out
    assert status == 2 and "not for analysis" in out


def test_the_command_prints_eligibility_and_scores(tmp_path, capsys):
    series = {
        "BTC-GBP": candles(rising(), Decimal(1_000_000)),
        "ETH-GBP": candles(rising()),
    }
    setup(tmp_path, series)
    status = main(
        ["--config", str(tmp_path / "crypto.toml"), "--data", str(tmp_path / "crypto")],
        now=lambda: NOW,
        sources=SOURCES_WITH_LICENSED,
    )
    out = capsys.readouterr().out
    assert status == 0
    btc, eth = (line for line in out.splitlines() if line.startswith(("BTC", "ETH")))
    assert "eligible" in btc and "momentum" in btc
    assert "excluded" in eth and "below the floor" in eth


def test_candles_out_of_order_are_excluded_not_scored(tmp_path):
    """Review of C2: two swapped days pass a first/last/count check but give wrong scores."""
    bars = list(candles(rising(), Decimal(1_000_000)))
    bars[20], bars[100] = bars[100], bars[20]
    config, folder = setup(tmp_path, {"BTC-GBP": tuple(bars)})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    assert not btc.eligible and "order" in btc.reason
    assert btc.momentum is None


def test_momentum_runs_from_exactly_180_days_before_the_last_day(tmp_path):
    config, folder = setup(tmp_path, {"BTC-GBP": candles(rising(), Decimal(1_000_000))})
    (btc,) = screen_crypto(folder, config, SOURCES_WITH_LICENSED, NOW).pairs
    # The last day's close is 299; 180 days before it, 119; 7 days before it, 292.
    assert btc.momentum == pytest.approx(292 / 119 - 1)
