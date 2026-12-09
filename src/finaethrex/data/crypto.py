"""Crypto prices for the dashboard's read-only Crypto section: the config, the per-coin
files and the refresh that writes them.

Exchange-neutral. An exchange is a :class:`CryptoSource` adapter (see
:mod:`finaethrex.data.crypto_importer` for the registry); only an adapter goes to the
network, and only the fetcher calls it. The dashboard reads the files.

One JSON file per coin, ``<folder>/<PAIR>.json``: the last good snapshot (price and its
time, the 24-hour figures, daily candles), when it was fetched and from where, and the
last attempt and its error. A failed fetch keeps the last good snapshot and records why.

What the figures may be used for (owner, 9 Dec 2026): each source says what its licence
allows (:class:`DataUse`), every file records it, and the screen and the analyst read
only through :func:`analysis_coins`, which refuses anything view only. An exchange's
free public data whose terms bar AI use is view only: shown on the local dashboard,
never screened or analysed.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import tomllib
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

# GBP-quoted pairs only: then there is no second currency to convert.
PAIR_RE = re.compile(r"[A-Z0-9]{2,10}-GBP")
STALE_HOURS_BOUNDS = (1, 720)
MAX_ERROR_LEN = 300
# How far ahead of our clock a fetch or trade time may be before it is not believed.
FUTURE_SLACK = timedelta(minutes=5)
# The crypto screen's liquidity floor (owner, 9 Dec 2026): the average daily traded value
# in GBP over the last 30 days. ``[screen] min_avg_daily_volume_gbp`` in crypto.toml.
DEFAULT_MIN_AVG_DAILY_VOLUME_GBP = Decimal(10_000_000)
MAX_FLOOR_GBP = 10**15


class DataUse(StrEnum):
    """What a source's licence allows its figures to be used for in this platform."""

    VIEW_ONLY = "view_only"  # shown to the owner on the local dashboard; nothing else
    ANALYSIS = "analysis"  # also screened and given to the AI analyst, in our own tool


class NotForAnalysis(Exception):
    """The screen or the analyst asked for figures that are not licensed for it."""


class CryptoConfigError(ValueError):
    pass


class CryptoFileError(ValueError):
    pass


class FetchError(Exception):
    """A coin could not be fetched; the message is the reason shown on the page."""


class CoinKeptError(Exception):
    """A fetch failed and the coin's existing file could not be read, so it was left as
    it is (it may hold good figures this code cannot read). Carries both reasons."""

    def __init__(self, pair: str, fetch_reason: str, read_reason: str) -> None:
        super().__init__(f"{fetch_reason}; its file could not be read: {read_reason}")
        self.pair = pair
        self.fetch_reason = fetch_reason
        self.read_reason = read_reason


class CoinWriteError(Exception):
    """A coin's file could not be written. ``fetch_reason`` is why its fetch failed
    first, or None if the fetch worked, so neither reason is lost."""

    def __init__(self, pair: str, fetch_reason: str | None, cause: BaseException) -> None:
        detail = f"{type(cause).__name__}: {cause}" if str(cause) else type(cause).__name__
        super().__init__(detail)
        self.pair = pair
        self.fetch_reason = fetch_reason


@dataclass(frozen=True)
class CryptoConfig:
    source: str
    pairs: tuple[str, ...]
    view_only: tuple[str, ...]  # shown in the Crypto section, never screened
    stale_after_hours: int
    # The crypto screen's liquidity floor, in whole pounds (screener/crypto.py).
    min_avg_daily_volume_gbp: Decimal = DEFAULT_MIN_AVG_DAILY_VOLUME_GBP

    @property
    def screen_pairs(self) -> tuple[str, ...]:
        return tuple(p for p in self.pairs if p not in self.view_only)

    def is_view_only(self, pair: str) -> bool:
        return pair in self.view_only


def load_crypto_config(path: Path, sources: Collection[str]) -> CryptoConfig:
    """Read and check config/crypto.toml. ``sources``: the names of the known adapters."""
    try:
        raw = tomllib.loads(Path(path).read_text())
    except OSError as exc:
        raise CryptoConfigError(f"{path} could not be read: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise CryptoConfigError(f"{path} is not UTF-8 text") from None
    except tomllib.TOMLDecodeError as exc:
        raise CryptoConfigError(f"{path} is not valid TOML: {exc}") from None
    extra = set(raw) - {"source", "pairs", "view_only", "stale_after_hours", "screen"}
    if extra:
        raise CryptoConfigError(f"unknown keys: {', '.join(sorted(extra))}")
    source = raw.get("source")
    if source not in sources:
        raise CryptoConfigError(f"source must be one of {sorted(sources)}, not {source!r}")
    pairs = _pairs(raw.get("pairs"), "pairs")
    if not pairs:
        raise CryptoConfigError("pairs must list at least one pair")
    view_only = _pairs(raw.get("view_only", []), "view_only")
    stray = [p for p in view_only if p not in pairs]
    if stray:
        raise CryptoConfigError(f"view_only lists pairs not in pairs: {', '.join(stray)}")
    hours = raw.get("stale_after_hours")
    lo, hi = STALE_HOURS_BOUNDS
    if type(hours) is not int or not lo <= hours <= hi:
        raise CryptoConfigError(f"stale_after_hours must be a whole number from {lo} to {hi}")
    return CryptoConfig(source, pairs, view_only, hours, _screen_floor(raw.get("screen", {})))


def _screen_floor(screen: Any) -> Decimal:
    if not isinstance(screen, dict):
        raise CryptoConfigError("screen must be a table ([screen])")
    extra = set(screen) - {"min_avg_daily_volume_gbp"}
    if extra:
        raise CryptoConfigError(f"unknown keys in [screen]: {', '.join(sorted(extra))}")
    floor = screen.get("min_avg_daily_volume_gbp", int(DEFAULT_MIN_AVG_DAILY_VOLUME_GBP))
    if type(floor) is not int or not 0 < floor <= MAX_FLOOR_GBP:
        raise CryptoConfigError(
            "min_avg_daily_volume_gbp must be a whole number of pounds above 0 "
            f"(default {int(DEFAULT_MIN_AVG_DAILY_VOLUME_GBP):,})"
        )
    return Decimal(floor)


def _pairs(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise CryptoConfigError(f"{key} must be a list of pairs")
    for p in value:
        if not isinstance(p, str) or not PAIR_RE.fullmatch(p):
            raise CryptoConfigError(f"{key}: {p!r} is not a GBP-quoted pair such as BTC-GBP")
    if len(set(value)) != len(value):
        raise CryptoConfigError(f"{key} lists a pair twice")
    return tuple(value)


@dataclass(frozen=True)
class Candle:
    """One UTC day: open, high, low and close in GBP; volume in the coin."""

    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(frozen=True)
class Snapshot:
    price: Decimal
    price_time: datetime
    open_24h: Decimal  # the price 24 hours before
    high_24h: Decimal
    low_24h: Decimal
    volume_24h: Decimal  # in the coin
    candles: tuple[Candle, ...]  # complete UTC days, oldest first

    @property
    def change_24h_pct(self) -> Decimal | None:
        if self.open_24h <= 0:
            return None
        return (self.price / self.open_24h - 1) * 100


@dataclass(frozen=True)
class CoinData:
    pair: str
    source: str  # e.g. the exchange's public market data
    listed_on: str  # the exchange's name
    fetched_at: datetime | None  # when ``snapshot`` was fetched
    snapshot: Snapshot | None  # the last good one; None if no fetch has worked
    last_attempt_at: datetime
    last_error: str | None  # why the last attempt failed; None if it worked
    # What the snapshot may be used for: the marking of the source that fetched it.
    use: DataUse = DataUse.VIEW_ONLY
    # Whether the source that fetched the snapshot allowed showing it to the public (the
    # demo's --crypto-public). Kept with the figures; no record (an older file) is False.
    public_display: bool = False

    @property
    def base(self) -> str:
        return self.pair.split("-")[0]


class CryptoSource(Protocol):
    """An exchange or data provider. It should also set ``use`` (a :class:`DataUse`: what
    its licence allows) and ``use_note`` (why, naming the licence). Both are optional on
    purpose: a source that does not say is view only (:func:`source_use`)."""

    name: str  # where the prices come from, shown beside every price
    listed_on: str  # the exchange the pair trades on

    def fetch(self, pair: str, now: datetime) -> Snapshot:
        """The pair's figures now. Raises FetchError with the reason."""
        ...


def coin_path(folder: Path, pair: str) -> Path:
    if not PAIR_RE.fullmatch(pair):
        raise CryptoFileError(f"{pair!r} is not a GBP-quoted pair")
    return Path(folder) / f"{pair}.json"


def refresh(source: CryptoSource, folder: Path, pair: str, now: datetime) -> CoinData:
    """Fetch one pair and write its file. If the fetch fails, for any reason, the last
    good snapshot is kept and the reason recorded. Raises CoinKeptError when the fetch
    failed and the existing file could not be read (the file is left untouched), and
    CoinWriteError when the file could not be written; both carry the fetch's reason."""
    try:
        snapshot = source.fetch(pair, now)
        coin = CoinData(
            pair,
            source.name,
            source.listed_on,
            now,
            snapshot,
            now,
            None,
            source_use(source),
            source_allows_display(source),
        )
    except Exception as exc:  # an adapter's surprise must not lose the reason
        reason = (_reason(exc) or "no reason given")[:MAX_ERROR_LEN]
        try:
            old = read_coin(folder, pair)
        except Exception as bad:  # never overwrite figures that could not be read
            raise CoinKeptError(pair, reason, _reason(bad)[:MAX_ERROR_LEN]) from bad
        if old is None or old.snapshot is None:
            coin = CoinData(
                pair, source.name, source.listed_on, None, None, now, reason, source_use(source)
            )
        else:  # the kept figures keep the markings of the source that fetched them
            coin = CoinData(
                pair,
                old.source,
                old.listed_on,
                old.fetched_at,
                old.snapshot,
                now,
                reason,
                old.use,
                # The reason is the failing source's text, and may quote its figures: the
                # file may be shown only if that source allows display too.
                old.public_display and source_allows_display(source),
            )
    try:
        write_coin(folder, coin)
    except Exception as exc:
        raise CoinWriteError(pair, coin.last_error, exc) from exc
    return coin


def _reason(exc: Exception) -> str:
    """A FetchError's message is the reason; anything else is named by its type too."""
    if isinstance(exc, FetchError):
        return str(exc)
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


# The file -------------------------------------------------------------------------------


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def write_coin(folder: Path, coin: CoinData) -> None:
    s = coin.snapshot
    body = {
        "pair": coin.pair,
        "source": coin.source,
        "listed_on": coin.listed_on,
        "fetched_at": _time(coin.fetched_at),
        "last_attempt_at": _time(coin.last_attempt_at),
        "last_error": coin.last_error,
        "use": coin.use.value,
        "public_display": coin.public_display,
        "snapshot": None
        if s is None
        else {
            "price": str(s.price),
            "price_time": _time(s.price_time),
            "open_24h": str(s.open_24h),
            "high_24h": str(s.high_24h),
            "low_24h": str(s.low_24h),
            "volume_24h": str(s.volume_24h),
            "candles": [
                [
                    c.day.isoformat(),
                    str(c.open),
                    str(c.high),
                    str(c.low),
                    str(c.close),
                    str(c.volume),
                ]  # fmt: skip
                for c in s.candles
            ],
        },
    }
    path = coin_path(folder, coin.pair)
    path.parent.mkdir(parents=True, exist_ok=True)
    _sweep(path.parent, coin.pair)
    fd, tmp = tempfile.mkstemp(prefix=f".{coin.pair}.", suffix=".tmp", dir=path.parent)
    try:
        if hasattr(os, "fchmod"):  # not on every platform
            os.fchmod(fd, 0o644)  # a data file like the others, not mkstemp's 0600
        try:
            f = os.fdopen(fd, "w")
        except BaseException:
            os.close(fd)
            raise
        with f:
            f.write(json.dumps(body, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # a reader sees the old file or the new one, never half
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    _sync_dir(path.parent)


def _sweep(folder: Path, pair: str) -> None:
    """Remove this pair's temporary files left by a run that was killed. Only those over
    an hour old: a younger one may belong to a run still writing."""
    cutoff = time.time() - 3600
    for left in folder.glob(f".{pair}.*.tmp"):
        try:
            if left.stat().st_mtime < cutoff:
                left.unlink()
        except OSError:
            pass


def _sync_dir(folder: Path) -> None:
    """Make the rename itself durable. Not every platform can open a directory."""
    try:
        dfd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def read_coin(folder: Path, pair: str) -> CoinData | None:
    """The pair's file, or None if there is none. Raises CryptoFileError if unreadable."""
    path = coin_path(folder, pair)
    try:
        body = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise CryptoFileError(f"{path.name}: {type(exc).__name__}") from None
    try:
        if body["pair"] != pair:
            raise ValueError("pair")
        s = body["snapshot"]
        snapshot = None
        if s is not None:
            snapshot = Snapshot(
                _price(s["price"]),
                _when(s["price_time"]),
                _price(s["open_24h"]),
                _price(s["high_24h"]),
                _price(s["low_24h"]),
                _dec(s["volume_24h"]),
                tuple(_candle(row) for row in s["candles"]),
            )
            days = [c.day for c in snapshot.candles]
            if len(set(days)) != len(days):
                raise ValueError("a day twice")
        error = body["last_error"]
        if error is not None and not isinstance(error, str):
            raise ValueError("last_error")
        if not isinstance(body["source"], str) or not isinstance(body["listed_on"], str):
            raise ValueError("source")
        return CoinData(
            pair,
            body["source"],
            body["listed_on"],
            None if body["fetched_at"] is None else _when(body["fetched_at"]),
            snapshot,
            _when(body["last_attempt_at"]),
            error,
            DataUse(body.get("use", DataUse.VIEW_ONLY)),  # no marking: written before it
            body.get("public_display", False) is True,  # likewise: not allowed
        )
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError) as exc:
        raise CryptoFileError(f"{path.name} is not a coin file ({type(exc).__name__})") from None


def _dec(value: Any) -> Decimal:
    """A finite, non-negative number written as text."""
    if not isinstance(value, str):
        raise ValueError("number")
    out = Decimal(value)
    if not out.is_finite() or out < 0:
        raise ValueError("number")
    return out


def _price(value: Any) -> Decimal:
    out = _dec(value)
    if out <= 0:
        raise ValueError("price")
    return out


def _candle(row: Any) -> Candle:
    d, o, h, lo, c, v = row
    return Candle(date.fromisoformat(d), _price(o), _price(h), _price(lo), _price(c), _dec(v))


def _when(value: Any) -> datetime:
    """An aware time, in UTC. One that cannot be put in UTC (near year 1 or 9999) is
    refused here, not left to overflow when a page shows it."""
    out = datetime.fromisoformat(value)
    if out.utcoffset() is None:
        raise ValueError("time")
    return out.astimezone(UTC)


def source_use(source: Any) -> DataUse:
    """A built source's marking; one that does not say, or says something else, is view
    only."""
    use = getattr(source, "use", None)
    return use if isinstance(use, DataUse) else DataUse.VIEW_ONLY


def source_note(source: Any) -> str:
    """Why a built source has its marking, in words."""
    note = getattr(source, "use_note", None)
    if isinstance(note, str) and note:
        return note
    if source_use(source) is DataUse.ANALYSIS:
        return "its licence allows analysis"
    return "it does not say its licence allows analysis, so it counts as view only"


def source_marking(
    sources: Mapping[str, Callable[[], Any]], name: str
) -> tuple[DataUse, str, str | None]:
    """The named source's marking, why, and the name it writes into its files, read from
    the source its factory builds, as the fetcher builds it (a factory such as a lambda
    carries no marking of its own)."""
    try:
        built = sources[name]()
    except Exception as exc:
        return (
            DataUse.VIEW_ONLY,
            f"it could not start ({type(exc).__name__}), so it counts as view only",
            None,
        )
    written_as = getattr(built, "name", None)
    if not isinstance(written_as, str):
        written_as = None
    return source_use(built), source_note(built), written_as


def source_allows_display(source: Any) -> bool:
    """A built source's public-display marking: only an explicit True allows it."""
    return getattr(source, "public_display", False) is True


def source_public_display(sources: Mapping[str, Callable[[], Any]], name: str) -> bool:
    """Whether the named source's licence allows showing its figures to people outside
    our organisation (the public demo). Only an explicit ``public_display = True`` on the
    built source does; a source that says nothing, or cannot start, does not."""
    try:
        built = sources[name]()
    except Exception:
        return False
    return source_allows_display(built)


@dataclass(frozen=True)
class AnalysisCoins:
    coins: dict[str, CoinData]  # pair -> figures fit to screen and analyse
    left_out: dict[str, str]  # pair -> why it was left out


def analysis_coins(
    folder: Path,
    config: CryptoConfig,
    sources: Mapping[str, Callable[[], Any]],
    now: datetime,
) -> AnalysisCoins:
    """The screen pairs' figures, for the screen and the analyst: the only way they read
    crypto prices. Raises :class:`NotForAnalysis` unless the configured source is marked
    for analysis. Each screen pair whose figures cannot be used is left out with the
    reason: no figures, fetched by a view-only source (so switching the config does not
    let old view-only files through), the last fetch failed, or stale by the config's
    ``stale_after_hours``."""
    use, note, written_as = source_marking(sources, config.source)
    if use is not DataUse.ANALYSIS:
        raise NotForAnalysis(
            f"the configured crypto source ({config.source}) is not for analysis: {note}"
        )
    coins: dict[str, CoinData] = {}
    left_out: dict[str, str] = {}
    for pair in config.screen_pairs:
        try:
            coin = read_coin(folder, pair)
        except CryptoFileError as exc:
            left_out[pair] = f"its file could not be read: {exc}"
            continue
        reason = _unusable(coin, config, now, written_as)
        if reason is None:
            coins[pair] = coin  # type: ignore[assignment]
        else:
            left_out[pair] = reason
    return AnalysisCoins(coins, left_out)


def _unusable(
    coin: CoinData | None, config: CryptoConfig, now: datetime, written_as: str | None
) -> str | None:
    if coin is None or coin.snapshot is None or coin.fetched_at is None:
        return "no figures yet"
    if coin.use is not DataUse.ANALYSIS:
        return (
            f"its figures were fetched from {coin.source}, which is view only, not for "
            "analysis: fetch them again from the configured source"
        )
    if coin.source != written_as:
        # Only the configured source's marking is current: another's licence may have lapsed.
        return (
            f"its figures were fetched from {coin.source}, not the configured source "
            f"({config.source}): fetch them again from it"
        )
    if coin.last_error is not None:
        return f"the last fetch failed: {coin.last_error}"
    fetched, traded = coin.fetched_at, coin.snapshot.price_time
    if max(fetched, traded) > now + FUTURE_SLACK:
        return "its fetch or last trade is dated in the future, so its age is unknown"
    limit = timedelta(hours=config.stale_after_hours)
    if now - fetched > limit:
        return f"stale: fetched {fetched.isoformat()}, older than {config.stale_after_hours} hours"
    if now - traded > limit:
        return (
            f"stale: last trade {traded.isoformat()}, older than {config.stale_after_hours} hours"
        )
    return None
