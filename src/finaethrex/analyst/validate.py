"""Evidence pack validation: a pack is rejected whole, never repaired or truncated.

Nothing in a pack may be dated after ``as_of``. ``as_of`` is a calendar date and
timestamps are compared in UTC: an item published at any time on ``as_of`` (UTC) is
allowed; one published at or after midnight UTC at the start of the next day is not.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.analyst.models import (
    EvidenceItem,
    EvidenceKind,
    EvidencePack,
    FundamentalsSnapshot,
    PriceSummary,
)
from finaethrex.markets import MarketError, check_listing

EVIDENCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
CURRENCY_RE = re.compile(r"[A-Z]{3}")
PENCE_CURRENCY = "GBX"
MAX_EVIDENCE_ITEMS = 40
MAX_EVIDENCE_CHARS = 8000  # per item; a longer item is rejected, never cut
MAX_SOURCE_CHARS = 200


class PackError(ValueError):
    """The evidence pack is invalid; no LLM call is made for it."""


def _is_date(value: Any) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _is_aware(value: Any) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _plain_value(value: Any, where: str) -> None:
    """Pack data must be JSON-safe and deterministic: no NaN, no unknown types."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PackError(f"{where} is not finite: {value!r}")
        return
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PackError(f"{where} is not finite: {value}")
        return
    if _is_date(value):
        return
    raise PackError(f"{where} has unsupported type {type(value).__name__}")


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PackError(f"{where} must be a mapping, got {type(value).__name__}")
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise PackError(f"{where} has a key that is not a non-empty string: {key!r}")
        _plain_value(item, f"{where}.{key}")
    return value


def _positive(value: Any, where: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise PackError(f"{where} must be a positive Decimal, got {value!r}")


def _optional_fraction(value: Any, where: str) -> None:
    if value is None:
        return
    if not isinstance(value, float) or not math.isfinite(value):
        raise PackError(f"{where} must be a finite float or None, got {value!r}")


def _check_price(price: Any, as_of: date) -> None:
    if not isinstance(price, PriceSummary):
        raise PackError(f"price must be a PriceSummary, got {type(price).__name__}")
    if not _is_date(price.last_date):
        raise PackError("price.last_date must be a date")
    if price.last_date > as_of:
        raise PackError(f"price.last_date {price.last_date} is after as_of {as_of}")
    for name in ("last_close", "high_52w", "low_52w"):
        _positive(getattr(price, name), f"price.{name}")
    if not price.low_52w <= price.last_close <= price.high_52w:
        raise PackError(
            f"price.last_close {price.last_close} is outside the 52-week range "
            f"{price.low_52w}-{price.high_52w}"
        )
    _optional_fraction(price.change_1m, "price.change_1m")
    _optional_fraction(price.change_12m, "price.change_12m")


def _check_fundamentals(items: Any, as_of: date) -> None:
    if not isinstance(items, tuple):
        raise PackError("fundamentals must be a tuple of FundamentalsSnapshot")
    seen: set[date] = set()
    for i, f in enumerate(items):
        where = f"fundamentals[{i}]"
        if not isinstance(f, FundamentalsSnapshot):
            raise PackError(f"{where} is a {type(f).__name__}, not a FundamentalsSnapshot")
        if not _is_date(f.published_on) or not _is_date(f.period_end):
            raise PackError(f"{where}: published_on and period_end must be dates")
        if f.published_on > as_of:
            raise PackError(f"{where} published_on {f.published_on} is after as_of {as_of}")
        if f.period_end > f.published_on:
            raise PackError(f"{where} period_end {f.period_end} is after its published_on")
        if f.published_on in seen:
            raise PackError(f"{where}: two snapshots share published_on {f.published_on}")
        seen.add(f.published_on)
        if not isinstance(f.debt_assumed_zero, bool):
            raise PackError(f"{where}.debt_assumed_zero must be True or False")
        values = _mapping(f.values, f"{where}.values")
        for key, value in values.items():
            if value is not None and not isinstance(value, Decimal):
                raise PackError(f"{where}.values.{key} must be a Decimal or None")


def evidence_item_fault(item: Any, where: str = "evidence item") -> str | None:
    """Why one evidence item would be refused on its own, or None. Duplicate ids and the
    as_of cut depend on the whole pack and are checked by :func:`check_pack`. The
    importer runs this on every story, so a story the analyst would refuse is skipped at
    import instead of stopping the analyst for the whole symbol."""
    if not isinstance(item, EvidenceItem):
        return f"{where} is a {type(item).__name__}, not an EvidenceItem"
    if not isinstance(item.id, str) or not EVIDENCE_ID_RE.fullmatch(item.id):
        return (
            f"{where}.id must be 1-64 characters of letters, digits and ._:- "
            f"(starting with a letter or digit), got {item.id!r}"
        )
    where = f"evidence {item.id!r}"
    if not isinstance(item.kind, EvidenceKind):
        return f"{where} kind must be an EvidenceKind, got {item.kind!r}"
    if not isinstance(item.source, str) or not item.source.strip():
        return f"{where} needs a source"
    if len(item.source) > MAX_SOURCE_CHARS:
        return f"{where} source is longer than {MAX_SOURCE_CHARS} characters"
    if not _is_aware(item.published_at):
        return f"{where} published_at must be a timezone-aware datetime"
    if not isinstance(item.text, str) or not item.text.strip():
        return f"{where} has no text"
    if len(item.text) > MAX_EVIDENCE_CHARS:
        return f"{where} text is {len(item.text)} characters, more than {MAX_EVIDENCE_CHARS}"
    return None


def _check_evidence(items: Any, as_of: date) -> None:
    if not isinstance(items, tuple):
        raise PackError("evidence must be a tuple of EvidenceItem")
    if len(items) > MAX_EVIDENCE_ITEMS:
        raise PackError(f"{len(items)} evidence items, more than {MAX_EVIDENCE_ITEMS}")
    cutoff = datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC) + timedelta(days=1)
    seen: set[str] = set()
    for i, item in enumerate(items):
        fault = evidence_item_fault(item, f"evidence[{i}]")
        if fault is not None:
            raise PackError(fault)
        if item.id in seen:
            raise PackError(f"evidence id {item.id!r} appears more than once")
        seen.add(item.id)
        if item.published_at >= cutoff:
            raise PackError(
                f"evidence {item.id!r} was published at {item.published_at.isoformat()}, "
                f"after as_of {as_of}"
            )


def _check_market_rank(rank: Any, eligible: Any) -> None:
    if rank is None and eligible is None:
        return
    for name, value in (("market_rank", rank), ("market_eligible", eligible)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise PackError(f"{name} must be a whole number of at least 1, got {value!r}")
    if rank > eligible:
        raise PackError(f"market_rank {rank} is past the {eligible} eligible in the market")


def check_pack(pack: Any) -> EvidencePack:
    """Return ``pack`` if it is valid; raise :class:`PackError` with the first problem."""
    if not isinstance(pack, EvidencePack):
        raise PackError(f"expected an EvidencePack, got {type(pack).__name__}")
    if not isinstance(pack.symbol, str) or not pack.symbol.strip():
        raise PackError("symbol must be a non-empty string")
    try:
        check_listing(pack.symbol, pack.market, pack.currency, "pack")
    except MarketError as exc:
        raise PackError(str(exc)) from None
    if pack.currency == PENCE_CURRENCY:
        raise PackError("currency cannot be GBX: prices must be in pounds (GBP)")
    if not isinstance(pack.currency, str) or not CURRENCY_RE.fullmatch(pack.currency):
        raise PackError(f"currency must be a 3-letter code, got {pack.currency!r}")
    if not _is_date(pack.as_of):
        raise PackError("as_of must be a date")
    scores = _mapping(pack.scores, "scores")
    for key, value in scores.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PackError(f"scores.{key} must be a number")
    raw = _mapping(pack.raw_values, "raw_values")
    for key, value in raw.items():
        if _is_date(value) and value > pack.as_of:
            raise PackError(f"raw_values.{key} {value} is after as_of {pack.as_of}")
    _check_market_rank(pack.market_rank, pack.market_eligible)
    _check_price(pack.price, pack.as_of)
    _check_fundamentals(pack.fundamentals, pack.as_of)
    _check_evidence(pack.evidence, pack.as_of)
    if not pack.evidence:
        raise PackError("the pack has no evidence items: there is nothing to cite")
    return pack
