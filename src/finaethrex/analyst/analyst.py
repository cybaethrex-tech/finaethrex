"""The analyst run: two independent calls per symbol, agreement, budget, logging.

For each subject (a screened candidate in mode "new", or a held position in mode
"review"):

1. The pack is validated. An invalid pack gets no call and an ``invalid_pack`` outcome.
2. The run caps are checked. A symbol starts only if its worst case fits in the token
   cap, so the cap is never crossed (see :func:`worst_case_tokens`). Once a cap stops
   the run, every remaining subject gets a ``budget_exhausted`` outcome.
3. The same request is sent twice, independently. Each call is retried after a
   transport error (a timeout, a dropped connection, rate limiting, an overloaded
   server), at most ``retry.transport_retries`` times. An answer is retried only when
   every fault in it is a length or count limit (:data:`RETRYABLE`), at most
   ``retry.validation_retries`` times, with a fresh request that names the limit, and
   only while the token cap can still take it and the symbol's remaining calls. Any
   other bad answer (a refusal, a trade field, an unknown evidence id, ...) is never
   retried.
4. A verdict counts only if both answers are valid and agree. Its confidence is the
   lower of the two, and the rest of it comes whole from the lower-confidence answer.

Fail closed: a refusal, a truncated or unparseable answer, an answer that fails
validation or cites an id not in the pack, a timeout or an API error gives no
verdict. In mode "new" that means no buy. In mode "review" the position is flagged for
a human (``needs_attention``) and is never automatically held or sold.

Every call attempt and every outcome is logged through ``Store.add_analysis`` with the
full prompt and response; the run's totals and estimated cost go to ``analyst_runs``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from finaethrex.analyst.config import AnalystConfig
from finaethrex.analyst.llm import LLMClient, LLMError, LLMResponse, Request, TransportError
from finaethrex.analyst.models import (
    FailureReason,
    Mode,
    Outcome,
    RunSummary,
    Subject,
    SymbolResult,
    Usage,
    Verdict,
)
from finaethrex.analyst.prompt import build_request, retry_request
from finaethrex.analyst.schema import Rejected, answer_faults
from finaethrex.analyst.validate import PackError, check_pack
from finaethrex.store import Candidate, RunStatus, Store

log = logging.getLogger(__name__)

CALLS_PER_SYMBOL = 2
# Answers that broke only a length or count limit: the judgement in them may be sound,
# so one more fresh attempt is allowed. Nothing about trading, evidence or refusals.
RETRYABLE = frozenset(
    {FailureReason.THESIS_TOO_LONG, FailureReason.TEXT_TOO_LONG, FailureReason.TOO_MANY_ITEMS}
)
# Tokens the API may add to a request beyond the text we send (message framing and its
# own instructions for the output format). Part of the worst case, per call.
REQUEST_OVERHEAD_TOKENS = 2_000
MILLION = Decimal(1_000_000)
COST_PLACES = Decimal("0.000001")


class AnalystError(ValueError):
    """The analyst was asked to do something it must not: nothing was called."""


def worst_case_call(request: Request, config: AnalystConfig) -> int:
    """The most one call can use: it reads the whole request (a token is at least one
    byte) plus the API's overhead, and writes at most ``max_tokens``."""
    return len(request.text.encode()) + REQUEST_OVERHEAD_TOKENS + config.model.max_tokens


def worst_case_tokens(request: Request, config: AnalystConfig) -> int:
    """The most one symbol's two calls can use, before any validation retry (each of
    those is checked against the cap on its own, before it is sent)."""
    return CALLS_PER_SYMBOL * worst_case_call(request, config)


def worst_case_cost(request: Request, config: AnalystConfig) -> Decimal:
    """The most one call can cost: every token it reads (as :func:`worst_case_call`
    counts them) at the dearest input price, cache writes included, plus ``max_tokens``
    at the output price. Unrounded, so a cap compared with it is never crossed."""
    p = config.pricing
    reading = len(request.text.encode()) + REQUEST_OVERHEAD_TOKENS
    dearest = max(p.input_per_mtok, p.cache_write_per_mtok, p.cache_read_per_mtok)
    return (reading * dearest + config.model.max_tokens * p.output_per_mtok) / MILLION


def estimated_cost(usage: Usage, config: AnalystConfig) -> Decimal:
    p = config.pricing
    cost = (
        usage.input_tokens * p.input_per_mtok
        + usage.output_tokens * p.output_per_mtok
        + usage.cache_creation_input_tokens * p.cache_write_per_mtok
        + usage.cache_read_input_tokens * p.cache_read_per_mtok
    ) / MILLION
    return cost.quantize(COST_PLACES)


def held_candidate(
    store: Store, run_id: int, symbol: str, currency: str, created_at: datetime, *, market: str
) -> Candidate:
    """The candidate row to review a held position under: the screener's row if it
    selected the symbol in this run, otherwise a new row with origin "held" in ``market``
    (the data layer's, never worked out from the symbol)."""
    existing = store.find_candidate(run_id, symbol)
    if existing is not None:
        return existing
    return store.add_candidate(
        run_id, symbol, currency, {}, created_at, market=market, origin="held"
    )


@dataclass(frozen=True)
class _Call:
    index: int
    attempts: int
    verdict: Verdict | None
    reason: FailureReason | None
    detail: str | None
    request: Request  # the request the last attempt sent
    faults: tuple[str, ...] = ()  # every fault in the last answer, "reason: detail"
    retries: tuple[dict, ...] = ()  # each answer that was asked again: attempt, faults
    retry_refused: str | None = None  # why a retry allowed by its faults was not sent


class _Run:
    def __init__(
        self,
        store: Store,
        run_id: int,
        client: LLMClient,
        config: AnalystConfig,
        clock: Callable[[], datetime],
        max_cost: Decimal | None = None,
    ) -> None:
        self.store = store
        self.max_cost = max_cost
        self.cost_capped = False
        self.cost_capped_by: str | None = None
        # A call that fails in transport reports no usage, but may still be billed: the
        # cost cap counts each such attempt at its worst case.
        self.unreported = Decimal(0)
        self.run_id = run_id
        self.client = client
        self.config = config
        self.clock = clock
        self.usage = Usage()
        self.calls = 0
        self.symbols_called = 0
        self.stopped_by: FailureReason | None = None

    def cost_refusal(self, worst: Decimal) -> str | None:
        """Why calls whose worst case together is ``worst`` may not be made under the
        cost cap, or None if they fit (or there is no cap). Priced from this run's own
        usage so far, unrounded."""
        if self.max_cost is None:
            return None
        p = self.config.pricing
        u = self.usage
        so_far = (
            u.input_tokens * p.input_per_mtok
            + u.output_tokens * p.output_per_mtok
            + u.cache_creation_input_tokens * p.cache_write_per_mtok
            + u.cache_read_input_tokens * p.cache_read_per_mtok
        ) / MILLION + self.unreported
        if so_far + worst <= self.max_cost:
            return None
        return (
            f"cost cap {self.max_cost} {p.currency}: {so_far.quantize(COST_PLACES)} "
            f"spent, up to {worst.quantize(COST_PLACES)} more needed"
        )

    # one call: bounded retries on transport errors, and on answers over a limit

    def call(self, subject: Subject, original: Request, index: int) -> _Call:
        transport_left = self.config.retry.transport_retries
        answers_left = self.config.retry.validation_retries
        request = original
        retries: list[dict] = []
        attempt = 0
        while True:
            attempt += 1
            self.calls += 1
            try:
                response = self.client.complete(request)
            except TransportError as exc:
                reason = FailureReason.TIMEOUT if exc.timeout else FailureReason.TRANSPORT_ERROR
                self._log_call(subject, request, index, attempt, None, None, reason, str(exc))
                self.unreported += worst_case_cost(request, self.config)
                if transport_left:
                    later = (CALLS_PER_SYMBOL - index) * worst_case_cost(original, self.config)
                    over = self.cost_refusal(worst_case_cost(request, self.config) + later)
                    if over is None:
                        transport_left -= 1
                        log.warning("%s call %d: %s; retrying", subject.pack.symbol, index, exc)
                        continue
                    refused = f"not tried again: {over}"
                    log.warning("%s call %d: %s", subject.pack.symbol, index, refused)
                    return _Call(
                        index, attempt, None, reason, str(exc), request, (), tuple(retries), refused
                    )
                return _Call(index, attempt, None, reason, str(exc), request, (), tuple(retries))
            except LLMError as exc:
                reason = FailureReason.API_ERROR
                self._log_call(subject, request, index, attempt, None, None, reason, str(exc))
                return _Call(index, attempt, None, reason, str(exc), request, (), tuple(retries))
            self.usage = self.usage + response.usage
            verdict, found = _judge(response, subject)
            reason = found[0].reason if found else None
            detail = found[0].detail if found else None
            faults = tuple(f"{f.reason.value}: {f.detail}" for f in found)
            self._log_call(subject, request, index, attempt, response, verdict, reason, detail)
            refused = None
            # Asked again only when every fault is a length or count limit: one other
            # fault (an unknown evidence id, say) and the answer fails as it is.
            if found and all(f.reason in RETRYABLE for f in found) and answers_left:
                # Always from the original request, so notes never pile up.
                again = retry_request(original, "; ".join(f.detail for f in found))
                # Room for this attempt and for the symbol's calls still to come, which
                # the symbol's own budget check counted on at the original request's size.
                later = (CALLS_PER_SYMBOL - index) * worst_case_call(original, self.config)
                need = self.usage.total + worst_case_call(again, self.config) + later
                cap = self.config.budget.max_tokens_per_run
                over = self.cost_refusal(
                    worst_case_cost(again, self.config)
                    + (CALLS_PER_SYMBOL - index) * worst_case_cost(original, self.config)
                )
                if need <= cap and over is None:
                    answers_left -= 1
                    retries.append({"attempt": attempt, "faults": list(faults)})
                    request = again
                    log.warning("%s call %d: %s; asking again", subject.pack.symbol, index, detail)
                    continue
                refused = (
                    f"not asked again: it needed up to {need} tokens, over the token cap of {cap}"
                    if need > cap
                    else f"not asked again: {over}"
                )
                log.warning("%s call %d: %s", subject.pack.symbol, index, refused)
            return _Call(
                index, attempt, verdict, reason, detail, request, faults, tuple(retries), refused
            )

    def _log_call(
        self,
        subject: Subject,
        request: Request,
        index: int,
        attempt: int,
        response: LLMResponse | None,
        verdict: Verdict | None,
        reason: FailureReason | None,
        detail: str | None,
    ) -> None:
        if response is None:
            raw = json.dumps({"error": detail}, ensure_ascii=False)
        else:
            raw = response.raw
        tokens = {} if response is None else vars(response.usage)
        self.store.add_analysis(
            subject.candidate_id,
            model=self.config.model.name if response is None else response.model,
            prompt=request.text,
            response=raw,
            verdict=None if verdict is None else verdict.verdict,
            confidence=None if verdict is None else verdict.confidence,
            thesis=None if verdict is None else verdict.thesis,
            invalidation=None if verdict is None else verdict.invalidation,
            created_at=self.clock(),
            mode=subject.mode.value,
            kind="call",
            call_index=index,
            attempt=attempt,
            prompt_hash=request.sha256,
            **tokens,
            stop_reason=None if response is None else response.stop_reason,
            request_id=None if response is None else response.request_id,
            failure_reason=None if reason is None else reason.value,
            key_risks=None if verdict is None else verdict.key_risks,
            evidence_ids=None if verdict is None else verdict.evidence_ids,
        )

    # one outcome per subject

    def outcome(
        self,
        subject: Subject,
        outcome: Outcome,
        *,
        request: Request | None = None,
        verdict: Verdict | None = None,
        reason: FailureReason | None = None,
        detail: dict | None = None,
    ) -> SymbolResult:
        summary = {"outcome": outcome.value, "reason": None if reason is None else reason.value}
        summary.update(detail or {})
        row = self.store.add_analysis(
            subject.candidate_id,
            model=self.config.model.name,
            prompt="" if request is None else request.text,
            response=json.dumps(summary, sort_keys=True, ensure_ascii=False, default=str),
            verdict=None if verdict is None else verdict.verdict,
            confidence=None if verdict is None else verdict.confidence,
            thesis=None if verdict is None else verdict.thesis,
            invalidation=None if verdict is None else verdict.invalidation,
            created_at=self.clock(),
            mode=subject.mode.value,
            kind="outcome",
            prompt_hash=None if request is None else request.sha256,
            failure_reason=None if reason is None else reason.value,
            outcome=outcome.value,
            key_risks=None if verdict is None else verdict.key_risks,
            evidence_ids=None if verdict is None else verdict.evidence_ids,
        )
        if outcome is not Outcome.AGREED:
            log.warning("%s (%s): no verdict: %s", row.symbol, subject.mode.value, reason.value)
        return SymbolResult(
            symbol=row.symbol,
            candidate_id=subject.candidate_id,
            mode=subject.mode,
            outcome=outcome,
            verdict=verdict,
            reason=reason,
            analysis_id=row.id,
        )

    # one subject

    def _cap_detail(self) -> dict:
        return {"cost_cap": self.cost_capped_by} if self.cost_capped else {}

    def analyse(self, subject: Subject) -> SymbolResult:
        if self.stopped_by is not None:
            return self.outcome(
                subject, Outcome.BUDGET_EXHAUSTED, reason=self.stopped_by, detail=self._cap_detail()
            )
        try:
            pack = check_pack(subject.pack)
        except PackError as exc:
            return self.outcome(
                subject,
                Outcome.INVALID_PACK,
                reason=FailureReason.INVALID_PACK,
                detail={"detail": str(exc)},
            )
        request = build_request(pack, subject.mode, self.config)

        budget = self.config.budget
        if self.symbols_called >= budget.max_symbols_per_run:
            self._stop(FailureReason.MAX_SYMBOLS_PER_RUN)
        elif self.usage.total + worst_case_tokens(request, self.config) > budget.max_tokens_per_run:
            self._stop(FailureReason.MAX_TOKENS_PER_RUN)
        else:
            over = self.cost_refusal(CALLS_PER_SYMBOL * worst_case_cost(request, self.config))
            if over is not None:
                # The store allows only the existing stop reasons: the cost cap records
                # the token cap's, and says in the detail that the cost cap stopped it.
                self.cost_capped = True
                self.cost_capped_by = over
                self._stop(FailureReason.MAX_TOKENS_PER_RUN)
        if self.stopped_by is not None:
            return self.outcome(
                subject,
                Outcome.BUDGET_EXHAUSTED,
                request=request,
                reason=self.stopped_by,
                detail={
                    "tokens_used": self.usage.total,
                    "symbols_called": self.symbols_called,
                    **self._cap_detail(),
                },
            )

        self.symbols_called += 1
        calls = [self.call(subject, request, i) for i in range(1, CALLS_PER_SYMBOL + 1)]
        detail = {
            "calls": [
                {
                    "call_index": c.index,
                    "attempts": c.attempts,
                    "verdict": None if c.verdict is None else c.verdict.verdict,
                    "confidence": None if c.verdict is None else str(c.verdict.confidence),
                    "failure_reason": None if c.reason is None else c.reason.value,
                    "detail": c.detail,
                    "faults": list(c.faults),
                    "retries": list(c.retries),
                    "retry_refused": c.retry_refused,
                    # The prompt this call's counted answer came from (a retry's, if asked
                    # again); the outcome row's own prompt is the original request's.
                    "prompt_hash": c.request.sha256,
                }
                for c in calls
            ],
            "retried": any(c.retries for c in calls),
        }
        if any(c.verdict is None for c in calls):
            return self.outcome(
                subject,
                Outcome.FAILED,
                request=request,
                reason=FailureReason.CALL_FAILED,
                detail=detail,
            )
        first, second = calls[0].verdict, calls[1].verdict
        if first.verdict != second.verdict:
            return self.outcome(
                subject,
                Outcome.DISAGREED,
                request=request,
                reason=FailureReason.DISAGREEMENT,
                detail=detail,
            )
        # Agreed: the lower confidence, and the whole of the answer that gave it, logged
        # with the request that produced it (a retry's, when that call was asked again).
        pick = calls[1] if second.confidence < first.confidence else calls[0]
        return self.outcome(
            subject, Outcome.AGREED, request=pick.request, verdict=pick.verdict, detail=detail
        )

    def _stop(self, reason: FailureReason) -> None:
        self.stopped_by = reason
        log.warning(
            "analyst run %d stopped by %s after %d symbols and %d tokens",
            self.run_id,
            reason.value,
            self.symbols_called,
            self.usage.total,
        )


def _judge(response: LLMResponse, subject: Subject) -> tuple[Verdict | None, list[Rejected]]:
    """The verdict, or every fault in the answer (the first is the one logged)."""
    if response.stop_reason == "refusal":
        return None, [Rejected(FailureReason.REFUSAL, "the model declined to answer")]
    if response.stop_reason == "max_tokens":
        detail = "the answer hit max_tokens and is incomplete"
        return None, [Rejected(FailureReason.TRUNCATED, detail)]
    if not response.text.strip():
        return None, [Rejected(FailureReason.EMPTY_RESPONSE, "the response has no text")]
    ids = {item.id for item in subject.pack.evidence}
    return answer_faults(response.text, subject.mode, ids)


def _check_subjects(store: Store, run_id: int, subjects: tuple[Subject, ...]) -> None:
    run = store.get_run(run_id)
    if run.status is not RunStatus.RUNNING:
        raise AnalystError(f"run {run_id} has finished ({run.status.value})")
    seen: set[int] = set()
    for i, subject in enumerate(subjects):
        if not isinstance(subject, Subject):
            raise AnalystError(f"subjects[{i}] is a {type(subject).__name__}, not a Subject")
        if not isinstance(subject.mode, Mode):
            raise AnalystError(f"subjects[{i}].mode must be a Mode, got {subject.mode!r}")
        if subject.candidate_id in seen:
            raise AnalystError(f"candidate {subject.candidate_id} appears more than once")
        seen.add(subject.candidate_id)
        candidate = store.get_candidate(subject.candidate_id)
        if candidate.run_id != run_id:
            raise AnalystError(f"candidate {candidate.id} belongs to run {candidate.run_id}")
        symbol = getattr(subject.pack, "symbol", None)
        if symbol != candidate.symbol:
            raise AnalystError(
                f"candidate {candidate.id} is {candidate.symbol!r} but its pack is {symbol!r}"
            )
        if subject.mode is Mode.NEW and candidate.origin != "screener":
            raise AnalystError(f"{candidate.symbol} is held, not screened: it can only be reviewed")


def run_analyst(
    store: Store,
    run_id: int,
    subjects: Iterable[Subject],
    client: LLMClient,
    config: AnalystConfig,
    *,
    clock: Callable[[], datetime],
    max_cost: Decimal | None = None,
) -> RunSummary:
    """Analyse every subject in order, log everything, and return what was completed.

    ``max_cost``, in the pricing currency, is an optional cap on the run's estimated
    cost: no call starts whose worst case could take the estimate past it. It stops the
    run with the ``max_tokens_per_run`` reason (the store allows no other), and each
    subject it stopped says ``cost_cap`` in its detail. A call that fails in transport
    reports no usage but may be billed: the cap counts it at its worst case, though the
    recorded estimate cannot include it.

    Raises :class:`AnalystError` before any call if the subjects do not fit the run.
    """
    if max_cost is not None and (
        type(max_cost) is not Decimal or not max_cost.is_finite() or max_cost <= 0
    ):
        raise AnalystError(f"max_cost must be a positive Decimal, got {max_cost!r}")
    subjects = tuple(subjects)
    _check_subjects(store, run_id, subjects)
    run = _Run(store, run_id, client, config, clock, max_cost)
    results = tuple(run.analyse(subject) for subject in subjects)
    cost = estimated_cost(run.usage, config)
    store.add_analyst_run(
        run_id,
        model=config.model.name,
        config_hash=config.config_hash(),
        config=config.canonical(),
        subjects=len(subjects),
        symbols_called=run.symbols_called,
        calls=run.calls,
        input_tokens=run.usage.input_tokens,
        output_tokens=run.usage.output_tokens,
        cache_creation_input_tokens=run.usage.cache_creation_input_tokens,
        cache_read_input_tokens=run.usage.cache_read_input_tokens,
        estimated_cost=cost,
        cost_currency=config.pricing.currency,
        stopped_by=None if run.stopped_by is None else run.stopped_by.value,
        created_at=clock(),
    )
    return RunSummary(
        run_id=run_id,
        results=results,
        symbols_called=run.symbols_called,
        calls=run.calls,
        usage=run.usage,
        estimated_cost=cost,
        cost_currency=config.pricing.currency,
        stopped_by=run.stopped_by,
        cost_capped=run.cost_capped,
    )
