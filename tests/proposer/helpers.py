"""Fixtures for the proposer: limits, calendar, bars, accounts and analyst outcomes."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.proposer import ProposerConfig, load_config, propose
from finaethrex.risk import AccountState, Order, Position, load_limits
from finaethrex.screener import Bar, TradingCalendar
from finaethrex.screener import load_config as load_screener_config
from finaethrex.store import Run, Store

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
LIMITS = load_limits(FIXTURES / "risk" / "limits_default.toml")
CONFIG = load_config(FIXTURES / "proposer" / "proposer.toml", LIMITS)
SCREENER = load_screener_config(FIXTURES / "screener" / "screener.toml")
CALENDAR = SCREENER.calendar_for("LSE")
US_CALENDAR = SCREENER.calendar_for("US")
CALENDARS = {"LSE": CALENDAR, "US": US_CALENDAR}
ATR_BY_HAND = json.loads((FIXTURES / "proposer" / "atr_by_hand.json").read_text())

AS_OF = date(2026, 11, 27)  # a Friday
NOW = datetime(2026, 11, 27, 17, 0, tzinfo=UTC)  # 17:00 in London too (GMT)
HASH = "ab" * 32


def bar(day: date, close: str | Decimal, spread: str = "0.25", high=None, low=None) -> Bar:
    c = Decimal(close)
    h = Decimal(high) if high is not None else c + Decimal(spread)
    lo = Decimal(low) if low is not None else c - Decimal(spread)
    return Bar(day, c, h, lo, c, c, 1_000_000)


def trading_days(end: date, count: int, calendar: TradingCalendar = CALENDAR) -> list[date]:
    days: list[date] = []
    day = end
    while len(days) < count:
        if calendar.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def flat(
    close: str = "10.00",
    count: int = 30,
    end: date = AS_OF,
    spread: str = "0.25",
    calendar: TradingCalendar = CALENDAR,
):
    """Bars at one close on consecutive trading days ending at ``end`` (on ``calendar``):
    every true range is 2 x spread, so ATR = 2 x spread (0.50 by default)."""
    return tuple(bar(d, close, spread) for d in trading_days(end, count, calendar))


def hand_bars(case: str) -> tuple[Bar, ...]:
    return tuple(
        Bar(
            date.fromisoformat(b["date"]),
            Decimal(b["open"]),
            Decimal(b["high"]),
            Decimal(b["low"]),
            Decimal(b["close"]),
            Decimal(b["close"]),
            1_000_000,
        )
        for b in ATR_BY_HAND[case]["bars"]
    )


def account(
    cash: str = "100000",
    positions: tuple[Position, ...] = (),
    pnl_today: str = "0",
    placed_today: tuple[Order, ...] = (),
    placed_this_week: tuple[Order, ...] = (),
) -> AccountState:
    equity = Decimal(cash) + sum((p.last_price * p.qty for p in positions), Decimal(0))
    return AccountState(
        cash=Decimal(cash),
        positions=positions,
        start_of_day_equity=equity,
        pnl_today=Decimal(pnl_today),
        placed_today=placed_today,
        placed_this_week=placed_this_week,
    )


def position(symbol: str, qty: int = 100, price: str = "10.00") -> Position:
    return Position(symbol, qty, Decimal(price), "GBP")


def placed_entry(symbol: str) -> Order:
    return Order(
        symbol=symbol,
        side="buy",
        intent="entry",
        qty=10,
        instrument="equity",
        currency="GBP",
        entry_price=Decimal("10"),
        stop=Decimal("9"),
        target=Decimal("12"),
    )


def _outcome(store: Store, candidate_id: int, mode: str, outcome: str, verdict, confidence):
    agreed = outcome == "agreed"
    return store.add_analysis(
        candidate_id,
        model="claude-opus-5-5",
        prompt="{}",
        response="{}",
        verdict=verdict if agreed else None,
        confidence=Decimal(confidence) if agreed else None,
        thesis="A thesis." if agreed else None,
        invalidation="Guidance is cut." if agreed else None,
        created_at=NOW - timedelta(hours=1),
        mode=mode,
        kind="outcome",
        prompt_hash=HASH,
        outcome=outcome,
        failure_reason=None
        if agreed
        else {"disagreed": "disagreement"}.get(outcome, "call_failed"),
        key_risks=["Execution"] if agreed else None,
        evidence_ids=["n1"] if agreed else None,
    )


@dataclass
class Scenario:
    """A run with analyst outcomes, and the inputs the proposer takes."""

    store: Store
    run: Run
    bars: dict[str, Any] = field(default_factory=dict)
    account: AccountState = field(default_factory=account)
    config: ProposerConfig = CONFIG
    as_of: date = AS_OF
    now: datetime = NOW
    market_dates: dict[str, date] = field(default_factory=dict)  # other markets than London

    def buy(
        self,
        symbol: str,
        confidence: str = "0.8",
        combined: Any = 0.5,
        *,
        bars=None,
        currency: str = "GBP",
        market: str = "LSE",
    ):
        scores = {} if combined is None else {"combined": combined}
        c = self.store.add_candidate(
            self.run.id, symbol, currency, scores, NOW - timedelta(hours=2), market=market
        )
        self.bars[symbol] = flat() if bars is None else bars
        return _outcome(self.store, c.id, "new", "agreed", "buy", confidence)

    def new_outcome(self, symbol: str, outcome: str, verdict: str | None = None):
        c = self.store.add_candidate(
            self.run.id, symbol, "GBP", {"combined": 0.5}, NOW, market="LSE"
        )
        self.bars[symbol] = flat()
        return _outcome(self.store, c.id, "new", outcome, verdict, "0.9")

    def review(
        self,
        symbol: str,
        outcome: str = "agreed",
        verdict: str | None = "sell",
        *,
        currency: str = "GBP",
        market: str = "LSE",
    ):
        c = self.store.add_candidate(
            self.run.id, symbol, currency, {}, NOW, origin="held", market=market
        )
        return _outcome(self.store, c.id, "review", outcome, verdict, "0.8")

    def propose(self, **changes):
        args = {
            "bars": self.bars,
            "account": self.account,
            "limits": LIMITS,
            "config": self.config,
            "calendars": CALENDARS,
            "as_of": self.as_of,
            "market_dates": self.market_dates,
            "now": self.now,
        }
        args.update(changes)
        return propose(self.store, self.run.id, **args)


def outline(summary) -> dict:
    """The parts of a summary that do not depend on row ids."""
    return {
        "proposals": [
            (p.symbol, p.order, p.prices, p.confidence, p.verdict.decision, p.verdict.codes)
            for p in summary.proposals
        ],
        "skipped": [(s.symbol, s.reason, s.detail) for s in summary.skipped],
        "needs_attention": [a.symbol for a in summary.needs_attention],
        "config_hash": summary.config_hash,
    }
