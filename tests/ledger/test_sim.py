"""The ledger engine's rules, one test per rule (docs/design/outcome-ledger.md, section 2)."""

from dataclasses import replace
from datetime import date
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

FAR = date(2027, 12, 31)


def run(bars, *, rules=RULES, costs=NO_COSTS, evaluate_to=FAR, terms=TERMS):
    return simulate(terms, bars, CALENDAR, rules, costs, evaluate_to)


def then_quiet(bars, n=3):
    """``bars`` followed by ``n`` bars that touch nothing."""
    return bars + quiet(n, bars[-1].date)


# --- the entry window ---------------------------------------------------------------------


def test_an_open_at_or_below_the_stop_cancels_the_order():
    for o in ("90", "85"):
        result = run(then_quiet(series((o, 95, 84, 92))))
        assert result.ended is Ended.CANCELLED
        assert result.entry_price is None and result.fill_day is None
        assert result.last_date == trading_days(D, 1)[0]


def test_an_open_between_the_stop_and_the_limit_fills_at_the_open():
    for o in ("100", "96"):
        result = run(then_quiet(series((o, 104, 95, 103))))
        assert result.entry_at is EntryAt.OPEN
        assert result.entry_price == Decimal(o)
        assert result.fill_day == 1
        assert result.entry_date == trading_days(D, 1)[0]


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
    assert run([reference()], evaluate_to=D).ended is Ended.PENDING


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


def test_a_gap_through_the_target_exits_at_the_open():
    result = run(series((99, 101, 98, 100), (125, 126, 123, 124)))
    assert result.ended is Ended.TARGET_GAP
    assert result.exit_price == Decimal(125)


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
    bars = series((100, 101, 98, 100), (101, 103, 100, 102))
    result = run(bars)
    assert result.ended is Ended.OPEN
    assert result.exit_date is None and result.exit_price is None
    assert (result.mark_date, result.mark_price) == (bars[1].date, Decimal(102))
    assert result.return_before_costs == Decimal("0.02")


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
    terms = replace(TERMS, data_date=late)
    bars = series((99, 101, 98, 100), (101, 121, 100, 110), start=late)
    assert [b.date for b in bars] == [date(2026, 12, 24), date(2026, 12, 29)]
    assert run(bars, terms=terms).ended is Ended.TARGET


def test_a_bar_on_a_holiday_stops_the_simulation():
    terms = replace(TERMS, data_date=date(2026, 12, 23))
    bars = [bar(date(2026, 12, 24), 103, 104, 101, 102), bar(date(2026, 12, 25), 99, 101, 98, 100)]
    result = run(bars, terms=terms)
    assert result.ended is Ended.NOT_SIMULATED
    assert "2026-12-25" in result.reason


def test_an_inconsistent_bar_stops_the_simulation():
    result = run(series((103, 104, 101, 102), (99, 100, 101, 100)))
    assert result.ended is Ended.NOT_SIMULATED


def test_bars_out_of_order_or_repeated_stop_the_simulation():
    bars = series((103, 104, 101, 102), (103, 104, 101, 102))
    assert run(bars[::-1]).ended is Ended.NOT_SIMULATED
    assert run([bars[0], bars[0]]).ended is Ended.NOT_SIMULATED


def test_a_likely_split_stops_the_simulation():
    """L: the adjusted close only detects a split; it is never a price anything fills at."""
    bars = [reference()] + series((103, 104, 101, 102), (99, 101, 98, 100))
    halved = replace(bars[2], open=Decimal("49.5"), high=Decimal("50.5"), low=Decimal(49),
                     close=Decimal(50), adj_close=Decimal(100))  # fmt: skip
    result = run([bars[0], bars[1], halved])
    assert result.ended is Ended.NOT_SIMULATED
    assert "split" in result.reason


def test_a_split_on_the_first_day_is_measured_against_the_data_dates_bar():
    first = bar(trading_days(D, 1)[0], 50, 51, 49, 50, ratio="2")
    result = run([reference(), first] + quiet(3, first.date))
    assert result.ended is Ended.NOT_SIMULATED


def test_a_dividend_sized_ratio_change_is_not_a_split():
    bars = [reference()] + series((99, 101, 98, 100), ratio="0.97")
    assert run(then_quiet(bars)).ended is Ended.OPEN


def test_the_adjusted_close_is_never_a_fill_price():
    plain = then_quiet(series((99, 104, 98, 103)))
    scaled = [replace(b, adj_close=b.close * Decimal("0.9")) for b in plain]
    assert run(plain) == run(scaled)


# --- look-ahead ---------------------------------------------------------------------------


def test_bars_on_or_before_the_data_date_change_nothing():
    bars = then_quiet(series((99, 104, 98, 103)))
    earlier = [bar(d, 500, 600, 400, 550) for d in trading_days(date(2026, 11, 1), 20)]
    assert run(bars) == run(earlier + bars)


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
        Terms(data_date=D, limit=Decimal(limit), stop=Decimal(stop), target=Decimal(target))


def test_terms_refuse_floats():
    with pytest.raises(ValueError):
        Terms(data_date=D, limit=100.0, stop=Decimal(90), target=Decimal(120))


def test_costs_must_be_small_non_negative_percentages():
    for bad in (Decimal(-1), Decimal(50), 0.5):
        with pytest.raises(ValueError):
            Costs(buy_pct=bad, sell_pct=Decimal(0))


@pytest.mark.parametrize(
    "field, value",
    [("entry_window_sessions", 0), ("max_holding_sessions", 0), ("entry_window_sessions", True),
     ("corporate_action_ratio_pct", Decimal(0)), ("corporate_action_ratio_pct", 20)],
)  # fmt: skip
def test_rules_are_checked(field, value):
    with pytest.raises(ValueError):
        replace(RULES, **{field: value})


def test_rules_types_match_the_engine():
    assert isinstance(RULES, Rules)
