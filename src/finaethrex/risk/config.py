"""Risk limits: a frozen, validated config loaded from TOML.

Loading fails on a missing key, an unknown key, a bad value, or a value outside the
hard bounds below. Nothing falls back to a default.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from decimal import Decimal
from pathlib import Path
from typing import Any

PCT_FIELDS = (
    "max_loss_per_trade_pct",
    "max_position_pct",
    "min_cash_buffer_pct",
    "max_daily_loss_pct",
    "fx_rate_margin_pct",
    "fx_conversion_cost_pct",
    "max_foreign_exposure_pct",
)
RATIO_FIELDS = ("min_reward_risk",)
DECIMAL_FIELDS = PCT_FIELDS + RATIO_FIELDS
INT_FIELDS = (
    "max_open_positions",
    "max_new_trades_per_week",
    "verdict_max_age_seconds",
    "max_rate_age_weekdays",
)
FLAG_FIELDS = ("allow_short", "allow_margin", "allow_options")

# Hard bounds the config can never move past: (floor, ceiling); None means unbounded.
HARD_BOUNDS: dict[str, tuple[Decimal | int, Decimal | int | None]] = {
    "max_loss_per_trade_pct": (Decimal(0), Decimal(2)),
    "max_position_pct": (Decimal(0), Decimal(25)),
    "min_cash_buffer_pct": (Decimal(5), Decimal(100)),
    "max_daily_loss_pct": (Decimal(0), Decimal(5)),
    "min_reward_risk": (Decimal(1), None),
    "max_open_positions": (1, 50),
    "max_new_trades_per_week": (1, 50),
    "verdict_max_age_seconds": (1, 300),
    "max_rate_age_weekdays": (1, 10),
    "fx_rate_margin_pct": (Decimal(1), Decimal(10)),
    "fx_conversion_cost_pct": (Decimal(0), Decimal(2)),
    "max_foreign_exposure_pct": (Decimal(0), Decimal(60)),
}

CURRENCY_RE = re.compile(r"[A-Z]{3}")
PENCE_CURRENCY = "GBX"
PENCE_MESSAGE = (
    "GBX prices are in pence; convert them to pounds (GBP) before they reach the risk gate"
)


class RiskConfigError(ValueError):
    """The limits config is missing, incomplete or invalid."""


@dataclass(frozen=True)
class RiskLimits:
    max_loss_per_trade_pct: Decimal
    max_position_pct: Decimal
    max_open_positions: int
    min_cash_buffer_pct: Decimal
    max_new_trades_per_week: int
    max_daily_loss_pct: Decimal
    min_reward_risk: Decimal
    allow_short: bool
    allow_margin: bool
    allow_options: bool
    verdict_max_age_seconds: int
    base_currency: str
    # Another currency (see risk.fx): a rate older than this many weekdays at the time
    # of a check has expired; the margin for rate moves; the broker's charge on each
    # conversion; the most of equity that may be held in other currencies.
    max_rate_age_weekdays: int
    fx_rate_margin_pct: Decimal
    fx_conversion_cost_pct: Decimal
    max_foreign_exposure_pct: Decimal

    def __post_init__(self) -> None:
        errors = self.validate()
        if errors:
            raise RiskConfigError("; ".join(errors))

    def validate(self) -> list[str]:
        """Return every problem with these limits; empty if valid."""
        errors: list[str] = []
        for name in DECIMAL_FIELDS + INT_FIELDS:
            value = getattr(self, name)
            if name in DECIMAL_FIELDS:
                if not isinstance(value, Decimal):
                    errors.append(f"{name} must be a Decimal, got {type(value).__name__}")
                    continue
                if not value.is_finite():
                    errors.append(f"{name} must be finite, got {value}")
                    continue
            elif not isinstance(value, int) or isinstance(value, bool):
                errors.append(f"{name} must be an integer, got {type(value).__name__}")
                continue
            floor, ceiling = HARD_BOUNDS[name]
            if value < floor:
                errors.append(f"{name} {value} is below hard floor {floor}")
            elif ceiling is not None and value > ceiling:
                errors.append(f"{name} {value} exceeds hard ceiling {ceiling}")
        for name in FLAG_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, bool):
                errors.append(f"{name} must be true or false, got {value!r}")
        currency = self.base_currency
        if currency == PENCE_CURRENCY:
            errors.append(f"base_currency cannot be GBX: {PENCE_MESSAGE}")
        elif not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency):
            errors.append(f"base_currency must be a 3-letter uppercase code, got {currency!r}")
        return errors

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> RiskLimits:
        if not isinstance(data, Mapping):
            raise RiskConfigError("limits config must be a table of key = value pairs")
        expected = {f.name for f in fields(cls)}
        missing = sorted(expected - set(data))
        unknown = sorted(set(data) - expected)
        errors = []
        if missing:
            errors.append(f"missing keys: {', '.join(missing)}")
        if unknown:
            errors.append(f"unknown keys: {', '.join(unknown)}")
        if errors:
            raise RiskConfigError("; ".join(errors))
        values = dict(data)
        for name in DECIMAL_FIELDS:
            value = values[name]
            # TOML integers (e.g. ``max_position_pct = 10``) become Decimal; bools do not.
            if isinstance(value, int) and not isinstance(value, bool):
                values[name] = Decimal(value)
        return cls(**values)


def load_limits(path: str | Path) -> RiskLimits:
    """Load and validate limits from a TOML file. Floats are read as Decimal."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise RiskConfigError(f"limits file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RiskConfigError(f"limits file is not valid TOML: {exc}") from exc
    return RiskLimits.from_mapping(data)
