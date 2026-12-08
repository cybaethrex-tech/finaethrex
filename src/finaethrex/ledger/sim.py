"""Simulate one limit buy on daily bars (docs/design/outcome-ledger.md, section 2).

Pure and deterministic: no clock, no I/O, no randomness, Decimal throughout. The same
terms, bars, calendar, rules, costs and evaluation date always give the same result.

Look-ahead: the order can fill only on sessions after the reference date and the run's
as_of that opened after the run was made (``Terms.earliest_fill``), and only on bars on
or before ``evaluate_to``. Bars are read one
session at a time and reading stops as soon as the outcome is decided, so bars after
that day can never change it. Only traded prices are read, never the dividend-adjusted
close. The reference date's own close is read once, to check that the stored prices
have not been revised since the levels were set (a split re-adjusts the whole history).

Malformed input never raises: a bar or evaluation date that is not a plain date, a price
that is not a positive Decimal of a sane size, or any Decimal fault gives "not
simulated" with the reason. The arithmetic runs in the engine's own Decimal context, so
the caller's context cannot change a result.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal, DecimalException, localcontext

from finaethrex.ledger.models import (
    CONTEXT,
    BarLike,
    BenchmarkPoint,
    BenchmarkWindow,
    CalendarLike,
    Costs,
    Ended,
    EntryAt,
    Rules,
    Terms,
    TradeResult,
    Unavailable,
    in_range,
)

ONE = Decimal(1)
HUNDRED = Decimal(100)
ONE_DAY = timedelta(days=1)
MAX_CLOSED_DAYS = 31  # no trading day within this many days: the calendar is broken


class _Stop(Exception):
    """A data problem: the simulation stops with this reason."""


def _session(calendar: CalendarLike, day: date, step: timedelta) -> date:
    """The next trading day after ``day`` (``step`` one day) or before it (minus one)."""
    start = day
    try:
        for _ in range(MAX_CLOSED_DAYS):
            day += step
            if calendar.is_trading_day(day):
                return day
    except OverflowError:
        raise _Stop(
            f"no trading day can follow or precede {start}: the end of the calendar"
        ) from None
    raise _Stop(f"the calendar has no trading day within {MAX_CLOSED_DAYS} days of {start}")


def _bar_problem(bar: BarLike) -> str | None:
    prices = tuple(getattr(bar, name, None) for name in ("open", "high", "low", "close"))
    if not all(in_range(p) and p > 0 for p in prices):
        return f"the bar on {bar.date} has a price that is not a positive Decimal of a sane size"
    if not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high:
        return f"the bar on {bar.date} has a high and low that do not contain its open and close"
    return None


def _check_reference(terms: Terms, bars: list[BarLike], rules: Rules) -> None:
    """Raise _Stop unless the stored close on the reference date still matches the
    reference price: otherwise the prices were revised since (likely a split)."""
    on_day = [b for b in bars if b.date == terms.reference_date]
    if len(on_day) != 1:
        raise _Stop(
            f"no bar on the reference date {terms.reference_date}"
            if not on_day
            else f"more than one bar on the reference date {terms.reference_date}"
        )
    problem = _bar_problem(on_day[0])
    if problem:
        raise _Stop(problem)
    close = on_day[0].close
    if abs(close / terms.reference_price - ONE) * HUNDRED > rules.price_revision_pct:
        raise _Stop(
            f"prices were revised (likely split): the close on {terms.reference_date} is "
            f"now {close}, the levels were set from {terms.reference_price}"
        )


class _Sessions:
    """The bars after the start day, one trading session at a time, checked as read."""

    def __init__(
        self, terms: Terms, bars: list[BarLike], calendar: CalendarLike, evaluate_to: date
    ) -> None:
        self._after = [b for b in bars if b.date > terms.start]
        self._calendar = calendar
        self._evaluate_to = evaluate_to
        self._day = terms.start
        self._index = 0
        self.last: BarLike | None = None

    def next(self) -> BarLike | None:
        """The next session's bar, or None when the data ends. Raises _Stop."""
        if self._index >= len(self._after):
            # The data runs to evaluate_to: a trading day on or before it with no bar is
            # missing data, not a trade still waiting.
            expected = _session(self._calendar, self._day, ONE_DAY)
            if expected <= self._evaluate_to:
                raise _Stop(f"no bar on {expected}, a trading day")
            return None
        bar = self._after[self._index]
        expected = _session(self._calendar, self._day, ONE_DAY)
        if bar.date != expected:
            if bar.date < expected or not self._calendar.is_trading_day(bar.date):
                raise _Stop(f"a bar on {bar.date} is out of order, repeated or not a trading day")
            raise _Stop(f"no bar on {expected}, a trading day")
        problem = _bar_problem(bar)
        if problem:
            raise _Stop(problem)
        self._index += 1
        self._day = bar.date
        self.last = bar
        return bar


def _returns(terms: Terms, costs: Costs, entry: Decimal, exit_: Decimal) -> dict:
    paid = entry * (ONE + costs.buy_pct / HUNDRED)
    got = exit_ * (ONE - costs.sell_pct / HUNDRED)
    return {
        "return_after_costs": (got - paid) / paid,
        "return_before_costs": exit_ / entry - ONE,
        "r_after_costs": (got - paid) / terms.risk,
        "r_before_costs": (exit_ - entry) / terms.risk,
    }


def _exit_on(bar: BarLike, terms: Terms, *, gaps: bool, target: bool):
    """The exit this bar makes, as (ended, price, ambiguous), or None. ``gaps``: check the
    open first; ``target``: the target may be reached on this bar. Reaching the target
    needs trading through it, at the open as in the day; a stop triggers on a touch."""
    if gaps and bar.open <= terms.stop:
        return Ended.STOP_GAP, bar.open, False
    if gaps and bar.open > terms.target:
        return Ended.TARGET_GAP, bar.open, False
    hit_stop = bar.low <= terms.stop
    hit_target = target and bar.high > terms.target
    if hit_stop:
        return Ended.STOP, terms.stop, hit_target
    if hit_target:
        return Ended.TARGET, terms.target, False
    return None


def _known_bars(bars: Iterable[BarLike], evaluate_to: object) -> list[BarLike]:
    """The bars dated with a plain date on or before ``evaluate_to``. A row without a
    plain date can't be placed in time, so it is left out: if it stood for a day the
    simulation needs, that day shows as missing. Only the bars used are checked, so
    nothing appended after ``evaluate_to`` can change the result. Raises _Stop."""
    if type(evaluate_to) is not date:
        raise _Stop(f"evaluate_to must be a date, got {evaluate_to!r}")
    try:
        rows = list(bars)
    except TypeError:
        raise _Stop(f"bars must be a list of bars, got {type(bars).__name__}") from None
    return [b for b in rows if type(getattr(b, "date", None)) is date and b.date <= evaluate_to]


def _check_inputs(terms: object, rules: object, costs: object) -> None:
    for value, kind in ((terms, Terms), (rules, Rules), (costs, Costs)):
        if not isinstance(value, kind):
            raise _Stop(f"expected {kind.__name__}, got {type(value).__name__}")


def simulate(
    terms: Terms,
    bars: Iterable[BarLike],
    calendar: CalendarLike,
    rules: Rules,
    costs: Costs,
    evaluate_to: date,
) -> TradeResult:
    """What a limit buy on ``terms`` would have done, judged on ``bars`` up to
    ``evaluate_to`` (the last date the data runs to) in the market's own ``calendar``.
    Never raises for bad inputs: they give "not simulated" with the reason."""
    read: list[BarLike] = []  # the sessions read so far, for the last date seen
    with localcontext(CONTEXT):
        try:
            return _simulate(terms, bars, calendar, rules, costs, evaluate_to, read)
        except _Stop as stop:
            reason = str(stop)
        except DecimalException as exc:
            reason = f"a price is out of range for exact arithmetic ({type(exc).__name__})"
        except OverflowError:
            reason = "a date is at the end of the calendar"
    return TradeResult(
        Ended.NOT_SIMULATED, reason=reason, last_date=read[-1].date if read else None
    )


def _simulate(terms, bars, calendar, rules, costs, evaluate_to, read) -> TradeResult:
    _check_inputs(terms, rules, costs)
    known = _known_bars(bars, evaluate_to)
    if evaluate_to < _session(calendar, terms.start, ONE_DAY):
        return TradeResult(Ended.PENDING)  # no session that could fill has happened yet
    _check_reference(terms, known, rules)
    sessions = _Sessions(terms, known, calendar, evaluate_to)

    def next_bar() -> BarLike | None:
        bar = sessions.next()
        if bar is not None:
            read.append(bar)
        return bar

    def last_date() -> date | None:
        return read[-1].date if read else None

    # The entry window. An open exactly at the limit is a touch, like a low exactly at
    # the limit: it fills only if the day trades through.
    fill = None
    for day in range(1, rules.entry_window_sessions + 1):
        bar = next_bar()
        if bar is None:
            return TradeResult(Ended.PENDING, last_date=last_date())
        if bar.open <= terms.stop:
            return TradeResult(Ended.CANCELLED, last_date=last_date())
        if bar.open < terms.limit:
            fill = (day, bar, bar.open, EntryAt.OPEN)
            break
        if bar.low < terms.limit:
            fill = (day, bar, terms.limit, EntryAt.LIMIT)
            break
    if fill is None:
        return TradeResult(Ended.NOT_FILLED, last_date=last_date())

    fill_day, entry_bar, entry, entry_at = fill
    entered = {
        "fill_day": fill_day,
        "entry_date": entry_bar.date,
        "entry_price": entry,
        "entry_at": entry_at,
    }

    def closed(bar: BarLike, ended: Ended, price: Decimal, ambiguous: bool = False):
        return TradeResult(
            ended,
            last_date=bar.date,
            exit_date=bar.date,
            exit_price=price,
            ambiguous=ambiguous,
            **entered,
            **_returns(terms, costs, entry, price),
        )

    # The fill day: after a fill at the open the bar can still reach either level; a
    # fill at the limit came some time in the day, so only the stop is checked.
    hit = _exit_on(entry_bar, terms, gaps=False, target=entry_at is EntryAt.OPEN)
    if hit:
        return closed(entry_bar, *hit)

    bar = entry_bar
    for _ in range(rules.max_holding_sessions):
        following = next_bar()
        if following is None:
            return TradeResult(
                Ended.OPEN,
                last_date=bar.date,
                mark_date=bar.date,
                mark_price=bar.close,
                **entered,
                **_returns(terms, costs, entry, bar.close),
            )
        bar = following
        hit = _exit_on(bar, terms, gaps=True, target=True)
        if hit:
            return closed(bar, *hit)
    return closed(bar, Ended.TIME_LIMIT, bar.close)


def benchmark_window(
    series: Sequence[BenchmarkPoint], calendar: CalendarLike, result: TradeResult
) -> BenchmarkWindow | Unavailable:
    """A benchmark over a filled trade's days, in the trade's market ``calendar``: from
    its level at the close of the session before the entry day, to its level at the
    close of the exit day. An exit at the open ends at the close of the session before
    the exit day; an open trade ends at its mark date.

    Unavailable, with the reason, unless both points exist on exactly those dates with
    positive Decimal levels: never a nearby day or an estimate. ``series`` is the
    benchmark's own total-return levels, already cut at the evaluation date by whoever
    supplies them."""
    if result.entry_date is None:
        return Unavailable("the trade was not filled")
    end = result.exit_date or result.mark_date
    if end is None:
        return Unavailable("the trade has no exit or mark date")
    try:
        start = _session(calendar, result.entry_date, -ONE_DAY)
        if result.exit_at_open:
            end = _session(calendar, end, -ONE_DAY)
    except _Stop as stop:
        return Unavailable(str(stop))
    if end < start:
        return Unavailable(f"the window ends ({end}) before it starts ({start})")
    levels = []
    for day in (start, end):
        found = [p for p in series if getattr(p, "date", None) == day]
        if len(found) != 1:
            return Unavailable(
                f"the benchmark has no level on {day}"
                if not found
                else f"the benchmark has more than one level on {day}"
            )
        level = getattr(found[0], "level", None)
        if not (in_range(level) and level > 0):
            return Unavailable(f"the benchmark's level on {day} is not a positive Decimal")
        levels.append(level)
    return BenchmarkWindow.between(start, levels[0], end, levels[1])
