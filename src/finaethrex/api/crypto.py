"""The read-only Crypto section's pages. Display only: it reads the files the crypto
fetcher writes (finaethrex.data.crypto) and never goes to the network or the store.

Every price is shown with its time and source. A coin is stale when its last good fetch
is older than config/crypto.toml's ``stale_after_hours``, or when the last fetch failed;
the page then says how old the figures are and why.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from finaethrex.api import charts
from finaethrex.api import format as fmt
from finaethrex.data.crypto import (
    FUTURE_SLACK,
    PAIR_RE,
    CoinData,
    CryptoConfig,
    CryptoConfigError,
    CryptoFileError,
    DataUse,
    load_crypto_config,
    read_coin,
    source_marking,
    source_public_display,
)
from finaethrex.screener.models import Bar

logger = logging.getLogger(__name__)

FETCH_COMMAND = "python -m finaethrex.data.crypto_importer --out market_data"
# Bar.volume is a whole number; a coin's volume is fractional. The chart only draws
# volume relative to the largest day, so it is scaled to whole hundred-millionths.
VOLUME_SCALE = 10**8
# On the public demo, in place of every figure of a source whose terms do not allow it.
HIDDEN = "Prices are not shown on the demo: the current source's terms do not allow public display."


@dataclass(frozen=True)
class CryptoSection:
    folder: Path | None  # <data dir>/crypto; None without a data directory
    config: CryptoConfig | None
    problem: str | None = None  # why there is no config
    # The configured source's marking. View only (the default) means no pair is screened.
    use: DataUse = DataUse.VIEW_ONLY
    # Public mode (--crypto-public) with a source whose terms do not allow public display:
    # why no figure is shown. Then ``folder`` is None and no coin file is ever read.
    hidden: str | None = None
    # Public mode with a source that allows display: the name that source writes into its
    # files. Only a file it wrote is shown; one another source wrote (Coinbase files left
    # in the folder, or kept by a failed fetch) gets the hidden card.
    public: bool = False
    shows: str | None = None

    @property
    def for_analysis(self) -> bool:
        return self.use is DataUse.ANALYSIS

    @classmethod
    def load(
        cls,
        path: Path,
        folder: Path | None,
        sources: Mapping[str, Callable[[], Any]],
        public: bool = False,
    ) -> CryptoSection:
        """Display only: a bad config costs the section, never the dashboard.

        ``public``: the pages are shown to people outside our organisation, so a source
        whose licence does not allow that is not read at all (its folder is dropped)."""
        try:
            config = load_crypto_config(path, sources)
            use, _note, name = source_marking(sources, config.source)
            if not public:
                return cls(folder, config, None, use)
            if name is None or not source_public_display(sources, config.source):
                return cls(None, config, None, use, HIDDEN, public=True)
            return cls(folder, config, None, use, None, public=True, shows=name)
        except CryptoConfigError as exc:
            logger.warning("crypto section: %s", exc)
            # The page shows the file's name only; the full path stays in the log.
            reason = str(exc).replace(str(path), Path(path).name)
        except Exception as exc:  # display only: whatever went wrong, start without it
            reason = type(exc).__name__
            logger.warning("crypto section: %s", reason, exc_info=True)
        return cls(folder, None, f"config/crypto.toml could not be used: {reason}")


@dataclass(frozen=True)
class CoinView:
    pair: str
    base: str
    view_only: bool
    coin: CoinData | None  # None: no file, or unreadable
    state: str  # "fresh", "stale", "none" (no figures), "unreadable" or "hidden"
    status: str  # one sentence: how fresh, from where, or what went wrong
    chart: charts.Frame | None = None


@dataclass(frozen=True)
class CryptoPage:
    coins: tuple[CoinView, ...]
    problem: str | None  # the whole section has nothing to show, and why
    stale_after_hours: int | None


def ago(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    for unit, size, upto in (("minute", 60, 60), ("hour", 3600, 48), ("day", 86400, None)):
        n = seconds // size
        if upto is None or n < upto:
            if n < 1:
                return "just now"
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    raise AssertionError("unreachable")


def coin_view(section: CryptoSection, pair: str, now: datetime, chart: bool = False) -> CoinView:
    config = section.config
    assert config is not None and section.folder is not None
    base = pair.split("-")[0]
    view_only = config.is_view_only(pair) or not section.for_analysis
    try:
        coin = read_coin(section.folder, pair)
    except CryptoFileError as exc:
        text = f"Its file could not be read: {exc}."
        return CoinView(pair, base, view_only, None, "unreadable", text)
    if coin is None:
        return CoinView(pair, base, view_only, None, "none", f"No data yet: run {FETCH_COMMAND}.")
    # Public mode: only figures fetched under a licence that allowed display, from the
    # configured source. The file's own record decides, not the source's name alone.
    if section.public and (not coin.public_display or coin.source != section.shows):
        return CoinView(pair, base, True, None, "hidden", HIDDEN)
    # Figures a view-only source fetched stay view only, whatever the config says now.
    view_only = view_only or coin.use is not DataUse.ANALYSIS
    if coin.snapshot is None or coin.fetched_at is None:
        text = (
            f"No price yet: every fetch so far failed. Last attempt "
            f"{fmt.stamp(coin.last_attempt_at)}: {coin.last_error or 'no reason recorded'}"
        )
        return CoinView(pair, base, view_only, coin, "none", text)
    fetched, traded = coin.fetched_at, coin.snapshot.price_time
    limit = timedelta(hours=config.stale_after_hours)
    age = ago(now - fetched)
    when = f"last updated {age} ({fmt.stamp(fetched)})"
    future = max(fetched, traded)
    if future > now + FUTURE_SLACK:
        state = "stale"
        failed = (
            f"; the last fetch failed: {coin.last_error} (tried {fmt.stamp(coin.last_attempt_at)})"
            if coin.last_error is not None
            else ""
        )
        text = (
            f"Stale: its fetch or last trade is dated {fmt.stamp(future)}, in the future, "
            f"so how old the figures are is unknown{failed}."
        )
    elif coin.last_error is not None:
        state = "stale"
        thin = (
            f" The last trade was {ago(now - traded)} ({fmt.stamp(traded)}), older than "
            f"{config.stale_after_hours} hours."
            if now - traded > limit
            else ""
        )
        text = (
            f"Stale: last updated {age}: the last fetch failed: {coin.last_error} "
            f"(tried {fmt.stamp(coin.last_attempt_at)}; figures from {fmt.stamp(fetched)}).{thin}"
        )
    elif now - fetched > limit:
        state = "stale"
        text = f"Stale: {when}, older than {config.stale_after_hours} hours."
    elif now - traded > limit:  # a thin pair: fetched recently, but nothing has traded
        state = "stale"
        text = (
            f"Stale: last trade {ago(now - traded)} ({fmt.stamp(traded)}), older than "
            f"{config.stale_after_hours} hours, though {when}."
        )
    else:
        state = "fresh"
        text = f"Updated {age} ({fmt.stamp(coin.fetched_at)})."
    frame = _chart(coin) if chart else None
    return CoinView(pair, base, view_only, coin, state, text, frame)


def _chart(coin: CoinData) -> charts.Frame | None:
    candles = sorted(coin.snapshot.candles if coin.snapshot else (), key=lambda c: c.day)
    if not candles:
        return None
    bars = [
        Bar(c.day, c.open, c.high, c.low, c.close, c.close, int(c.volume * VOLUME_SCALE))
        for c in candles
    ]
    return charts.price_chart(coin.pair, bars, candles[-1].day, "GBP")


def page(section: CryptoSection | None, now: datetime) -> CryptoPage:
    if section is None or section.config is None:
        problem = None if section is None else section.problem
        return CryptoPage((), problem or "No crypto data yet: crypto is not set up here.", None)
    hours = section.config.stale_after_hours
    if section.hidden is not None:  # nothing is read: one card per coin, saying why
        config = section.config
        coins = tuple(
            CoinView(p, p.split("-")[0], True, None, "hidden", section.hidden) for p in config.pairs
        )
        return CryptoPage(coins, None, hours)
    if section.folder is None or not section.folder.is_dir():
        where = "" if section.folder is None else f" in {section.folder.name}/"
        return CryptoPage((), f"No crypto data yet{where}: run {FETCH_COMMAND}.", hours)
    coins = tuple(coin_view(section, p, now) for p in section.config.pairs)
    return CryptoPage(coins, None, hours)


def detail(section: CryptoSection | None, pair: str, now: datetime) -> CryptoPage | None:
    """One coin's page, or None if the pair is not configured or crypto is not set up.
    With a config that could not be used, the page says why instead."""
    if not PAIR_RE.fullmatch(pair) or section is None:
        return None
    if section.config is None:
        return page(section, now)
    if pair not in section.config.pairs:
        return None
    whole = page(section, now)
    if whole.problem is not None:
        return whole
    if section.hidden is not None:
        return CryptoPage(tuple(c for c in whole.coins if c.pair == pair), None, None)
    return CryptoPage((coin_view(section, pair, now, chart=True),), None, whole.stale_after_hours)
