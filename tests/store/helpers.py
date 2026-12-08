"""Builds decision chains from the saved fixture, using the real risk gate."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from finaethrex.risk import Decision, Order, Verdict, evaluate, load_limits
from finaethrex.store import (
    Analysis,
    Approval,
    Candidate,
    OrderRecord,
    Proposal,
    RiskVerdictRecord,
    Run,
    Store,
)
from tests.risk.helpers import FIXTURES as RISK_FIXTURES
from tests.risk.helpers import exit_order, load_account

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "store"
CHAIN = json.loads((FIXTURES / "chain.json").read_text())
LIMITS = load_limits(RISK_FIXTURES / "limits_default.toml")
FLAT = load_account("account_flat.json")  # the gate passes the fixture order
EXHAUSTED = load_account("account_exhausted.json")  # the gate blocks it

T0 = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)  # fixed clock: tests never read system time


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def fixture_order(**changes) -> Order:
    data = dict(CHAIN["order"], **changes)
    for name in ("entry_price", "stop", "target"):
        if isinstance(data.get(name), str):
            data[name] = Decimal(data[name])
    return Order(**data)


def payload() -> dict:
    data = dict(CHAIN["payload"])
    data["limit_price"] = Decimal(data["limit_price"])
    return data


def gate(order: Order, now: datetime, *, passing: bool = True) -> Verdict:
    (verdict,) = evaluate([order], FLAT if passing else EXHAUSTED, LIMITS, now=now)
    assert verdict.decision is (Decision.PASS if passing else Decision.BLOCK), verdict.reasons
    return verdict


@dataclass
class Chain:
    run: Run
    candidate: Candidate
    analysis: Analysis
    proposal: Proposal
    shown_verdict: RiskVerdictRecord | None = None
    approval: Approval | None = None
    send_verdict: RiskVerdictRecord | None = None
    order: OrderRecord | None = None


def build_proposal(
    store: Store, symbol: str = "XYZ", run: Run | None = None, *, market: str | None = None
) -> Chain:
    """Run -> candidate -> analysis -> proposal, at T0 + 0/60/120/180s."""
    run = run or store.start_run(T0)
    c = CHAIN["candidate"]
    candidate = store.add_candidate(
        run.id, symbol, c["currency"], c["scores"], at(60), market=market or c["market"]
    )
    a = CHAIN["analysis"]
    analysis = store.add_analysis(
        candidate.id,
        model=a["model"],
        prompt=a["prompt"],
        response=a["response"],
        verdict=a["verdict"],
        confidence=Decimal(a["confidence"]),
        thesis=a["thesis"],
        invalidation=a["invalidation"],
        created_at=at(120),
    )
    proposal = store.add_proposal(analysis.id, fixture_order(symbol=symbol), at(180))
    return Chain(run, candidate, analysis, proposal)


def build_approved(store: Store, symbol: str = "XYZ", *, chain: Chain | None = None) -> Chain:
    """Proposal, a PASS shown to the user at +190s, the run finished as succeeded at +300s
    (only then can a proposal from an analysis be approved), approved at +400s (verdict
    now stale), and a fresh PASS from re-running the gate at +410s, ready to send."""
    chain = chain or build_proposal(store, symbol)
    order = chain.proposal.order
    chain.shown_verdict = store.add_risk_verdict(chain.proposal.id, gate(order, at(190)))
    chain.run = store.finish_run(chain.run.id, "succeeded", at(300))
    chain.approval = store.add_approval(chain.shown_verdict.id, "approve", at(400), note="ok")
    chain.send_verdict = store.add_risk_verdict(chain.proposal.id, gate(order, at(410)))
    return chain


def send(store: Store, chain: Chain, *, client_order_id: str | None = None, **changes):
    kwargs = {
        "client_order_id": client_order_id or CHAIN["client_order_id"],
        "broker": CHAIN["broker"],
        "mode": "paper",
        "payload": payload(),
        "sent_at": at(411),
    }
    kwargs.update(changes)
    return store.add_order(chain.approval.id, chain.send_verdict.id, **kwargs)


def build_full(store: Store, *, chain: Chain | None = None) -> Chain:
    """The whole fixture chain: sent at +411s, events and fills at +412s onward."""
    chain = build_approved(store, chain=chain)
    chain.order = send(store, chain)
    fills = iter(CHAIN["fills"])
    for i, event in enumerate(CHAIN["events"]):
        when = at(412 + 3 * i)
        if event["status"] in ("partially_filled", "filled"):
            f = next(fills)
            store.add_fill(
                chain.order.id,
                broker_fill_id=f["broker_fill_id"],
                qty=f["qty"],
                price=Decimal(f["price"]),
                fee=Decimal(f["fee"]),
                currency=f["currency"],
                side=f["side"],
                leg=f["leg"],
                filled_at=when,
            )
        store.add_order_event(chain.order.id, event["status"], when, event["detail"])
    return chain


INVESTED = load_account("account_invested.json")  # holds AAPL 250 and MSFT 50, in GBP


def send_manual_exit(store: Store, symbol: str = "AAPL", qty: int = 100) -> OrderRecord:
    """A manual exit of a held position, passed by the gate, approved and sent at +0..3s."""
    order = exit_order(symbol, qty)

    def passing(now: datetime) -> Verdict:
        (verdict,) = evaluate([order], INVESTED, LIMITS, now=now)
        assert verdict.decision is Decision.PASS, verdict.reasons
        return verdict

    proposal = store.add_exit_proposal(order, at(0), source="manual", reason="take profit")
    shown = store.add_risk_verdict(proposal.id, passing(at(1)))
    approval = store.add_approval(shown.id, "approve", at(2))
    return store.add_order(
        approval.id,
        shown.id,
        client_order_id=f"manual-{proposal.id}",
        broker="paper",
        mode="paper",
        payload={"symbol": symbol, "side": "sell", "qty": qty},
        sent_at=at(3),
    )
