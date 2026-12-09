"""Write and read the decision log.

Every ``add_*`` method validates its inputs, inserts one row and returns the record as
read back from the database. The database enforces the rest (append-only triggers,
foreign keys, the order guards); its refusals surface as :class:`StoreError`.

Timestamps are always passed in by the caller: the store never reads the clock.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from finaethrex.markets import BASE_MARKET, MARKETS, MarketError, check_listing
from finaethrex.risk import (
    Code,
    Decision,
    ExchangeRate,
    Order,
    Position,
    Reason,
    Verdict,
    order_hash,
)
from finaethrex.store.codec import (
    CodecError,
    decode_date,
    decode_decimal,
    decode_json,
    decode_optional_decimal,
    decode_optional_ts,
    decode_ts,
    encode_date,
    encode_decimal,
    encode_json,
    encode_optional_decimal,
    encode_ts,
)
from finaethrex.store.db import MigrationError, check_pragmas
from finaethrex.store.models import (
    AccountSnapshot,
    Analysis,
    AnalystRun,
    Approval,
    ApprovalDecision,
    Candidate,
    Fill,
    FillLeg,
    FillSide,
    MarketCorrection,
    OrderEvent,
    OrderMode,
    OrderRecord,
    OrderStatus,
    PipelineRun,
    Proposal,
    ProposalSource,
    ProposerRun,
    RiskVerdictRecord,
    Run,
    RunFailure,
    RunStatus,
    ScreenRun,
    SignIn,
    SignInResult,
    Trace,
)

# How long recording a sign-in waits for a busy database (db.py's usual wait is 5000).
SIGN_IN_BUSY_TIMEOUT_MS = 250

# A dashboard account's username, as the login module accepts it (0014 checks it too).
_USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")

# What a holding issue (holding_market_issues) is about: its market (0012) or its
# currency, when the data source prices it in another (0013).
HOLDING_ISSUE_KINDS = ("market", "currency")


class StoreError(Exception):
    """The store refused a write, or a requested record does not exist."""


def _issue_kind(kind: Any) -> None:
    if kind not in HOLDING_ISSUE_KINDS:
        raise StoreError(f"a holding issue's kind must be one of {HOLDING_ISSUE_KINDS}")


def _text(value: Any, name: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value:
        raise StoreError(f"{name} must be a non-empty string")
    return value


def _int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise StoreError(f"{name} must be an int")
    return value


def _enum(enum: type, value: Any, name: str) -> Any:
    try:
        return enum(value)
    except ValueError:
        allowed = ", ".join(m.value for m in enum)
        raise StoreError(f"{name} must be one of: {allowed}") from None


@contextmanager
def _snapshot(conn: sqlite3.Connection):
    """Read several tables from one consistent snapshot."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.execute("COMMIT")


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    return cur.execute(sql, params).fetchall()


def _row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> sqlite3.Row | None:
    rows = _rows(conn, sql, params)
    return rows[0] if rows else None


# Row -> record -------------------------------------------------------------------------


def _run(r: sqlite3.Row) -> Run:
    return Run(
        r["id"],
        decode_ts(r["started_at"]),
        decode_optional_ts(r["finished_at"]),
        RunStatus(r["status"]),
    )


def _pipeline_run(r: sqlite3.Row) -> PipelineRun:
    return PipelineRun(
        r["id"],
        r["run_id"],
        decode_date(r["as_of"]),
        r["analyst"],
        r["data_dir"],
        bool(r["rerun"]),
        decode_ts(r["created_at"]),
        {m: decode_date(d) for m, d in json.loads(r["market_dates_json"]).items()},
    )


def _run_failure(r: sqlite3.Row) -> RunFailure:
    return RunFailure(r["id"], r["run_id"], r["step"], r["error"], decode_ts(r["created_at"]))


def _candidate(r: sqlite3.Row) -> Candidate:
    return Candidate(
        r["id"],
        r["run_id"],
        r["symbol"],
        r["currency"],
        decode_json(r["scores_json"]),
        decode_ts(r["created_at"]),
        r["origin"],
        r["market"],
    )


def _screen_run(r: sqlite3.Row) -> ScreenRun:
    return ScreenRun(
        r["id"],
        r["run_id"],
        decode_date(r["as_of"]),
        r["config_hash"],
        decode_json(r["result_json"]),
        decode_ts(r["created_at"]),
    )


def _analysis(r: sqlite3.Row) -> Analysis:
    return Analysis(
        id=r["id"],
        run_id=r["run_id"],
        candidate_id=r["candidate_id"],
        symbol=r["symbol"],
        model=r["model"],
        prompt=r["prompt"],
        response=r["response"],
        verdict=r["verdict"],
        confidence=decode_optional_decimal(r["confidence"]),
        thesis=r["thesis"],
        invalidation=r["invalidation"],
        created_at=decode_ts(r["created_at"]),
        mode=r["mode"],
        kind=r["kind"],
        call_index=r["call_index"],
        attempt=r["attempt"],
        prompt_hash=r["prompt_hash"],
        input_tokens=r["input_tokens"],
        output_tokens=r["output_tokens"],
        cache_creation_input_tokens=r["cache_creation_input_tokens"],
        cache_read_input_tokens=r["cache_read_input_tokens"],
        stop_reason=r["stop_reason"],
        request_id=r["request_id"],
        failure_reason=r["failure_reason"],
        outcome=r["outcome"],
        key_risks=_optional_strings(r["key_risks_json"]),
        evidence_ids=_optional_strings(r["evidence_ids_json"]),
    )


def _optional_strings(text: str | None) -> tuple[str, ...] | None:
    return None if text is None else tuple(decode_json(text))


def _analyst_run(r: sqlite3.Row) -> AnalystRun:
    return AnalystRun(
        id=r["id"],
        run_id=r["run_id"],
        model=r["model"],
        config_hash=r["config_hash"],
        config=decode_json(r["config_json"]),
        subjects=r["subjects"],
        symbols_called=r["symbols_called"],
        calls=r["calls"],
        input_tokens=r["input_tokens"],
        output_tokens=r["output_tokens"],
        cache_creation_input_tokens=r["cache_creation_input_tokens"],
        cache_read_input_tokens=r["cache_read_input_tokens"],
        total_tokens=r["total_tokens"],
        estimated_cost=decode_decimal(r["estimated_cost"]),
        cost_currency=r["cost_currency"],
        stopped_by=r["stopped_by"],
        created_at=decode_ts(r["created_at"]),
    )


def _proposal(r: sqlite3.Row) -> Proposal:
    order = Order(
        symbol=r["symbol"],
        side=r["side"],
        intent=r["intent"],
        qty=r["qty"],
        instrument=r["instrument"],
        currency=r["currency"],
        entry_price=decode_optional_decimal(r["entry_price"]),
        stop=decode_optional_decimal(r["stop"]),
        target=decode_optional_decimal(r["target"]),
    )
    return Proposal(
        id=r["id"],
        run_id=r["run_id"],
        analysis_id=r["analysis_id"],
        source=ProposalSource(r["source"]),
        reason=r["reason"],
        order=order,
        order_hash=r["order_hash"],
        created_at=decode_ts(r["created_at"]),
        reference_price=decode_optional_decimal(r["reference_price"]),
        reference_date=None if r["reference_date"] is None else decode_date(r["reference_date"]),
        atr=decode_optional_decimal(r["atr"]),
        proposer_config_hash=r["proposer_config_hash"],
        market=r["market"],
    )


def _proposer_run(r: sqlite3.Row) -> ProposerRun:
    return ProposerRun(
        id=r["id"],
        run_id=r["run_id"],
        as_of=decode_date(r["as_of"]),
        config_hash=r["config_hash"],
        config=decode_json(r["config_json"]),
        result=decode_json(r["result_json"]),
        created_at=decode_ts(r["created_at"]),
    )


def _verdict(r: sqlite3.Row) -> RiskVerdictRecord:
    reasons = tuple(Reason(Code(x["code"]), x["detail"]) for x in decode_json(r["reasons_json"]))
    return RiskVerdictRecord(
        id=r["id"],
        proposal_id=r["proposal_id"],
        decision=Decision(r["decision"]),
        reasons=reasons,
        derived_intent=r["derived_intent"],
        order_hash=r["order_hash"],
        limits_hash=r["limits_hash"],
        account_hash=r["account_hash"],
        created_at=decode_ts(r["created_at"]),
        fx_rate=None
        if r["fx_pair"] is None
        else ExchangeRate(
            r["fx_pair"], decode_decimal(r["fx_rate"]), decode_date(r["fx_rate_date"])
        ),
    )


def _approval(r: sqlite3.Row) -> Approval:
    return Approval(
        r["id"],
        r["proposal_id"],
        r["risk_verdict_id"],
        ApprovalDecision(r["decision"]),
        r["note"],
        decode_ts(r["created_at"]),
    )


def _order(r: sqlite3.Row) -> OrderRecord:
    return OrderRecord(
        id=r["id"],
        proposal_id=r["proposal_id"],
        approval_id=r["approval_id"],
        send_verdict_id=r["send_verdict_id"],
        client_order_id=r["client_order_id"],
        broker=r["broker"],
        mode=OrderMode(r["mode"]),
        payload=decode_json(r["payload_json"]),
        sent_at=decode_ts(r["sent_at"]),
    )


def _event(r: sqlite3.Row) -> OrderEvent:
    return OrderEvent(
        r["id"],
        r["order_id"],
        OrderStatus(r["status"]),
        decode_json(r["detail_json"]),
        decode_ts(r["occurred_at"]),
    )


def _fill(r: sqlite3.Row) -> Fill:
    return Fill(
        id=r["id"],
        order_id=r["order_id"],
        broker_fill_id=r["broker_fill_id"],
        qty=r["qty"],
        price=decode_decimal(r["price"]),
        fee=decode_decimal(r["fee"]),
        currency=r["currency"],
        side=FillSide(r["side"]),
        leg=FillLeg(r["leg"]),
        filled_at=decode_ts(r["filled_at"]),
    )


def _snapshot_record(r: sqlite3.Row) -> AccountSnapshot:
    # Snapshots written before the stale flag existed have no stale, price_date or
    # price_age keys: they read back as fresh, with the price's age unknown. Those
    # written before 0012 have no market key: their holdings read back with no market.
    items = decode_json(r["positions_json"])
    positions = tuple(
        Position(
            p["symbol"],
            p["qty"],
            p["last_price"],
            p["currency"],
            stale=p.get("stale", False),
            price_date=None if p.get("price_date") is None else decode_date(p["price_date"]),
            price_age=p.get("price_age"),
        )
        for p in items
    )
    return AccountSnapshot(
        r["id"],
        r["run_id"],
        decode_ts(r["taken_at"]),
        r["currency"],
        decode_decimal(r["cash"]),
        decode_decimal(r["equity"]),
        positions,
        tuple(
            ExchangeRate(x["pair"], x["rate"], decode_date(x["date"]))
            for x in decode_json(r["fx_rates_json"])
        ),
        {p["symbol"]: p.get("market") for p in items},
    )


def _correction(r: sqlite3.Row) -> MarketCorrection:
    return MarketCorrection(
        r["id"],
        r["symbol"],
        r["currency"],
        r["old_market"],
        r["new_market"],
        r["reason"],
        r["who"],
        decode_ts(r["corrected_at"]),
    )


# trace ---------------------------------------------------------------------------------


def trace(conn: sqlite3.Connection, proposal_id: int) -> Trace:
    """The full chain for a proposal: candidate, analysis, proposal, risk verdicts (oldest
    first), approval, order, order events and fills. Candidate and analysis are None for
    a rule or manual exit, which has no analysis."""
    _int(proposal_id, "proposal_id")
    with _snapshot(conn):
        p = _row(conn, "SELECT * FROM proposals WHERE id = ?", (proposal_id,))
        if p is None:
            raise StoreError(f"no proposal with id {proposal_id}")
        a = c = None
        if p["analysis_id"] is not None:
            a = _row(conn, "SELECT * FROM analyses WHERE id = ?", (p["analysis_id"],))
            c = _row(conn, "SELECT * FROM candidates WHERE id = ?", (a["candidate_id"],))
        verdicts = _rows(
            conn,
            "SELECT * FROM risk_verdicts WHERE proposal_id = ? ORDER BY created_at, id",
            (proposal_id,),
        )
        approval = _row(conn, "SELECT * FROM approvals WHERE proposal_id = ?", (proposal_id,))
        order = _row(conn, "SELECT * FROM orders WHERE proposal_id = ?", (proposal_id,))
        events: list[sqlite3.Row] = []
        fills: list[sqlite3.Row] = []
        if order is not None:
            events = _rows(
                conn,
                "SELECT * FROM order_events WHERE order_id = ? ORDER BY occurred_at, id",
                (order["id"],),
            )
            fills = _rows(
                conn,
                "SELECT * FROM fills WHERE order_id = ? ORDER BY filled_at, id",
                (order["id"],),
            )
    return Trace(
        candidate=None if c is None else _candidate(c),
        analysis=None if a is None else _analysis(a),
        proposal=_proposal(p),
        risk_verdicts=tuple(_verdict(v) for v in verdicts),
        approval=None if approval is None else _approval(approval),
        order=None if order is None else _order(order),
        order_events=tuple(_event(e) for e in events),
        fills=tuple(_fill(f) for f in fills),
    )


# Store ---------------------------------------------------------------------------------


class Store:
    """The decision log over one migrated connection.

    ``allow_live`` must be passed explicitly (from the live-trading config flag, which
    defaults to false) before an order with mode ``live`` can be recorded.
    """

    def __init__(self, conn: sqlite3.Connection, *, allow_live: bool = False) -> None:
        try:
            check_pragmas(conn)
        except MigrationError as exc:
            raise StoreError(str(exc)) from exc
        if conn.isolation_level is not None:
            raise StoreError("the connection must use explicit transactions; use store.connect()")
        self.conn = conn
        self.allow_live = allow_live is True

    def _insert(self, table: str, values: Mapping[str, Any]) -> int:
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        try:
            cur = self.conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())
            )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"{table}: {exc}") from exc
        return cur.lastrowid

    def _get(self, table: str, row_id: int) -> sqlite3.Row:
        row = _row(self.conn, f"SELECT * FROM {table} WHERE id = ?", (row_id,))
        if row is None:
            raise StoreError(f"no row in {table} with id {row_id}")
        return row

    @staticmethod
    def _encode(fn, *args):
        try:
            return fn(*args)
        except CodecError as exc:
            raise StoreError(str(exc)) from exc

    @contextmanager
    def transaction(self):
        """Group several writes into one transaction: all are kept or none are.

        Commits when the block finishes and rolls back if it raises. Transactions do
        not nest: opening one while another is open raises :class:`StoreError`.

        If COMMIT itself fails, the transaction is rolled back and the COMMIT error is
        raised, so the connection is never left with a transaction open. If SQLite has
        already rolled back on its own (a trigger's RAISE(ROLLBACK), a full disk), the
        original error is raised, not a second "no transaction is active" error.
        """
        if self.conn.in_transaction:
            raise StoreError("a transaction is already open on this connection")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self._rollback_if_open()
            raise
        try:
            self.conn.execute("COMMIT")
        except BaseException:
            self._rollback_if_open()
            raise

    def _rollback_if_open(self) -> None:
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")

    # runs

    def start_run(self, started_at: datetime) -> Run:
        row_id = self._insert(
            "runs",
            {"started_at": self._encode(encode_ts, started_at, "started_at"), "status": "running"},
        )
        return _run(self._get("runs", row_id))

    def finish_run(self, run_id: int, status: RunStatus | str, finished_at: datetime) -> Run:
        status = _enum(RunStatus, status, "status")
        if status is RunStatus.RUNNING:
            raise StoreError("finish_run needs a final status: succeeded or failed")
        try:
            cur = self.conn.execute(
                "UPDATE runs SET status = ?, finished_at = ? WHERE id = ?",
                (
                    status.value,
                    self._encode(encode_ts, finished_at, "finished_at"),
                    _int(run_id, "run_id"),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"runs: {exc}") from exc
        if cur.rowcount != 1:
            raise StoreError(f"no run with id {run_id}")
        return _run(self._get("runs", run_id))

    def get_run(self, run_id: int) -> Run:
        return _run(self._get("runs", _int(run_id, "run_id")))

    def latest_succeeded_run_id(self) -> int | None:
        """The most recent run that succeeded, by id (runs start one at a time). Only
        its proposals from an analysis can be approved (migration 0007)."""
        row = _row(self.conn, "SELECT max(id) FROM runs WHERE status = 'succeeded'")
        return None if row is None else row[0]

    def open_runs(self) -> tuple[Run, ...]:
        """Every run still running, oldest first."""
        rows = _rows(self.conn, "SELECT * FROM runs WHERE status = 'running' ORDER BY id")
        return tuple(_run(r) for r in rows)

    def fail_run(self, run_id: int, *, step: str, error: str, at: datetime) -> Run:
        """Record why a running run failed and finish it as failed, in one transaction.

        Refused (StoreError) for a run that has already finished: the database does not
        allow a failure row on a finished run, nor any change to a finished run."""
        run_id = _int(run_id, "run_id")
        with self.transaction():
            run = self.get_run(run_id)
            if run.status is not RunStatus.RUNNING:
                raise StoreError(f"run {run_id} is not open: it has {run.status.value}")
            self._insert(
                "run_failures",
                {
                    "run_id": run_id,
                    "step": _text(step, "step"),
                    "error": _text(error, "error"),
                    "created_at": self._encode(encode_ts, at, "at"),
                },
            )
            return self.finish_run(run_id, RunStatus.FAILED, at)

    def get_run_failure(self, run_id: int) -> RunFailure | None:
        row = _row(
            self.conn, "SELECT * FROM run_failures WHERE run_id = ?", (_int(run_id, "run_id"),)
        )
        return None if row is None else _run_failure(row)

    # the weekly pipeline

    def add_pipeline_run(
        self,
        run_id: int,
        *,
        as_of: date,
        analyst: str,
        data_dir: str,
        rerun: bool,
        created_at: datetime,
        market_dates: Mapping[str, date] | None = None,
    ) -> PipelineRun:
        """Record how the pipeline started a run (at most one per run), with the date
        each market other than London was read as of."""
        if analyst not in ("live", "stub"):
            raise StoreError(f"analyst must be 'live' or 'stub', got {analyst!r}")
        if not isinstance(rerun, bool):
            raise StoreError("rerun must be a bool")
        dates = {}
        for market, day in (market_dates or {}).items():
            if market not in MARKETS or market == BASE_MARKET:
                raise StoreError(f"unknown market {market!r}: one of {', '.join(MARKETS)}")
            if isinstance(day, datetime) or not isinstance(day, date) or day > as_of:
                raise StoreError(
                    f"the {market} date {day!r} must be a date, not after the run's as_of {as_of}"
                )
            dates[market] = encode_date(day, f"market_dates.{market}")
        row_id = self._insert(
            "pipeline_runs",
            {
                "run_id": _int(run_id, "run_id"),
                "as_of": self._encode(encode_date, as_of, "as_of"),
                "analyst": analyst,
                "data_dir": _text(data_dir, "data_dir"),
                "rerun": int(rerun),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
                "market_dates_json": json.dumps(dates, sort_keys=True),
            },
        )
        return _pipeline_run(self._get("pipeline_runs", row_id))

    def market_dates_for(self, as_of: date) -> dict[str, date] | None:
        """The market dates of the latest succeeded pipeline run for ``as_of``, which a
        rerun reads again; None when no run for it has succeeded."""
        row = _row(
            self.conn,
            "SELECT p.* FROM runs r JOIN pipeline_runs p ON p.run_id = r.id"
            " WHERE p.as_of = ? AND r.status = 'succeeded' ORDER BY r.id DESC LIMIT 1",
            (self._encode(encode_date, as_of, "as_of"),),
        )
        return None if row is None else _pipeline_run(row).market_dates

    def get_pipeline_run(self, run_id: int) -> PipelineRun | None:
        """None for a run the pipeline did not start (a seeded demo run, a test run)."""
        row = _row(
            self.conn, "SELECT * FROM pipeline_runs WHERE run_id = ?", (_int(run_id, "run_id"),)
        )
        return None if row is None else _pipeline_run(row)

    def succeeded_runs_for(self, as_of: date) -> tuple[Run, ...]:
        """The pipeline runs for ``as_of`` that succeeded, oldest first."""
        rows = _rows(
            self.conn,
            "SELECT r.* FROM runs r JOIN pipeline_runs p ON p.run_id = r.id"
            " WHERE p.as_of = ? AND r.status = 'succeeded' ORDER BY r.id",
            (self._encode(encode_date, as_of, "as_of"),),
        )
        return tuple(_run(r) for r in rows)

    def latest_priced_as_of(self) -> tuple[date, int] | None:
        """The latest as_of of a pipeline run that succeeded or recorded an account
        snapshot, and the newest such run. Either one priced the account at that as_of:
        a run that failed after its snapshot step still left the latest snapshot."""
        row = _row(
            self.conn,
            "SELECT p.as_of, r.id FROM runs r JOIN pipeline_runs p ON p.run_id = r.id"
            " WHERE r.status = 'succeeded'"
            " OR EXISTS (SELECT 1 FROM account_snapshots s WHERE s.run_id = r.id)"
            " ORDER BY p.as_of DESC, r.id DESC",
        )
        return None if row is None else (decode_date(row[0]), row[1])

    # screener and analyst

    def add_candidate(
        self,
        run_id: int,
        symbol: str,
        currency: str,
        scores: Any,
        created_at: datetime,
        *,
        market: str,
        origin: str = "screener",
    ) -> Candidate:
        """``origin`` is "screener" for a screened symbol, or "held" for a position
        already held that the screener did not select (it can only be reviewed).

        ``market`` is required: the market the data layer listed the symbol in. It is
        checked against the symbol's suffix and currency, never worked out from them."""
        symbol = _text(symbol, "symbol")
        currency = _text(currency, "currency")
        try:
            check_listing(symbol, market, currency, "candidate")
        except MarketError as exc:
            raise StoreError(str(exc)) from exc
        row_id = self._insert(
            "candidates",
            {
                "run_id": _int(run_id, "run_id"),
                "symbol": symbol,
                "currency": currency,
                "scores_json": self._encode(encode_json, scores, "scores"),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
                "origin": _text(origin, "origin"),
                "market": market,
            },
        )
        return _candidate(self._get("candidates", row_id))

    def get_candidate(self, candidate_id: int) -> Candidate:
        return _candidate(self._get("candidates", _int(candidate_id, "candidate_id")))

    def find_candidate(self, run_id: int, symbol: str) -> Candidate | None:
        row = _row(
            self.conn,
            "SELECT * FROM candidates WHERE run_id = ? AND symbol = ?",
            (_int(run_id, "run_id"), _text(symbol, "symbol")),
        )
        return None if row is None else _candidate(row)

    def add_screen_run(
        self,
        run_id: int,
        *,
        as_of: date,
        config_hash: str,
        result: Mapping[str, Any],
        created_at: datetime,
    ) -> ScreenRun:
        """Record the screener's full result for a run (at most one per run)."""
        if not isinstance(result, Mapping):
            raise StoreError("result must be a mapping")
        row_id = self._insert(
            "screen_runs",
            {
                "run_id": _int(run_id, "run_id"),
                "as_of": self._encode(encode_date, as_of, "as_of"),
                "config_hash": _text(config_hash, "config_hash"),
                "result_json": self._encode(encode_json, result, "result"),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
            },
        )
        return _screen_run(self._get("screen_runs", row_id))

    def get_screen_run(self, run_id: int) -> ScreenRun:
        row = _row(
            self.conn, "SELECT * FROM screen_runs WHERE run_id = ?", (_int(run_id, "run_id"),)
        )
        if row is None:
            raise StoreError(f"no screen run for run {run_id}")
        return _screen_run(row)

    def get_candidates(self, run_id: int) -> tuple[Candidate, ...]:
        """The run's candidates, in the order they were written."""
        rows = _rows(
            self.conn,
            "SELECT * FROM candidates WHERE run_id = ? ORDER BY id",
            (_int(run_id, "run_id"),),
        )
        return tuple(_candidate(r) for r in rows)

    def add_analysis(
        self,
        candidate_id: int,
        *,
        model: str,
        prompt: str,
        response: str,
        verdict: str | None,
        confidence: Decimal | None,
        thesis: str | None,
        invalidation: str | None,
        created_at: datetime,
        mode: str | None = None,
        kind: str | None = None,
        call_index: int | None = None,
        attempt: int | None = None,
        prompt_hash: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_creation_input_tokens: int | None = None,
        cache_read_input_tokens: int | None = None,
        stop_reason: str | None = None,
        request_id: str | None = None,
        failure_reason: str | None = None,
        outcome: str | None = None,
        key_risks: Iterable[str] | None = None,
        evidence_ids: Iterable[str] | None = None,
    ) -> Analysis:
        """Log one AI verdict, one LLM call attempt (``kind="call"``) or a symbol's
        outcome (``kind="outcome"``). Parsed fields may be None if the response did not
        parse; the full prompt and response are logged either way. The database checks
        that the columns fit the kind of row (migration 0004)."""
        candidate = self._get("candidates", _int(candidate_id, "candidate_id"))
        if not isinstance(prompt, str) or not isinstance(response, str):
            raise StoreError("prompt and response must be strings")
        ints = {
            "call_index": call_index,
            "attempt": attempt,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_creation_input_tokens": cache_creation_input_tokens,
            "cache_read_input_tokens": cache_read_input_tokens,
        }
        row_id = self._insert(
            "analyses",
            {
                "run_id": candidate["run_id"],
                "candidate_id": candidate_id,
                "symbol": candidate["symbol"],
                "model": _text(model, "model"),
                "prompt": prompt,
                "response": response,
                "verdict": _text(verdict, "verdict", optional=True),
                "confidence": self._encode(encode_optional_decimal, confidence, "confidence"),
                "thesis": _text(thesis, "thesis", optional=True),
                "invalidation": _text(invalidation, "invalidation", optional=True),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
                "mode": _text(mode, "mode", optional=True),
                "kind": _text(kind, "kind", optional=True),
                "prompt_hash": _text(prompt_hash, "prompt_hash", optional=True),
                "stop_reason": _text(stop_reason, "stop_reason", optional=True),
                "request_id": _text(request_id, "request_id", optional=True),
                "failure_reason": _text(failure_reason, "failure_reason", optional=True),
                "outcome": _text(outcome, "outcome", optional=True),
                "key_risks_json": self._strings_json(key_risks, "key_risks"),
                "evidence_ids_json": self._strings_json(evidence_ids, "evidence_ids"),
                **{k: None if v is None else _int(v, k) for k, v in ints.items()},
            },
        )
        return _analysis(self._get("analyses", row_id))

    def _strings_json(self, values: Iterable[str] | None, name: str) -> str | None:
        if values is None:
            return None
        if isinstance(values, str):
            raise StoreError(f"{name} must be a sequence of strings, not a string")
        items = list(values)
        if not all(isinstance(v, str) for v in items):
            raise StoreError(f"{name} must contain only strings")
        return self._encode(encode_json, items, name)

    def get_analyses(self, run_id: int) -> tuple[Analysis, ...]:
        """Every analyses row of a run, in write order."""
        rows = _rows(
            self.conn,
            "SELECT * FROM analyses WHERE run_id = ? ORDER BY id",
            (_int(run_id, "run_id"),),
        )
        return tuple(_analysis(r) for r in rows)

    def get_analysis(self, analysis_id: int) -> Analysis:
        return _analysis(self._get("analyses", _int(analysis_id, "analysis_id")))

    def add_analyst_run(
        self,
        run_id: int,
        *,
        model: str,
        config_hash: str,
        config: Any,
        subjects: int,
        symbols_called: int,
        calls: int,
        input_tokens: int,
        output_tokens: int,
        cache_creation_input_tokens: int,
        cache_read_input_tokens: int,
        estimated_cost: Decimal,
        cost_currency: str,
        stopped_by: str | None,
        created_at: datetime,
    ) -> AnalystRun:
        """Log the analyst's totals for a run. One per run."""
        tokens = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_creation_input_tokens": cache_creation_input_tokens,
            "cache_read_input_tokens": cache_read_input_tokens,
        }
        tokens = {k: _int(v, k) for k, v in tokens.items()}
        row_id = self._insert(
            "analyst_runs",
            {
                "run_id": _int(run_id, "run_id"),
                "model": _text(model, "model"),
                "config_hash": _text(config_hash, "config_hash"),
                "config_json": self._encode(encode_json, config, "config"),
                "subjects": _int(subjects, "subjects"),
                "symbols_called": _int(symbols_called, "symbols_called"),
                "calls": _int(calls, "calls"),
                **tokens,
                "total_tokens": sum(tokens.values()),
                "estimated_cost": self._encode(encode_decimal, estimated_cost, "estimated_cost"),
                "cost_currency": _text(cost_currency, "cost_currency"),
                "stopped_by": _text(stopped_by, "stopped_by", optional=True),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
            },
        )
        return _analyst_run(self._get("analyst_runs", row_id))

    def get_analyst_run(self, run_id: int) -> AnalystRun:
        row = _row(
            self.conn, "SELECT * FROM analyst_runs WHERE run_id = ?", (_int(run_id, "run_id"),)
        )
        if row is None:
            raise StoreError(f"no analyst run for run {run_id}")
        return _analyst_run(row)

    # proposals and the risk gate

    def add_proposal(
        self,
        analysis_id: int,
        order: Order,
        created_at: datetime,
        reason: str | None = None,
        *,
        reference_price: Decimal | None = None,
        reference_date: date | None = None,
        atr: Decimal | None = None,
        proposer_config_hash: str | None = None,
    ) -> Proposal:
        """Log a sized order caused by an analysis. Its symbol must match the analysis.

        The proposer passes the inputs behind its prices; the database checks that they
        fit the proposal (migration 0005). The market is not an argument: it is copied
        from the analysis's candidate, so no caller can pass a wrong one (0011). For an
        exit of a holding it must also be the holding's, which the candidate has (0012)."""
        analysis = self._get("analyses", _int(analysis_id, "analysis_id"))
        candidate = self._get("candidates", analysis["candidate_id"])
        if candidate["market"] is None:
            raise StoreError(
                f"candidate {candidate['id']} ({candidate['symbol']}) predates markets "
                "(migration 0011) and has no market, so no proposal can be made from it"
            )
        values = self._proposal_values(order, created_at)
        if values["symbol"] != analysis["symbol"]:
            raise StoreError(
                f"order symbol {values['symbol']!r} does not match the analysis "
                f"symbol {analysis['symbol']!r}"
            )
        held, market = (
            self.holding_market(values["symbol"]) if values["intent"] == "exit" else (False, None)
        )
        if held and market != candidate["market"]:
            # The review candidate takes the holding's market (held_candidate), so this
            # means it was built from somewhere else: refuse rather than pick one.
            where = "with no market" if market is None else f"in the {market} market"
            raise StoreError(
                f"{values['symbol']} is held {where}, but its candidate {candidate['id']} "
                f"is in the {candidate['market']} market: an exit takes the holding's (0012)"
            )
        values.update(
            run_id=analysis["run_id"],
            analysis_id=analysis_id,
            source=ProposalSource.ANALYSIS.value,
            reason=_text(reason, "reason", optional=True),
            reference_price=self._encode(
                encode_optional_decimal, reference_price, "reference_price"
            ),
            reference_date=None
            if reference_date is None
            else self._encode(encode_date, reference_date, "reference_date"),
            atr=self._encode(encode_optional_decimal, atr, "atr"),
            proposer_config_hash=_text(proposer_config_hash, "proposer_config_hash", optional=True),
            market=candidate["market"],
        )
        row_id = self._insert("proposals", values)
        return _proposal(self._get("proposals", row_id))

    def get_proposals(self, run_id: int) -> tuple[Proposal, ...]:
        """Every proposal of a run, in write order."""
        rows = _rows(
            self.conn,
            "SELECT * FROM proposals WHERE run_id = ? ORDER BY id",
            (_int(run_id, "run_id"),),
        )
        return tuple(_proposal(r) for r in rows)

    def entry_symbols_proposed(self, start: datetime, end: datetime) -> frozenset[str]:
        """Symbols with an entry proposal created at or after ``start`` and before
        ``end``, in any run, whatever its verdict."""
        rows = _rows(
            self.conn,
            "SELECT DISTINCT symbol FROM proposals"
            " WHERE intent = 'entry' AND created_at >= ? AND created_at < ?",
            (self._encode(encode_ts, start, "start"), self._encode(encode_ts, end, "end")),
        )
        return frozenset(r["symbol"] for r in rows)

    def add_proposer_run(
        self,
        run_id: int,
        *,
        as_of: date,
        config_hash: str,
        config: Any,
        result: Any,
        created_at: datetime,
    ) -> ProposerRun:
        """Log the proposer's record of a run. One per run."""
        row_id = self._insert(
            "proposer_runs",
            {
                "run_id": _int(run_id, "run_id"),
                "as_of": self._encode(encode_date, as_of, "as_of"),
                "config_hash": _text(config_hash, "config_hash"),
                "config_json": self._encode(encode_json, config, "config"),
                "result_json": self._encode(encode_json, result, "result"),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
            },
        )
        return _proposer_run(self._get("proposer_runs", row_id))

    def get_proposer_run(self, run_id: int) -> ProposerRun:
        row = _row(
            self.conn, "SELECT * FROM proposer_runs WHERE run_id = ?", (_int(run_id, "run_id"),)
        )
        if row is None:
            raise StoreError(f"no proposer run for run {run_id}")
        return _proposer_run(row)

    def add_exit_proposal(
        self,
        order: Order,
        created_at: datetime,
        *,
        source: ProposalSource | str,
        reason: str,
        run_id: int | None = None,
    ) -> Proposal:
        """Log an exit that did not come from an analysis: from a rule or from the user.

        Only exits are allowed here; entries must always come from an analysis. ``reason``
        is required. ``run_id`` is optional, since a manual exit can happen outside a run.
        The risk gate still derives the real intent and blocks a disguised entry.

        The market is not an argument: it is the holding's, in the latest snapshot (the
        one the account provider reads), so no caller can leave it blank (0012). It is
        None only for a holding with no recorded market, or a symbol not held (which
        the gate blocks): exits are never refused for it.
        """
        source = _enum(ProposalSource, source, "source")
        if source is ProposalSource.ANALYSIS:
            raise StoreError("a proposal from an analysis must go through add_proposal")
        if not isinstance(reason, str) or not reason.strip():
            raise StoreError(f"a {source.value} proposal needs a reason")
        values = self._proposal_values(order, created_at)
        if values["intent"] != "exit":
            raise StoreError(
                f"a {source.value} proposal must be an exit; entries must come from an analysis"
            )
        values.update(
            run_id=None if run_id is None else _int(run_id, "run_id"),
            analysis_id=None,
            source=source.value,
            reason=reason,
            market=self.holding_market(values["symbol"])[1],
        )
        row_id = self._insert("proposals", values)
        return _proposal(self._get("proposals", row_id))

    def holding_market(self, symbol: str) -> tuple[bool, str | None]:
        """Whether the latest snapshot holds ``symbol``, and the market stored with it.
        The same snapshot and the same reading as the 0012 trigger."""
        row = _row(
            self.conn,
            "SELECT positions_json FROM account_snapshots ORDER BY taken_at DESC, id DESC LIMIT 1",
        )
        for p in [] if row is None else decode_json(row["positions_json"]):
            if p["symbol"] == symbol:
                return True, p.get("market")
        return False, None

    def _proposal_values(self, order: Order, created_at: datetime) -> dict[str, Any]:
        if not isinstance(order, Order):
            raise StoreError("order must be a finaethrex.risk.Order")
        return {
            "symbol": _text(order.symbol, "order.symbol"),
            "side": _text(order.side, "order.side"),
            "intent": _text(order.intent, "order.intent"),
            "qty": _int(order.qty, "order.qty"),
            "instrument": _text(order.instrument, "order.instrument"),
            "currency": _text(order.currency, "order.currency"),
            "entry_price": self._encode(encode_optional_decimal, order.entry_price, "entry_price"),
            "stop": self._encode(encode_optional_decimal, order.stop, "stop"),
            "target": self._encode(encode_optional_decimal, order.target, "target"),
            "order_hash": order_hash(order),
            "created_at": self._encode(encode_ts, created_at, "created_at"),
        }

    def add_risk_verdict(self, proposal_id: int, verdict: Verdict) -> RiskVerdictRecord:
        """Log the gate's verdict. Its order hash must match the proposal's."""
        if not isinstance(verdict, Verdict):
            raise StoreError("verdict must be a finaethrex.risk.Verdict")
        reasons = [{"code": Code(r.code).value, "detail": str(r.detail)} for r in verdict.reasons]
        fx = verdict.fx_rate
        if fx is not None and not isinstance(fx, ExchangeRate):
            raise StoreError("verdict.fx_rate must be a finaethrex.risk.ExchangeRate")
        row_id = self._insert(
            "risk_verdicts",
            {
                "proposal_id": _int(proposal_id, "proposal_id"),
                "decision": Decision(verdict.decision).value,
                "reasons_json": self._encode(encode_json, reasons, "reasons"),
                "derived_intent": verdict.derived_intent,
                "order_hash": verdict.order_hash,
                "limits_hash": verdict.limits_hash,
                "account_hash": verdict.account_hash,
                "created_at": self._encode(encode_ts, verdict.created_at, "verdict.created_at"),
                "fx_pair": None if fx is None else _text(fx.pair, "verdict.fx_rate.pair"),
                "fx_rate": None
                if fx is None
                else self._encode(encode_decimal, fx.rate, "verdict.fx_rate.rate"),
                "fx_rate_date": None
                if fx is None
                else self._encode(encode_date, fx.date, "verdict.fx_rate.date"),
            },
        )
        return _verdict(self._get("risk_verdicts", row_id))

    # the user's decision

    def add_approval(
        self,
        risk_verdict_id: int,
        decision: ApprovalDecision | str,
        created_at: datetime,
        note: str | None = None,
    ) -> Approval:
        """Log the user's approve or reject of the verdict they were shown. Final."""
        verdict = self._get("risk_verdicts", _int(risk_verdict_id, "risk_verdict_id"))
        row_id = self._insert(
            "approvals",
            {
                "proposal_id": verdict["proposal_id"],
                "risk_verdict_id": risk_verdict_id,
                "decision": _enum(ApprovalDecision, decision, "decision").value,
                "note": _text(note, "note", optional=True),
                "created_at": self._encode(encode_ts, created_at, "created_at"),
            },
        )
        return _approval(self._get("approvals", row_id))

    # the broker

    def add_order(
        self,
        approval_id: int,
        send_verdict_id: int,
        *,
        client_order_id: str,
        broker: str,
        mode: OrderMode | str,
        payload: Any,
        sent_at: datetime,
    ) -> OrderRecord:
        """Log an order before sending it to the broker.

        ``send_verdict_id`` is the verdict from re-running the gate just before sending.
        At most one order is ever recorded per approval, so a retry after a crash fails
        here instead of sending twice.
        """
        mode = _enum(OrderMode, mode, "mode")
        if mode is OrderMode.LIVE and not self.allow_live:
            raise StoreError("live orders are disabled: paper trading only")
        approval = self._get("approvals", _int(approval_id, "approval_id"))
        row_id = self._insert(
            "orders",
            {
                "proposal_id": approval["proposal_id"],
                "approval_id": approval_id,
                "send_verdict_id": _int(send_verdict_id, "send_verdict_id"),
                "client_order_id": _text(client_order_id, "client_order_id"),
                "broker": _text(broker, "broker"),
                "mode": mode.value,
                "payload_json": self._encode(encode_json, payload, "payload"),
                "sent_at": self._encode(encode_ts, sent_at, "sent_at"),
            },
        )
        return _order(self._get("orders", row_id))

    def add_order_event(
        self,
        order_id: int,
        status: OrderStatus | str,
        occurred_at: datetime,
        detail: Any = None,
    ) -> OrderEvent:
        row_id = self._insert(
            "order_events",
            {
                "order_id": _int(order_id, "order_id"),
                "status": _enum(OrderStatus, status, "status").value,
                "detail_json": self._encode(
                    encode_json, {} if detail is None else detail, "detail"
                ),
                "occurred_at": self._encode(encode_ts, occurred_at, "occurred_at"),
            },
        )
        return _event(self._get("order_events", row_id))

    def add_fill(
        self,
        order_id: int,
        *,
        broker_fill_id: str,
        qty: int,
        price: Decimal,
        fee: Decimal,
        currency: str,
        side: FillSide | str,
        leg: FillLeg | str,
        filled_at: datetime,
    ) -> Fill:
        """Log a fill. The database refuses one that would take the total filled for this
        order and leg past the proposal's qty."""
        row_id = self._insert(
            "fills",
            {
                "order_id": _int(order_id, "order_id"),
                "broker_fill_id": _text(broker_fill_id, "broker_fill_id"),
                "qty": _int(qty, "qty"),
                "price": self._encode(encode_decimal, price, "price"),
                "fee": self._encode(encode_decimal, fee, "fee"),
                "currency": _text(currency, "currency"),
                "side": _enum(FillSide, side, "side").value,
                "leg": _enum(FillLeg, leg, "leg").value,
                "filled_at": self._encode(encode_ts, filled_at, "filled_at"),
            },
        )
        return _fill(self._get("fills", row_id))

    # the account

    def add_snapshot(
        self,
        *,
        taken_at: datetime,
        currency: str,
        cash: Decimal,
        equity: Decimal,
        positions: Iterable[Position],
        markets: Mapping[str, str | None],
        run_id: int | None = None,
        fx_rates: Iterable[ExchangeRate] = (),
    ) -> AccountSnapshot:
        """Record the account. ``markets`` gives each position's market, as the data
        layer stamped it: an entry for every position, None only for a holding whose
        market was never stamped and that the data source does not list (0012)."""
        if not isinstance(markets, Mapping):
            raise StoreError("markets must map each held symbol to its market")
        rates = []
        for i, r in enumerate(fx_rates):
            if not isinstance(r, ExchangeRate) or not isinstance(r.rate, Decimal):
                raise StoreError(f"fx_rates[{i}] must be an ExchangeRate with a Decimal rate")
            rates.append(
                {
                    "pair": _text(r.pair, f"fx_rates[{i}].pair"),
                    "rate": r.rate,
                    "date": self._encode(encode_date, r.date, f"fx_rates[{i}].date"),
                }
            )
        items = []
        for i, p in enumerate(positions):
            if not isinstance(p, Position):
                raise StoreError(f"positions[{i}] must be a finaethrex.risk.Position")
            if not isinstance(p.last_price, Decimal):
                raise StoreError(f"positions[{i}].last_price must be a Decimal")
            if not isinstance(p.stale, bool):
                raise StoreError(f"positions[{i}].stale must be a bool")
            if p.price_date is not None and (
                isinstance(p.price_date, datetime) or not isinstance(p.price_date, date)
            ):
                raise StoreError(f"positions[{i}].price_date must be a date or None")
            if p.price_age is not None:
                _int(p.price_age, f"positions[{i}].price_age")
                if p.price_age < 0:
                    raise StoreError(f"positions[{i}].price_age must not be negative")
            if p.symbol not in markets:
                raise StoreError(f"markets has no entry for {p.symbol}")
            market = markets[p.symbol]
            if market is not None:
                try:
                    check_listing(p.symbol, market, p.currency, f"positions[{i}]")
                except MarketError as exc:
                    raise StoreError(str(exc)) from exc
            items.append(
                {
                    "symbol": _text(p.symbol, f"positions[{i}].symbol"),
                    "qty": _int(p.qty, f"positions[{i}].qty"),
                    "last_price": p.last_price,
                    "currency": _text(p.currency, f"positions[{i}].currency"),
                    "stale": p.stale,
                    "price_date": None if p.price_date is None else p.price_date.isoformat(),
                    "price_age": p.price_age,
                    "market": market,
                }
            )
        extra = sorted(set(markets) - {item["symbol"] for item in items})
        if extra:
            raise StoreError(f"markets names {', '.join(extra)}, which is not a position")
        row_id = self._insert(
            "account_snapshots",
            {
                "run_id": None if run_id is None else _int(run_id, "run_id"),
                "taken_at": self._encode(encode_ts, taken_at, "taken_at"),
                "currency": _text(currency, "currency"),
                "cash": self._encode(encode_decimal, cash, "cash"),
                "equity": self._encode(encode_decimal, equity, "equity"),
                "positions_json": self._encode(encode_json, items, "positions"),
                "fx_rates_json": self._encode(encode_json, rates, "fx_rates"),
            },
        )
        return _snapshot_record(self._get("account_snapshots", row_id))

    def add_market_correction(
        self, symbol: str, market: str, *, reason: str, who: str, corrected_at: datetime
    ) -> MarketCorrection:
        """Correct a holding's market by hand (0012): the next run uses it, even over a
        data source that disagrees. The symbol must be in the account: in the latest
        snapshot, or bought (filled) since through a proposal. The new market must fit
        the symbol and the holding's currency. Corrections go by entry order: the one
        entered last is the one in force, whatever its timestamp."""
        if not isinstance(reason, str) or not reason.strip():
            raise StoreError("a market correction needs a reason")
        if not isinstance(who, str) or not who.strip():
            raise StoreError("a market correction needs who made it")
        snap = _row(
            self.conn,
            "SELECT id, positions_json FROM account_snapshots"
            " ORDER BY taken_at DESC, id DESC LIMIT 1",
        )
        held = [] if snap is None else decode_json(snap["positions_json"])
        holding = next((p for p in held if p["symbol"] == symbol), None)
        if holding is None:
            holding = self._bought_since(symbol)
        if holding is None:
            raise StoreError(f"{symbol} is not held in the account: nothing to correct")
        try:
            check_listing(symbol, market, holding["currency"], f"correction of {symbol}")
        except MarketError as exc:
            raise StoreError(str(exc)) from exc
        snapshot_id = None if snap is None else snap["id"]
        # The market in force: a correction entered since the latest snapshot (the last
        # one entered), else the holding's own.
        since = _row(
            self.conn,
            "SELECT new_market FROM holding_market_corrections"
            " WHERE symbol = ? AND snapshot_id IS ? ORDER BY id DESC LIMIT 1",
            (symbol, snapshot_id),
        )
        row_id = self._insert(
            "holding_market_corrections",
            {
                "symbol": symbol,
                "currency": holding["currency"],
                "old_market": holding.get("market") if since is None else since["new_market"],
                "new_market": market,
                "reason": reason.strip(),
                "who": who.strip(),
                "corrected_at": self._encode(encode_ts, corrected_at, "corrected_at"),
                "snapshot_id": snapshot_id,
            },
        )
        return _correction(self._get("holding_market_corrections", row_id))

    def _bought_since(self, symbol: str) -> dict[str, Any] | None:
        """A symbol held through the fills ledger (bought more than sold), with the
        currency and market of the proposal it was last bought through."""
        row = _row(
            self.conn,
            "SELECT sum(CASE f.side WHEN 'buy' THEN f.qty ELSE -f.qty END) AS net"
            " FROM fills f JOIN orders o ON o.id = f.order_id"
            " JOIN proposals p ON p.id = o.proposal_id WHERE p.symbol = ?",
            (symbol,),
        )
        if row is None or not row["net"] or row["net"] <= 0:
            return None
        bought = _row(
            self.conn,
            "SELECT p.currency, p.market FROM fills f JOIN orders o ON o.id = f.order_id"
            " JOIN proposals p ON p.id = o.proposal_id"
            " WHERE p.symbol = ? AND f.side = 'buy' ORDER BY f.id DESC LIMIT 1",
            (symbol,),
        )
        return {"currency": bought["currency"], "market": bought["market"]}

    def bought_markets(self) -> dict[str, str]:
        """For each symbol held through the fills ledger (bought more than sold), the
        market of the proposal it was last bought through, which the store checked when
        the proposal was written. A holding takes its market from here before the data
        source (0012)."""
        rows = _rows(
            self.conn,
            "SELECT p.symbol, p.market FROM fills f JOIN orders o ON o.id = f.order_id"
            " JOIN proposals p ON p.id = o.proposal_id"
            " WHERE f.side = 'buy' AND p.market IS NOT NULL"
            " AND (SELECT sum(CASE g.side WHEN 'buy' THEN g.qty ELSE -g.qty END)"
            "      FROM fills g JOIN orders go ON go.id = g.order_id"
            "      JOIN proposals gp ON gp.id = go.proposal_id WHERE gp.symbol = p.symbol) > 0"
            " ORDER BY f.id",
        )
        return {r["symbol"]: r["market"] for r in rows}

    def add_holding_market_issue(
        self, run_id: int, symbol: str, detail: str, noted_at: datetime, *, kind: str = "market"
    ) -> None:
        """A holding that needs the owner's attention, noted by a run (0012): Home lists
        those of the run that wrote the latest snapshot. ``kind`` is "market" (its market,
        0012) or "currency" (the data source prices it in another currency, 0013)."""
        if not isinstance(detail, str) or not detail.strip():
            raise StoreError("a holding market issue needs a detail")
        _issue_kind(kind)
        self._insert(
            "holding_market_issues",
            {
                "run_id": _int(run_id, "run_id"),
                "symbol": symbol,
                "detail": detail.strip(),
                "noted_at": self._encode(encode_ts, noted_at, "noted_at"),
                "kind": kind,
            },
        )

    def latest_holding_market_issues(self, kind: str = "market") -> dict[str, str]:
        """The holding issues of ``kind`` of the latest run that took a snapshot (the run
        whose markets the account now carries)."""
        _issue_kind(kind)
        row = _row(
            self.conn,
            "SELECT run_id FROM account_snapshots WHERE run_id IS NOT NULL"
            " ORDER BY taken_at DESC, id DESC LIMIT 1",
        )
        return {} if row is None else self.holding_market_issues(row["run_id"], kind)

    def holding_market_issues(self, run_id: int, kind: str = "market") -> dict[str, str]:
        """The run's holding issues of ``kind``, by symbol (the last noted for each)."""
        _issue_kind(kind)
        rows = _rows(
            self.conn,
            "SELECT symbol, detail FROM holding_market_issues WHERE run_id = ? AND kind = ?"
            " ORDER BY id",
            (_int(run_id, "run_id"), kind),
        )
        return {r["symbol"]: r["detail"] for r in rows}

    def add_sign_in(self, at: datetime, username: str | None, result: SignInResult | str) -> int:
        """Record one sign-in attempt (0014). ``username`` only when it names an account:
        never pass what was typed for an unknown one."""
        if username is not None and (
            not isinstance(username, str) or not _USERNAME_RE.fullmatch(username)
        ):
            raise StoreError("sign_ins: not a valid username")
        try:
            result = SignInResult(result)
        except ValueError:
            raise StoreError(f"sign_ins: unknown result {result!r}") from None
        values = {"at": self._encode(encode_ts, at, "at"), "username": username, "result": result}
        # A sign-in must not wait on the pipeline's writes for the full busy timeout: wait
        # briefly, then fail (the caller logs it), and restore the connection's timeout.
        before = int(self.conn.execute("PRAGMA busy_timeout").fetchone()[0])
        self.conn.execute(f"PRAGMA busy_timeout = {min(before, SIGN_IN_BUSY_TIMEOUT_MS)}")
        try:
            return self._insert("sign_ins", values)
        except sqlite3.OperationalError as exc:
            raise StoreError(f"sign_ins: {exc}") from exc
        finally:
            self.conn.execute(f"PRAGMA busy_timeout = {before}")

    def sign_ins(self, limit: int = 100) -> tuple[SignIn, ...]:
        """The latest sign-in attempts, newest first."""
        rows = _rows(
            self.conn,
            "SELECT * FROM sign_ins ORDER BY at DESC, id DESC LIMIT ?",
            (_int(limit, "limit"),),
        )
        return tuple(
            SignIn(r["id"], decode_ts(r["at"]), r["username"], SignInResult(r["result"]))
            for r in rows
        )

    def get_market_corrections(self, symbol: str) -> tuple[MarketCorrection, ...]:
        """A symbol's corrections, in the order they were entered."""
        rows = _rows(
            self.conn,
            "SELECT * FROM holding_market_corrections WHERE symbol = ? ORDER BY id",
            (symbol,),
        )
        return tuple(_correction(r) for r in rows)

    def market_corrections(self) -> dict[str, str]:
        """The market of the last correction entered for each corrected symbol."""
        rows = _rows(self.conn, "SELECT * FROM holding_market_corrections ORDER BY id")
        return {r["symbol"]: r["new_market"] for r in rows}

    def orders_sent_between(self, start: datetime, end: datetime) -> tuple[Order, ...]:
        """The orders sent at or after ``start`` and before ``end``, oldest first, as the
        risk gate's ``placed_today`` and ``placed_this_week`` take them."""
        rows = _rows(
            self.conn,
            "SELECT p.* FROM orders o JOIN proposals p ON p.id = o.proposal_id"
            " WHERE o.sent_at >= ? AND o.sent_at < ? ORDER BY o.sent_at, o.id",
            (self._encode(encode_ts, start, "start"), self._encode(encode_ts, end, "end")),
        )
        return tuple(_proposal(r).order for r in rows)

    def snapshot_for_run(self, run_id: int) -> AccountSnapshot | None:
        """The newest snapshot a run recorded, or None if it recorded none."""
        row = _row(
            self.conn,
            "SELECT * FROM account_snapshots WHERE run_id = ? ORDER BY id DESC",
            (_int(run_id, "run_id"),),
        )
        return None if row is None else _snapshot_record(row)

    def latest_snapshot(self) -> AccountSnapshot | None:
        row = _row(self.conn, "SELECT * FROM account_snapshots ORDER BY taken_at DESC, id DESC")
        return None if row is None else _snapshot_record(row)

    # reading the chain

    def trace(self, proposal_id: int) -> Trace:
        return trace(self.conn, proposal_id)
