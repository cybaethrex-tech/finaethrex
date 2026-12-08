"""Read-only views for the workspace: the shell every page shares, the equity note,
positions with their cost basis, risk usage, and Home.

Nothing here writes. Every figure comes from the store, the risk limits, the account
provider or the data provider; a figure that cannot be known is returned as None with
the reason, never estimated.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.account import AccountProvider
from finaethrex.api import charts, funnel, holdings, queries
from finaethrex.api import format as fmt
from finaethrex.api.equity import EquityNote, equity_note, uncounted
from finaethrex.api.funnel import FunnelRow
from finaethrex.api.listing import UNKNOWN, Listing
from finaethrex.api.screen_text import market_word, thin_markets, thin_text
from finaethrex.data import DataError, DataProvider
from finaethrex.markets import MARKETS
from finaethrex.risk import Decision, RiskLimits
from finaethrex.store import AccountSnapshot, FillSide, Run, RunStatus, Store

logger = logging.getLogger(__name__)
HUNDRED = Decimal(100)
NO_FILLS = "No fills recorded: the broker module does not send orders yet."
NO_DATA_DIR = "Names need the data source: start the dashboard with --data-dir."
TODAY_UNKNOWN = "Not known: an account snapshot is taken once per run and holds no intraday P&L."
UNREAD = "Not known: the account could not be read now."
OLD_DATA_DAYS = 7  # data older than this many calendar days is called out on Home


# runs ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shell:
    """What the top bar shows on every page."""

    latest: Run | None  # the latest run: the highest that succeeded, else the highest
    as_of: date | None
    stub: bool
    newer: tuple[Run, ...]  # runs after ``latest`` that failed or are still open


def shell(store: Store) -> Shell:
    latest = queries.latest_run(store)
    if latest is None:
        return Shell(None, None, False, ())
    flags = queries.run_flags(store, latest.id)
    newer = tuple(r for r in queries.all_runs(store) if r.id > latest.id)
    return Shell(latest, run_as_of(store, latest.id), bool(flags and flags.stub), newer)


def run_as_of(store: Store, run_id: int) -> date | None:
    pipeline = store.get_pipeline_run(run_id)
    if pipeline is not None:
        return pipeline.as_of
    screen = queries.screen_run(store, run_id)
    return None if screen is None else screen.as_of


# positions and their cost basis -----------------------------------------------------------


@dataclass
class _Lot:
    qty: int
    cost: Decimal  # per share, fees included


@dataclass(frozen=True)
class ClosedTrade:
    symbol: str
    qty: int
    pnl: Decimal  # after fees on both sides
    closed_at: datetime
    currency: str = "GBP"  # the fills' currency: the pnl is in it


@dataclass
class _Book:
    lots: list[_Lot] = field(default_factory=list)
    realised: Decimal = Decimal(0)
    stop: Any = None
    target: Any = None


@dataclass(frozen=True)
class CostBasis:
    has_fills: bool
    books: dict[str, _Book]
    closed: tuple[ClosedTrade, ...]


def cost_basis(store: Store) -> CostBasis:
    """Every fill, first in first out per symbol: what the remaining shares cost, the
    realised profit or loss, and the stop and target of the latest entry filled."""
    rows = store.conn.execute("SELECT DISTINCT proposal_id FROM orders ORDER BY proposal_id")
    fills = []
    for (pid,) in rows.fetchall():
        t = store.trace(pid)
        fills += [(f, t.proposal.order) for f in t.fills]
    fills.sort(key=lambda pair: (pair[0].filled_at, pair[0].id))
    books: dict[str, _Book] = defaultdict(_Book)
    closed: list[ClosedTrade] = []
    for fill, order in fills:
        book = books[order.symbol]
        per_share_fee = fill.fee / fill.qty
        if fill.side is FillSide.BUY:
            book.lots.append(_Lot(fill.qty, fill.price + per_share_fee))
            book.stop, book.target = order.stop, order.target
            continue
        remaining, pnl = fill.qty, Decimal(0)
        proceeds = fill.price - per_share_fee
        while remaining and book.lots:
            lot = book.lots[0]
            used = min(lot.qty, remaining)
            pnl += (proceeds - lot.cost) * used
            lot.qty -= used
            remaining -= used
            if lot.qty == 0:
                book.lots.pop(0)
        book.realised += pnl
        if not book.lots:  # every recorded share sold: the trade's stop and target are over
            book.stop = book.target = None
        # Shares no recorded buy opened (a starting holding) have no cost, so no result:
        # only the matched part is a closed trade, and a sell that matched none is not one.
        matched = fill.qty - remaining
        if matched:
            closed.append(ClosedTrade(order.symbol, matched, pnl, fill.filled_at, fill.currency))
    return CostBasis(bool(fills), dict(books), tuple(closed))


@dataclass(frozen=True)
class PositionRow:
    symbol: str
    name: str | None
    qty: int
    currency: str
    kind: str  # "counted", "stale", "unpriced" or "foreign"
    last_price: Decimal
    price_date: date | None
    avg_cost: Decimal | None
    cost_reason: str | None
    stop: Decimal | None
    target: Decimal | None
    levels_reason: str | None
    trend: charts.Trend | None = None  # the last 3 months of closes, when the source has them

    @property
    def value(self) -> Decimal | None:
        return None if self.kind == "unpriced" else self.last_price * self.qty

    @property
    def pnl(self) -> Decimal | None:
        if self.avg_cost is None or self.kind == "unpriced":
            return None
        return (self.last_price - self.avg_cost) * self.qty

    @property
    def pnl_pct(self) -> Decimal | None:
        if self.avg_cost is None or self.kind == "unpriced" or not self.avg_cost:
            return None
        return (self.last_price / self.avg_cost - 1) * HUNDRED

    @property
    def to_stop_pct(self) -> Decimal | None:
        if self.stop is None or self.kind == "unpriced":
            return None
        return (self.stop / self.last_price - 1) * HUNDRED

    @property
    def through_stop(self) -> bool:
        """Already at or below its stop: a stop order would sell at about the last price."""
        return self.stop is not None and self.kind != "unpriced" and self.last_price <= self.stop

    @property
    def loss_if_stopped(self) -> Decimal | None:
        """What selling at the stop would lose from here, before fees: never a gain. A
        holding already through its stop has nothing more to lose to it."""
        if self.stop is None or self.kind != "counted":
            return None
        return max((self.last_price - self.stop) * self.qty, Decimal(0))

    @property
    def to_target_pct(self) -> Decimal | None:
        if self.target is None or self.kind == "unpriced":
            return None
        return (self.target / self.last_price - 1) * HUNDRED


# money in more than one currency ---------------------------------------------------------------

# Without an exchange rate, amounts in different currencies are never added together: a
# figure totals only the account's (base) currency, and when others are present it is
# withheld, with each currency's own figure in the reason. Converting at a rate, with the
# rate and its date shown, is for a later change.
CURRENCY_NOUNS = holdings.CURRENCY_NOUNS
CURRENCY_ADJECTIVES = {"GBP": "pound", "USD": "US dollar", "EUR": "euro"}


def by_currency(amounts) -> dict[str, list[Decimal]]:
    """``(currency, amount)`` pairs grouped by currency, in order of first appearance."""
    out: dict[str, list[Decimal]] = {}
    for currency, amount in amounts:
        out.setdefault(currency, []).append(amount)
    return out


def mixed_reason(
    figures: dict[str, Decimal], base: str, what: str = "amounts", signed: bool = False
) -> str:
    """Why a total of ``figures`` (one per currency) is not shown, with each one apart:
    "Not added up: includes US dollar amounts: not added to pounds. By currency: ..."."""
    others = sorted(c for c in figures if c != base)
    named = " and ".join(CURRENCY_ADJECTIVES.get(c, c) for c in others)
    show = fmt.signed_money if signed else fmt.money
    order = ([base] if base in figures else []) + others
    parts = ", ".join(f"{show(figures[c], c)} in {CURRENCY_NOUNS.get(c, c)}" for c in order)
    return (
        f"Not added up: includes {named} {what}: not added to "
        f"{CURRENCY_NOUNS.get(base, base)} without an exchange rate. By currency: {parts}."
    )


def symbol_name(provider: DataProvider | None, symbol: str) -> str | None:
    if provider is None:
        return None
    try:
        return provider.name(symbol)
    except DataError:
        return None
    except Exception as exc:  # a broken data source costs the name, never the page
        logger.error("data source failed for a name: %s", type(exc).__name__)
        return None


def position_rows(
    store: Store, snapshot: AccountSnapshot | None, provider: DataProvider | None
) -> list[PositionRow]:
    if snapshot is None:
        return []
    basis = cost_basis(store)
    kinds = {u.position.symbol: u.kind for u in uncounted(snapshot)}
    rows = []
    for p in snapshot.positions:
        book = basis.books.get(p.symbol)
        held = sum(lot.qty for lot in book.lots) if book else 0
        avg = cost_reason = None
        if not basis.has_fills:
            cost_reason = NO_FILLS
        elif book is None:
            cost_reason = f"No fills recorded for {p.symbol}."
        elif held == 0:
            cost_reason = (
                f"Every recorded trade in {p.symbol} is closed, but {p.qty} shares are held."
            )
        elif held != p.qty:
            cost_reason = f"The fills add up to {held} shares, but {p.qty} are held."
        else:
            avg = sum((lot.cost * lot.qty for lot in book.lots), Decimal(0)) / held
        stop = target = levels_reason = None
        if book is not None and isinstance(book.stop, Decimal):
            stop = book.stop
            target = book.target if isinstance(book.target, Decimal) else None
        else:
            levels_reason = cost_reason or f"No filled entry for {p.symbol} carries a stop."
        rows.append(
            PositionRow(
                symbol=p.symbol,
                name=symbol_name(provider, p.symbol),
                qty=p.qty,
                currency=p.currency,
                kind=kinds.get(p.symbol, "counted"),
                last_price=p.last_price,
                price_date=p.price_date,
                avg_cost=avg,
                cost_reason=cost_reason,
                stop=stop,
                target=target,
                levels_reason=levels_reason,
            )
        )
    return rows


def with_trends(
    rows: list[PositionRow], provider: DataProvider | None, as_of: date
) -> list[PositionRow]:
    """Each holding with its 3-month close trend from the data source (63 closes up to
    ``as_of``). A symbol the source does not list gets none; after any other failure
    the source is not asked again for this page."""
    if provider is None:
        return rows
    out = []
    for i, r in enumerate(rows):
        try:
            bars = provider.bars([r.symbol], as_of)[r.symbol]
        except DataError:
            out.append(r)
            continue
        except Exception as exc:  # a display aid: never stop the page
            logger.error("data source failed for a position trend: %s", type(exc).__name__)
            return out + rows[i:]
        out.append(replace(r, trend=charts.close_trend(bars, as_of)))
    return out


SORT_KEYS = {
    "symbol": lambda r: r.symbol,
    "qty": lambda r: r.qty,
    "value": lambda r: r.value,
    "pnl": lambda r: r.pnl,
    "pnl_pct": lambda r: r.pnl_pct,
    "to_stop": lambda r: r.to_stop_pct,
}


def sort_rows(rows: list, keys: dict, key: str, direction: str) -> tuple[list, str, str]:
    """Rows sorted by an allow-listed key; missing values always last. Returns the rows
    and the key and direction actually used."""
    if key not in keys:
        key = next(iter(keys))
    direction = "desc" if direction == "desc" else "asc"
    get = keys[key]
    present = [r for r in rows if get(r) is not None]
    absent = [r for r in rows if get(r) is None]
    present.sort(key=get, reverse=direction == "desc")
    return present + absent, key, direction


# Home ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tile:
    term: str
    value: Decimal | None
    kind: str = "money"  # "money" or "signed_money"
    reason: str | None = None
    note: str | None = None
    spark: charts.Spark | None = None  # the recorded history, when there is one
    as_of: datetime | None = None  # when its figure is from
    live: bool = False  # its line ends at a value measured now, after the snapshots


SPARK_SNAPSHOTS = 30  # the newest snapshots a tile's sparkline joins


def home_tiles_history(store: Store) -> dict[str, charts.Spark]:
    """A sparkline per account tile that has a recorded history: equity, cash and
    invested (equity less cash) at each of the newest snapshots in the latest snapshot's
    currency. Profit or loss has no stored history, so it gets none."""
    sparks = {term: charts.sparkline(points) for term, points in home_tiles_points(store).items()}
    return {term: spark for term, spark in sparks.items() if spark is not None}


def ending_at(points: list[charts.Point], when: datetime, value: Decimal) -> list[charts.Point]:
    """The recorded points up to ``when``, then the tile's own value at ``when``: a
    snapshot's point at that very time (the fallback's) is replaced by it, so the line
    always ends at the figure the tile shows."""
    return [p for p in points if p.when < when] + [charts.Point(when, value)]


def home_tiles_points(store: Store) -> dict[str, list[charts.Point]]:
    """The recorded history behind each account tile's line."""
    rows = store.conn.execute(
        "SELECT taken_at, currency, cash, equity FROM account_snapshots"
        " ORDER BY taken_at DESC, id DESC LIMIT ?",
        (SPARK_SNAPSHOTS,),
    ).fetchall()
    if not rows:
        return {}
    currency = rows[0][1]
    snaps = [
        (datetime.fromisoformat(t), Decimal(cash), Decimal(equity))
        for t, c, cash, equity in reversed(rows)
        if c == currency
    ]
    return {
        "equity_used_for_risk": [charts.Point(t, e) for t, _, e in snaps],
        "cash": [charts.Point(t, c) for t, c, _ in snaps],
        "invested": [charts.Point(t, e - c) for t, c, e in snaps],
    }


@dataclass(frozen=True)
class Meter:
    term: str
    used_text: str
    limit_text: str
    ratio: Decimal | None  # used / limit, for the bar; None when used is unknown
    over: bool
    reason: str | None = None
    connector: str = "of"  # "of" a limit, or "minimum" for a floor


@dataclass(frozen=True)
class Action:
    # "decide", "attention", "run", "budget", "thin", "warning", "data", "stub", "account"
    kind: str
    title: str
    detail: str
    href: str


@dataclass(frozen=True)
class Step:
    name: str
    status: str  # "done", "failed", "not reached"
    summary: str


@dataclass(frozen=True)
class RunPanel:
    run: Run
    as_of: date | None
    duration: timedelta | None
    steps: tuple[Step, ...]
    analyst: Any
    stub: bool
    failure: Any
    # The funnel per market; None for a run screened before the result had markets.
    funnel: tuple[FunnelRow, ...] | None = None


@dataclass(frozen=True)
class Home:
    first_run: bool
    note: EquityNote | None
    tiles: tuple[Tile, ...]
    actions: tuple[Action, ...]
    meters: tuple[Meter, ...]
    positions: list[PositionRow]
    sort: str
    direction: str
    panel: RunPanel | None
    expired: int
    valued_from: datetime | None = None  # the snapshot's time, when the account was unread


def awaiting(store: Store) -> tuple[list[queries.ProposalView], int]:
    """Undecided proposals you can act on now (approve, or check again), and how many
    undecided ones have expired. Expired ones can only be rejected: they are not counted
    as waiting for you."""
    rows = store.conn.execute(
        "SELECT p.id FROM proposals p LEFT JOIN approvals a ON a.proposal_id = p.id"
        " WHERE a.id IS NULL ORDER BY p.id"
    ).fetchall()
    waiting, expired = [], 0
    for (pid,) in rows:
        view = queries.proposal_view(store, pid)
        if view.expired:
            expired += 1
        elif view.can_approve or view.can_recheck:
            waiting.append(view)
    return waiting, expired


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else plural or word + 's'}"


def exit_form(symbol: str) -> str:
    """The link to ``symbol``'s manual exit form on Needs attention."""
    return f"/attention#{queries.exit_anchor(symbol)}"


def actions(
    store: Store,
    sh: Shell,
    snapshot: AccountSnapshot | None,
    waiting: list,
    today: date,
) -> tuple[Action, ...]:
    out = []
    if waiting:
        entries = sum(1 for v in waiting if not v.is_exit)
        exits = len(waiting) - entries
        parts = [_plural(entries, "entry", "entries")] if entries else []
        parts += [_plural(exits, "exit")] if exits else []
        out.append(
            Action(
                "decide",
                f"{_plural(len(waiting), 'proposal')} waiting for your decision",
                " and ".join(parts) + ". Each passed the risk gate, or is an exit to check again.",
                "/proposals",
            )
        )
    held = set() if snapshot is None else {p.symbol for p in snapshot.positions}
    # A held sell with no exit that passed the gate: one item each, linking to its manual
    # exit form, or to the exit already on its way.
    sells = queries.skipped_sells(store)
    for sell in sells:
        href = exit_form(sell.symbol) if sell.exit_id is None else f"/proposals/{sell.exit_id}"
        out.append(Action("attention", sell.title, sell.detail, href))
    skipped = {sell.symbol for sell in sells}
    issues = {
        s: d
        for s, d in store.latest_holding_market_issues().items()
        if s in held and s not in skipped
    }
    mismatched = {
        s: d
        for s, d in store.latest_holding_market_issues(kind="currency").items()
        if s in held and s not in skipped
    }
    if sh.latest is not None:
        # Skipped sells, market issues and currency mismatches have their own items
        # below (the attention page still lists each, with the exit form): not named twice.
        items = [
            i
            for i in queries.needs_attention(store, sh.latest.id, sells)
            if i.symbol not in skipped and i.symbol not in issues and i.symbol not in mismatched
        ]
        if items:
            named = ", ".join(
                f"{i.symbol} ({i.outcome})" if i.outcome else i.symbol for i in items[:6]
            )
            more = f" and {len(items) - 6} more" if len(items) > 6 else ""
            out.append(
                Action(
                    "attention",
                    f"{_plural(len(items), 'position')} need{'s' if len(items) == 1 else ''} "
                    "attention",
                    f"{named}{more}. Each can be exited by hand there.",
                    "/attention",
                )
            )
    for symbol, detail in sorted(issues.items()):
        pending = queries.pending_exit(store, symbol)
        out.append(
            Action(
                "attention",
                f"{symbol}: its market needs checking",
                f"{detail.rstrip('.')}. "
                + (
                    "Exit it by hand from Needs attention if it should be closed."
                    if pending is None
                    else f"Exit proposal #{pending} is already on its way."
                ),
                exit_form(symbol) if pending is None else f"/proposals/{pending}",
            )
        )
    if mismatched:
        out.append(
            Action(
                "attention",
                f"{_plural(len(mismatched), 'holding')} whose currency does not match the "
                "data source",
                " ".join(f"{detail.rstrip('.')}." for _, detail in sorted(mismatched.items())),
                "/attention",
            )
        )
    unmarked = tuple(
        s
        for s in (() if snapshot is None else snapshot.without_market())
        if s not in issues and s not in skipped and s not in mismatched
    )
    if unmarked:
        out.append(
            Action(
                "attention",
                f"{_plural(len(unmarked), 'holding')} with no recorded market",
                " ".join(
                    f"{symbol} has no recorded market, so it cannot be priced on its "
                    "market's calendar. It can still be exited."
                    for symbol in unmarked
                ),
                "/attention",
            )
        )
    # Runs after the latest successful one, and the latest itself when none succeeded.
    unsettled = list(sh.newer)
    if sh.latest is not None and sh.latest.status is not RunStatus.SUCCEEDED:
        unsettled.insert(0, sh.latest)
    for r in unsettled:
        if r.status is RunStatus.RUNNING:
            out.append(
                Action(
                    "run",
                    f"Run #{r.id} is still running",
                    "Nothing from it can be approved until it finishes and succeeds. If it "
                    "is not running any more, close it with the pipeline's abandon command.",
                    "/activity?type=run",
                )
            )
        else:
            failure = store.get_run_failure(r.id)
            where = f" at step {failure.step}" if failure else ""
            out.append(
                Action(
                    "run",
                    f"Run #{r.id} failed{where}",
                    (failure.error if failure else "No failure was recorded.")
                    + " Nothing from it can be approved; "
                    + (
                        "the latest successful run is shown."
                        if sh.latest is not None and sh.latest.status is RunStatus.SUCCEEDED
                        else "no run has succeeded yet."
                    ),
                    "/activity?type=run",
                )
            )
    if sh.as_of is not None and (today - sh.as_of).days > OLD_DATA_DAYS:
        out.append(
            Action(
                "data",
                f"The latest data is {(today - sh.as_of).days} days old",
                "Run the weekly pipeline to bring prices, scores and proposals up to date.",
                "/activity?type=run",
            )
        )
    if sh.latest is not None:
        out.extend(_budget_stop(store, sh.latest.id))
        out.extend(_thin_markets(store, sh.latest.id))
        out.extend(_proposer_warnings(store, sh.latest.id))
    if sh.stub and sh.latest is not None:
        out.append(
            Action(
                "stub",
                f"Run #{sh.latest.id} used the stub analyst",
                "Its verdicts were read from a file, not produced by a model: they are not "
                "analysis.",
                "/proposals",
            )
        )
    if snapshot is None and sh.latest is not None:
        out.append(
            Action(
                "account",
                "No account snapshot",
                "No account state is recorded, so nothing can be approved.",
                "/activity?type=run",
            )
        )
    return tuple(out)


def _proposer_warnings(store: Store, run_id: int) -> list[Action]:
    """One item per warning the proposer logged for the run (``warnings`` in its stored
    result: absent on older runs, so nothing is shown; anything but text is skipped)."""
    pr = queries.proposer_run(store, run_id)
    found = pr.result.get("warnings") if pr is not None and isinstance(pr.result, dict) else None
    if not isinstance(found, list):
        return []
    return [
        Action("warning", f"Proposer warning in run #{run_id}", w, "/activity?type=run")
        for w in found
        if isinstance(w, str) and w
    ]


def _thin_markets(store: Store, run_id: int) -> list[Action]:
    """Each market the run's screen found too thin to rank: no new candidates from it."""
    screen = queries.screen_run(store, run_id)
    result = screen.result if screen is not None and isinstance(screen.result, dict) else {}
    return [
        Action(
            "thin",
            f"No new {market_word(m)} candidates in run #{run_id}",
            thin_text(m, eligible, minimum),
            f"/research?run={run_id}&status=not+selected",
        )
        for m, eligible, minimum in thin_markets(result)
    ]


STOPPED_BY = {"max_tokens_per_run": "token budget", "max_symbols_per_run": "symbol limit"}


def _budget_stop(store: Store, run_id: int) -> list[Action]:
    """The analyst's budget stopped the run before every subject was reached: how many
    shares of each market were not analysed (decision 14 of the per-market design)."""
    analyst = queries.analyst_run(store, run_id)
    if analyst is None or analyst.stopped_by is None:
        return []
    skipped = queries.budget_skips(store, run_id)
    total = sum(skipped.values())
    if not total:
        return []
    parts = [f"{skipped[m]} {market_word(m)}" for m in MARKETS if skipped.get(m)]
    parts += [f"{n} {market_word(m)}" for m, n in skipped.items() if m not in MARKETS and m]
    if skipped.get(None):
        parts.append(f"{skipped[None]} unknown-market")
    which = STOPPED_BY.get(analyst.stopped_by, analyst.stopped_by)
    return [
        Action(
            "budget",
            f"The analyst's {which} stopped run #{run_id} early",
            f"{' and '.join(parts)} {'share was' if total == 1 else 'shares were'} not "
            "analysed. Research lists them as skipped.",
            f"/research?run={run_id}&status=skipped",
        )
    ]


def _count(value: int) -> str:
    return f"{value:,}"


def _no_listing(_symbol: str) -> Listing:
    return UNKNOWN  # the meter needs no countries


def meters(
    snapshot: AccountSnapshot | None,
    limits: RiskLimits,
    account: AccountProvider,
    now: datetime,
    spread: holdings.Breakdown | None = None,
) -> tuple[Meter, ...]:
    """The limits in use. Every share is of the one equity used for risk that the
    holdings card and the Allocation chart show (api/holdings.py), measured from the
    same state: the account now, or the snapshot when the account cannot be read."""
    if snapshot is None:
        return ()
    b = spread or holdings.breakdown(account, limits, _no_listing, now, snapshot)
    if b is None or b.state is None:
        return ()
    state, equity, currency = b.state, b.equity, b.base
    out = []
    held = len(state.positions)
    out.append(
        Meter(
            "open_positions",
            _count(held),
            _count(limits.max_open_positions),
            Decimal(held) / limits.max_open_positions,
            held > limits.max_open_positions,
        )
    )
    if b.from_snapshot is not None:  # a snapshot holds no orders placed since
        out.append(
            Meter(
                "new_trades_week",
                fmt.MISSING,
                _count(limits.max_new_trades_per_week),
                None,
                False,
                reason=UNREAD,
            )
        )
    else:
        week = sum(1 for o in state.placed_this_week if o.intent == "entry")
        out.append(
            Meter(
                "new_trades_week",
                _count(week),
                _count(limits.max_new_trades_per_week),
                Decimal(week) / limits.max_new_trades_per_week,
                week > limits.max_new_trades_per_week,
            )
        )
    budget = state.start_of_day_equity * limits.max_daily_loss_pct / HUNDRED
    out.append(
        Meter(
            "daily_loss_budget",
            fmt.MISSING,
            fmt.MISSING if b.from_snapshot else fmt.money(budget, currency),
            None,
            False,
            reason=UNREAD if b.from_snapshot else TODAY_UNKNOWN,
        )
    )
    cash_limit, size_limit = f"{limits.min_cash_buffer_pct}%", f"{limits.max_position_pct}%"
    if equity <= 0:
        why = holdings.not_positive(b)
        out.append(Meter("cash_buffer", fmt.MISSING, cash_limit, None, False, why, "minimum"))
        out.append(Meter("largest_position", fmt.MISSING, size_limit, None, False, why))
        return tuple(out)
    cash_pct = state.cash / equity * HUNDRED
    out.append(
        Meter(
            "cash_buffer",
            f"{cash_pct:.2f}%",
            cash_limit,
            min(Decimal(1), cash_pct / HUNDRED),
            cash_pct < limits.min_cash_buffer_pct,
            connector="minimum",
        )
    )
    big = b.largest
    left_out = big.not_sized_text if big else None
    if big is None or big.pct is None or (big.symbol is None and left_out):
        # something is held, but no holding can be valued
        why = f"Can't be measured: no holding can be valued. {left_out or ''}".rstrip()
        out.append(Meter("largest_position", fmt.MISSING, size_limit, None, False, why))
        return tuple(out)
    # As the gate's position-size check measures one: at the most it could be worth,
    # among the holdings that can be valued; those that can't are named.
    largest = big.pct
    if limits.max_position_pct > 0:
        ratio = largest / limits.max_position_pct
    else:  # a zero limit (no positions allowed): any holding fills the bar
        ratio = Decimal(1) if largest > 0 else Decimal(0)
    out.append(
        Meter(
            "largest_position",
            f"{largest:.2f}%",
            size_limit,
            ratio,
            largest > limits.max_position_pct,
            f"Of the holdings that can be valued. {left_out}" if left_out else None,
        )
    )
    return tuple(out)


def _step_for(failed_step: str | None) -> str | None:
    return {
        "universe": "Screen",
        "screen": "Screen",
        "packs": "Analyst",
        "analyst": "Analyst",
        "snapshot": "Snapshot",
        "proposer": "Proposer",
        "finish": "Finish",
        "abandoned": "Finish",
    }.get(failed_step or "")


def run_panel(store: Store, run: Run) -> RunPanel:
    failure = store.get_run_failure(run.id)
    screen = queries.screen_run(store, run.id)
    analyst = queries.analyst_run(store, run.id)
    snapshot = store.snapshot_for_run(run.id)
    proposer = queries.proposer_run(store, run.id)
    proposals = store.get_proposals(run.id)
    outcomes = queries.outcomes(store, run.id)

    summaries: dict[str, str | None] = {"Screen": None, "Analyst": None, "Snapshot": None}
    if screen is not None and isinstance(screen.result, dict):
        r = screen.result
        selected = sum(1 for s in r.get("scored", []) if s.get("selected"))
        screened_text, selected_text = f"{r.get('universe_size')} screened", f"{selected} selected"
        if (per := funnel.screen_markets(r)) is not None:
            figures = {m: v for m, v in per.items() if isinstance(v, dict)}
            universe = {m: v.get("universe") for m, v in figures.items()}
            chosen = {m: v.get("selected") for m, v in figures.items()}
            screened_text += f" ({funnel.by_market(universe)})"
            selected_text += f" ({funnel.by_market(chosen)})"
        summaries["Screen"] = (
            f"{screened_text}, {selected_text}, {r.get('excluded_count', 0)} excluded"
        )
    if analyst is not None or outcomes:
        verdicts: dict[str, int] = defaultdict(int)
        for a in outcomes:
            verdicts[a.verdict if a.outcome in ("agreed", None) else "no verdict"] += 1
        order = ("buy", "sell", "hold", "avoid", "no verdict")
        parts = [f"{verdicts[k]} {k}" for k in order if verdicts.get(k)]
        summaries["Analyst"] = f"{len(outcomes)} analysed: " + ", ".join(parts or ["none"])
    if snapshot is not None:
        held = len(snapshot.positions)
        summaries["Snapshot"] = f"{held} held, cash {fmt.money(snapshot.cash, snapshot.currency)}"
    gate = None
    if proposer is not None:
        result = proposer.result if isinstance(proposer.result, dict) else {}
        skipped = len(result.get("skipped", []))
        passed = blocked = 0
        rechecked = False
        for p in proposals:
            # The verdict that counts comes from queries.latest_verdict, as in run_summary.
            latest = queries.latest_verdict(store, p.id)
            if latest is not None and latest.decision is Decision.PASS:
                passed += 1
            else:
                blocked += 1
            rechecked = rechecked or len(store.trace(p.id).risk_verdicts) > 1
        proposed = f"{len(proposals)} proposed"
        if proposals and screen is not None and funnel.screen_markets(screen.result):
            counts: dict[str, int] = defaultdict(int)
            for p in proposals:
                counts[p.market or funnel.UNKNOWN] += 1
            proposed += f" ({funnel.by_market(counts)})"
        summaries["Proposer"] = f"{proposed}, {skipped} skipped"
        # A re-check after the run (on approval, say) changes the count: say so.
        gate = f"{passed} PASS, {blocked} BLOCK" + (" (after re-checks)" if rechecked else "")
    summaries["Risk gate"] = gate
    if run.status is RunStatus.SUCCEEDED:
        summaries["Finish"] = "succeeded"

    failed_at = _step_for(failure.step if failure else None)
    names = ("Screen", "Analyst", "Snapshot", "Proposer", "Risk gate", "Finish")
    steps, reached = [], True
    for name in names:
        summary = summaries.get(name)
        if not reached:
            steps.append(Step(name, "not reached", "not reached: an earlier step failed"))
        elif name == failed_at:
            steps.append(Step(name, "failed", failure.error if failure else "failed"))
            reached = False
        elif summary is not None:
            steps.append(Step(name, "done", summary))
        elif run.status is RunStatus.RUNNING:
            steps.append(Step(name, "not reached", "not reached yet: the run is still open"))
            reached = False
        else:
            steps.append(Step(name, "not reached", "no record of this step"))
    duration = None if run.finished_at is None else run.finished_at - run.started_at
    flags = queries.run_flags(store, run.id)
    return RunPanel(
        run=run,
        as_of=run_as_of(store, run.id),
        duration=duration,
        steps=tuple(steps),
        analyst=analyst,
        stub=bool(flags and flags.stub),
        failure=failure,
        funnel=None
        if screen is None
        else funnel.market_funnel(store, run.id, screen.result, proposals, outcomes),
    )


def _left_out(row: PositionRow, base: str) -> str:
    """Why a holding cannot go into the total profit or loss."""
    if row.kind == "unpriced":
        return f"{row.symbol} has no price"
    if row.kind == "stale":
        return f"{row.symbol} is valued at a stale price"
    if row.kind == "foreign":
        return (
            f"{row.symbol} is held in {row.currency}, which cannot be added to {base} "
            "without exchange rates"
        )
    return f"{row.symbol} is not counted in the equity used for risk"


def home(
    store: Store,
    *,
    limits: RiskLimits,
    account: AccountProvider,
    provider: DataProvider | None,
    now: datetime,
    today: date,
    sort: str = "symbol",
    direction: str = "asc",
    spread: holdings.Breakdown | None = None,
) -> Home:
    """``spread``: the page's one measure of the account (holdings.breakdown); measured
    here when not given. The equity, cash and invested tiles and the meters take it."""
    sh = shell(store)
    snapshot = store.latest_snapshot()
    if spread is None and snapshot is not None:
        spread = holdings.breakdown(account, limits, _no_listing, now, snapshot)
    if sh.latest is None and snapshot is None:
        return Home(True, None, (), (), (), [], "symbol", "asc", None, 0)
    note = equity_note(snapshot)
    if spread is not None and snapshot is not None:  # the same measure as the cards
        note = holdings.equity_note(spread, snapshot.run_id)
    rows = with_trends(position_rows(store, snapshot, provider), provider, today)
    rows, sort, direction = sort_rows(rows, SORT_KEYS, sort, direction)
    tiles: list[Tile] = []
    if snapshot is not None:
        live = spread is not None and spread.from_snapshot is None
        if spread is not None:  # as the gate measures it: the holdings card's figures
            equity, cash = spread.equity, spread.cash.counted
            when = spread.from_snapshot or spread.measured_at
        else:
            equity, cash, when = snapshot.equity, snapshot.cash, snapshot.taken_at
        measured = "Measured now, as the risk gate would" if live else None
        invested = equity - cash
        basis = cost_basis(store)
        counted = [r for r in rows if r.kind == "counted"]
        unrealised = [r.pnl for r in counted]
        left_out = [_left_out(r, snapshot.currency) for r in rows if r.kind != "counted"]
        total = total_reason = None
        if left_out:
            total_reason = (
                f"Not added up: {'; '.join(left_out)}. "
                f"A total without {'it' if len(left_out) == 1 else 'them'} would be wrong "
                "by an unknown amount."
            )
        elif not basis.has_fills:
            total_reason = NO_FILLS
        elif any(p is None for p in unrealised):
            total_reason = "Not every counted holding has a cost from its fills."
        else:
            # Unrealised per holding and realised per closed trade, each in its own
            # currency: a closed $50 gain is never £50.
            amounts = [(r.currency, r.pnl) for r in counted]
            amounts += [(t.currency, t.pnl) for t in basis.closed]
            figures = {c: sum(v, Decimal(0)) for c, v in by_currency(amounts).items()}
            if set(figures) - {snapshot.currency}:
                total_reason = mixed_reason(figures, snapshot.currency, signed=True)
            else:
                total = figures.get(snapshot.currency, Decimal(0))
        history = home_tiles_points(store)

        def account_tile(term: str, value: Decimal, note: str | None = None) -> Tile:
            line = charts.sparkline(ending_at(history.get(term, []), when, value))
            return Tile(term, value, note=note, spark=line, as_of=when, live=live)

        taken = snapshot.taken_at
        tiles = [
            account_tile("equity_used_for_risk", equity, measured),
            account_tile("cash", cash),
            account_tile("invested", invested),
            Tile("pnl_today", None, "signed_money", TODAY_UNKNOWN, as_of=taken),
            Tile("pnl_total", total, "signed_money", total_reason, as_of=taken),
        ]
    waiting, expired = awaiting(store)
    return Home(
        first_run=False,
        note=note,
        tiles=tuple(tiles),
        actions=actions(store, sh, snapshot, waiting, today),
        meters=meters(snapshot, limits, account, now, spread),
        positions=rows,
        sort=sort,
        direction=direction,
        panel=None if sh.latest is None else run_panel(store, sh.latest),
        expired=expired,
        valued_from=None if spread is None else spread.from_snapshot,
    )
