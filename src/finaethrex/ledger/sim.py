"""Simulate one limit buy on daily bars (docs/design/outcome-ledger.md, section 2).

Pure and deterministic: no clock, no I/O, no randomness, Decimal throughout. The same
terms, bars, calendar, rules, costs and evaluation date always give the same result.

Look-ahead: the order can fill only on bars dated after the data date, and only on
bars on or before ``evaluate_to``. Bars are read one session at a time and reading stops
as soon as the outcome is decided, so bars after that day can never change it. Fills use
traded prices only; the adjusted close is read solely to detect a likely split, comparing
each bar with the one before it (for the first session, the data date's own bar).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal

from finaethrex.ledger.models import (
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
)

ONE = Decimal(1)
HUNDRED = Decimal(100)
ONE_DAY = timedelta(days=1)


class _Stop(Exception):
    """A data problem: the simulation stops with this reason."""


def _bar_problem(bar: BarLike) -> str | None:
    prices = (bar.open, bar.high, bar.low, bar.close, bar.adj_close)
    if not all(isinstance(p, Decimal) and p.is_finite() and p > 0 for p in prices):
        return f"the bar on {bar.date} has a price that is not a positive Decimal"
    if not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high:
        return f"the bar on {bar.date} has a high and low that do not contain its open and close"
    return None


class _Sessions:
    """The bars after the data date, one trading session at a time, checked as read."""

    def __init__(
        self,
        terms: Terms,
        bars: Iterable[BarLike],
        calendar: CalendarLike,
        rules: Rules,
        evaluate_to: date,
    ) -> None:
        bars = list(bars)
        self._after = [b for b in bars if b.date > terms.data_date and b.date <= evaluate_to]
        before = [b for b in bars if b.date <= terms.data_date]
        self._previous = max(before, key=lambda b: b.date) if before else None
        self._calendar = calendar
        self._jump = rules.corporate_action_ratio_pct / HUNDRED
        self._day = terms.data_date
        self._index = 0
        self.last: BarLike | None = None

    def _next_trading_day(self, day: date) -> date:
        day += ONE_DAY
        while not self._calendar.is_trading_day(day):
            day += ONE_DAY
        return day

    def next(self) -> BarLike | None:
        """The next session's bar, or None when the data ends. Raises _Stop."""
        if self._index >= len(self._after):
            return None  # the data ends: whether it is up to date is the caller's check
        bar = self._after[self._index]
        expected = self._next_trading_day(self._day)
        if bar.date != expected:
            if bar.date < expected or not self._calendar.is_trading_day(bar.date):
                raise _Stop(f"a bar on {bar.date} is out of order, repeated or not a trading day")
            raise _Stop(f"no bar on {expected}, a trading day")
        problem = _bar_problem(bar)
        if problem:
            raise _Stop(problem)
        if self._previous is not None and _bar_problem(self._previous) is None:
            before = self._previous.adj_close / self._previous.close
            now = bar.adj_close / bar.close
            if abs(now / before - ONE) > self._jump:
                raise _Stop(f"a likely split or consolidation on {bar.date}")
        self._index += 1
        self._day = bar.date
        self._previous = bar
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
    open first; ``target``: the target may be reached on this bar."""
    if gaps and bar.open <= terms.stop:
        return Ended.STOP_GAP, bar.open, False
    if gaps and bar.open >= terms.target:
        return Ended.TARGET_GAP, bar.open, False
    hit_stop = bar.low <= terms.stop
    hit_target = target and bar.high > terms.target
    if hit_stop:
        return Ended.STOP, terms.stop, hit_target
    if hit_target:
        return Ended.TARGET, terms.target, False
    return None


def simulate(
    terms: Terms,
    bars: Iterable[BarLike],
    calendar: CalendarLike,
    rules: Rules,
    costs: Costs,
    evaluate_to: date,
) -> TradeResult:
    """What a limit buy on ``terms`` would have done, judged on ``bars`` up to
    ``evaluate_to`` in the market's own ``calendar``."""
    sessions = _Sessions(terms, bars, calendar, rules, evaluate_to)

    def last_date() -> date | None:
        return sessions.last.date if sessions.last is not None else None

    try:
        # The entry window.
        fill = None
        for day in range(1, rules.entry_window_sessions + 1):
            bar = sessions.next()
            if bar is None:
                return TradeResult(Ended.PENDING, last_date=last_date())
            if bar.open <= terms.stop:
                return TradeResult(Ended.CANCELLED, last_date=last_date())
            if bar.open <= terms.limit:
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
            following = sessions.next()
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
    except _Stop as stop:
        return TradeResult(Ended.NOT_SIMULATED, reason=str(stop), last_date=last_date())


def benchmark_return(
    series: Sequence[BenchmarkPoint], start: date, end: date
) -> BenchmarkWindow | None:
    """A benchmark over a trade's days: from its last point before ``start`` (the close
    before the entry session) to its point on ``end``. None when either is missing:
    never an estimate. ``series`` is the benchmark's own, oldest first, already cut at
    the evaluation date by whoever supplies it."""
    before = [p for p in series if p.date < start]
    on_end = [p for p in series if p.date == end]
    if not before or len(on_end) != 1 or end < start:
        return None
    first = max(before, key=lambda p: p.date)
    return BenchmarkWindow(first.date, first.level, end, on_end[0].level)
