"""The ledger engine's rules, one test per rule (docs/design/outcome-ledger.md, section 2)."""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pytest

from finaethrex.ledger import Costs, Ended, EntryAt, Rules, Terms, simulate
from tests.ledger.helpers import (
    CALENDAR,
    NO_COSTS,
    RULES,
    TERMS,
    D,
    bar,
    quiet,
    reference,
    series,
    trading_days,
)


def run(bars, *, rules=RULES, costs=NO_COSTS, evaluate_to=None, terms=TERMS, ref=True):
    """Simulate ``bars``, with the reference bar on D in front unless ``ref`` is False,
    evaluated to the last bar's date unless ``evaluate_to`` is given."""
    bars = ([reference()] if ref else []) + list(bars)
    if evaluate_to is None:
        evaluate_to = max((b.date for b in bars), default=D)
    return simulate(terms, bars, CALENDAR, rules, costs, evaluate_to)


def then_quiet(bars, n=3):
    """``bars`` followed by ``n`` bars that touch nothing."""
    return bars + quiet(n, bars[-1].date)


# --- the start day ------------------------------------------------------------------------


def test_the_first_fill_day_is_after_the_later_of_the_reference_date_and_as_of():
    """A stale reference date: the bars between it and as_of were backfilled later and
    were never fill days, even though they would have filled."""
    stale = date(2026, 12, 2)  # Wednesday; as_of is Friday 4 December
    terms = replace(TERMS, reference_date=stale)
    backfilled = [bar(date(2026, 12, 3), 95, 96, 94, 95), bar(D, 95, 96, 94, 95)]
    after = series((103, 104, 99, 102))
    result = run(then_quiet([bar(stale, 101, 102, 99, 100.5)] + backfilled + after),
                 terms=terms, ref=False)  # fmt: skip
    assert result.fill_day == 1
    assert result.entry_date == date(2026, 12, 7)
    assert result.entry_at is EntryAt.LIMIT


def test_bars_between_the_reference_date_and_as_of_need_not_be_there():
    terms = replace(TERMS, reference_date=date(2026, 12, 2))
    bars = [bar(date(2026, 12, 2), 101, 102, 99, 100.5)] + series((96, 104, 95, 103))
    assert run(then_quiet(bars), terms=terms, ref=False).fill_day == 1


def test_as_of_cannot_be_before_the_reference_date():
    with pytest.raises(ValueError):
        replace(TERMS, as_of=date(2026, 12, 3))


def test_the_earliest_fill_must_be_after_the_reference_date_and_as_of():
    for day in (D, date(2026, 12, 3)):
        with pytest.raises(ValueError):
            replace(TERMS, earliest_fill=day)


def test_no_fill_on_a_session_that_opened_before_the_run_was_made():
    """A US run made in the London evening: A is Monday (the last finished New York
    session), but Tuesday's session opened before the proposal existed, so the first
    fill day is Wednesday, even though Tuesday's bar would have filled."""
    monday = date(2026, 12, 7)
    terms = replace(TERMS, reference_date=monday, as_of=monday, earliest_fill=date(2026, 12, 9))
    bars = [bar(monday, 101, 102, 99, 100.5)]
    bars += series((95, 96, 94, 95), (103, 104, 99, 102), start=monday)
    result = run(then_quiet(bars), terms=terms, ref=False)
    assert result.fill_day == 1
    assert result.entry_date == date(2026, 12, 9)
    assert result.entry_at is EntryAt.LIMIT


def test_an_evaluation_date_before_the_earliest_fill_is_pending():
    """Before the first fill day nothing can have happened, so nothing is checked yet."""
    terms = replace(TERMS, earliest_fill=date(2026, 12, 8))
    assert run([], terms=terms, ref=False, evaluate_to=date(2026, 12, 7)).ended is Ended.PENDING
    assert run([], ref=False, evaluate_to=D).ended is Ended.PENDING


# --- prices revised since the proposal ----------------------------------------------------


def test_no_bar_on_the_reference_date_stops_the_simulation():
    result = run(then_quiet(series((96, 104, 95, 103))), ref=False)
    assert result.ended is Ended.NOT_SIMULATED
    assert str(D) in result.reason


def test_a_reference_close_that_moved_means_the_prices_were_revised():
    """L: a split re-adjusts the whole stored history, so D's close no longer matches the
    stored reference price. The terms are never scaled to fit."""
    halved = [bar(D, 50.5, 51, 49.5, 50.25)] + series((48, 52, 47, 50))
    result = run(then_quiet(halved), ref=False)
    assert result.ended is Ended.NOT_SIMULATED
    assert "revised" in result.reason and "split" in result.reason
    assert result.entry_price is None


def test_a_reference_close_within_the_tolerance_is_accepted():
    nearly = [bar(D, 101, 102, 99, Decimal("100.5") * Decimal("1.0099"))]
    assert run(then_quiet(nearly + series((96, 104, 95, 103))), ref=False).fill_day == 1
    beyond = [bar(D, 101, 102, 99, Decimal("100.5") * Decimal("1.0101"))]
    result = run(then_quiet(beyond + series((96, 104, 95, 103))), ref=False)
    assert result.ended is Ended.NOT_SIMULATED


def test_the_adjusted_close_is_never_read():
    """L: only traded prices; adj_close may say anything."""
    plain = [reference()] + then_quiet(series((96, 104, 95, 103)))
    wild = [replace(b, adj_close=b.close * Decimal(n + 2)) for n, b in enumerate(plain)]
    assert run(plain, ref=False) == run(wild, ref=False)


# --- the entry window ---------------------------------------------------------------------


def test_an_open_at_or_below_the_stop_cancels_the_order():
    for o in ("90", "85"):
        result = run(then_quiet(series((o, 95, 84, 92))))
        assert result.ended is Ended.CANCELLED
        assert result.entry_price is None and result.fill_day is None
        assert result.last_date == trading_days(D, 1)[0]


def test_an_open_between_the_stop_and_the_limit_fills_at_the_open():
    for o in ("96", "99.99", "90.01"):
        result = run(then_quiet(series((o, 104, 90.01, 103))))
        assert result.entry_at is EntryAt.OPEN
        assert result.entry_price == Decimal(o)
        assert result.fill_day == 1
        assert result.entry_date == trading_days(D, 1)[0]


def test_an_open_exactly_at_the_limit_is_a_touch():
    touch = run(series((100, 104, 100, 103)))
    assert touch.fill_day is None and touch.ended is Ended.PENDING
    through = run(then_quiet(series((100, 104, 99, 103))))
    assert through.entry_at is EntryAt.LIMIT
    assert through.entry_price == Decimal(100)


def test_trading_through_the_limit_fills_at_the_limit():
    result = run(then_quiet(series((103, 104, 99.5, 102))))
    assert result.entry_at is EntryAt.LIMIT
    assert result.entry_price == Decimal(100)
    assert result.fill_day == 1


def test_a_touch_of_the_limit_does_not_fill():
    bars = series((103, 104, 100, 102), (102, 103, 99, 101))
    result = run(then_quiet(bars))
    assert result.fill_day == 2
    assert result.entry_date == bars[1].date


def test_the_fill_day_counts_trading_days_not_calendar_days():
    # From Friday 4 December: Mon 7, Tue 8, Wed 9, Thu 10, Fri 11.
    bars = series(*[(103, 104, 101, 102)] * 4, (101, 102, 99, 100))
    result = run(then_quiet(bars))
    assert result.fill_day == 5
    assert result.entry_date == date(2026, 12, 11)


def test_no_fill_within_the_window_is_not_filled():
    bars = series(*[(103, 104, 101, 102)] * 5, (99, 100, 98, 99))
    result = run(bars)
    assert result.ended is Ended.NOT_FILLED
    assert result.entry_price is None and result.fill_day is None
    assert result.last_date == bars[4].date  # the sixth bar is never read


def test_a_window_still_running_when_the_data_ends_is_pending():
    result = run(series(*[(103, 104, 101, 102)] * 3))
    assert result.ended is Ended.PENDING
    assert result.entry_price is None


def test_nothing_after_the_data_date_is_pending():
    assert run([], evaluate_to=D).ended is Ended.PENDING


def test_a_day_order_is_the_window_cut_to_one_day():
    """Decision B: "filled on day 1 only" is the same as a one-day window."""
    one_day = replace(RULES, entry_window_sessions=1)
    day_one = then_quiet(series((99, 104, 98, 103)))
    day_two = then_quiet(series((103, 104, 101, 102), (99, 104, 98, 103)))
    assert run(day_one, rules=one_day) == run(day_one)
    assert run(day_two).fill_day == 2
    assert run(day_two, rules=one_day).ended is Ended.NOT_FILLED


# --- after entry --------------------------------------------------------------------------


def test_a_gap_through_the_stop_exits_at_the_open():
    result = run(series((99, 101, 98, 100), (88, 92, 87, 91)))
    assert result.ended is Ended.STOP_GAP
    assert result.exit_price == Decimal(88)
    assert result.exit_at_open


def test_a_gap_through_the_target_exits_at_the_open():
    result = run(series((99, 101, 98, 100), (125, 126, 123, 124)))
    assert result.ended is Ended.TARGET_GAP
    assert result.exit_price == Decimal(125)
    assert result.exit_at_open


def test_an_open_exactly_at_the_target_is_a_touch():
    touch = run(then_quiet(series((99, 101, 98, 100), (120, 120, 115, 118))))
    assert touch.ended is Ended.OPEN
    through = run(series((99, 101, 98, 100), (120, 121, 115, 118)))
    assert through.ended is Ended.TARGET
    assert through.exit_price == Decimal(120)
    assert not through.exit_at_open


def test_a_bar_through_both_the_stop_and_the_target_takes_the_stop():
    result = run(series((99, 101, 98, 100), (100, 121, 89, 110)))
    assert result.ended is Ended.STOP
    assert result.ambiguous is True
    assert result.exit_price == Decimal(90)


def test_a_touch_of_the_stop_exits_at_the_stop():
    result = run(series((99, 101, 98, 100), (95, 97, 90, 96)))
    assert result.ended is Ended.STOP
    assert result.exit_price == Decimal(90)
    assert result.ambiguous is False


def test_the_target_needs_trading_through():
    touch = run(then_quiet(series((99, 101, 98, 100), (110, 120, 108, 115))))
    assert touch.ended is Ended.OPEN
    through = run(series((99, 101, 98, 100), (110, 121, 108, 115)))
    assert through.ended is Ended.TARGET
    assert through.exit_price == Decimal(120)
    assert through.exit_date == trading_days(D, 2)[1]


# --- the fill day itself ------------------------------------------------------------------


def test_after_a_fill_at_the_open_the_same_bar_can_reach_the_target():
    result = run(series((99, 121, 98, 115)))
    assert result.ended is Ended.TARGET
    assert result.entry_date == result.exit_date


def test_after_a_fill_at_the_open_the_same_bar_can_reach_the_stop():
    result = run(series((99, 101, 90, 95)))
    assert result.ended is Ended.STOP


def test_after_a_fill_at_the_limit_the_same_bar_never_reaches_the_target():
    result = run(then_quiet(series((105, 125, 99, 110))))
    assert result.entry_at is EntryAt.LIMIT
    assert result.ended is Ended.OPEN


def test_after_a_fill_at_the_limit_the_same_bar_can_reach_the_stop():
    result = run(series((105, 106, 89, 95)))
    assert result.ended is Ended.STOP
    assert result.ambiguous is False
    assert result.exit_date == result.entry_date


# --- the time limit and open trades -------------------------------------------------------


def test_the_time_limit_exits_at_the_close_of_the_last_day():
    rules = replace(RULES, max_holding_sessions=3)
    bars = series((99, 101, 98, 100), (101, 103, 100, 102), (102, 104, 101, 103),
                  (103, 105, 102, 104), (104, 125, 103, 110))  # fmt: skip
    result = run(bars, rules=rules)
    assert result.ended is Ended.TIME_LIMIT
    assert result.exit_date == bars[3].date
    assert result.exit_price == Decimal(104)


def test_a_trade_still_open_when_the_data_ends_is_marked_at_the_last_close():
    bars = series((99.5, 101, 98, 100), (101, 103, 100, 102))
    result = run(bars)
    assert result.ended is Ended.OPEN
    assert result.exit_date is None and result.exit_price is None
    assert (result.mark_date, result.mark_price) == (bars[1].date, Decimal(102))
    assert result.return_before_costs == Decimal(102) / Decimal("99.5") - 1


# --- data problems stop the simulation ----------------------------------------------------


def test_a_missing_bar_on_a_trading_day_stops_the_simulation():
    bars = series((103, 104, 101, 102), (103, 104, 101, 102), (99, 101, 98, 100))
    del bars[1]
    result = run(bars)
    assert result.ended is Ended.NOT_SIMULATED
    assert str(trading_days(D, 2)[1]) in result.reason


def test_holidays_are_not_missing_bars():
    # Fill on Thursday 24 December; the next trading day is Tuesday 29 December.
    late = date(2026, 12, 23)
    terms = replace(TERMS, reference_date=late, as_of=late, earliest_fill=date(2026, 12, 24))
    bars = [bar(late, 101, 102, 99, 100.5)]
    bars += series((99, 101, 98, 100), (101, 121, 100, 110), start=late)
    assert [b.date for b in bars[1:]] == [date(2026, 12, 24), date(2026, 12, 29)]
    assert run(bars, terms=terms, ref=False).ended is Ended.TARGET


def test_a_bar_on_a_holiday_stops_the_simulation():
    late = date(2026, 12, 23)
    terms = replace(TERMS, reference_date=late, as_of=late, earliest_fill=date(2026, 12, 24))
    bars = [
        bar(late, 101, 102, 99, 100.5),
        bar(date(2026, 12, 24), 103, 104, 101, 102),
        bar(date(2026, 12, 25), 99, 101, 98, 100),
    ]
    result = run(bars, terms=terms, ref=False)
    assert result.ended is Ended.NOT_SIMULATED
    assert "2026-12-25" in result.reason


def test_an_inconsistent_bar_stops_the_simulation():
    result = run(series((103, 104, 101, 102), (99, 100, 101, 100)))
    assert result.ended is Ended.NOT_SIMULATED


def test_bars_out_of_order_or_repeated_stop_the_simulation():
    bars = series((103, 104, 101, 102), (103, 104, 101, 102))
    assert run(bars[::-1]).ended is Ended.NOT_SIMULATED
    assert run([bars[0], bars[0]]).ended is Ended.NOT_SIMULATED


def test_a_calendar_without_trading_days_stops_rather_than_loops():
    class Closed:
        def is_trading_day(self, day):
            return False

    bars = [reference()] + series((103, 104, 101, 102))
    result = simulate(TERMS, bars, Closed(), RULES, NO_COSTS, bars[-1].date)
    assert result.ended is Ended.NOT_SIMULATED
    assert "calendar" in result.reason and str(TERMS.start) in result.reason


# --- look-ahead ---------------------------------------------------------------------------


def test_bars_before_the_data_date_change_nothing():
    bars = then_quiet(series((99, 104, 98, 103)))
    earlier = [bar(d, 500, 600, 400, 550) for d in trading_days(date(2026, 11, 1), 20)]
    assert run(earlier + [reference()] + bars, ref=False) == run(bars)


def test_future_bars_do_not_change_a_resolved_outcome():
    """L: appending bars after the outcome is decided changes nothing."""
    bars = series((99, 101, 98, 100), (101, 121, 100, 110))
    resolved = run(bars, evaluate_to=bars[-1].date)
    assert resolved.ended is Ended.TARGET
    later = series((50, 51, 10, 11), (11, 12, 10, 11), start=bars[-1].date)
    assert run(bars + later) == resolved
    assert run(bars + later, evaluate_to=later[-1].date) == resolved


def test_bars_after_the_evaluation_date_are_not_read():
    bars = series((103, 104, 101, 102), (99, 101, 98, 100))
    result = run(bars, evaluate_to=bars[0].date)
    assert result.ended is Ended.PENDING
    assert result.last_date == bars[0].date


def test_every_prefix_gives_the_result_known_on_that_day():
    """The result at E from the full history is the result from the history cut at E."""
    bars = series((103, 104, 101, 102), (99, 101, 98, 100), (101, 103, 100, 102),
                  (102, 104, 92, 96), (96, 97, 89, 90), (90, 91, 80, 85))  # fmt: skip
    for cut in range(len(bars) + 1):
        evaluate_to = bars[cut - 1].date if cut else D
        assert run(bars, evaluate_to=evaluate_to) == run(bars[:cut], evaluate_to=evaluate_to)


# --- results and costs --------------------------------------------------------------------


def test_returns_and_r_after_and_before_costs():
    costs = Costs(buy_pct=Decimal("0.6"), sell_pct=Decimal("0.1"))
    result = run(series((99, 101, 98, 100), (101, 121, 100, 110)), costs=costs)
    assert result.entry_price == Decimal(99)
    assert result.exit_price == Decimal(120)
    paid = Decimal(99) * Decimal("1.006")
    got = Decimal(120) * Decimal("0.999")
    assert result.return_before_costs == Decimal(120) / Decimal(99) - 1
    assert result.return_after_costs == (got - paid) / paid
    assert result.r_before_costs == Decimal(21) / Decimal(10)
    assert result.r_after_costs == (got - paid) / Decimal(10)
    assert result.return_after_costs < result.return_before_costs


def test_an_outcome_without_a_fill_has_no_returns():
    for bars in (series((88, 95, 84, 92)), series(*[(103, 104, 101, 102)] * 5)):
        result = run(bars)
        assert result.return_after_costs is None and result.r_before_costs is None


def test_the_result_is_deterministic():
    bars = series((99, 101, 98, 100), (101, 103, 100, 102))
    assert run(bars) == run(list(bars))


# --- input checks -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "limit, stop, target",
    [("100", "100", "120"), ("100", "110", "120"), ("100", "90", "100"), ("100", "0", "120")],
)
def test_terms_must_be_in_order(limit, stop, target):
    with pytest.raises(ValueError):
        replace(TERMS, limit=Decimal(limit), stop=Decimal(stop), target=Decimal(target))


def test_terms_refuse_floats_and_datetimes():
    with pytest.raises(ValueError):
        replace(TERMS, limit=100.0)
    with pytest.raises(ValueError):
        replace(TERMS, reference_price=Decimal(0))
    with pytest.raises(ValueError):
        replace(TERMS, as_of=datetime(2026, 12, 4, 16, 30))
    with pytest.raises(ValueError):
        replace(TERMS, reference_date=datetime(2026, 12, 4))


def test_costs_must_be_small_non_negative_percentages():
    for bad in (Decimal(-1), Decimal(50), 0.5):
        with pytest.raises(ValueError):
            Costs(buy_pct=bad, sell_pct=Decimal(0))


@pytest.mark.parametrize(
    "field, value",
    [("entry_window_sessions", 0), ("max_holding_sessions", 0), ("entry_window_sessions", True),
     ("price_revision_pct", Decimal(0)), ("price_revision_pct", 1)],
)  # fmt: skip
def test_rules_are_checked(field, value):
    with pytest.raises(ValueError):
        replace(RULES, **{field: value})


def test_rules_types_match_the_engine():
    assert isinstance(RULES, Rules) and isinstance(TERMS, Terms)


# --- malformed and extreme inputs never crash -----------------------------------------------


def test_a_datetime_or_other_evaluation_date_is_not_simulated():
    bars = [reference()] + then_quiet(series((96, 104, 95, 103)))
    for bad in (datetime(2026, 12, 10, 21), "2026-12-10", None):
        result = simulate(TERMS, bars, CALENDAR, RULES, NO_COSTS, bad)
        assert result.ended is Ended.NOT_SIMULATED
        assert "evaluate_to" in result.reason


def test_a_bar_dated_with_a_datetime_or_not_a_bar_is_not_simulated():
    good = series((96, 104, 95, 103))
    timed = replace(good[0], date=datetime(2026, 12, 7, 16, 30))
    for bad in (timed, object(), None):
        result = run([bad] + good[1:], evaluate_to=date(2026, 12, 10))
        assert result.ended is Ended.NOT_SIMULATED


@pytest.mark.parametrize(
    "price",
    [Decimal("1E+999999"), Decimal("1E-999999"), Decimal("9E+400"), Decimal("1E-400")],
)
def test_extreme_prices_are_not_simulated_rather_than_raising(price):
    first = series((96, 104, 95, 103))[0]
    wild = replace(first, high=price) if price > 104 else replace(first, low=price)
    result = run(then_quiet([wild]))
    assert result.ended is Ended.NOT_SIMULATED


def test_an_extreme_reference_close_is_not_simulated():
    for close in (Decimal("1E+999999"), Decimal("1E-999999")):
        ref = bar(D, 1, 1, 1, 1)
        ref = replace(ref, open=close, high=close, low=close, close=close)
        result = run([ref] + then_quiet(series((96, 104, 95, 103))), ref=False)
        assert result.ended is Ended.NOT_SIMULATED


def test_extreme_terms_are_refused_when_made():
    for value in (Decimal("1E+999999"), Decimal("1E-999999")):
        with pytest.raises(ValueError):
            replace(TERMS, reference_price=value)
    with pytest.raises(ValueError):
        replace(TERMS, stop=Decimal("1E-999999"))


def test_the_callers_decimal_context_does_not_change_the_result():
    import decimal

    bars = [reference()] + series((99, 101, 98, 100), (101, 121, 100, 110))
    costs = Costs(buy_pct=Decimal("0.6"), sell_pct=Decimal("0.1"))
    expected = simulate(TERMS, bars, CALENDAR, RULES, costs, bars[-1].date)
    with decimal.localcontext() as ctx:
        ctx.prec = 3
        ctx.traps[decimal.Inexact] = True
        assert simulate(TERMS, bars, CALENDAR, RULES, costs, bars[-1].date) == expected


def test_bars_that_end_before_the_evaluation_date_stop_with_the_missing_day():
    """The data runs to evaluate_to, so a symbol whose bars stop short is missing data,
    not still open."""
    bars = series((99, 101, 98, 100), (101, 103, 100, 102))
    result = run(bars, evaluate_to=date(2026, 12, 10))
    assert result.ended is Ended.NOT_SIMULATED
    assert "no bar on 2026-12-09" in result.reason
    pending = series((103, 104, 101, 102))
    result = run(pending, evaluate_to=date(2026, 12, 8))
    assert result.ended is Ended.NOT_SIMULATED
    assert "no bar on 2026-12-08" in result.reason


def test_an_evaluation_date_on_a_weekend_needs_no_weekend_bar():
    bars = series(*[(103, 104, 101, 102)] * 4, (101, 102, 99, 100))
    assert run(then_quiet(bars, 0), evaluate_to=date(2026, 12, 13)).ended is Ended.OPEN


# --- only the bars used are checked -------------------------------------------------------


def test_malformed_rows_after_the_evaluation_date_change_nothing():
    """Appending anything after E never changes the result at E."""
    bars = then_quiet(series((96, 104, 95, 103)))
    expected = run(bars)
    later = date(2026, 12, 31)
    junk = [replace(bars[0], date=None), replace(bars[0], date=datetime(2027, 1, 4, 9)),
            replace(bars[0], date=later, low=Decimal(0)), object(), None]  # fmt: skip
    assert run(bars + junk, evaluate_to=expected.last_date) == expected


def test_malformed_rows_before_the_reference_date_change_nothing():
    bars = then_quiet(series((96, 104, 95, 103)))
    early = bar(date(2026, 11, 30), 101, 102, 99, 100)
    junk = [replace(early, date=None), replace(early, low=Decimal(-5)), object()]
    end = bars[-1].date
    assert run(junk + [reference()] + bars, ref=False, evaluate_to=end) == run(bars)


def test_a_malformed_row_inside_the_window_shows_as_a_missing_day():
    bars = then_quiet(series((103, 104, 101, 102), (96, 104, 95, 103)))
    bars[1] = replace(bars[1], date=None)
    result = run(bars, evaluate_to=bars[-1].date)
    assert result.ended is Ended.NOT_SIMULATED
    assert "no bar on 2026-12-08" in result.reason


def test_dates_at_the_end_of_time_are_not_simulated_rather_than_raising():
    terms = replace(TERMS, reference_date=date(9999, 12, 30), as_of=date(9999, 12, 30),
                    earliest_fill=date.max)  # fmt: skip
    bars = [bar(date(9999, 12, 30), 101, 102, 99, 100.5), bar(date.max, 96, 104, 95, 103)]
    result = simulate(terms, bars, CALENDAR, RULES, NO_COSTS, date.max)
    assert result.ended is Ended.NOT_SIMULATED


def test_wrong_inputs_are_not_simulated_rather_than_raising():
    bars = [reference()] + series((96, 104, 95, 103))
    end = bars[-1].date
    for args in ((TERMS, None, CALENDAR, RULES, NO_COSTS, end),
                 (TERMS, 5, CALENDAR, RULES, NO_COSTS, end),
                 (None, bars, CALENDAR, RULES, NO_COSTS, end),
                 (TERMS, bars, CALENDAR, None, NO_COSTS, end),
                 (TERMS, bars, CALENDAR, RULES, "free", end)):  # fmt: skip
        assert simulate(*args).ended is Ended.NOT_SIMULATED


def test_the_pending_check_uses_the_first_trading_day_from_the_earliest_fill():
    """earliest_fill on a Saturday: nothing can fill before Monday, so a Sunday
    evaluation is pending, with no other check made."""
    terms = replace(TERMS, earliest_fill=date(2026, 12, 5))
    assert run([], terms=terms, ref=False, evaluate_to=date(2026, 12, 6)).ended is Ended.PENDING
    monday = run([], terms=terms, ref=False, evaluate_to=date(2026, 12, 7))
    assert monday.ended is Ended.NOT_SIMULATED  # no reference bar, and Monday is missing


def test_prices_with_too_many_significant_digits_are_refused():
    with pytest.raises(ValueError):
        replace(TERMS, limit=Decimal("100.0000000000000001"))
    first = series((96, 104, 95, 103))[0]
    noisy = replace(first, close=Decimal("103.00000000000000001"))
    assert run(then_quiet([noisy])).ended is Ended.NOT_SIMULATED
    assert run(then_quiet([replace(first, close=Decimal("103.000"))])).fill_day == 1
