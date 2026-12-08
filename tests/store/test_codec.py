"""Money as text, read back as the identical Decimal; timestamps as UTC; JSON with Decimals."""

import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from finaethrex.store.codec import (
    CodecError,
    decode_decimal,
    decode_json,
    decode_ts,
    encode_decimal,
    encode_json,
    encode_ts,
)
from tests.store.helpers import at, build_approved, send


@pytest.mark.parametrize(
    "text",
    ["1.10", "100.00", "0", "0.00", "-3", "-0.5", "0.0000001", "123456789012345678901234.5678"],
)
def test_decimal_round_trip_keeps_digits_and_scale(text):
    value = Decimal(text)
    stored = encode_decimal(value, "x")
    back = decode_decimal(stored)
    assert back.as_tuple() == value.as_tuple()
    assert str(back) == str(value)
    assert "E" not in stored


@pytest.mark.parametrize(
    "value",
    [1.1, 1, True, "1.10", None, Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_non_decimal_or_non_finite_money_is_refused(value):
    with pytest.raises(CodecError):
        encode_decimal(value, "price")


def test_decimal_with_positive_exponent_is_refused():
    """Decimal("1E+2") would come back as Decimal("100"), a different value for hashing."""
    with pytest.raises(CodecError, match="plain notation"):
        encode_decimal(Decimal("1E+2"), "price")


def test_naive_timestamp_is_refused():
    with pytest.raises(CodecError, match="timezone-aware"):
        encode_ts(datetime(2026, 11, 23, 9, 0), "t")


def test_non_utc_timestamp_is_stored_as_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    stored = encode_ts(datetime(2026, 11, 23, 14, 30, tzinfo=ist), "t")
    assert stored == "2026-11-23T09:00:00.000000+00:00"
    back = decode_ts(stored)
    assert back == datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
    assert back.tzinfo is UTC


def test_stored_timestamps_sort_as_text_in_time_order():
    times = [at(0), at(0.000001), at(59.5), at(3600), at(-86400)]
    stored = [encode_ts(t, "t") for t in times]
    assert sorted(stored) == [encode_ts(t, "t") for t in sorted(times)]


def test_json_round_trips_decimals():
    value = {"price": Decimal("1.10"), "nested": [Decimal("-0.001"), 2, "x", None, True, 0.5]}
    assert decode_json(encode_json(value, "v")) == value
    assert str(decode_json(encode_json(value, "v"))["price"]) == "1.10"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"x": float("nan")}, "non-finite"),
        ({"x": float("inf")}, "non-finite"),
        ({1: "x"}, "non-string key"),
        ({"$decimal": "1"}, "reserved key"),
        ({"x": object()}, "JSON cannot hold"),
        ({"x": Decimal("NaN")}, "finite"),
    ],
)
def test_json_refuses_what_it_cannot_store_faithfully(value, message):
    with pytest.raises(CodecError, match=message):
        encode_json(value, "v")


# The database's own CHECKs catch bad values written around the Store ---------------------


@pytest.mark.parametrize(
    "price",
    ["1e5", "abc", "", "1.2.3", "-1.00", ".5", "5.", " 5", 1.5, 5, b"5"],
)
def test_database_refuses_malformed_money(store, conn, price):
    order = send(store, build_approved(store))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(
            "INSERT INTO fills (order_id, broker_fill_id, qty, price, fee, currency, side, leg,"
            " filled_at) VALUES (?, 'f', 1, ?, '0', 'GBP', 'buy', 'entry',"
            " '2026-11-23T10:00:00.000000+00:00')",
            (order.id, price),
        )


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-11-23T10:00:00+00:00",
        "2026-11-23T10:00:00.000000",
        "2026-11-23T10:00:00.000000+01:00",
        "2026-11-23 10:00:00.000000+00:00",
        "2026-11-23T10:00:00.000000Z",
    ],
)
def test_database_refuses_non_canonical_timestamps(conn, stamp):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO runs (started_at, status) VALUES (?, 'running')", (stamp,))


def test_database_allows_negative_cash(store):
    snap = store.add_snapshot(
        taken_at=at(0),
        currency="GBP",
        cash=Decimal("-12.50"),
        equity=Decimal("0"),
        positions=(),
        markets={},
    )
    assert str(snap.cash) == "-12.50"
