"""Screener config: a frozen, validated config loaded from TOML.

Every key is required and unknown keys are rejected; nothing falls back to a default.
Money thresholds and weights are Decimal (TOML floats are read as Decimal). Window
lengths count bars; staleness and gaps count trading days (see ``calendar``).
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.markets import MARKETS
from finaethrex.risk.hashing import canonical
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import COMPONENTS

CURRENCY_RE = re.compile(r"[A-Z]{3}")
PENCE_CURRENCY = "GBX"
MAX_SCORE_PRECISION = 12
# The lowest min_eligible_per_market the config may set: percentiles over fewer shares
# than this are too coarse to rank a market on.
MIN_ELIGIBLE_FLOOR = 10


class ScreenerConfigError(ValueError):
    """The screener config is missing, incomplete or invalid."""


@dataclass(frozen=True)
class Eligibility:
    min_history_bars: int
    max_stale_trading_days: int
    max_gap_trading_days: int
    gap_lookback_trading_days: int
    min_price: Decimal
    liquidity_window: int
    min_median_traded_value: Decimal


@dataclass(frozen=True)
class Scoring:
    momentum_lookback: int  # bars back to the start of the momentum window
    momentum_skip: int  # most recent bars left out (about one month)
    sma_short: int
    sma_long: int
    vol_window: int  # daily returns in the volatility window


@dataclass(frozen=True)
class Weights:
    momentum: Decimal
    trend: Decimal
    quality: Decimal
    volatility: Decimal

    def normalised(self) -> dict[str, float]:
        total = sum((getattr(self, c) for c in COMPONENTS), Decimal(0))
        return {c: float(getattr(self, c) / total) for c in COMPONENTS}


@dataclass(frozen=True)
class ScreenerConfig:
    base_currency: str
    top_n: int
    min_per_market: int  # at least this many from each market (all if it has fewer)
    min_eligible_per_market: int  # a market with fewer eligible is thin: not ranked
    score_precision: int
    max_bad_data_pct: Decimal
    eligibility: Eligibility
    scoring: Scoring
    weights: Weights
    lse_holidays: tuple[date, ...]  # London Stock Exchange closures
    us_holidays: tuple[date, ...]  # NYSE and Nasdaq closures

    def __post_init__(self) -> None:
        errors = self.validate()
        if errors:
            raise ScreenerConfigError("; ".join(errors))

    def validate(self) -> list[str]:
        """Return every problem with this config; empty if valid."""
        errors: list[str] = []
        if self.base_currency == PENCE_CURRENCY:
            errors.append("base_currency cannot be GBX: prices must be in pounds (GBP)")
        elif not isinstance(self.base_currency, str) or not CURRENCY_RE.fullmatch(
            self.base_currency
        ):
            errors.append(f"base_currency must be a 3-letter code, got {self.base_currency!r}")

        def need_int(owner: Any, name: str, low: int, high: int | None = None) -> None:
            value = getattr(owner, name)
            if not isinstance(value, int) or isinstance(value, bool):
                errors.append(f"{name} must be an integer, got {type(value).__name__}")
            elif value < low or (high is not None and value > high):
                bound = f">= {low}" if high is None else f"in {low}..{high}"
                errors.append(f"{name} must be {bound}, got {value}")

        def need_decimal(owner: Any, name: str, low: Decimal, high: Decimal | None = None):
            value = getattr(owner, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                errors.append(f"{name} must be a finite Decimal, got {value!r}")
            elif value < low or (high is not None and value > high):
                bound = f">= {low}" if high is None else f"in {low}..{high}"
                errors.append(f"{name} must be {bound}, got {value}")

        def valid(name: str, low: int) -> bool:
            """need_int, and whether the value passed (so later checks can use it)."""
            before = len(errors)
            need_int(self, name, low)
            return len(errors) == before

        top_n_ok = valid("top_n", 1)
        per_market_ok = valid("min_per_market", 0)
        eligible_ok = valid("min_eligible_per_market", MIN_ELIGIBLE_FLOOR)
        if top_n_ok and per_market_ok and self.min_per_market * len(MARKETS) > self.top_n:
            errors.append(
                f"min_per_market {self.min_per_market} for each of {len(MARKETS)} markets "
                f"is more than top_n {self.top_n}"
            )
        if per_market_ok and eligible_ok and self.min_eligible_per_market < self.min_per_market:
            errors.append(
                f"min_eligible_per_market {self.min_eligible_per_market} is below "
                f"min_per_market {self.min_per_market}"
            )
        need_int(self, "score_precision", 0, MAX_SCORE_PRECISION)
        need_decimal(self, "max_bad_data_pct", Decimal(0), Decimal(100))

        e, s, w = self.eligibility, self.scoring, self.weights
        if not isinstance(e, Eligibility) or not isinstance(s, Scoring):
            return errors + ["eligibility and scoring must be config tables"]
        if not isinstance(w, Weights):
            return errors + ["weights must be a config table"]
        need_int(e, "min_history_bars", 2)
        need_int(e, "max_stale_trading_days", 0)
        need_int(e, "max_gap_trading_days", 0)
        need_int(e, "gap_lookback_trading_days", 1)
        need_int(e, "liquidity_window", 1)
        need_decimal(e, "min_price", Decimal(0))
        need_decimal(e, "min_median_traded_value", Decimal(0))
        need_int(s, "momentum_lookback", 2)
        need_int(s, "momentum_skip", 0)
        need_int(s, "sma_short", 1)
        need_int(s, "sma_long", 2)
        need_int(s, "vol_window", 2)
        for name in COMPONENTS:
            need_decimal(w, name, Decimal(0))
        if errors:
            return errors

        if sum((getattr(w, c) for c in COMPONENTS), Decimal(0)) <= 0:
            errors.append("weights must not all be zero")
        if s.momentum_skip >= s.momentum_lookback - 1:
            errors.append("momentum_skip must be less than momentum_lookback - 1")
        if s.sma_short >= s.sma_long:
            errors.append("sma_short must be less than sma_long")
        needs = {
            "momentum_lookback": s.momentum_lookback,
            "sma_long": s.sma_long,
            "vol_window + 1": s.vol_window + 1,
            "liquidity_window": e.liquidity_window,
        }
        for what, bars in needs.items():
            if e.min_history_bars < bars:
                errors.append(f"min_history_bars {e.min_history_bars} is below {what} ({bars})")

        for name in ("lse_holidays", "us_holidays"):
            days = getattr(self, name)
            if not isinstance(days, tuple):
                errors.append(f"{name} must be a tuple of dates")
                continue
            for day in days:
                if isinstance(day, datetime) or not isinstance(day, date):
                    errors.append(f"{name}: holiday {day!r} must be a date (YYYY-MM-DD)")
                elif day.weekday() >= 5:
                    errors.append(f"{name}: holiday {day} is a weekend day")
            if len(set(days)) != len(days):
                errors.append(f"{name} contains duplicates")
        return errors

    def calendar_for(self, market: str) -> TradingCalendar:
        """The trading calendar of ``market`` ("LSE" or "US"); KeyError for another."""
        days = {"LSE": self.lse_holidays, "US": self.us_holidays}[market]
        return TradingCalendar(days)

    def canonical(self) -> dict[str, Any]:
        """The exact config as type-tagged JSON: what is hashed, and what is logged."""
        return _canonical(self)

    def config_hash(self) -> str:
        """SHA-256 of the exact config, so a result can be tied to the settings used."""
        return canonical_hash(self.canonical())

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> ScreenerConfig:
        top = _exact_keys(
            data,
            "config",
            {
                "base_currency",
                "top_n",
                "min_per_market",
                "min_eligible_per_market",
                "score_precision",
                "max_bad_data_pct",
                "eligibility",
                "scoring",
                "weights",
                "calendar",
            },
        )
        calendar = _exact_keys(top["calendar"], "calendar", {"lse_holidays", "us_holidays"})
        for name in ("lse_holidays", "us_holidays"):
            if not isinstance(calendar[name], list):
                raise ScreenerConfigError(f"calendar.{name} must be a list of dates")
        return cls(
            base_currency=top["base_currency"],
            top_n=top["top_n"],
            min_per_market=top["min_per_market"],
            min_eligible_per_market=top["min_eligible_per_market"],
            score_precision=top["score_precision"],
            max_bad_data_pct=_decimal(top["max_bad_data_pct"]),
            eligibility=_table(Eligibility, top["eligibility"], "eligibility"),
            scoring=_table(Scoring, top["scoring"], "scoring"),
            weights=_table(Weights, top["weights"], "weights"),
            lse_holidays=tuple(sorted(calendar["lse_holidays"], key=_sort_key)),
            us_holidays=tuple(sorted(calendar["us_holidays"], key=_sort_key)),
        )


def _sort_key(value: Any) -> tuple[str, str]:
    # Sort valid dates; anything else still sorts (validate() reports it).
    return (type(value).__name__, str(value))


def canonical_hash(canonical_config: Any) -> str:
    """SHA-256 of a canonical config, e.g. one read back from the log."""
    payload = json.dumps(canonical_config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _canonical(value: Any) -> Any:
    if isinstance(value, date) and not isinstance(value, datetime):
        return {"date": value.isoformat()}
    if isinstance(value, tuple) and value and all(isinstance(v, date) for v in value):
        return {"seq": [_canonical(v) for v in value]}
    if hasattr(value, "__dataclass_fields__"):
        return {"fields": {f.name: _canonical(getattr(value, f.name)) for f in fields(value)}}
    return canonical(value)


def _exact_keys(data: Any, name: str, expected: set[str]) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise ScreenerConfigError(f"{name} must be a table of key = value pairs")
    missing = sorted(expected - set(data))
    unknown = sorted(set(data) - expected)
    errors = []
    if missing:
        errors.append(f"{name}: missing keys: {', '.join(missing)}")
    if unknown:
        errors.append(f"{name}: unknown keys: {', '.join(unknown)}")
    if errors:
        raise ScreenerConfigError("; ".join(errors))
    return data


def _decimal(value: Any) -> Any:
    # TOML integers (``min_price = 1``) become Decimal; bools and other types do not.
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    return value


def _table(cls: type, data: Any, name: str) -> Any:
    names = [f.name for f in fields(cls)]
    values = _exact_keys(data, name, set(names))
    kwargs = {}
    for f in fields(cls):
        value = values[f.name]
        kwargs[f.name] = _decimal(value) if f.type in ("Decimal", Decimal) else value
    return cls(**kwargs)


def load_config(path: str | Path) -> ScreenerConfig:
    """Load and validate the screener config from a TOML file."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise ScreenerConfigError(f"screener config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ScreenerConfigError(f"screener config is not valid TOML: {exc}") from exc
    return ScreenerConfig.from_mapping(data)
