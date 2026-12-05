"""The answer parser: every way an answer is rejected, and what a valid one gives."""

import json
from decimal import Decimal

import pytest

from finaethrex.analyst import FailureReason, Mode, Rejected, Verdict, parse_answer
from finaethrex.analyst.schema import (
    FIELDS,
    MAX_RISK_CHARS,
    MAX_RISKS,
    MAX_THESIS_CHARS,
    count_sentences,
    is_trade_field,
    json_schema,
)

IDS = {"n1", "f1", "e1"}
GOOD = {
    "verdict": "buy",
    "confidence": 0.75,
    "thesis": "Margins are rising. The order book is at a record.",
    "invalidation": "Guidance is cut.",
    "key_risks": ["Execution"],
    "evidence_ids": ["n1", "e1"],
}


def answer(**changes) -> str:
    data = dict(GOOD)
    for key, value in changes.items():
        if value is DROP:
            del data[key]
        else:
            data[key] = value
    return json.dumps(data)


DROP = object()


def reason(text: str, mode: Mode = Mode.NEW, ids=IDS) -> FailureReason:
    with pytest.raises(Rejected) as info:
        parse_answer(text, mode, ids)
    return info.value.reason


def test_a_valid_answer_gives_a_verdict():
    v = parse_answer(answer(), Mode.NEW, IDS)
    assert v == Verdict(
        verdict="buy",
        confidence=Decimal("0.75"),
        thesis=GOOD["thesis"],
        invalidation="Guidance is cut.",
        key_risks=("Execution",),
        evidence_ids=("n1", "e1"),
    )


def test_the_verdict_type_has_no_trade_fields():
    names = set(Verdict.__dataclass_fields__)
    assert names == set(FIELDS)
    assert not any(is_trade_field(n) for n in names)


@pytest.mark.parametrize(
    ("mode", "verdict"),
    [(Mode.NEW, "buy"), (Mode.NEW, "avoid"), (Mode.REVIEW, "hold"), (Mode.REVIEW, "sell")],
)
def test_each_mode_allows_its_two_verdicts(mode, verdict):
    assert parse_answer(answer(verdict=verdict), mode, IDS).verdict == verdict


@pytest.mark.parametrize(
    ("mode", "verdict"),
    [
        (Mode.NEW, "sell"),
        (Mode.NEW, "hold"),
        (Mode.REVIEW, "buy"),
        (Mode.REVIEW, "avoid"),
        (Mode.NEW, "Buy"),  # exact, lower case only
        (Mode.NEW, "strong buy"),
        (Mode.NEW, ""),
    ],
)
def test_a_verdict_outside_the_mode_is_rejected(mode, verdict):
    assert reason(answer(verdict=verdict), mode) is FailureReason.VERDICT_NOT_ALLOWED


@pytest.mark.parametrize(
    "text",
    [
        "",
        "buy",
        "I think XYZ is a buy.",
        '{"verdict": "buy"',  # cut off
        "[]",
        '"buy"',
        "null",
        '{"verdict": "buy", "verdict": "avoid", "confidence": 0.5}',  # duplicate key
        answer(confidence=None).replace("null", "NaN"),
        answer(confidence=None).replace("null", "Infinity"),
    ],
)
def test_unparseable(text):
    assert reason(text) is FailureReason.UNPARSEABLE


@pytest.mark.parametrize(
    "field",
    [
        "quantity",
        "qty",
        "shares",
        "position_size",
        "positionSize",
        "price",
        "entry_price",
        "limitPrice",
        "stop",
        "stop_loss",
        "stopLoss",
        "target",
        "price_target",
        "take_profit",
        "takeProfit",
        "allocation",
        "weight",
        "notional",
        "QUANTITY",
    ],
)
def test_a_trade_field_is_rejected_with_its_own_reason(field):
    assert reason(answer(**{field: 100})) is FailureReason.TRADE_FIELD


def test_a_trade_field_is_reported_even_alongside_unknown_fields():
    assert reason(answer(sector="x", stop=1)) is FailureReason.TRADE_FIELD


@pytest.mark.parametrize("field", ["sector", "rationale", "verdict_reason", "notes"])
def test_an_unknown_field_is_rejected(field):
    assert reason(answer(**{field: "x"})) is FailureReason.UNKNOWN_FIELD


@pytest.mark.parametrize("field", FIELDS)
def test_every_field_is_required(field):
    assert reason(answer(**{field: DROP})) is FailureReason.MISSING_FIELD


@pytest.mark.parametrize(
    "changes",
    [
        {"verdict": 1},
        {"confidence": "0.8"},
        {"confidence": True},
        {"confidence": None},
        {"thesis": 3},
        {"invalidation": ["x"]},
        {"key_risks": "one risk"},
        {"key_risks": [1]},
        {"evidence_ids": "n1"},
        {"evidence_ids": [{"id": "n1"}]},
    ],
)
def test_wrong_types(changes):
    assert reason(answer(**changes)) is FailureReason.WRONG_TYPE


@pytest.mark.parametrize("value", [-0.01, 1.01, 2, -1, 1e9])
def test_confidence_outside_zero_to_one(value):
    assert reason(answer(confidence=value)) is FailureReason.CONFIDENCE_OUT_OF_RANGE


@pytest.mark.parametrize(("value", "expected"), [(0, "0"), (1, "1"), (0.5, "0.5"), (5e-1, "0.5")])
def test_confidence_bounds_are_inclusive_and_stored_plain(value, expected):
    text = answer(confidence=value)
    assert str(parse_answer(text, Mode.NEW, IDS).confidence) == expected


def test_confidence_in_exponent_notation_is_stored_plain():
    text = answer().replace('"confidence": 0.75', '"confidence": 7.5E-1')
    assert str(parse_answer(text, Mode.NEW, IDS).confidence) == "0.75"


@pytest.mark.parametrize(
    "changes",
    [
        {"thesis": ""},
        {"thesis": "   "},
        {"invalidation": ""},
        {"key_risks": []},
        {"key_risks": ["Execution", " "]},
    ],
)
def test_empty_text(changes):
    assert reason(answer(**changes)) is FailureReason.EMPTY_TEXT


@pytest.mark.parametrize(
    "thesis",
    [
        "One. Two. Three. Four.",
        "Margins rose! Orders rose? Debt fell. Cash rose.",
        "One. Two. Three. And a fourth without a full stop",
    ],
)
def test_a_thesis_over_three_sentences_is_rejected(thesis):
    assert reason(answer(thesis=thesis)) is FailureReason.THESIS_TOO_LONG


@pytest.mark.parametrize(
    "thesis",
    [
        "Margins rose to 14.1% and the order book is at 1.1 billion pounds.",
        "One. Two. Three.",
        "One. Two. Three without a full stop",
    ],
)
def test_up_to_three_sentences_is_fine(thesis):
    assert parse_answer(answer(thesis=thesis), Mode.NEW, IDS).thesis == thesis


def test_sentence_count():
    assert count_sentences("") == 0
    assert count_sentences("No full stop") == 1
    assert count_sentences("Revenue grew 3.5% in the U.K. market.") == 2  # errs high
    assert count_sentences("Really?! Yes.") == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"thesis": "x" * (MAX_THESIS_CHARS + 1)},
        {"invalidation": "x" * 601},
        {"key_risks": ["x" * (MAX_RISK_CHARS + 1)]},
    ],
)
def test_text_too_long(changes):
    assert reason(answer(**changes)) is FailureReason.TEXT_TOO_LONG


def test_too_many_risks():
    risks = [f"Risk {i}" for i in range(MAX_RISKS + 1)]
    assert reason(answer(key_risks=risks)) is FailureReason.TOO_MANY_ITEMS


def test_no_evidence_ids():
    assert reason(answer(evidence_ids=[])) is FailureReason.NO_EVIDENCE_IDS


def test_duplicate_evidence_ids():
    assert reason(answer(evidence_ids=["n1", "n1"])) is FailureReason.DUPLICATE_EVIDENCE_ID


@pytest.mark.parametrize("ids", [["n9"], ["n1", "n9"], ["N1"], [" n1"], ["SYSTEM"]])
def test_an_evidence_id_not_in_the_pack_is_rejected(ids):
    assert reason(answer(evidence_ids=ids)) is FailureReason.UNKNOWN_EVIDENCE_ID


def test_the_rejection_carries_a_detail():
    with pytest.raises(Rejected, match="n9") as info:
        parse_answer(answer(evidence_ids=["n9"]), Mode.NEW, IDS)
    assert "not in the pack" in info.value.detail


# the schema sent to the API ---------------------------------------------------------


@pytest.mark.parametrize("mode", list(Mode))
def test_the_api_schema_matches_the_parser(mode):
    schema = json_schema(mode)
    assert tuple(schema["required"]) == FIELDS
    assert set(schema["properties"]) == set(FIELDS)
    assert schema["additionalProperties"] is False
    assert schema["properties"]["verdict"]["enum"] == list(
        {"new": ("buy", "avoid"), "review": ("hold", "sell")}[mode.value]
    )


def test_the_api_schema_uses_only_supported_keywords():
    """Structured outputs reject maxLength, maxItems, minimum and maximum (400)."""
    text = json.dumps([json_schema(m) for m in Mode])
    for unsupported in ("maxLength", "minLength", "maxItems", "minimum", "maximum"):
        assert unsupported not in text


# every fault, not only the first -------------------------------------------------------


def faults(text: str, mode: Mode = Mode.NEW, ids=IDS) -> list[FailureReason]:
    from finaethrex.analyst.schema import answer_faults

    verdict, found = answer_faults(text, mode, ids)
    assert (verdict is None) == bool(found)
    return [f.reason for f in found]


def test_every_fault_behind_a_long_thesis_is_found():
    text = answer(
        thesis="One. Two. Three. Four.",
        key_risks=["x"] * (MAX_RISKS + 1),
        evidence_ids=["n1", "zz"],
    )
    assert faults(text) == [
        FailureReason.THESIS_TOO_LONG,
        FailureReason.TOO_MANY_ITEMS,
        FailureReason.UNKNOWN_EVIDENCE_ID,
    ]


def test_the_first_fault_is_still_the_one_parse_answer_raises():
    text = answer(thesis="One. Two. Three. Four.", evidence_ids=[])
    assert faults(text)[0] is reason(text) is FailureReason.THESIS_TOO_LONG


def test_a_valid_answer_has_no_faults():
    assert faults(answer()) == []


def test_a_structural_fault_stops_the_checks():
    assert faults("not json") == [FailureReason.UNPARSEABLE]
    assert faults(answer(stop_loss=1)) == [FailureReason.TRADE_FIELD]


# huge numbers -----------------------------------------------------------------------------


def guard_format(monkeypatch):
    """Fail the test if the parser writes out a number with a huge exponent in full."""
    from finaethrex.analyst import schema

    def safe(value, spec):
        if isinstance(value, Decimal) and abs(value.as_tuple().exponent) > 1000:
            raise AssertionError(f"wrote out {value!r} in full")
        return format(value, spec)

    monkeypatch.setattr(schema, "format", safe, raising=False)


@pytest.mark.parametrize("number", ["1E+999999999", "1E-999999999", "-1E+999999999"])
def test_a_confidence_with_a_huge_exponent_is_a_fault_not_a_crash(monkeypatch, number):
    guard_format(monkeypatch)
    text = answer().replace('"confidence": 0.75', f'"confidence": {number}')
    assert faults(text) == [FailureReason.CONFIDENCE_OUT_OF_RANGE]


def test_a_confidence_with_thousands_of_digits_is_a_fault_not_a_crash():
    text = answer().replace('"confidence": 0.75', '"confidence": ' + "9" * 5000)
    assert faults(text) == [FailureReason.UNPARSEABLE]
    assert reason(text) is FailureReason.UNPARSEABLE


def test_an_ordinary_long_confidence_still_parses():
    text = answer().replace('"confidence": 0.75', '"confidence": 0.3333333333333333')
    assert str(parse_answer(text, Mode.NEW, IDS).confidence) == "0.3333333333333333"
