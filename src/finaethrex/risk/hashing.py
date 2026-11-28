"""Canonical hashing of orders and limits.

Every value is tagged with its type, so ``Decimal("100")``, ``Decimal("100.0")``,
``100`` and ``"100"`` all hash differently: a verdict is bound to the exact order.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from decimal import Decimal
from typing import Any


def canonical(value: Any) -> Any:
    """Convert a value into a JSON-safe, type-tagged structure."""
    if value is None:
        return None
    if isinstance(value, bool):
        return {"bool": value}
    if isinstance(value, int):
        return {"int": str(value)}
    if isinstance(value, Decimal):
        return {"decimal": str(value)}
    if isinstance(value, str):
        return {"str": value}
    if isinstance(value, float):
        return {"float": repr(value)}
    if is_dataclass(value) and not isinstance(value, type):
        return {"fields": {f.name: canonical(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, Mapping):
        return {"fields": {str(k): canonical(v) for k, v in value.items()}}
    if isinstance(value, (list, tuple)):
        return {"seq": [canonical(v) for v in value]}
    kind = f"{type(value).__module__}.{type(value).__qualname__}"
    return {"other": f"{kind}:{value!r}"}


def _digest(value: Any) -> str:
    payload = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def order_hash(order: Any) -> str:
    """SHA-256 of the exact order. An ``Order`` and a mapping with the same fields match."""
    return _digest(order)


def limits_hash(limits: Any) -> str:
    return _digest(limits)


def account_hash(account: Any) -> str:
    return _digest(account)
