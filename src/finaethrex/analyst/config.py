"""Analyst config: a frozen, validated config loaded from TOML.

Every key is required and unknown keys are rejected; nothing falls back to a default.
There is deliberately no ``temperature``: current Claude models reject it (see
:data:`SAMPLING_KEYS`). Depth of reasoning, and with it cost, is set with ``effort``.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.risk.hashing import canonical
from finaethrex.screener.config import canonical_hash

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SAMPLING_KEYS = ("temperature", "top_p", "top_k")
SAMPLING_EXPLANATION = (
    "is not supported: Claude Opus 4.7 and later models, and every model on API version "
    "2026-10-21 (which the Anthropic SDK sends), reject temperature, top_p and top_k with a "
    "400 error. Remove it, and set model.effort (low, medium, high, xhigh or max) to trade "
    "depth of reasoning against cost."
)


class AnalystConfigError(ValueError):
    """The analyst config is missing, incomplete or invalid."""


@dataclass(frozen=True)
class ModelConfig:
    name: str
    max_tokens: int  # per call, thinking included
    effort: str
    timeout_seconds: Decimal


@dataclass(frozen=True)
class BudgetConfig:
    max_symbols_per_run: int  # symbols that reach the LLM
    max_tokens_per_run: int  # input, output and cache tokens, all calls


@dataclass(frozen=True)
class RetryConfig:
    transport_retries: int  # extra attempts after a transport error
    validation_retries: int  # fresh attempts after an answer over a length or count limit


@dataclass(frozen=True)
class PricingConfig:
    """Per million tokens, for the run's cost estimate only. Not used to make decisions."""

    currency: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_write_per_mtok: Decimal
    cache_read_per_mtok: Decimal


@dataclass(frozen=True)
class AnalystConfig:
    model: ModelConfig
    budget: BudgetConfig
    retry: RetryConfig
    pricing: PricingConfig

    def __post_init__(self) -> None:
        errors = self.validate()
        if errors:
            raise AnalystConfigError("; ".join(errors))

    def validate(self) -> list[str]:
        errors: list[str] = []

        def need_int(owner: Any, table: str, name: str, low: int) -> None:
            value = getattr(owner, name)
            if not isinstance(value, int) or isinstance(value, bool):
                errors.append(f"{table}.{name} must be an integer, got {type(value).__name__}")
            elif value < low:
                errors.append(f"{table}.{name} must be >= {low}, got {value}")

        def need_decimal(owner: Any, table: str, name: str, low: Decimal, strict: bool) -> None:
            value = getattr(owner, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                errors.append(f"{table}.{name} must be a number, got {value!r}")
            elif value < low or (strict and value == low):
                errors.append(f"{table}.{name} must be {'>' if strict else '>='} {low}")

        m, b, r, p = self.model, self.budget, self.retry, self.pricing
        if not isinstance(m.name, str) or not m.name.strip():
            errors.append("model.name must be a non-empty string")
        need_int(m, "model", "max_tokens", 1)
        if m.effort not in EFFORTS:
            errors.append(f"model.effort must be one of {', '.join(EFFORTS)}, got {m.effort!r}")
        need_decimal(m, "model", "timeout_seconds", Decimal(0), strict=True)
        need_int(b, "budget", "max_symbols_per_run", 1)
        need_int(b, "budget", "max_tokens_per_run", 1)
        need_int(r, "retry", "transport_retries", 0)
        need_int(r, "retry", "validation_retries", 0)
        if not isinstance(p.currency, str) or len(p.currency) != 3 or not p.currency.isupper():
            errors.append(f"pricing.currency must be a 3-letter code, got {p.currency!r}")
        for name in (
            "input_per_mtok",
            "output_per_mtok",
            "cache_write_per_mtok",
            "cache_read_per_mtok",
        ):
            need_decimal(p, "pricing", name, Decimal(0), strict=False)
        return errors

    def canonical(self) -> dict[str, Any]:
        return canonical(self)

    def config_hash(self) -> str:
        return canonical_hash(self.canonical())

    @classmethod
    def from_mapping(cls, data: Any) -> AnalystConfig:
        top = _exact_keys(data, "config", {"model", "budget", "retry", "pricing"})
        model = top["model"]
        if isinstance(model, Mapping):
            for key in SAMPLING_KEYS:
                if key in model:
                    raise AnalystConfigError(f"model.{key} {SAMPLING_EXPLANATION}")
        return cls(
            model=_table(ModelConfig, model, "model"),
            budget=_table(BudgetConfig, top["budget"], "budget"),
            retry=_table(RetryConfig, top["retry"], "retry"),
            pricing=_table(PricingConfig, top["pricing"], "pricing"),
        )


def _exact_keys(data: Any, name: str, expected: set[str]) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise AnalystConfigError(f"{name} must be a table of key = value pairs")
    missing = sorted(expected - set(data))
    unknown = sorted(set(data) - expected)
    errors = []
    if missing:
        errors.append(f"{name}: missing keys: {', '.join(missing)}")
    if unknown:
        errors.append(f"{name}: unknown keys: {', '.join(unknown)}")
    if errors:
        raise AnalystConfigError("; ".join(errors))
    return data


def _table(cls: type, data: Any, name: str) -> Any:
    values = _exact_keys(data, name, {f.name for f in fields(cls)})
    kwargs = {}
    for f in fields(cls):
        value = values[f.name]
        if (
            f.type in ("Decimal", Decimal)
            and isinstance(value, int)
            and not isinstance(value, bool)
        ):
            value = Decimal(value)  # TOML integers (timeout_seconds = 120) become Decimal
        kwargs[f.name] = value
    return cls(**kwargs)


def load_config(path: str | Path) -> AnalystConfig:
    """Load and validate the analyst config from a TOML file."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise AnalystConfigError(f"analyst config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise AnalystConfigError(f"analyst config is not valid TOML: {exc}") from exc
    return AnalystConfig.from_mapping(data)
