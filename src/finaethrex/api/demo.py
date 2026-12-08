"""Seed a store with one complete weekly run, for the tests and the local demo.

The spec (``tests/fixtures/api/run.json``) gives the account, the screen, and each
symbol's analyst result with its evidence. From it this writes what the pipeline would:
the screen result, candidates, two logged calls and an outcome per symbol (the prompt
is built by the real ``analyst.prompt.build_request``), the analyst's totals, an
account snapshot, and then runs the real proposer, which sizes, gates and logs the
proposals. Nothing here reads the clock or the network.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.analyst.config import AnalystConfig
from finaethrex.analyst.models import (
    EvidenceItem,
    EvidenceKind,
    EvidencePack,
    Mode,
    PriceSummary,
)
from finaethrex.analyst.prompt import build_request
from finaethrex.proposer import ProposerConfig, propose
from finaethrex.risk import AccountState, Position, RiskLimits
from finaethrex.screener import Bar, TradingCalendar
from finaethrex.store import Run, Store

CONFIG_HASH = "c0" * 32
DEMO_MARKET = "LSE"  # every company in the demo spec is an invented London share, in GBP


def _positions(spec: Mapping[str, Any]) -> tuple[Position, ...]:
    return tuple(
        Position(p["symbol"], p["qty"], Decimal(p["last_price"]), p["currency"])
        for p in spec["account"]["positions"]
    )


def _bars(close: Decimal, spread: Decimal, as_of: date, calendar: TradingCalendar, n: int = 40):
    days: list[date] = []
    day = as_of
    while len(days) < n:
        if calendar.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return tuple(
        Bar(d, close, close + spread, close - spread, close, close, 1_000_000) for d in days[::-1]
    )


def _pack(subject: Mapping[str, Any], as_of: date) -> EvidencePack:
    close = Decimal(subject.get("close", "10.00"))
    return EvidencePack(
        symbol=subject["symbol"],
        market=DEMO_MARKET,
        currency="GBP",
        as_of=as_of,
        scores=subject.get("scores", {}),
        raw_values={},
        price=PriceSummary(as_of, close, close * Decimal("1.2"), close * Decimal("0.8"), 0.02, 0.1),
        fundamentals=(),
        evidence=tuple(
            EvidenceItem(
                id=e["id"],
                kind=EvidenceKind(e["kind"]),
                source=e["source"],
                published_at=datetime.fromisoformat(e["published_at"]),
                text=e["text"],
            )
            for e in subject["evidence"]
        ),
    )


def _answer(subject: Mapping[str, Any], verdict: str) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "confidence": subject["confidence"],
            "thesis": subject["thesis"],
            "invalidation": subject["invalidation"],
            "key_risks": subject["key_risks"],
            "evidence_ids": subject["evidence_ids"],
        }
    )


def seed_run(
    store: Store,
    spec: Mapping[str, Any],
    *,
    limits: RiskLimits,
    proposer_config: ProposerConfig,
    analyst_config: AnalystConfig,
    calendar: TradingCalendar,
) -> Run:
    """Write one finished run from ``spec``. Returns the run."""
    now = datetime.fromisoformat(spec["now"])
    as_of = date.fromisoformat(spec["as_of"])
    t = iter(range(1, 10_000))

    def tick() -> datetime:
        return now - timedelta(hours=3) + timedelta(seconds=next(t))

    run = store.start_run(now - timedelta(hours=3))
    screen = spec["screen"]
    scored = [
        {
            "symbol": s["symbol"],
            "currency": "GBP",
            "market": DEMO_MARKET,
            "rank": s["rank"],
            "selected": s["selected"],
            "combined": s["combined"],
            "components": {},
            "raw": {},
            "flags": [],
            "quality_missing_reason": None,
        }
        for s in screen["scored"]
    ]
    excluded = [
        {
            "symbol": e["symbol"],
            "currency": "GBP",
            "market": DEMO_MARKET,
            "code": e["code"],
            "detail": e["detail"],
            "value": None,
        }
        for e in screen["excluded"]
    ]
    store.add_screen_run(
        run.id,
        as_of=as_of,
        config_hash=CONFIG_HASH,
        result={
            "as_of": as_of.isoformat(),
            "config_hash": CONFIG_HASH,
            "universe_size": len(scored) + len(excluded),
            "eligible_count": len(scored),
            "excluded_count": len(excluded),
            "top_n": screen["top_n"],
            "weights": {},
            "scored": scored,
            "excluded": excluded,
            "config": {},
        },
        created_at=tick(),
    )
    combined = {s["symbol"]: s["combined"] for s in screen["scored"]}

    bars: dict[str, Any] = {}
    totals = {"calls": 0, "input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
    for subject in spec["subjects"]:
        symbol = subject["symbol"]
        held = subject["origin"] == "held"
        mode = Mode.REVIEW if held else Mode.NEW
        scores = {} if held else {"combined": combined[symbol]}
        candidate = store.add_candidate(
            run.id, symbol, "GBP", scores, tick(), market=DEMO_MARKET, origin=subject["origin"]
        )
        if not held:
            bars[symbol] = _bars(
                Decimal(subject.get("close", "10.00")), Decimal("0.25"), as_of, calendar
            )
        request = build_request(_pack(subject, as_of), mode, analyst_config)
        outcome = subject["outcome"]
        verdicts = subject.get("call_verdicts") or [subject.get("verdict")] * 2
        for index, verdict in enumerate(verdicts, start=1):
            ok = verdict is not None
            tokens = (5200, 410, 4800 if index == 1 else 0, 0 if index == 1 else 4800)
            totals["calls"] += 1
            for key, value in zip(
                ("input", "output", "cache_write", "cache_read"), tokens, strict=True
            ):
                totals[key] += value
            store.add_analysis(
                candidate.id,
                model=analyst_config.model.name,
                prompt=request.text,
                response=_answer(subject, verdict) if ok else "",
                verdict=verdict,
                confidence=Decimal(subject["confidence"]) if ok else None,
                thesis=subject["thesis"] if ok else None,
                invalidation=subject["invalidation"] if ok else None,
                created_at=tick(),
                mode=mode.value,
                kind="call",
                call_index=index,
                attempt=1,
                prompt_hash=request.sha256,
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                cache_creation_input_tokens=tokens[2],
                cache_read_input_tokens=tokens[3],
                stop_reason="end_turn" if ok else "refusal",
                request_id=f"req_demo_{symbol.lower()}_{index}",
                failure_reason=None if ok else "refusal",
                key_risks=subject["key_risks"] if ok else None,
                evidence_ids=subject["evidence_ids"] if ok else None,
            )
        agreed = outcome == "agreed"
        store.add_analysis(
            candidate.id,
            model=analyst_config.model.name,
            prompt=request.text,
            response=_answer(subject, subject["verdict"]) if agreed else "",
            verdict=subject["verdict"] if agreed else None,
            confidence=Decimal(subject["confidence"]) if agreed else None,
            thesis=subject["thesis"] if agreed else None,
            invalidation=subject["invalidation"] if agreed else None,
            created_at=tick(),
            mode=mode.value,
            kind="outcome",
            prompt_hash=request.sha256,
            outcome=outcome,
            failure_reason=None if agreed else subject["failure_reason"],
            key_risks=subject["key_risks"] if agreed else None,
            evidence_ids=subject["evidence_ids"] if agreed else None,
        )

    store.add_analyst_run(
        run.id,
        model=analyst_config.model.name,
        config_hash=CONFIG_HASH,
        config={"demo": True},
        subjects=len(spec["subjects"]),
        symbols_called=len(spec["subjects"]),
        calls=totals["calls"],
        input_tokens=totals["input"],
        output_tokens=totals["output"],
        cache_creation_input_tokens=totals["cache_write"],
        cache_read_input_tokens=totals["cache_read"],
        estimated_cost=Decimal(spec["analyst_cost"]),
        cost_currency="USD",
        stopped_by=None,
        created_at=tick(),
    )

    acct = spec["account"]
    positions = _positions(spec)
    equity = Decimal(acct["cash"]) + sum((p.last_price * p.qty for p in positions), Decimal(0))
    store.add_snapshot(
        taken_at=tick(),
        currency="GBP",
        cash=Decimal(acct["cash"]),
        equity=equity,
        positions=positions,
        markets={p.symbol: DEMO_MARKET for p in positions},
        run_id=run.id,
    )
    account = AccountState(
        cash=Decimal(acct["cash"]),
        positions=positions,
        start_of_day_equity=equity,
        pnl_today=Decimal(acct["pnl_today"]),
    )
    # The demo has London shares only and no US holiday list, so US entries are switched
    # off: a US buy would be skipped as market_not_traded, never priced on London's days.
    calendars = {DEMO_MARKET: calendar, "US": TradingCalendar()}
    proposer_config = replace(proposer_config, entry_markets=(DEMO_MARKET,))
    propose(
        store,
        run.id,
        bars,
        account,
        limits,
        proposer_config,
        calendars,
        as_of,
        market_dates={},
        now=now,
    )
    return store.finish_run(run.id, "succeeded", now)
