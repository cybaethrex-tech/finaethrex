"""Saved packs and responses, and a fake LLM client that replays them."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.analyst import (
    AnalystConfig,
    EvidenceItem,
    EvidenceKind,
    EvidencePack,
    FundamentalsSnapshot,
    LLMResponse,
    Mode,
    PriceSummary,
    Request,
    Subject,
    Usage,
    held_candidate,
    load_config,
)
from finaethrex.store import Store

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "analyst"
T0 = datetime(2026, 11, 28, 7, 0, tzinfo=UTC)


def config(**tables: dict[str, Any]) -> AnalystConfig:
    """The test config, with fields of a table replaced: config(budget={"...": 1})."""
    base = load_config(FIXTURES / "analyst.toml")
    changes = {name: replace(getattr(base, name), **values) for name, values in tables.items()}
    return replace(base, **changes)


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def pack(name: str = "xyz") -> EvidencePack:
    data = json.loads((FIXTURES / "packs" / f"{name}.json").read_text())
    p = data["price"]
    return EvidencePack(
        symbol=data["symbol"],
        market=data["market"],
        currency=data["currency"],
        as_of=date.fromisoformat(data["as_of"]),
        scores=data["scores"],
        raw_values=data["raw_values"],
        price=PriceSummary(
            last_date=date.fromisoformat(p["last_date"]),
            last_close=Decimal(p["last_close"]),
            high_52w=Decimal(p["high_52w"]),
            low_52w=Decimal(p["low_52w"]),
            change_1m=p["change_1m"],
            change_12m=p["change_12m"],
        ),
        fundamentals=tuple(
            FundamentalsSnapshot(
                published_on=date.fromisoformat(f["published_on"]),
                period_end=date.fromisoformat(f["period_end"]),
                values={k: _dec(v) for k, v in f["values"].items()},
            )
            for f in data["fundamentals"]
        ),
        evidence=tuple(
            EvidenceItem(
                id=e["id"],
                kind=EvidenceKind(e["kind"]),
                source=e["source"],
                published_at=datetime.fromisoformat(e["published_at"]),
                text=e["text"],
            )
            for e in data["evidence"]
        ),
        market_rank=data.get("market_rank"),
        market_eligible=data.get("market_eligible"),
    )


def saved(name: str) -> LLMResponse:
    """A saved response, as the Anthropic client would return it."""
    text = (FIXTURES / "responses" / f"{name}.json").read_text()
    data = json.loads(text)
    return LLMResponse(
        text=data["text"],
        model=data["model"],
        usage=Usage(**data["usage"]),
        stop_reason=data["stop_reason"],
        request_id=data["request_id"],
        raw=text,
    )


class FakeLLMClient:
    """Replays a script: each step is a saved response name, an LLMResponse, or an
    exception to raise. Records every request. Fails if the script runs out."""

    def __init__(self, *script: str | LLMResponse | Exception) -> None:
        self.script = list(script)
        self.requests: list[Request] = []

    def complete(self, request: Request) -> LLMResponse:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("the fake client has no saved response left")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return saved(step) if isinstance(step, str) else step

    @property
    def exhausted(self) -> bool:
        return not self.script


class Clock:
    """A fixed clock that moves one millisecond per reading."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


def screened(store: Store, run_id: int, p: EvidencePack, market: str = "LSE") -> Subject:
    candidate = store.add_candidate(run_id, p.symbol, p.currency, dict(p.scores), T0, market=market)
    return Subject(candidate.id, Mode.NEW, p)


def held(store: Store, run_id: int, p: EvidencePack, market: str = "LSE") -> Subject:
    candidate = held_candidate(store, run_id, p.symbol, p.currency, T0, market=market)
    return Subject(candidate.id, Mode.REVIEW, p)
