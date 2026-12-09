"""The ledger's rules, loaded from ``config/ledger.toml``.

Every key is required and unknown keys are refused; nothing falls back to a default.
The ``[costs]`` table beside the rules is read and checked by :mod:`.costs`.
The hash of the rules goes with every set of results, so a result can be traced to the
rules that made it.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import fields
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from finaethrex.ledger.models import CONTEXT, Rules

COSTS_TABLE = "costs"


class LedgerConfigError(ValueError):
    """The ledger config is missing, incomplete or invalid."""


def rules_from_mapping(data: Any) -> Rules:
    if not isinstance(data, dict):
        raise LedgerConfigError("ledger config must be a table of key = value pairs")
    expected = {f.name for f in fields(Rules)}
    given = set(data) - {COSTS_TABLE}
    missing, unknown = sorted(expected - given), sorted(given - expected)
    errors = []
    if missing:
        errors.append(f"missing keys: {', '.join(missing)}")
    if unknown:
        errors.append(f"unknown keys: {', '.join(unknown)}")
    if errors:
        raise LedgerConfigError("; ".join(errors))
    values = {k: v for k, v in data.items() if k != COSTS_TABLE}
    pct = values["price_revision_pct"]
    if isinstance(pct, int) and not isinstance(pct, bool):
        values["price_revision_pct"] = Decimal(pct)
    try:
        return Rules(**values)
    except ValueError as exc:
        raise LedgerConfigError(str(exc)) from exc


def load_rules(path: str | Path) -> Rules:
    """Load and check the ledger rules from a TOML file."""
    return rules_from_mapping(read_config(path))


def read_config(path: str | Path) -> Any:
    """The parsed TOML file, decimals kept exact; every failure a LedgerConfigError."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise LedgerConfigError(f"ledger config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise LedgerConfigError(f"ledger config is not valid TOML: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise LedgerConfigError(f"ledger config is not UTF-8 text: {path}") from exc
    except OSError as exc:
        raise LedgerConfigError(f"ledger config cannot be read: {path}: {exc.strerror}") from exc
    return data


def _text(value: Any) -> str:
    """A value as text, with a Decimal normalised: 1, 1.0 and 1.00 are the same rule."""
    if isinstance(value, Decimal):
        with localcontext(CONTEXT):  # normalize() rounds to the context's precision
            return format(value.normalize(), "f")
    return str(value)


def rules_hash(rules: Rules) -> str:
    """SHA-256 of the rules as canonical JSON (every value as text, keys sorted)."""
    payload = {f.name: _text(getattr(rules, f.name)) for f in fields(Rules)}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
