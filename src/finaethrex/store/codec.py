"""Conversions between Python values and their stored text form.

* Decimals are stored as plain-notation text and read back as the identical Decimal,
  same digits, same scale (``Decimal("1.10")`` stays ``Decimal("1.10")``). Floats are
  rejected: money never passes through binary floating point.
* Timestamps must be timezone-aware. They are converted to UTC and stored in one fixed
  format, so text order is time order. Naive datetimes are rejected.
* JSON is canonical (sorted keys, no whitespace). Decimals inside it are stored as
  ``{"$decimal": "1.10"}`` and decoded back to Decimal; NaN and infinity are rejected.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

DECIMAL_TAG = "$decimal"


class CodecError(ValueError):
    """A value cannot be stored faithfully."""


def encode_decimal(value: Any, name: str) -> str:
    if not isinstance(value, Decimal):
        raise CodecError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise CodecError(f"{name} must be finite, got {value}")
    text = format(value, "f")
    # Plain notation loses a positive exponent (Decimal("1E+2") -> "100"), which would
    # change the value's identity and therefore any hash computed from it.
    if Decimal(text).as_tuple() != value.as_tuple():
        raise CodecError(f"{name}={value} cannot be stored exactly; use plain notation")
    return text


def encode_optional_decimal(value: Any, name: str) -> str | None:
    return None if value is None else encode_decimal(value, name)


def decode_decimal(text: str) -> Decimal:
    return Decimal(text)


def decode_optional_decimal(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)


def encode_ts(value: Any, name: str) -> str:
    if not isinstance(value, datetime):
        raise CodecError(f"{name} must be a datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise CodecError(f"{name} must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def decode_ts(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise CodecError(f"stored timestamp {text!r} has no timezone")
    return value.astimezone(UTC)


def decode_optional_ts(text: str | None) -> datetime | None:
    return None if text is None else decode_ts(text)


def encode_date(value: Any, name: str) -> str:
    """A calendar date as YYYY-MM-DD. A datetime is refused: it is not a date."""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise CodecError(f"{name} must be a date, got {type(value).__name__}")
    return value.isoformat()


def decode_date(text: str) -> date:
    return date.fromisoformat(text)


def _to_jsonable(value: Any, name: str) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CodecError(f"{name} contains a non-finite float")
        return value
    if isinstance(value, Decimal):
        return {DECIMAL_TAG: encode_decimal(value, name)}
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CodecError(f"{name} has a non-string key {key!r}")
            out[key] = _to_jsonable(item, f"{name}.{key}")
        if set(out) == {DECIMAL_TAG}:
            raise CodecError(f"{name} uses the reserved key {DECIMAL_TAG!r}")
        return out
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item, f"{name}[{i}]") for i, item in enumerate(value)]
    raise CodecError(f"{name} contains a {type(value).__name__}, which JSON cannot hold")


def encode_json(value: Any, name: str) -> str:
    return json.dumps(
        _to_jsonable(value, name), sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _decode_object(obj: dict[str, Any]) -> Any:
    if set(obj) == {DECIMAL_TAG}:
        return Decimal(obj[DECIMAL_TAG])
    return obj


def decode_json(text: str) -> Any:
    return json.loads(text, object_hook=_decode_object)
