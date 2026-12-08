"""Evidence pack validation: nothing dated after as_of, and nothing malformed."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from finaethrex.analyst import EvidenceItem, EvidenceKind, PackError, check_pack
from finaethrex.analyst.validate import MAX_EVIDENCE_CHARS, MAX_EVIDENCE_ITEMS
from tests.analyst.helpers import pack

P = pack("xyz")
AS_OF = P.as_of  # 2026-11-27
END_OF_AS_OF = datetime(2026, 11, 27, 23, 59, 59, 999999, tzinfo=UTC)


def item(**changes) -> EvidenceItem:
    return replace(P.evidence[0], **changes)


def with_item(**changes):
    return replace(P, evidence=(item(**changes), *P.evidence[1:]))


def rejected(p, match: str) -> None:
    with pytest.raises(PackError, match=match):
        check_pack(p)


def test_the_fixture_packs_are_valid():
    for name in ("xyz", "held", "injected"):
        assert check_pack(pack(name)) == pack(name)


# nothing dated after as_of ------------------------------------------------------------


def test_evidence_published_on_as_of_is_allowed():
    check_pack(with_item(published_at=END_OF_AS_OF))


def test_evidence_published_the_next_day_is_rejected():
    rejected(with_item(published_at=END_OF_AS_OF + timedelta(microseconds=1)), "after as_of")


def test_the_cutoff_is_in_utc():
    # 23:30 on as_of in New York is 04:30 UTC the next day: too late.
    new_york = timezone(timedelta(hours=-5))
    rejected(with_item(published_at=datetime(2026, 11, 27, 23, 30, tzinfo=new_york)), "after")
    # 00:30 on the next day in Paris is 23:30 UTC on as_of: allowed.
    paris = timezone(timedelta(hours=1))
    check_pack(with_item(published_at=datetime(2026, 11, 28, 0, 30, tzinfo=paris)))


def test_a_naive_timestamp_is_rejected():
    rejected(with_item(published_at=datetime(2026, 11, 20, 8, 0)), "timezone-aware")


def test_a_price_after_as_of_is_rejected():
    rejected(replace(P, price=replace(P.price, last_date=date(2026, 11, 30))), "after as_of")


def test_fundamentals_published_after_as_of_are_rejected():
    late = replace(P.fundamentals[0], published_on=date(2026, 11, 28))
    rejected(replace(P, fundamentals=(late,)), "after as_of")


def test_fundamentals_published_on_as_of_are_allowed():
    on_the_day = replace(P.fundamentals[0], published_on=AS_OF)
    check_pack(replace(P, fundamentals=(on_the_day,)))


def test_a_period_ending_after_it_was_published_is_rejected():
    odd = replace(P.fundamentals[0], period_end=date(2026, 4, 1))
    rejected(replace(P, fundamentals=(odd,)), "period_end")


def test_a_raw_value_date_after_as_of_is_rejected():
    rejected(replace(P, raw_values={"published": date(2026, 12, 1)}), "after as_of")


# malformed ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"id": ""}, "id must be"),
        ({"id": "has space"}, "id must be"),
        ({"id": '"><evidence id="x'}, "id must be"),
        ({"id": "-leading"}, "id must be"),
        ({"id": "x" * 65}, "id must be"),
        ({"kind": "tweet"}, "kind must be"),
        ({"source": " "}, "needs a source"),
        ({"source": "x" * 201}, "source is longer"),
        ({"text": ""}, "has no text"),
        ({"text": "  \n"}, "has no text"),
        ({"text": "x" * (MAX_EVIDENCE_CHARS + 1)}, "more than"),
    ],
)
def test_bad_evidence_item(changes, match):
    rejected(with_item(**changes), match)


def test_duplicate_evidence_ids_are_rejected():
    rejected(replace(P, evidence=(*P.evidence, item())), "more than once")


def test_too_many_evidence_items_are_rejected():
    many = tuple(item(id=f"n{i}") for i in range(MAX_EVIDENCE_ITEMS + 1))
    rejected(replace(P, evidence=many), "evidence items, more than")


def test_a_pack_with_no_evidence_is_rejected():
    rejected(replace(P, evidence=()), "nothing to cite")


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"symbol": ""}, "symbol"),
        ({"currency": "GBX"}, "GBX"),
        ({"currency": "gbp"}, "3-letter"),
        ({"as_of": datetime(2026, 11, 27)}, "as_of must be a date"),
        ({"scores": {"momentum": "high"}}, "must be a number"),
        ({"scores": {"momentum": True}}, "must be a number"),
        ({"scores": {"momentum": float("nan")}}, "not finite"),
        ({"raw_values": {"x": Decimal("NaN")}}, "not finite"),
        ({"raw_values": {"x": object()}}, "unsupported type"),
        ({"raw_values": {1: "x"}}, "key"),
        ({"evidence": [P.evidence[0]]}, "tuple"),
        ({"fundamentals": [P.fundamentals[0]]}, "tuple"),
        ({"price": None}, "PriceSummary"),
    ],
)
def test_bad_pack_fields(changes, match):
    rejected(replace(P, **changes), match)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"last_close": Decimal(0)}, "positive"),
        ({"last_close": 12.3}, "positive Decimal"),
        ({"last_close": Decimal("14")}, "outside the 52-week range"),
        ({"change_1m": float("inf")}, "finite float"),
        ({"change_12m": Decimal("0.1")}, "finite float"),
    ],
)
def test_bad_price(changes, match):
    rejected(replace(P, price=replace(P.price, **changes)), match)


def test_bad_fundamentals_values():
    odd = replace(P.fundamentals[0], values={"roe": 0.18})
    rejected(replace(P, fundamentals=(odd,)), "Decimal or None")


def test_two_fundamentals_snapshots_on_the_same_day_are_rejected():
    rejected(replace(P, fundamentals=(P.fundamentals[0],) * 2), "share published_on")


def test_not_a_pack():
    rejected({"symbol": "XYZ"}, "expected an EvidencePack")


def test_a_kind_must_be_the_enum_not_its_value():
    rejected(with_item(kind="news"), "kind must be")
    check_pack(with_item(kind=EvidenceKind.NEWS))


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"market": None}, "market None must be one of LSE, US"),
        ({"market": "NYSE"}, "market 'NYSE' must be one of LSE, US"),
        ({"market": "US", "currency": "USD"}, r"XYZ is a US symbol, so it must end in \.US"),
        ({"symbol": "XYZ.US", "market": "US"}, "US shares are priced in USD, not GBP"),
        ({"symbol": "XYZ.US"}, r"ends in \.US, so its market must be US, not LSE"),
    ],
)
def test_a_pack_whose_market_does_not_fit_its_symbol_is_rejected(changes, match):
    with pytest.raises(PackError, match=match):
        check_pack(replace(P, **changes))


def test_a_us_pack_in_dollars_is_valid():
    us = replace(P, symbol="XYZ.US", market="US", currency="USD")
    assert check_pack(us) is us


@pytest.mark.parametrize(
    ("rank", "eligible", "match"),
    [
        (3, None, "market_eligible must be a whole number"),
        (None, 9, "market_rank must be a whole number"),
        (0, 9, "market_rank must be a whole number"),
        (True, 9, "market_rank must be a whole number"),
        (10, 9, "market_rank 10 is past the 9 eligible"),
    ],
)
def test_a_bad_market_rank_is_rejected(rank, eligible, match):
    with pytest.raises(PackError, match=match):
        check_pack(replace(P, market_rank=rank, market_eligible=eligible))
