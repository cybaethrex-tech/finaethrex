"""Read-only views for the dashboard pages.

Nothing here writes: it uses the store's get/find/trace methods and plain SELECTs on
the store's connection. ``decisions`` is the only dashboard module that writes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from finaethrex.analyst.stub import STUB_MODEL
from finaethrex.api.equity import EquityNote, equity_note, has_rate
from finaethrex.api.evidence import EvidenceView, cited_evidence
from finaethrex.api.reasons import plain
from finaethrex.api.screen_text import not_selected, selected_text
from finaethrex.risk import Code, Decision, Order, Position, RiskLimits, limits_hash
from finaethrex.risk.fx import Conversion, risk_per_share
from finaethrex.store import (
    AccountSnapshot,
    Analysis,
    AnalystRun,
    Approval,
    ApprovalDecision,
    OrderRecord,
    PipelineRun,
    Proposal,
    ProposalSource,
    ProposerRun,
    RiskVerdictRecord,
    Run,
    RunFailure,
    RunStatus,
    ScreenRun,
    Store,
    StoreError,
    Trace,
)

HUNDRED = Decimal(100)


# runs --------------------------------------------------------------------------------


def latest_run(store: Store) -> Run | None:
    """The latest run: the highest-numbered one that succeeded, the same rule proposal
    expiry uses (migration 0007). With no successful run, the highest-numbered run of
    any status, so a store whose only runs failed still shows them. Ordered by id, not
    by clock: runs start one at a time, so ids follow start order."""
    succeeded = store.latest_succeeded_run_id()
    if succeeded is not None:
        return store.get_run(succeeded)
    row = store.conn.execute("SELECT max(id) FROM runs").fetchone()
    return None if row is None or row[0] is None else store.get_run(row[0])


def all_runs(store: Store) -> list[Run]:
    """Every run, newest first by id."""
    rows = store.conn.execute("SELECT id FROM runs ORDER BY id DESC").fetchall()
    return [store.get_run(r[0]) for r in rows]


def get_run(store: Store, run_id: int) -> Run | None:
    try:
        return store.get_run(run_id)
    except StoreError:
        return None


@dataclass(frozen=True)
class RunFlags:
    """What every page about a run must say up front: whether its analyst was the stub
    (not real AI output) and, for a failed run, the step that failed and why."""

    run: Run
    stub: bool
    failure: RunFailure | None
    pipeline: PipelineRun | None


def run_flags(store: Store, run_id: int | None) -> RunFlags | None:
    if run_id is None:
        return None
    run = get_run(store, run_id)
    if run is None:
        return None
    pipeline = store.get_pipeline_run(run_id)
    analyst = analyst_run(store, run_id)
    stub = (pipeline is not None and pipeline.stub) or (
        analyst is not None and analyst.model == STUB_MODEL
    )
    return RunFlags(run, stub, store.get_run_failure(run_id), pipeline)


def _optional(fn, run_id: int):
    try:
        return fn(run_id)
    except StoreError:
        return None


def screen_run(store: Store, run_id: int) -> ScreenRun | None:
    return _optional(store.get_screen_run, run_id)


def analyst_run(store: Store, run_id: int) -> AnalystRun | None:
    return _optional(store.get_analyst_run, run_id)


def proposer_run(store: Store, run_id: int) -> ProposerRun | None:
    return _optional(store.get_proposer_run, run_id)


def budget_skips(store: Store, run_id: int) -> dict[str | None, int]:
    """How many subjects of the run the analyst's budget cut, per candidate market (None
    for a candidate written before markets were stored): the ``budget_exhausted``
    outcome rows, joined to their candidates."""
    rows = store.conn.execute(
        "SELECT c.market, count(DISTINCT a.candidate_id)"
        " FROM analyses a JOIN candidates c ON c.id = a.candidate_id"
        " WHERE c.run_id = ? AND a.kind = 'outcome' AND a.outcome = 'budget_exhausted'"
        " GROUP BY c.market",
        (run_id,),
    ).fetchall()
    return {market: n for market, n in rows}


def outcomes(store: Store, run_id: int) -> list[Analysis]:
    """The analyst's result per symbol: outcome rows, or legacy rows (kind None)."""
    return [a for a in store.get_analyses(run_id) if a.kind in ("outcome", None)]


def run_equity(store: Store, run_id: int | None) -> Decimal | None:
    """The equity the proposer sized against for this run, from its own record."""
    if run_id is None:
        return None
    pr = proposer_run(store, run_id)
    if pr is None or not isinstance(pr.result, dict):
        return None
    value = pr.result.get("equity")
    try:
        return Decimal(str(value)) if value is not None else None
    except ArithmeticError:
        return None


@dataclass(frozen=True)
class RunSummary:
    run: Run
    screened: int | None  # the universe the screener looked at
    selected: int | None  # screened symbols sent on to the analyst
    analysed: int
    proposed: int
    passed: int
    blocked: int
    undecided: int
    needs_attention: int | None
    analyst: AnalystRun | None
    # For the pipeline figure, which follows screened symbols only, so it only narrows:
    screened_analysed: int = 0  # screened symbols with an analyst outcome
    entries_proposed: int = 0
    entries_passed: int = 0
    held_reviewed: int = 0  # held positions the analyst reviewed (shown apart)
    exits_proposed: int = 0
    flags: RunFlags | None = None


def latest_verdict(store: Store, proposal_id: int) -> RiskVerdictRecord | None:
    verdicts = store.trace(proposal_id).risk_verdicts
    return verdicts[-1] if verdicts else None


def run_summary(store: Store, run: Run) -> RunSummary:
    screen = screen_run(store, run.id)
    screened = selected = None
    if screen is not None and isinstance(screen.result, dict):
        screened = screen.result.get("universe_size")
        selected = sum(1 for s in screen.result.get("scored", []) if s.get("selected"))
    proposals = store.get_proposals(run.id)
    passed = blocked = undecided = entries_passed = 0
    for p in proposals:
        t = store.trace(p.id)
        latest = latest_verdict(store, p.id)
        if latest is not None and latest.decision is Decision.PASS:
            passed += 1
            entries_passed += p.order.intent == "entry"
        else:
            blocked += 1
        if t.approval is None:
            undecided += 1
    pr = proposer_run(store, run.id)
    attention = None
    if pr is not None and isinstance(pr.result, dict):
        attention = len(pr.result.get("needs_attention", []))
    origin = {c.id: c.origin for c in store.get_candidates(run.id)}
    done = outcomes(store, run.id)
    return RunSummary(
        screened_analysed=sum(1 for a in done if origin.get(a.candidate_id) != "held"),
        held_reviewed=sum(1 for a in done if origin.get(a.candidate_id) == "held"),
        entries_proposed=sum(1 for p in proposals if p.order.intent == "entry"),
        entries_passed=entries_passed,
        exits_proposed=sum(1 for p in proposals if p.order.intent == "exit"),
        run=run,
        screened=screened,
        selected=selected,
        analysed=len(done),
        proposed=len(proposals),
        passed=passed,
        blocked=blocked,
        undecided=undecided,
        needs_attention=attention,
        analyst=analyst_run(store, run.id),
        flags=run_flags(store, run.id),
    )


# proposals ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pounds:
    """An entry in another currency in the account's currency, at the rate its latest
    verdict was valued at. The gate's figures use the gate's own arithmetic (risk.fx)
    with the rate margin and conversion cost; the plain ones divide by the rate."""

    pair: str
    rate: Decimal
    date: date
    cost_plain: Decimal
    loss_plain: Decimal | None
    # True when the limits now in use are not the ones the verdict was bound to: the
    # gate's figures below are then left None, never worked out with other margins.
    limits_changed: bool = False
    margin_pct: Decimal | None = None
    cost_pct: Decimal | None = None
    cost_gate: Decimal | None = None  # the most it could cost (cash check)
    loss_gate: Decimal | None = None  # what the loss-per-trade limit checked
    loss_gate_pct: Decimal | None = None  # of the run's equity used for risk


def _pounds(
    o: Order,
    latest: RiskVerdictRecord | None,
    limits: RiskLimits | None,
    equity: Decimal | None,
    equity_currency: str | None,
) -> tuple[Pounds | None, str | None]:
    """(the pounds figures, or why there are none) for an entry priced in a currency
    other than the account's. (None, None) for anything else."""
    if limits is None or o.intent != "entry" or not isinstance(o.entry_price, Decimal):
        return None, None
    base = limits.base_currency
    if o.currency == base:
        return None, None
    pair = f"{base}{o.currency}"
    if latest is None:
        return None, f"it has no risk verdict, so no {pair} rate was used for it."
    rate = latest.fx_rate
    if rate is None or rate.pair != pair:
        why = next((r.detail for r in latest.reasons if r.code is Code.FX_RATE_MISSING), None)
        return None, f"the risk gate had no usable {pair} rate: {why or 'none was recorded'}."
    entry, stop, qty = o.entry_price, o.stop, o.qty
    has_stop = isinstance(stop, Decimal) and stop < entry
    plain = Pounds(
        pair,
        rate.rate,
        rate.date,
        cost_plain=entry * qty / rate.rate,
        loss_plain=(entry - stop) * qty / rate.rate if has_stop else None,
    )
    if limits_hash(limits) != latest.limits_hash:
        return replace(plain, limits_changed=True), None
    conv = Conversion.at(rate, limits)
    loss = risk_per_share(conv, entry, stop) * qty if has_stop else None
    pct = (
        loss / equity * HUNDRED if loss is not None and equity and equity_currency == base else None
    )
    gate = replace(
        plain,
        margin_pct=limits.fx_rate_margin_pct,
        cost_pct=limits.fx_conversion_cost_pct,
        cost_gate=conv.paid_max(entry) * qty,
        loss_gate=loss,
        loss_gate_pct=pct,
    )
    return gate, None


@dataclass(frozen=True)
class ProposalView:
    proposal: Proposal
    analysis: Analysis | None
    evidence: list[EvidenceView]
    equity: Decimal | None
    cost: Decimal | None
    loss_at_stop: Decimal | None
    loss_pct: Decimal | None
    verdicts: tuple[RiskVerdictRecord, ...]
    approval: Approval | None
    order: OrderRecord | None
    run_status: RunStatus | None = None
    # The most recent run that succeeded, when it is not this proposal's own run.
    superseded_by: int | None = None
    other_exits: tuple[int, ...] = ()  # other live exits of the same symbol
    # The run's snapshot: its equity and every holding left out of it.
    note: EquityNote | None = None
    # The currency of ``equity`` (the run snapshot's), when known. The loss at the stop
    # is shown as a share of it only when the order is in the same currency.
    equity_currency: str | None = None
    # An entry in another currency: its figures in the account's currency, or why none.
    pounds: Pounds | None = None
    no_rate: str | None = None

    @property
    def expired(self) -> bool:
        """From an analysis in a run that succeeded, but a newer run has succeeded
        since: it can be rejected, never approved (migration 0007)."""
        return (
            self.proposal.source is ProposalSource.ANALYSIS
            and self.run_status is RunStatus.SUCCEEDED
            and self.superseded_by is not None
        )

    @property
    def run_allows_approval(self) -> bool:
        """A proposal from an analysis needs its run to be the most recent one that
        succeeded. Rule and manual exits do not depend on any run."""
        return self.proposal.source is not ProposalSource.ANALYSIS or (
            self.run_status is RunStatus.SUCCEEDED and self.superseded_by is None
        )

    @property
    def run_still_running(self) -> bool:
        return self.run_status is RunStatus.RUNNING

    @property
    def order_spec(self) -> Order:
        return self.proposal.order

    @property
    def latest(self) -> RiskVerdictRecord | None:
        return self.verdicts[-1] if self.verdicts else None

    @property
    def blocked(self) -> bool:
        return self.latest is None or self.latest.decision is not Decision.PASS

    @property
    def is_exit(self) -> bool:
        return self.proposal.order.intent == "exit"

    @property
    def can_approve(self) -> bool:
        return self.approval is None and not self.blocked and self.run_allows_approval

    @property
    def can_recheck(self) -> bool:
        """A blocked exit: approving re-runs the gate and approves on a fresh PASS."""
        return (
            self.approval is None
            and self.blocked
            and self.is_exit
            and self.latest is not None
            and self.run_allows_approval
        )

    @property
    def can_reject(self) -> bool:
        return self.approval is None and self.latest is not None


def proposal_view(store: Store, proposal_id: int, limits: RiskLimits | None = None) -> ProposalView:
    """Raises StoreError if there is no such proposal. With ``limits``, an entry in
    another currency also gets its pounds figures (``Pounds``)."""
    t: Trace = store.trace(proposal_id)
    p = t.proposal
    o = p.order
    equity = run_equity(store, p.run_id)
    note = None if p.run_id is None else equity_note(store.snapshot_for_run(p.run_id))
    equity_currency = None if note is None else note.currency
    cost = loss = pct = None
    if isinstance(o.entry_price, Decimal):
        cost = o.entry_price * o.qty
        if isinstance(o.stop, Decimal):
            loss = (o.entry_price - o.stop) * o.qty
            # Never a dollar loss over pound equity: no exchange rate is applied here.
            if equity and o.currency == equity_currency:
                pct = loss / equity * HUNDRED
    run_status = None if p.run_id is None else store.get_run(p.run_id).status
    latest = store.latest_succeeded_run_id()
    superseded_by = (
        latest
        if p.source is ProposalSource.ANALYSIS and latest is not None and latest != p.run_id
        else None
    )
    live = o.intent == "exit" and p.id in on_its_way(store, o.symbol)  # the one rule
    evidence = []
    if t.analysis is not None:
        evidence = cited_evidence(t.analysis.prompt, t.analysis.evidence_ids)
    latest_v = t.risk_verdicts[-1] if t.risk_verdicts else None
    pounds, no_rate = _pounds(o, latest_v, limits, equity, equity_currency)
    return ProposalView(
        proposal=p,
        analysis=t.analysis,
        evidence=evidence,
        equity=equity,
        cost=cost,
        loss_at_stop=loss,
        loss_pct=pct,
        verdicts=t.risk_verdicts,
        approval=t.approval,
        order=t.order,
        run_status=run_status,
        superseded_by=superseded_by,
        other_exits=other_live_exits(store, o.symbol, p.id) if live else (),
        note=note,
        equity_currency=equity_currency,
        pounds=pounds,
        no_rate=no_rate,
    )


def run_proposals(store: Store, run_id: int) -> list[ProposalView]:
    return [proposal_view(store, p.id) for p in store.get_proposals(run_id)]


def exits_outside_runs(store: Store, limit: int = 50) -> list[ProposalView]:
    """Manual and rule exits with no run, newest first."""
    rows = store.conn.execute(
        "SELECT id FROM proposals WHERE run_id IS NULL ORDER BY created_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [proposal_view(store, r[0]) for r in rows]


def approved_unsent_orders(store: Store, exclude: int | None = None) -> list[Order]:
    """Orders the user approved that have not been sent yet, oldest approval first.

    They go through the gate ahead of a new approval: entries so that approvals cannot
    add up past cash, position slots or the weekly cap before any of them is sent, and
    exits so that a second exit of the same shares is seen as selling shares that are
    no longer held, and blocked."""
    rows = store.conn.execute(
        "SELECT p.id FROM approvals a JOIN proposals p ON p.id = a.proposal_id"
        " LEFT JOIN orders o ON o.approval_id = a.id"
        " WHERE a.decision = 'approve' AND o.id IS NULL"
        " ORDER BY a.created_at, a.id"
    ).fetchall()
    return [store.trace(r[0]).proposal.order for r in rows if r[0] != exclude]


# The one rule for an exit of a symbol that is on its way, so that no second exit is
# offered or accepted (Home, every Needs attention card, the manual exit on the server):
# - it can still be approved: it has a risk verdict, is undecided, and is not from an
#   analysis whose run is not the latest that succeeded (expired, open or failed); or
# - it is approved and its order is not yet sent; or
# - its order was sent and is not finished: not filled in full, and its latest broker
#   event is not filled, rejected or cancelled.
# Anything else (no verdict, rejected, expired, finished or failed at the broker) leaves
# the holding free to be exited by hand again.
_ON_ITS_WAY = (
    "SELECT p.id FROM proposals p LEFT JOIN approvals a ON a.proposal_id = p.id"
    " LEFT JOIN orders o ON o.approval_id = a.id"
    " WHERE p.symbol = ? AND p.intent = 'exit' AND ("
    " (a.id IS NULL"
    "  AND EXISTS (SELECT 1 FROM risk_verdicts v WHERE v.proposal_id = p.id)"
    "  AND (p.source != 'analysis'"
    "       OR p.run_id IS (SELECT max(id) FROM runs WHERE status = 'succeeded')))"
    " OR (a.decision = 'approve' AND o.id IS NULL)"
    " OR (o.id IS NOT NULL"
    "  AND coalesce((SELECT sum(f.qty) FROM fills f WHERE f.order_id = o.id), 0) < p.qty"
    "  AND coalesce((SELECT e.status FROM order_events e WHERE e.order_id = o.id"
    "      ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1), '')"
    "      NOT IN ('filled', 'rejected', 'cancelled')))"
)


def on_its_way(store: Store, symbol: str) -> tuple[int, ...]:
    """The exits of ``symbol`` on its way (see ``_ON_ITS_WAY``), newest first."""
    rows = store.conn.execute(_ON_ITS_WAY + " ORDER BY p.id DESC", (symbol,)).fetchall()
    return tuple(r[0] for r in rows)


def pending_exit(store: Store, symbol: str) -> int | None:
    """The newest exit of ``symbol`` on its way, which stops another (``_ON_ITS_WAY``)."""
    ways = on_its_way(store, symbol)
    return ways[0] if ways else None


def _pending(store: Store, symbol: str) -> dict[str, Any]:
    """A Needs attention card's exit on its way (shown in place of the form), and what
    it is doing."""
    pid = pending_exit(store, symbol)
    if pid is None:
        return {"pending_exit": None, "exit_state": None}
    return {"pending_exit": pid, "exit_state": STATE_TEXT[exit_state(store.trace(pid), True)]}


def other_live_exits(store: Store, symbol: str, proposal_id: int) -> tuple[int, ...]:
    """Other exits of ``symbol`` on their way (``_ON_ITS_WAY``). Two can exist when a
    manual exit was proposed while a run was open and that run then succeeded with an AI
    exit of its own. Only one of them can be sent."""
    return tuple(sorted(i for i in on_its_way(store, symbol) if i != proposal_id))


# needs attention -----------------------------------------------------------------------


@dataclass(frozen=True)
class AttentionItem:
    symbol: str
    outcome: str | None
    failure_reason: str | None
    analysis: Analysis | None
    held_qty: int | None
    pending_exit: int | None
    # What the pending exit is doing, when it is not simply waiting (e.g. sent).
    exit_state: str | None = None


def exit_anchor(symbol: str) -> str:
    """The id of ``symbol``'s card on Needs attention, and Home's link fragment to it:
    ASCII letters and digits kept, every other character as _ and six hex digits, so it
    is safe in both and two symbols never share one."""
    return "exit-" + "".join(c if c.isascii() and c.isalnum() else f"_{ord(c):06x}" for c in symbol)


# What one exit proposal is doing. On its way (``_ON_ITS_WAY``): one of ``LIVE_STATES``.
LIVE_STATES = frozenset({"sent", "approved", "waiting", "blocked"})
STATE_TEXT = {
    "sent": "was sent to the broker and is awaiting its fill",
    "approved": "is approved and not yet sent",
    "waiting": "passed the risk gate and is waiting for your decision",
    "blocked": "was blocked by the risk gate: re-check it or reject it",
}
STATE_TITLE = {
    "sent": "exit sent, awaiting its fill",
    "approved": "exit approved, not yet sent",
    "waiting": "exit waiting for your decision",
    "blocked": "exit blocked by the risk gate",
}
STATE_BADGE = {
    "sent": "exit sent",
    "approved": "exit approved",
    "waiting": "exit waiting",
    "blocked": "exit blocked",
}
_ENDED_TEXT = {
    "filled": "was filled",
    "expired": "can no longer be approved: its run is not the latest that succeeded",
    "rejected": "was rejected by you",
    "broker_rejected": "was rejected by the broker",
    "broker_cancelled": "was cancelled at the broker",
    "unchecked": "was never checked by the risk gate, so it cannot be approved",
}


def exit_state(t: Trace, live: bool) -> str:
    """One of ``LIVE_STATES`` when ``live`` (on its way), else a key of ``_ENDED_TEXT``."""
    if t.order is not None:
        last = t.order_events[-1].status.value if t.order_events else None
        if live:
            return "sent"
        if last in ("rejected", "cancelled"):
            return f"broker_{last}"
        return "filled"
    if t.approval is not None:
        return "approved" if live else "rejected"
    if not t.risk_verdicts:
        return "unchecked"
    if not live:
        return "expired"
    return "waiting" if t.risk_verdicts[-1].decision is Decision.PASS else "blocked"


@dataclass(frozen=True)
class SkippedSell:
    """A holding whose latest AI review said sell, and whose own AI exit is not passed
    and on its way, nor filled. ``state`` is that of the exit on its way it is linked to
    (one of ``LIVE_STATES``), or None when there is none: then it is exited by hand."""

    symbol: str
    reason: str  # in plain English, then what was recorded
    blocked: bool  # its AI exit's latest risk verdict is BLOCK
    proposed: bool  # an AI exit was proposed for it
    state: str | None
    exit_id: int | None  # the exit ``state`` is of
    own_linked: bool  # that exit is its own AI exit
    analysis: Analysis
    held_qty: int

    @property
    def title(self) -> str:
        if self.state is not None:
            return f"{self.symbol}: the analyst said sell; {STATE_TITLE[self.state]}"
        if self.blocked:
            return f"{self.symbol}: the analyst said sell, but the risk gate blocked its exit"
        if self.proposed:
            return f"{self.symbol}: the analyst said sell, but its exit did not go through"
        return f"{self.symbol}: the analyst said sell, but no exit was proposed"

    @property
    def badge(self) -> str:
        if self.state is not None:
            return STATE_BADGE[self.state]
        if self.blocked:
            return "exit blocked"
        return "sell not exited" if self.proposed else "sell not proposed"

    @property
    def detail(self) -> str:
        if self.state is None:
            return f"{self.reason} Exit it by hand from Needs attention."
        if self.own_linked and self.state == "blocked":  # the reason already says blocked
            return f"{self.reason} Re-check or reject exit proposal #{self.exit_id}."
        return f"{self.reason} Exit proposal #{self.exit_id} {STATE_TEXT[self.state]}."


# The latest review outcome of a symbol from a finished run (a running run's proposer may
# not have acted yet). A newer review, whatever it said, supersedes an older sell.
_LATEST_REVIEW = (
    "SELECT a.id FROM analyses a JOIN runs r ON r.id = a.run_id"
    " WHERE a.symbol = ? AND a.kind = 'outcome' AND a.mode = 'review'"
    " AND r.status != 'running' ORDER BY a.run_id DESC, a.id DESC LIMIT 1"
)


def _with_detail(text: str, detail: object) -> str:
    if isinstance(detail, str) and detail.strip():
        return f"{text} Recorded: {detail.strip().rstrip('.')}."
    return text


def _skip_reason(store: Store, analysis: Analysis) -> str:
    pr = proposer_run(store, analysis.run_id)
    skipped = pr.result.get("skipped") if pr and isinstance(pr.result, dict) else None
    for entry in skipped if isinstance(skipped, list) else ():
        if isinstance(entry, dict) and entry.get("analysis_id") == analysis.id:
            return _with_detail(plain("skip", entry.get("reason")), entry.get("detail"))
    if pr is None:
        return f"Run #{analysis.run_id} ended before the proposer built its exit."
    return "The proposer recorded neither an exit nor a skip for it."


# An exit of the symbol, proposed after the review, that finished filled: in full, or
# its broker's latest event says so.
_FILLED_SINCE = (
    "SELECT p.id FROM proposals p JOIN orders o ON o.proposal_id = p.id"
    " WHERE p.symbol = ? AND p.intent = 'exit' AND p.created_at >= ?"
    " AND (coalesce((SELECT sum(f.qty) FROM fills f WHERE f.order_id = o.id), 0) >= p.qty"
    "  OR (SELECT e.status FROM order_events e WHERE e.order_id = o.id"
    "      ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1) = 'filled')"
    " LIMIT 1"
)


def _sell(store: Store, analysis: Analysis, qty: int) -> SkippedSell | None:
    """The item for a held sell review, or None when its own AI exit passed the gate and
    is on its way, or an exit of the holding has filled since the review."""
    created = store.conn.execute(
        "SELECT created_at FROM analyses WHERE id = ?", (analysis.id,)
    ).fetchone()[0]
    if store.conn.execute(_FILLED_SINCE, (analysis.symbol, created)).fetchone():
        return None
    ways = on_its_way(store, analysis.symbol)
    own_ids = [
        r[0]
        for r in store.conn.execute(
            "SELECT id FROM proposals WHERE analysis_id = ? AND intent = 'exit' ORDER BY id DESC",
            (analysis.id,),
        ).fetchall()
    ]
    # Traced: its own AI exits, and the exits on their way. Ended exits of other sources
    # do not matter here.
    traces = {pid: store.trace(pid) for pid in dict.fromkeys([*own_ids, *ways])}
    states = {pid: exit_state(t, pid in ways) for pid, t in traces.items()}
    for pid in own_ids:
        if pid in ways and states[pid] != "blocked":
            return None  # passed and on its way: handled
    if own_ids:
        t = traces[own_ids[0]]
        blocked = bool(t.risk_verdicts) and t.risk_verdicts[-1].decision is not Decision.PASS
        reason = ""
        if blocked:
            reasons = " ".join(
                _with_detail(plain("risk", r.code), r.detail) for r in t.risk_verdicts[-1].reasons
            )
            reason = f"The risk gate blocked its exit. {reasons}"
        state = states[own_ids[0]]
        if state in _ENDED_TEXT:
            reason = f"Its exit (proposal #{own_ids[0]}) {_ENDED_TEXT[state]}. {reason}"
        reason = reason.strip()
    else:
        blocked, reason = False, _skip_reason(store, analysis)
    # An exit of the holding on its way (a sent one first, then the newest) is linked
    # instead of the form, so the holding is never sold twice.
    sent = [pid for pid in ways if states[pid] == "sent"]
    linked = (sent or list(ways) or [None])[0]
    return SkippedSell(
        symbol=analysis.symbol,
        reason=reason,
        blocked=blocked,
        proposed=bool(own_ids),
        state=None if linked is None else states[linked],
        exit_id=linked,
        own_linked=linked is not None and linked in own_ids,
        analysis=analysis,
        held_qty=qty,
    )


def skipped_sells(store: Store) -> list[SkippedSell]:
    """Each holding still held (the latest snapshot, the account of record) whose latest
    AI review, in whichever finished run made it, is an agreed sell whose own AI exit is
    not passed and live, sent or filled: skipped by the proposer for any reason, blocked
    by the gate, expired, rejected by you or by the broker, or left by a run that ended
    before its proposer. Listed until a newer review supersedes it or an exit of it fills.
    By symbol; each can be exited by hand unless another exit of it is on its way."""
    snap = store.latest_snapshot()
    found = []
    for p in sorted(() if snap is None else snap.positions, key=lambda p: p.symbol):
        row = store.conn.execute(_LATEST_REVIEW, (p.symbol,)).fetchone()
        analysis = None if row is None else store.get_analysis(row[0])
        if analysis is None or analysis.outcome != "agreed" or analysis.verdict != "sell":
            continue
        item = _sell(store, analysis, p.qty)
        if item is not None:
            found.append(item)
    return found


def _flagged_in(source: AccountSnapshot | None, newer: bool = False) -> str:
    """'' for the run's own snapshot; otherwise which snapshot the flag comes from, and
    why: a newer run's (``newer``), or the latest one because this run took none."""
    if source is None:
        return ""
    taken = source.taken_at.strftime("%Y-%m-%d %H:%M UTC")
    whose = "the account snapshot" if source.run_id is None else f"run #{source.run_id}'s snapshot"
    why = "the newest one" if newer else "this run took no snapshot of its own"
    return f"Flagged in {whose}, taken {taken}: {why}. "


def stale_reason(p: Position, source: AccountSnapshot | None = None, newer: bool = False) -> str:
    """Why a stale or unpriced holding needs attention. ``source`` is the snapshot that
    flagged it when that is not the run's own (the run failed before its snapshot
    step): the reason then names it, and does not claim the run shown left it out."""
    if p.price_date is None:
        what = (
            f"The data source has no price for it: it does not list {p.symbol}, or has no "
            "bars for it on or before the run's as_of. Its price is unknown; "
            f"{p.last_price} {p.currency} is only the last price recorded for it."
        )
    else:
        age = "of unknown age" if p.price_age is None else f"{p.price_age} trading days old"
        what = (
            f"Its last price, {p.last_price} {p.currency} on {p.price_date}, is {age}: "
            "older than the staleness limit, so the stock may be suspended."
        )
    tail = (
        " It was not sent to the analyst, and it is counted as zero in the equity used for risk."
        if source is None
        else " It is counted as zero in the equity used for risk."
    )
    return f"{_flagged_in(source, newer)}{what}{tail}"


def foreign_reason(
    p: Position, base: str, source: AccountSnapshot | None = None, newer: bool = False
) -> str:
    return (
        f"{_flagged_in(source, newer)}Held in {p.currency}, not {base}, and there was no "
        f"fresh {base}{p.currency} rate: it is counted as zero in the equity used for risk, "
        f"and new entries in {p.currency} are blocked until a fresh run or a data refresh. "
        f"It can still be exited."
    )


def currency_reason(detail: str, source: AccountSnapshot | None = None, newer: bool = False) -> str:
    """Why a holding the data source prices in another currency needs attention: the
    run's own reason (``holding_market_issues``, kind "currency")."""
    return f"{_flagged_in(source, newer)}{detail.rstrip('.')}."


def needs_attention(
    store: Store, run_id: int, sells: list[SkippedSell] | None = None
) -> list[AttentionItem]:
    """The proposer's needs-attention list for the run, its skipped sells, the holdings
    the run did not review because of their market, then every stale, unpriced or
    foreign-currency holding in the run's snapshot that is still held. When the newest
    run (this one or a later one) did not succeed or is still open, every other held
    position is listed too, so each one can be exited by hand."""
    pr = proposer_run(store, run_id)
    entries = pr.result.get("needs_attention", []) if pr and isinstance(pr.result, dict) else []
    snap = store.latest_snapshot()
    held = {} if snap is None else {p.symbol: p.qty for p in snap.positions}
    items = []
    for entry in entries:
        symbol = str(entry.get("symbol"))
        analysis = None
        analysis_id = entry.get("analysis_id")
        if isinstance(analysis_id, int):
            try:
                analysis = store.get_analysis(analysis_id)
            except StoreError:
                analysis = None
        items.append(
            AttentionItem(
                symbol=symbol,
                outcome=entry.get("outcome"),
                failure_reason=entry.get("failure_reason"),
                analysis=analysis,
                held_qty=held.get(symbol),
                **_pending(store, symbol),
            )
        )
    listed = {item.symbol for item in items}
    # A sell the proposer skipped, and a holding the run did not review because of its
    # market (``build_subjects``' on_skip, noted in holding_market_issues): both exited
    # by hand here.
    for sell in skipped_sells(store) if sells is None else sells:
        if sell.symbol not in listed:
            items.append(
                AttentionItem(
                    symbol=sell.symbol,
                    outcome=sell.badge,
                    failure_reason=sell.reason,
                    analysis=sell.analysis,
                    held_qty=sell.held_qty,
                    # An exit on its way replaces the form: never two sells.
                    pending_exit=sell.exit_id,
                    exit_state=None if sell.state is None else STATE_TEXT[sell.state],
                )
            )
            listed.add(sell.symbol)
    for symbol, detail in sorted(store.latest_holding_market_issues().items()):
        if symbol in held and symbol not in listed:
            items.append(
                AttentionItem(
                    symbol=symbol,
                    outcome="market to check",
                    failure_reason=detail,
                    analysis=None,
                    held_qty=held[symbol],
                    **_pending(store, symbol),
                )
            )
            listed.add(symbol)
    # Flags come from the most recent snapshot, whichever run (or none) wrote it, and
    # the reason names it when it is not this run's own: a later run's, perhaps one that
    # failed, or the latest one because this run took none.
    own = store.snapshot_for_run(run_id)
    flagged = snap
    source = None if own is not None and snap is not None and snap.id == own.id else snap
    is_newer = own is not None and source is not None
    # A holding left unpriced because the data source prices it in another currency
    # carries that reason, noted by the run that wrote the snapshot.
    mismatched = (
        {}
        if flagged is None or flagged.run_id is None
        else store.holding_market_issues(flagged.run_id, kind="currency")
    )
    # Only what is still held (the latest snapshot) is listed, at the quantity held now:
    # a holding sold since that snapshot has nothing left to exit.
    for p in () if flagged is None else flagged.positions:
        if p.stale and p.symbol not in listed and p.symbol in held:
            mismatch = mismatched.get(p.symbol) if p.price_date is None else None
            items.append(
                AttentionItem(
                    symbol=p.symbol,
                    outcome=(
                        "currency mismatch"
                        if mismatch is not None
                        else "no price"
                        if p.price_date is None
                        else "stale price"
                    ),
                    failure_reason=(
                        currency_reason(mismatch, source, is_newer)
                        if mismatch is not None
                        else stale_reason(p, source, is_newer)
                    ),
                    analysis=None,
                    held_qty=held[p.symbol],
                    **_pending(store, p.symbol),
                )
            )
            listed.add(p.symbol)
    for p in () if flagged is None else flagged.positions:
        if (
            p.currency != flagged.currency
            and not has_rate(flagged, p.currency)
            and p.symbol not in listed
            and p.symbol in held
        ):
            items.append(
                AttentionItem(
                    symbol=p.symbol,
                    outcome="foreign currency",
                    failure_reason=foreign_reason(p, flagged.currency, source, is_newer),
                    analysis=None,
                    held_qty=held[p.symbol],
                    **_pending(store, p.symbol),
                )
            )
            listed.add(p.symbol)
    # The newest run of any status: when it failed or is still open (it may be newer
    # than ``run_id``, the latest successful run), every held position is offered here,
    # so each can be exited by hand whatever that run left behind.
    newest_id = store.conn.execute("SELECT max(id) FROM runs").fetchone()[0]
    run = store.get_run(max(run_id, newest_id or run_id))
    if run.status is not RunStatus.SUCCEEDED:
        if run.status is RunStatus.RUNNING:
            reason = (
                f"Run #{run.id} is still running, so nothing from it can be approved yet. "
                "Exit by hand here if this position should be closed now."
            )
        else:
            reason = (
                f"Run #{run.id} did not succeed, so nothing from it can be approved. Exit "
                "by hand here if this position should be closed."
            )
        for symbol in sorted(set(held) - listed):
            items.append(
                AttentionItem(
                    symbol=symbol,
                    outcome=None,
                    failure_reason=reason,
                    analysis=None,
                    held_qty=held[symbol],
                    **_pending(store, symbol),
                )
            )
    return items


# why not -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    name: str
    status: str  # "passed", "dropped", "stopped" (by design, e.g. hold) or "waiting"
    detail: str
    reasons: tuple[str, ...] = ()
    proposal_id: int | None = None


def _find(items: Any, symbol: str) -> dict | None:
    if not isinstance(items, list):
        return None
    for item in items:
        if isinstance(item, dict) and item.get("symbol") == symbol:
            return item
    return None


def why_not(store: Store, run_id: int, symbol: str) -> list[Stage]:
    """Where ``symbol`` got to in a run, stage by stage, ending at the first drop."""
    stages: list[Stage] = []
    screen = screen_run(store, run_id)
    candidate = store.find_candidate(run_id, symbol)
    result = screen.result if screen is not None and isinstance(screen.result, dict) else {}
    excluded = _find(result.get("excluded"), symbol)
    scored = _find(result.get("scored"), symbol)
    held = candidate is not None and candidate.origin == "held"

    if excluded is not None and not held:
        detail = f"Excluded by the screen: {excluded.get('code')}: {excluded.get('detail')}"
        return [Stage("Screen", "dropped", detail)]
    if scored is not None and not scored.get("selected") and not held:
        return [Stage("Screen", "dropped", f"Eligible. {not_selected(scored, result)}")]
    if candidate is None:
        if screen is None:
            return [Stage("Screen", "dropped", "No screen was recorded for this run.")]
        return [Stage("Screen", "dropped", "Not in this run's universe.")]
    if held:
        stages.append(Stage("Screen", "passed", "Held position: sent to the analyst for review."))
    elif scored is not None:
        stages.append(Stage("Screen", "passed", selected_text(scored, result)))
    else:
        stages.append(Stage("Screen", "passed", "A candidate in this run."))

    outcome = next((a for a in outcomes(store, run_id) if a.candidate_id == candidate.id), None)
    if outcome is None:
        stages.append(Stage("Analyst", "dropped", "No analyst outcome was recorded."))
        return stages
    if outcome.kind == "outcome" and outcome.outcome != "agreed":
        stages.append(
            Stage(
                "Analyst",
                "dropped",
                f"Outcome {outcome.outcome}: {outcome.failure_reason}. No verdict.",
            )
        )
        return stages
    verdict_line = f"Verdict {outcome.verdict}, confidence {outcome.confidence}."
    if outcome.verdict in ("avoid", "hold"):
        status = "dropped" if outcome.verdict == "avoid" else "stopped"
        stages.append(Stage("Analyst", status, verdict_line, (outcome.thesis or "",)))
        return stages
    stages.append(Stage("Analyst", "passed", verdict_line))

    proposal = next((p for p in store.get_proposals(run_id) if p.analysis_id == outcome.id), None)
    if proposal is None:
        pr = proposer_run(store, run_id)
        skipped = None
        if pr is not None and isinstance(pr.result, dict):
            skipped = next(
                (
                    s
                    for s in pr.result.get("skipped", [])
                    if isinstance(s, dict) and s.get("analysis_id") == outcome.id
                ),
                None,
            )
        if skipped is not None:
            detail = f"Skipped: {skipped.get('reason')}: {skipped.get('detail')}"
        elif pr is None:
            detail = "No proposer record for this run."
        else:
            detail = "Not proposed, and no skip was recorded."
        stages.append(Stage("Proposer", "dropped", detail))
        return stages
    stages.append(Stage("Proposer", "passed", f"Proposal #{proposal.id}.", proposal_id=proposal.id))

    t = store.trace(proposal.id)
    if not t.risk_verdicts:
        stages.append(Stage("Risk gate", "dropped", "No verdict recorded."))
        return stages
    latest = t.risk_verdicts[-1]
    if latest.decision is not Decision.PASS:
        reasons = tuple(f"{r.code.value}: {r.detail}" for r in latest.reasons)
        stages.append(Stage("Risk gate", "dropped", "Blocked.", reasons, proposal.id))
        return stages
    stages.append(Stage("Risk gate", "passed", "Passed.", proposal_id=proposal.id))

    if t.approval is None:
        stages.append(Stage("Your decision", "waiting", "Not decided yet.", (), proposal.id))
    elif t.approval.decision is ApprovalDecision.REJECT:
        note = (t.approval.note,) if t.approval.note else ()
        stages.append(Stage("Your decision", "dropped", "Rejected.", note, proposal.id))
    else:
        stages.append(Stage("Your decision", "passed", "Approved.", (), proposal.id))
    return stages


def analyses_for_candidate(store: Store, run_id: int, candidate_id: int) -> list[Analysis]:
    return [a for a in store.get_analyses(run_id) if a.candidate_id == candidate_id]
