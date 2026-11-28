"""The answer schema and its strict parser.

The schema has exactly six fields: verdict, confidence, thesis, invalidation, key_risks
and evidence_ids. There is no field for quantity, price, stop or target. Any other key
is rejected; a key that looks like a trade instruction is rejected with its own reason,
``trade_field``, so the log shows that the model tried to size or price a trade.

The JSON schema is also sent to the API (structured outputs), which constrains the
shape. The API cannot express lengths, ranges or "this id is in the pack", and a
refusal or truncation can break the shape anyway, so this parser is the real check:
it runs on the raw text of every answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from decimal import Decimal
from typing import Any

from finaethrex.analyst.models import VERDICTS, FailureReason, Mode, Verdict

FIELDS = ("verdict", "confidence", "thesis", "invalidation", "key_risks", "evidence_ids")
MAX_THESIS_SENTENCES = 3
MAX_THESIS_CHARS = 800
MAX_INVALIDATION_CHARS = 600
MAX_RISKS = 8
MAX_RISK_CHARS = 300

# Words that mean the answer is trying to size, price or time a trade. Keys are split
# into words (snake_case, camelCase, kebab-case) and compared case-insensitively.
TRADE_WORDS = frozenset(
    {
        "qty",
        "quantity",
        "shares",
        "units",
        "lots",
        "size",
        "sizing",
        "position",
        "allocation",
        "weight",
        "notional",
        "amount",
        "price",
        "entry",
        "exit",
        "limit",
        "stop",
        "stoploss",
        "target",
        "takeprofit",
        "tp",
        "sl",
        "leverage",
    }
)

_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
_WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])")


class Rejected(ValueError):
    """The answer is not a valid verdict. No verdict is produced from it."""

    def __init__(self, reason: FailureReason, detail: str) -> None:
        super().__init__(f"{reason.value}: {detail}")
        self.reason = reason
        self.detail = detail


def json_schema(mode: Mode) -> dict[str, Any]:
    """The schema sent to the API for ``mode``. Built fresh each call: never mutated."""
    return {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": list(VERDICTS[mode])},
            "confidence": {"type": "number"},
            "thesis": {"type": "string"},
            "invalidation": {"type": "string"},
            "key_risks": {"type": "array", "items": {"type": "string"}},
            "evidence_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
        "required": list(FIELDS),
        "additionalProperties": False,
    }


def is_trade_field(key: str) -> bool:
    words = {w.lower() for w in _WORD_SPLIT.split(key) if w}
    joined = re.sub(r"[^a-z0-9]", "", key.lower())
    return bool(words & TRADE_WORDS) or joined in TRADE_WORDS


def count_sentences(text: str) -> int:
    """Sentence-ending punctuation followed by a space or the end. Counts high, not low:
    "U.K. sales rose." is two, which errs towards rejecting."""
    stripped = text.strip()
    if not stripped:
        return 0
    count = len(_SENTENCE_END.findall(stripped))
    if stripped[-1] not in ".!?":
        count += 1  # a last sentence with no closing punctuation
    return count


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise Rejected(FailureReason.UNPARSEABLE, f"key {key!r} appears more than once")
        out[key] = value
    return out


def _no_constants(name: str) -> Any:
    raise Rejected(FailureReason.UNPARSEABLE, f"{name} is not valid JSON")


def _text(data: dict[str, Any], name: str, max_chars: int) -> str:
    value = data[name]
    if not isinstance(value, str):
        raise Rejected(FailureReason.WRONG_TYPE, f"{name} must be a string")
    if not value.strip():
        raise Rejected(FailureReason.EMPTY_TEXT, f"{name} is empty")
    if len(value) > max_chars:
        raise Rejected(
            FailureReason.TEXT_TOO_LONG, f"{name} is {len(value)} characters, max {max_chars}"
        )
    return value


def _strings(data: dict[str, Any], name: str) -> list[str]:
    value = data[name]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Rejected(FailureReason.WRONG_TYPE, f"{name} must be a list of strings")
    return value


def parse_answer(text: str, mode: Mode, evidence_ids: Collection[str]) -> Verdict:
    """Parse and validate one answer; raise :class:`Rejected` with the first problem."""
    try:
        data = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_float=Decimal,
            parse_constant=_no_constants,
        )
    except json.JSONDecodeError as exc:
        raise Rejected(FailureReason.UNPARSEABLE, f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise Rejected(FailureReason.UNPARSEABLE, f"expected an object, got {type(data).__name__}")

    trade = sorted(k for k in data if is_trade_field(k))
    if trade:
        raise Rejected(FailureReason.TRADE_FIELD, f"fields not allowed: {', '.join(trade)}")
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        raise Rejected(FailureReason.UNKNOWN_FIELD, f"unknown fields: {', '.join(unknown)}")
    missing = [f for f in FIELDS if f not in data]
    if missing:
        raise Rejected(FailureReason.MISSING_FIELD, f"missing fields: {', '.join(missing)}")

    verdict = data["verdict"]
    if not isinstance(verdict, str):
        raise Rejected(FailureReason.WRONG_TYPE, "verdict must be a string")
    if verdict not in VERDICTS[mode]:
        allowed = " or ".join(VERDICTS[mode])
        raise Rejected(
            FailureReason.VERDICT_NOT_ALLOWED,
            f"verdict {verdict!r} is not allowed in mode {mode.value!r} ({allowed})",
        )

    confidence = data["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, Decimal)):
        raise Rejected(FailureReason.WRONG_TYPE, "confidence must be a number")
    confidence = Decimal(confidence)
    if not Decimal(0) <= confidence <= Decimal(1):
        raise Rejected(
            FailureReason.CONFIDENCE_OUT_OF_RANGE, f"confidence {confidence} is not in 0..1"
        )
    confidence = Decimal(format(confidence, "f"))  # plain notation: 5E-1 -> 0.5

    thesis = _text(data, "thesis", MAX_THESIS_CHARS)
    sentences = count_sentences(thesis)
    if sentences > MAX_THESIS_SENTENCES:
        raise Rejected(
            FailureReason.THESIS_TOO_LONG,
            f"thesis has {sentences} sentences, max {MAX_THESIS_SENTENCES}",
        )
    invalidation = _text(data, "invalidation", MAX_INVALIDATION_CHARS)

    risks = _strings(data, "key_risks")
    if not risks:
        raise Rejected(FailureReason.EMPTY_TEXT, "key_risks is empty")
    if len(risks) > MAX_RISKS:
        raise Rejected(FailureReason.TOO_MANY_ITEMS, f"{len(risks)} key_risks, max {MAX_RISKS}")
    for i, risk in enumerate(risks):
        if not risk.strip():
            raise Rejected(FailureReason.EMPTY_TEXT, f"key_risks[{i}] is empty")
        if len(risk) > MAX_RISK_CHARS:
            raise Rejected(
                FailureReason.TEXT_TOO_LONG, f"key_risks[{i}] is longer than {MAX_RISK_CHARS}"
            )

    ids = _strings(data, "evidence_ids")
    if not ids:
        raise Rejected(FailureReason.NO_EVIDENCE_IDS, "evidence_ids is empty")
    if len(set(ids)) != len(ids):
        raise Rejected(FailureReason.DUPLICATE_EVIDENCE_ID, "evidence_ids has duplicates")
    unknown_ids = [i for i in ids if i not in evidence_ids]
    if unknown_ids:
        raise Rejected(
            FailureReason.UNKNOWN_EVIDENCE_ID,
            f"evidence ids not in the pack: {', '.join(repr(i) for i in unknown_ids)}",
        )

    return Verdict(
        verdict=verdict,
        confidence=confidence,
        thesis=thesis,
        invalidation=invalidation,
        key_risks=tuple(risks),
        evidence_ids=tuple(ids),
    )
