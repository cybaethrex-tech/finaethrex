"""T3b: a waiting order whose fill would break a limit is cancelled at the fill, and says
which limit. Offline: synthetic daily bars and rates."""

from __future__ import annotations

from dataclasses import replace

from finaethrex.trial.book import Status, gate_account, simulate_book
from finaethrex.trial.state import book_lines
from tests.trial.test_trial_t3 import (
    MON,
    SETUP,
    THU,
    TUE,
    WED,
    D,
    Data,
    bar,
    entry,
    run_end,
    upto,
)


def fills_tue(*symbols):
    """Each symbol: Monday's close at the reference, a fill at 99 on Tuesday's open,
    then quiet sessions far from the stop and the target."""
    return {
        s: [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "100", "101", "99", "100"),
            bar(THU, "100", "101", "99", "100"),
        ]
        for s in symbols
    }


def statuses(book):
    return [(t.entry.symbol, t.status, t.cancelled) for t in book.trades]


def test_an_eleventh_fill_is_cancelled_for_the_position_count():
    rich = replace(SETUP, starting_cash=D(100_000))
    symbols = [f"P{i:02}" for i in range(11)]
    placed = [entry(i + 1, s, run_id=1) for i, s in enumerate(symbols)]
    book = simulate_book(placed, Data(fills_tue(*symbols)), rich, upto(WED))
    assert [t.status for t in book.trades] == [Status.OPEN] * 10 + [Status.LIMIT_CANCELLED]
    assert book.trades[-1].cancelled == "cancelled: would break position count"


def test_a_us_fill_past_the_foreign_exposure_limit_is_cancelled():
    # 2 x 99 USD at 1.25 is about £160 a fill; 30% of about £1,000 is about £300
    placed = [entry(1, "UA", qty=2, market="US"), entry(2, "UB", qty=2, market="US")]
    book = simulate_book(placed, Data(fills_tue("UA", "UB")), SETUP, upto(WED))
    assert statuses(book) == [
        ("UA", Status.OPEN, None),
        ("UB", Status.LIMIT_CANCELLED, "cancelled: would break foreign exposure"),
    ]


def test_a_fill_that_would_leave_cash_under_the_buffer_is_cancelled_and_a_smaller_one_still_fills():
    # 3 x 99 x 1.006 is about £299 a fill: after two, about £402 is left; a third
    # would leave about £103, under 20% of about £1,000; one share (about £100) fits
    placed = [
        entry(1, "A", qty=3),
        entry(2, "B", qty=3),
        entry(3, "C", qty=3),
        entry(4, "SMALL", qty=1),
    ]
    book = simulate_book(placed, Data(fills_tue("A", "B", "C", "SMALL")), SETUP, upto(WED))
    assert statuses(book) == [
        ("A", Status.OPEN, None),
        ("B", Status.OPEN, None),
        ("C", Status.LIMIT_CANCELLED, "cancelled: would break cash buffer"),
        ("SMALL", Status.OPEN, None),
    ]
    assert book.cash == D(1000) - 7 * D(99) * D("1.006")


def test_every_broken_limit_is_named():
    rich = replace(SETUP, starting_cash=D(2000))
    symbols = [f"P{i:02}" for i in range(10)]
    placed = [entry(i + 1, s) for i, s in enumerate(symbols)]
    placed.append(entry(11, "UBIG", qty=8, market="US"))  # about £640, 11th position
    book = simulate_book(placed, Data(fills_tue(*symbols, "UBIG")), rich, upto(WED))
    assert book.trades[-1].cancelled == (
        "cancelled: would break position count, foreign exposure, cash buffer"
    )


def test_a_sale_before_the_fill_day_frees_the_slot_and_the_cash():
    rich = replace(SETUP, starting_cash=D(100_000))
    bars = fills_tue(*(f"P{i:02}" for i in range(10)))
    bars["P00"][2] = bar(WED, "105", "111", "104", "110")  # target on Wednesday
    bars["LATE"] = [
        bar(MON, "101", "101", "100", "100.5"),
        bar(TUE, "101", "102", "100.5", "101"),
        bar(WED, "101", "102", "100.5", "101"),
        bar(THU, "99", "101", "98", "100"),  # fills Thursday, after P00 was sold
    ]
    placed = [entry(i + 1, f"P{i:02}") for i in range(10)] + [entry(11, "LATE")]
    book = simulate_book(placed, Data(bars), rich, upto(THU))
    assert book.trades[0].status is Status.CLOSED
    assert book.trades[-1].status is Status.OPEN


def test_a_holding_that_ends_on_the_fill_day_still_counts_on_the_safe_side():
    rich = replace(SETUP, starting_cash=D(100_000))
    bars = fills_tue(*(f"P{i:02}" for i in range(10)))
    bars["P00"][2] = bar(WED, "105", "111", "104", "110")  # target on Wednesday
    bars["SAME"] = [
        bar(MON, "101", "101", "100", "100.5"),
        bar(TUE, "101", "102", "100.5", "101"),
        bar(WED, "99", "101", "98", "100"),  # fills the day P00 is sold
        bar(THU, "100", "101", "99", "100"),
    ]
    placed = [entry(i + 1, f"P{i:02}") for i in range(10)] + [entry(11, "SAME")]
    book = simulate_book(placed, Data(bars), rich, upto(THU))
    assert book.trades[-1].cancelled == "cancelled: would break position count"


def test_london_fills_come_before_new_york_fills_on_the_same_day():
    # Placed US first, but London trades first: the London fill takes the cash
    placed = [entry(1, "US1", qty=3, market="US"), entry(2, "LON", qty=7)]
    book = simulate_book(placed, Data(fills_tue("US1", "LON")), SETUP, upto(WED))
    assert [t.status for t in book.trades] == [Status.LIMIT_CANCELLED, Status.OPEN]
    assert book.trades[0].cancelled == "cancelled: would break cash buffer"


def test_a_cancelled_fill_holds_no_cash_and_no_slot_at_the_gate():
    placed = [entry(1, "A", qty=3), entry(2, "B", qty=3), entry(3, "C", qty=3)]
    data = Data(fills_tue("A", "B", "C"))
    book = simulate_book(placed, data, SETUP, upto(WED))
    state = gate_account(book, placed, data, SETUP, run_end(WED))
    assert [p.symbol for p in state.positions] == ["A", "B"]
    assert state.cash == book.cash == D(1000) - 6 * D(99) * D("1.006")


def test_the_book_is_the_same_whichever_later_day_it_is_worked_out_on():
    placed = [entry(1, "A", qty=3), entry(2, "B", qty=3), entry(3, "C", qty=3)]
    data = Data(fills_tue("A", "B", "C"))
    on_wed = simulate_book(placed, data, SETUP, upto(WED))
    on_thu = simulate_book(placed, data, SETUP, upto(THU))
    assert [t.cancelled for t in on_wed.trades] == [t.cancelled for t in on_thu.trades]


def test_the_state_text_lists_the_cancelled_fills():
    placed = [entry(1, "A", qty=3), entry(2, "B", qty=3), entry(3, "C", qty=3)]
    data = Data(fills_tue("A", "B", "C"))
    book = simulate_book(placed, data, SETUP, upto(WED))
    text = "\n".join(book_lines(book, data, SETUP, WED))
    assert (
        "Simulated orders cancelled at the fill: 1\n"
        "  C buy 3 at 100 GBP (placed 2026-11-30): cancelled: would break cash buffer"
    ) in text


def test_a_late_market_s_fills_never_change_a_fill_already_decided():
    """With New York's prices behind London's, a London fill is not decided until every
    market's prices reach its day: a New York fill found later could come first."""
    bars = fills_tue("US1")
    bars["LON"] = [
        bar(MON, "101", "101", "100", "100.5"),
        bar(TUE, "101", "102", "100.5", "101"),
        bar(WED, "99", "101", "98", "100"),  # fills Wednesday
        bar(THU, "100", "101", "99", "100"),
    ]
    placed = [entry(1, "US1", qty=3, market="US"), entry(2, "LON", qty=7)]
    data = Data(bars)
    behind = {"LSE": WED, "US": MON}  # New York's prices two days behind
    early = simulate_book(placed, data, SETUP, behind)
    late = simulate_book(placed, data, SETUP, upto(WED))
    # filled and held (its slot and cost counted), but not decided yet
    assert (early.trades[1].status, early.trades[1].undecided) == (Status.OPEN, True)
    state = gate_account(early, placed, data, SETUP, run_end(WED))
    assert "LON" in [p.symbol for p in state.positions]  # so no second entry for it
    assert late.trades[0].status is Status.OPEN  # the US fill on Tuesday came first
    assert late.trades[1].cancelled == "cancelled: would break cash buffer"
    for a, b in zip(early.trades, late.trades, strict=True):
        if not a.undecided and a.status is not Status.WAITING:  # decided early: kept
            assert (a.status, a.cancelled) == (b.status, b.cancelled)


def test_an_undecided_fill_is_never_cancelled_until_it_is_decided():
    rich = replace(SETUP, starting_cash=D(100_000))
    symbols = [f"P{i:02}" for i in range(11)]
    bars = fills_tue(*symbols)
    placed = [entry(i + 1, s) for i, s in enumerate(symbols)]
    early = simulate_book(placed, Data(bars), rich, {"LSE": WED, "US": MON})
    later = simulate_book(placed, Data(bars), rich, upto(WED))
    # Tuesday is after New York's complete day (Monday): all 11 held for now
    assert [t.status for t in early.trades] == [Status.OPEN] * 11
    assert all(t.undecided for t in early.trades)
    assert later.trades[-1].cancelled == "cancelled: would break position count"
    assert not any(t.undecided for t in later.trades)


def test_a_market_closed_for_a_holiday_does_not_hold_back_the_other_s_fills():
    bars = fills_tue("LON")
    us = SETUP.calendars["US"]
    closed = replace(
        SETUP, calendars={**SETUP.calendars, "US": type(us)(holidays=[TUE])}
    )  # New York shut on Tuesday: its last session is Monday, and that is complete
    book = simulate_book([entry(1, "LON")], Data(bars), closed, {"LSE": TUE, "US": MON})
    assert book.trades[0].status is Status.OPEN
