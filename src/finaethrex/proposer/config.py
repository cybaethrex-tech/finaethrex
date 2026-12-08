"""Proposer config: a frozen, validated config loaded from TOML.

Every key is required and unknown keys are rejected; nothing falls back to a default.
The loader also takes the risk limits: a ``reward_multiple`` below the limits'
``min_reward_risk`` would build targets the gate always blocks, so it is refused.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from finaethrex.markets import MARKETS
from finaethrex.risk import RiskLimits
from finaethrex.risk.hashing import canonical
from finaethrex.screener.config import canonical_hash

MAX_PRICE_PRECISION = 6
MAX_SLIPPAGE_PCT = Decimal(5)


class ProposerConfigError(ValueError):
    """The proposer config is missing, incomplete or invalid."""


@dataclass(frozen=True)
class ProposerConfig:
    min_confidence: Decimal  # an agreed buy below this is not proposed
    max_entry_slippage_pct: Decimal  # limit = reference * (1 + this / 100)
    atr_period: int  # true ranges averaged; needs atr_period + 1 bars
    atr_multiple: Decimal  # stop = limit - atr_multiple * ATR
    reward_multiple: Decimal  # target = limit + reward_multiple * (limit - stop)
    price_precision: int  # decimal places for limit, stop and target
    max_reference_age_trading_days: int  # trading days from the last close to as_of
    market_timezone: str  # the market's day, for "already proposed today"
    entry_markets: tuple[str, ...]  # markets whose agreed buys may become entries, sorted

    def __post_init__(self) -> None:
        # A list or tuple of codes is kept as a sorted tuple, so the order they are
        # written in does not change the config hash. Anything else is left to validate.
        markets = self.entry_markets
        if isinstance(markets, (list, tuple)) and all(isinstance(m, str) for m in markets):
            object.__setattr__(self, "entry_markets", tuple(sorted(markets)))
        errors = self.validate()
        if errors:
            raise ProposerConfigError("; ".join(errors))

    def validate(self) -> list[str]:
        errors: list[str] = []

        def need_int(name: str, low: int, high: int | None = None) -> None:
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                errors.append(f"{name} must be an integer, got {type(value).__name__}")
            elif value < low or (high is not None and value > high):
                bound = f">= {low}" if high is None else f"in {low}..{high}"
                errors.append(f"{name} must be {bound}, got {value}")

        def need_decimal(name: str, low: Decimal, high: Decimal | None, strict: bool) -> None:
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                errors.append(f"{name} must be a number, got {value!r}")
            elif value < low or (strict and value == low):
                errors.append(f"{name} must be {'>' if strict else '>='} {low}, got {value}")
            elif high is not None and value > high:
                errors.append(f"{name} must be <= {high}, got {value}")

        need_decimal("min_confidence", Decimal(0), Decimal(1), strict=False)
        need_decimal("max_entry_slippage_pct", Decimal(0), MAX_SLIPPAGE_PCT, strict=False)
        need_int("atr_period", 1)
        need_decimal("atr_multiple", Decimal(0), None, strict=True)
        need_decimal("reward_multiple", Decimal(0), None, strict=True)
        need_int("price_precision", 0, MAX_PRICE_PRECISION)
        need_int("max_reference_age_trading_days", 0)
        if not isinstance(self.market_timezone, str) or not self.market_timezone:
            errors.append("market_timezone must be an IANA name such as Europe/London")
        else:
            try:
                ZoneInfo(self.market_timezone)
            except (ZoneInfoNotFoundError, ValueError):
                errors.append(f"market_timezone {self.market_timezone!r} is not a known zone")
        errors.extend(_entry_market_errors(self.entry_markets))
        return errors

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.market_timezone)

    def canonical(self) -> dict[str, Any]:
        return canonical(self)

    def config_hash(self) -> str:
        return canonical_hash(self.canonical())

    def check_against(self, limits: RiskLimits) -> None:
        """Refuse a config whose targets the gate would always block."""
        if not isinstance(limits, RiskLimits):
            raise ProposerConfigError("limits must be RiskLimits")
        if self.reward_multiple < limits.min_reward_risk:
            raise ProposerConfigError(
                f"reward_multiple {self.reward_multiple} is below the risk limits' "
                f"min_reward_risk {limits.min_reward_risk}: every target would be blocked"
            )

    @classmethod
    def from_mapping(cls, data: Any, limits: RiskLimits) -> ProposerConfig:
        if not isinstance(data, Mapping):
            raise ProposerConfigError("proposer config must be a table of key = value pairs")
        expected = {f.name for f in fields(cls)}
        missing = sorted(expected - set(data))
        unknown = sorted(set(data) - expected)
        errors = []
        if missing:
            errors.append(f"missing keys: {', '.join(missing)}")
        if unknown:
            errors.append(f"unknown keys: {', '.join(unknown)}")
        if errors:
            raise ProposerConfigError("; ".join(errors))
        values = dict(data)
        for f in fields(cls):
            value = values[f.name]
            # TOML integers (atr_multiple = 2) become Decimal; bools and others do not.
            if f.type in ("Decimal", Decimal) and isinstance(value, int):
                if not isinstance(value, bool):
                    values[f.name] = Decimal(value)
        config = cls(**values)
        config.check_against(limits)
        return config


def _entry_market_errors(markets: Any) -> list[str]:
    known = ", ".join(MARKETS)
    if not isinstance(markets, (list, tuple)):
        return [f"entry_markets must be a list of market codes ({known})"]
    if not markets:
        return [f"entry_markets must list at least one market ({known})"]
    errors = [
        f"entry_markets: unknown market {m!r}, known: {known}"
        for m in markets
        if not isinstance(m, str) or m not in MARKETS
    ]
    repeated = sorted({m for m in markets if isinstance(m, str) and markets.count(m) > 1})
    if repeated:
        errors.append(f"entry_markets lists {', '.join(repeated)} more than once")
    return errors


def load_config(path: str | Path, limits: RiskLimits) -> ProposerConfig:
    """Load and validate the proposer config from a TOML file, against ``limits``."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise ProposerConfigError(f"proposer config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ProposerConfigError(f"proposer config is not valid TOML: {exc}") from exc
    return ProposerConfig.from_mapping(data, limits)
