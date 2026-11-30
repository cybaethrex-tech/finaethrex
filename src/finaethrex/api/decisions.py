"""The user's decisions: approve, reject, propose a manual exit.

This is the only dashboard module that writes to the store. Nothing here sends an
order: approving records a decision, and sending is the broker module's job.

Approving re-runs the risk gate for that one order against the current account state
and the current time, behind every entry already approved but not yet sent, and
stores the fresh verdict. The approval is recorded only if that verdict is a PASS.

* An entry whose latest verdict is a BLOCK can be rejected but never approved.
* A proposal from an analysis can be approved only once its run has succeeded (the
  database enforces this too). Rule and manual exits do not depend on any run.
* An exit is always re-checked, even after a BLOCK: being unable to leave a position
  because of a stale or broken account snapshot would be the riskier failure. It is
  approved only on a fresh PASS, like everything else.

The database also requires a PASS behind every approval and allows one decision per
proposal.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from finaethrex.account import AccountProvider, AccountUnavailable
from finaethrex.api.clock import Clock
from finaethrex.api.queries import approved_unsent_orders, pending_exit
from finaethrex.risk import Decision, Order, RiskLimits, Verdict, evaluate
from finaethrex.store import ApprovalDecision, ProposalSource, RunStatus, Store, StoreError

MAX_TEXT = 2000


class Result(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    NOW_BLOCKED = "now_blocked"  # the fresh verdict is a BLOCK: nothing approved
    EXIT_BLOCKED = "exit_blocked"  # an exit's fresh verdict is a BLOCK: it can be re-checked
    BLOCKED = "blocked"  # the latest stored verdict is a BLOCK: cannot be approved
    RUN_NOT_SUCCEEDED = "run_not_succeeded"  # from an analysis in a failed run
    RUN_STILL_RUNNING = "run_still_running"  # from an analysis in a run still open
    EXPIRED = "expired"  # from an analysis in a run a newer successful run superseded
    ALREADY_DECIDED = "already_decided"
    NO_VERDICT = "no_verdict"
    NO_ACCOUNT = "no_account"
    NOT_FOUND = "not_found"
    EXIT_PROPOSED = "exit_proposed"
    EXIT_NOT_HELD = "exit_not_held"
    EXIT_PENDING = "exit_pending"
    REASON_REQUIRED = "reason_required"
    BAD_TEXT = "bad_text"


@dataclass(frozen=True)
class Outcome:
    result: Result
    proposal_id: int | None = None
    existing: int | None = None  # e.g. the exit already pending


class BadText(ValueError):
    pass


def clean_text(value: str | None, *, required: bool) -> str | None:
    """A note or reason: stripped, at most MAX_TEXT characters, no control characters
    other than newlines and tabs. Empty is None (or BadText when required)."""
    text = (value or "").strip()
    if not text:
        if required:
            raise BadText("required")
        return None
    if len(text) > MAX_TEXT:
        raise BadText("too long")
    if any(ord(c) < 32 and c not in "\n\r\t" for c in text) or "\x7f" in text:
        raise BadText("control characters")
    return text


def _gate(
    store: Store,
    order: Order,
    account_provider: AccountProvider,
    limits: RiskLimits,
    clock: Clock,
    exclude: int | None,
) -> Verdict:
    """The order's verdict, checked after every approved-but-unsent order."""
    now = clock.now()
    account = account_provider.account_state(now)
    ahead = approved_unsent_orders(store, exclude=exclude)
    verdicts = evaluate([*ahead, order], account, limits, now=now)
    return verdicts[-1]


class _AlreadyDecided(Exception):
    pass


def _add_approval(store: Store, verdict_id: int, decision, at, note) -> None:
    try:
        store.add_approval(verdict_id, decision, at, note)
    except StoreError as exc:
        if "UNIQUE" in str(exc):  # a decision got in first: the database said no
            raise _AlreadyDecided from exc
        raise


def approve(
    store: Store,
    proposal_id: int,
    note: str | None,
    *,
    account_provider: AccountProvider,
    limits: RiskLimits,
    clock: Clock,
) -> Outcome:
    try:
        with store.transaction():
            try:
                t = store.trace(proposal_id)
            except StoreError:
                return Outcome(Result.NOT_FOUND, proposal_id)
            if t.approval is not None:
                return Outcome(Result.ALREADY_DECIDED, proposal_id)
            if not t.risk_verdicts:
                return Outcome(Result.NO_VERDICT, proposal_id)
            p = t.proposal
            if p.source is ProposalSource.ANALYSIS:
                status = store.get_run(p.run_id).status
                if status is RunStatus.RUNNING:
                    return Outcome(Result.RUN_STILL_RUNNING, proposal_id)
                if status is not RunStatus.SUCCEEDED:
                    return Outcome(Result.RUN_NOT_SUCCEEDED, proposal_id)
                if p.run_id != store.latest_succeeded_run_id():
                    return Outcome(Result.EXPIRED, proposal_id)
            order = t.proposal.order
            is_exit = order.intent == "exit"
            if t.risk_verdicts[-1].decision is not Decision.PASS and not is_exit:
                return Outcome(Result.BLOCKED, proposal_id)
            try:
                fresh = _gate(store, order, account_provider, limits, clock, proposal_id)
            except AccountUnavailable:
                return Outcome(Result.NO_ACCOUNT, proposal_id)
            record = store.add_risk_verdict(proposal_id, fresh)
            if record.decision is not Decision.PASS:
                return Outcome(Result.EXIT_BLOCKED if is_exit else Result.NOW_BLOCKED, proposal_id)
            # The verdict's own time: never earlier than the verdict, whatever the clock does.
            _add_approval(store, record.id, ApprovalDecision.APPROVE, fresh.created_at, note)
    except _AlreadyDecided:
        return Outcome(Result.ALREADY_DECIDED, proposal_id)
    return Outcome(Result.APPROVED, proposal_id)


def reject(store: Store, proposal_id: int, note: str | None, *, clock: Clock) -> Outcome:
    """Reject against the latest verdict the user was shown. No gate run is needed."""
    try:
        with store.transaction():
            try:
                t = store.trace(proposal_id)
            except StoreError:
                return Outcome(Result.NOT_FOUND, proposal_id)
            if t.approval is not None:
                return Outcome(Result.ALREADY_DECIDED, proposal_id)
            if not t.risk_verdicts:
                return Outcome(Result.NO_VERDICT, proposal_id)
            verdict_id = t.risk_verdicts[-1].id
            now = max(clock.now(), t.risk_verdicts[-1].created_at)
            _add_approval(store, verdict_id, ApprovalDecision.REJECT, now, note)
    except _AlreadyDecided:
        return Outcome(Result.ALREADY_DECIDED, proposal_id)
    return Outcome(Result.REJECTED, proposal_id)


def propose_manual_exit(
    store: Store,
    symbol: str,
    reason: str,
    *,
    account_provider: AccountProvider,
    limits: RiskLimits,
    clock: Clock,
) -> Outcome:
    """Log a full exit of a held position with the user's reason, and gate it.

    The quantity and currency come from the account state, never from the form. The
    exit then waits for the user's approval like any other proposal."""
    with store.transaction():
        now = clock.now()
        try:
            account = account_provider.account_state(now)
        except AccountUnavailable:
            return Outcome(Result.NO_ACCOUNT)
        position = next((p for p in account.positions if p.symbol == symbol), None)
        if position is None:
            return Outcome(Result.EXIT_NOT_HELD)
        existing = pending_exit(store, symbol)
        if existing is not None:
            return Outcome(Result.EXIT_PENDING, existing=existing)
        order = Order(
            symbol=position.symbol,
            side="sell",
            intent="exit",
            qty=position.qty,
            instrument="equity",
            currency=position.currency,
        )
        proposal = store.add_exit_proposal(order, now, source=ProposalSource.MANUAL, reason=reason)
        verdict = _gate(store, order, account_provider, limits, clock, None)
        store.add_risk_verdict(proposal.id, verdict)
    return Outcome(Result.EXIT_PROPOSED, proposal.id)
