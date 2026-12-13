"""Read-only views for Recommendations, Research, the Symbol page, Portfolio,
Performance and Activity. Nothing here writes; every figure comes from the store, the
risk limits or the data provider, and a figure that cannot be known says why.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from finaethrex.api import charts, heatmap, holdings, movers, queries, screen_text, workspace
from finaethrex.api.equity import EquityNote, equity_note
from finaethrex.api.listing import LISTINGS, UNKNOWN, Listing
from finaethrex.api.reasons import plain
from finaethrex.data import DataError, DataProvider
from finaethrex.risk import Decision, RiskLimits
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.store import ApprovalDecision, Run, RunStatus, Store, StoreError

logger = logging.getLogger(__name__)
NO_DATA = "No price data: the dashboard was started without --data-dir."
MIN_CLOSED_TRADES = 20


# shared -----------------------------------------------------------------------------------


def _bars(provider: DataProvider | None, symbol: str, as_of: date | None):
    """(bars, None) or (None, the reason there are none)."""
    if provider is None:
        return None, NO_DATA
    if as_of is None:
        return None, "No run has recorded an as-of date to cut the prices at."
    try:
        return provider.bars([symbol], as_of)[symbol], None
    except DataError:
        return None, f"The data source does not list {symbol}."
    except Exception as exc:  # a broken data source costs the chart, never the page
        logger.error("data source failed for a chart: %s", type(exc).__name__)
        return None, f"The data source could not supply prices for {symbol}."


def _currency(provider: DataProvider | None, symbol: str, position, proposals) -> str:
    """The currency the chart's prices are in: the data source's own, else the position's
    or a proposal's, else the base currency."""
    if provider is not None:
        try:
            return provider.currency(symbol)
        except Exception:  # an unknown symbol or a source without currencies
            pass
    if position is not None:
        return position.currency
    if proposals:
        return proposals[0][0].proposal.order.currency
    return "GBP"


def _screen_entry(store: Store, run_id: int | None, symbol: str) -> dict | None:
    if run_id is None:
        return None
    screen = queries.screen_run(store, run_id)
    if screen is None or not isinstance(screen.result, dict):
        return None
    return queries._find(screen.result.get("scored"), symbol)


def _min_per_market(store: Store, run_id: int | None) -> Any:
    screen = None if run_id is None else queries.screen_run(store, run_id)
    result = screen.result if screen is not None and isinstance(screen.result, dict) else {}
    return result.get("min_per_market")


@dataclass(frozen=True)
class GateReason:
    code: str
    detail: str
    plain: str


def gate_reasons(view: queries.ProposalView) -> tuple[GateReason, ...]:
    if view.latest is None:
        return ()
    return tuple(
        GateReason(r.code.value, r.detail, plain("risk", r.code)) for r in view.latest.reasons
    )


# Recommendations ------------------------------------------------------------------------------

TABS = (
    ("awaiting", "Awaiting decision"),
    ("approved", "Approved"),
    ("rejected", "Rejected"),
    ("blocked", "Blocked"),
    ("expired", "Expired"),
)
# On a demo that shows the paper trial nothing waits for a decision (owner, 13 Dec 2026).
DEMO_TABS = (("awaiting", "Not decided"), *TABS[1:])


def tab_of(view: queries.ProposalView) -> str:
    if view.approval is not None:
        return "approved" if view.approval.decision is ApprovalDecision.APPROVE else "rejected"
    if view.expired:
        return "expired"
    if view.can_approve or view.can_recheck:
        return "awaiting"
    return "blocked"


@dataclass(frozen=True)
class RecCard:
    view: queries.ProposalView
    name: str | None
    rank: int | None
    as_of: date | None
    chart: charts.Frame | None
    chart_reason: str | None
    scores: charts.Bars | None
    reasons: tuple[GateReason, ...]
    tab: str


def rec_card(store: Store, provider: DataProvider | None, view: queries.ProposalView) -> RecCard:
    p, o = view.proposal, view.proposal.order
    as_of = (
        workspace.run_as_of(store, p.run_id)
        if p.run_id is not None
        else workspace.shell(store).as_of
    )
    bars, reason = _bars(provider, o.symbol, as_of)
    chart = None
    if bars is not None:
        levels = (
            []
            if o.intent == "exit"
            else [("Limit", o.entry_price), ("Stop", o.stop), ("Target", o.target)]
        )
        chart = charts.price_chart(o.symbol, bars, as_of, o.currency, levels, charts.CARD_W)
    scored = _screen_entry(store, p.run_id, o.symbol)
    return RecCard(
        view=view,
        name=workspace.symbol_name(provider, o.symbol),
        rank=None if scored is None else scored.get("rank"),
        as_of=as_of,
        chart=chart,
        chart_reason=reason,
        scores=None
        if scored is None
        else charts.score_bars(o.symbol, scored, min_per_market=_min_per_market(store, p.run_id)),
        reasons=gate_reasons(view),
        tab=tab_of(view),
    )


@dataclass(frozen=True)
class Recommendations:
    tab: str
    counts: dict[str, int]
    cards: list[RecCard]
    run: Run | None


def recommendations(
    store: Store,
    provider: DataProvider | None,
    tab: str,
    run: Run | None = None,
    limits: RiskLimits | None = None,
) -> Recommendations:
    if tab not in dict(TABS):
        tab = "awaiting"
    sql = "SELECT id FROM proposals" + (" WHERE run_id = ?" if run else "") + " ORDER BY id DESC"
    ids = [r[0] for r in store.conn.execute(sql, (run.id,) if run else ()).fetchall()]
    views = [queries.proposal_view(store, pid, limits) for pid in ids]
    counts = {key: 0 for key, _ in TABS}
    chosen = []
    for v in views:
        t = tab_of(v)
        counts[t] += 1
        if t == tab:
            chosen.append(v)
    return Recommendations(tab, counts, [rec_card(store, provider, v) for v in chosen], run)


# Research -----------------------------------------------------------------------------------

STATUSES = ("proposed", "blocked", "skipped", "not selected", "excluded")
RESEARCH_ONLY = "research only"  # a mark across the statuses: shown, not tradable here


@dataclass(frozen=True)
class ResearchRow:
    rank: int | None
    symbol: str
    name: str | None
    combined: float | None
    components: dict[str, float]
    verdict: str | None
    confidence: Decimal | None
    status: str
    reason: str
    detail: str | None = None
    proposal_id: int | None = None
    held: bool = False  # a held position reviewed by the analyst, outside the screen
    debt_assumed_zero: bool = False  # quality counted a missing debt row as no debt
    listing: Listing = UNKNOWN  # where the data source says it is listed
    currency: str | None = None  # its price currency in the data source; None: unknown
    trend: charts.Trend | None = None  # its closes up to the run's as_of, when enough
    market: str | None = None  # as the screen or candidate stored it, else its listing's
    market_rank: int | None = None  # 1 is best within its market; None for old results
    rank_note: str | None = None  # e.g. selected to meet its market's minimum
    stored_currency: str | None = None  # the currency the screen or candidate recorded
    exclusion: str | None = None  # the screen's exclusion code, if it was excluded
    research_only: str | None = None  # why it can be shown but not traded here


def _row_status(store: Store, run_id: int, symbol: str, scored: dict | None, result: dict):
    """(status, plain reason, recorded detail, verdict, confidence, proposal id)."""
    if scored is not None and not scored.get("selected"):
        held = store.find_candidate(run_id, symbol)
        if held is None or held.origin != "held":
            return (
                "not selected",
                screen_text.not_selected(scored, result),
                None,
                None,
                None,
                None,
            )
    candidate = store.find_candidate(run_id, symbol)
    if candidate is None:
        return ("skipped", "Not a candidate in this run.", None, None, None, None)
    outcome = next(
        (a for a in queries.outcomes(store, run_id) if a.candidate_id == candidate.id), None
    )
    if outcome is None:
        return ("skipped", "No analyst outcome was recorded.", None, None, None, None)
    if outcome.kind == "outcome" and outcome.outcome != "agreed":
        return (
            "skipped",
            plain("outcome", outcome.outcome),
            outcome.failure_reason,
            None,
            None,
            None,
        )
    verdict, confidence = outcome.verdict, outcome.confidence
    proposal = next((p for p in store.get_proposals(run_id) if p.analysis_id == outcome.id), None)
    if proposal is None:
        if verdict in ("hold", "avoid"):
            return ("skipped", plain("verdict", verdict), None, verdict, confidence, None)
        pr = queries.proposer_run(store, run_id)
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
            return (
                "skipped",
                plain("skip", skipped.get("reason")),
                skipped.get("detail"),
                verdict,
                confidence,
                None,
            )
        return (
            "skipped",
            "Not proposed, and no reason was recorded.",
            None,
            verdict,
            confidence,
            None,
        )
    view = queries.proposal_view(store, proposal.id)
    if view.latest is not None and view.latest.decision is not Decision.PASS:
        reasons = gate_reasons(view)
        return (
            "blocked",
            " ".join(r.plain for r in reasons) or "Blocked by the risk gate.",
            "; ".join(f"{r.code}: {r.detail}" for r in reasons) or None,
            verdict,
            confidence,
            proposal.id,
        )
    state = {
        "approved": "Passed the risk gate and approved.",
        "rejected": "Passed the risk gate; you rejected it.",
        "expired": "Passed the risk gate; it has expired, as a newer run has succeeded.",
        "awaiting": "Passed the risk gate; waiting for your decision.",
        "blocked": "Passed the risk gate, but its run did not succeed.",
    }[tab_of(view)]
    return ("proposed", state, None, verdict, confidence, proposal.id)


RESEARCH_SORT = {
    "rank": lambda r: r.rank,
    "symbol": lambda r: r.symbol,
    "combined": lambda r: r.combined,
    "momentum": lambda r: r.components.get("momentum"),
    "trend": lambda r: r.components.get("trend"),
    "quality": lambda r: r.components.get("quality"),
    "volatility": lambda r: r.components.get("volatility"),
    "confidence": lambda r: r.confidence,
    "status": lambda r: STATUSES.index(r.status),
}


@dataclass(frozen=True)
class Research:
    run: Run | None
    runs: list[Run]
    as_of: date | None
    rows: list[ResearchRow]
    total: int
    q: str
    status: str
    sort: str
    direction: str
    counts: dict[str, int] = field(default_factory=dict)
    country: str = ""  # a key of countries, or "" for all
    currency: str = ""  # a key of currencies, or "" for all
    view: str = "table"  # "table", or "grouped": one table per country
    countries: dict[str, tuple[Listing, int]] = field(default_factory=dict)
    currencies: dict[str, int] = field(default_factory=dict)  # "GBP": 97, ..., "unknown"
    groups: list[tuple[Listing, list[ResearchRow]]] = field(default_factory=list)
    heat: str = "day"  # the heatmap's period: "day" or "week"
    heatmap: heatmap.Heatmap | None = None


RESEARCH_VIEWS = ("table", "grouped")
UNKNOWN_KEY = "unknown"


def country_key(listing: Listing) -> str:
    """The filter's value for a country: "uk", "us" or "unknown"."""
    return listing.short.lower() if listing.known else UNKNOWN_KEY


class _Guarded:
    """The data source for one Research page. Only symbols it lists (their listing is
    known: one cached universe read) are asked about, and after its first failure it is
    not asked again on this page, so an unreadable directory is not re-read per row."""

    def __init__(self, provider: DataProvider | None) -> None:
        self.provider = provider
        self.failed = False

    def ask(self, what: str, call: Callable[[DataProvider], Any]) -> Any:
        if self.provider is None:
            return None
        try:
            return call(self.provider)
        except Exception as exc:  # a display aid: never stop the page
            logger.error("data source failed for %s: %s", what, type(exc).__name__)
            self.provider = None
            self.failed = True
            return None


def _place(
    rows: list[ResearchRow],
    source: _Guarded,
    listing: Callable[[str], Listing] | None,
) -> list[ResearchRow]:
    """Each row with where it is listed and, for a listed symbol, its currency."""
    out = []
    for r in rows:
        where = listing(r.symbol) if listing is not None else UNKNOWN
        currency = (
            source.ask("a currency", lambda p, s=r.symbol: p.currency(s)) if where.known else None
        )
        out.append(replace(r, listing=where, currency=currency))
    return out


def _mark(rows: list[ResearchRow], entry: tuple[str, ...]) -> list[ResearchRow]:
    """Each row's market (the stored one, else its listing's) and, when it can be shown
    but not traded here, why (:func:`screen_text.research_only`)."""
    out = []
    for r in rows:
        market = r.market or r.listing.market
        currency = r.stored_currency or r.currency
        why = screen_text.research_only(
            market, currency, r.exclusion, entry, held=r.held, proposed=r.status == "proposed"
        )
        out.append(replace(r, market=market, research_only=why))
    return out


def _prices(rows: list[ResearchRow], source: _Guarded, as_of: date | None) -> dict:
    """Each listed row's daily closes up to the run's as_of, in one bars lookup for all of
    them, answered from the provider's cached as_of cut."""
    wanted = [r.symbol for r in rows if r.listing.known]
    if not wanted or as_of is None:
        return {}
    return source.ask("bars", lambda p: p.bars(wanted, as_of)) or {}


def _heatmap(
    rows: list[ResearchRow],
    found: dict,
    source: _Guarded,
    as_of: date | None,
    heat: str,
    calendars: Mapping[str, TradingCalendar] | None,
) -> heatmap.Heatmap:
    """The rows shown, as a heatmap: market values from each listed row's fundamentals."""
    if source.provider is None and not source.failed:
        return heatmap.Heatmap(heat, (), (), NO_DATA)
    entries = []
    for r in rows:
        cap = None
        if r.listing.known and as_of is not None:
            snaps = source.ask("fundamentals", lambda p, s=r.symbol: p.fundamentals(s, as_of))
            cap = heatmap.latest_cap(snaps)
        entries.append(
            heatmap.Entry(r.symbol, r.name, r.listing, r.currency, found.get(r.symbol, ()), cap)
        )
    if source.failed:  # what is missing is not known, so nothing is drawn
        return heatmap.Heatmap(heat, (), (), "The data source could not be read for the heatmap.")
    return heatmap.build(entries, as_of, heat, calendars)


def research(
    store: Store,
    provider: DataProvider | None,
    run: Run | None,
    *,
    q: str = "",
    status: str = "",
    sort: str = "rank",
    direction: str = "asc",
    listing: Callable[[str], Listing] | None = None,
    country: str = "",
    currency: str = "",
    view: str = "table",
    heat: str = "day",
    calendars: Mapping[str, TradingCalendar] | None = None,
) -> Research:
    """A run's universe, filtered and sorted. ``country`` and ``currency`` are checked
    against the values present (unknown ones mean all); ``listing`` is the dashboard's
    :class:`~finaethrex.api.listing.Listings`, so a market is never read from a symbol."""
    runs = queries.all_runs(store)
    view = view if view in RESEARCH_VIEWS else "table"
    heat = heat if heat in heatmap.PERIODS else "day"
    if run is None:
        return Research(None, runs, None, [], 0, q, status, "rank", "asc", view=view, heat=heat)
    screen = queries.screen_run(store, run.id)
    result = screen.result if screen is not None and isinstance(screen.result, dict) else {}
    rows: list[ResearchRow] = []
    for s in result.get("scored", []):
        st, reason, detail, verdict, confidence, pid = _row_status(
            store, run.id, s["symbol"], s, result
        )
        candidate = store.find_candidate(run.id, s["symbol"])
        rows.append(
            ResearchRow(
                s.get("rank"),
                s["symbol"],
                workspace.symbol_name(provider, s["symbol"]),
                s.get("combined"),
                dict(s.get("components") or {}),
                verdict,
                confidence,
                st,
                reason,
                detail,
                pid,
                held=candidate is not None and candidate.origin == "held",
                debt_assumed_zero=(s.get("raw") or {}).get("debt_assumed_zero") is True,
                market=s.get("market"),
                market_rank=s.get("market_rank"),
                rank_note=screen_text.rank_note(s, result),
                stored_currency=s.get("currency"),
            )
        )
    for e in result.get("excluded", []):
        candidate = store.find_candidate(run.id, e["symbol"])
        if candidate is not None and candidate.origin == "held":
            # Held, so the analyst reviewed it although the screen excluded it: show the
            # review, and keep the exclusion beside it.
            st, reason, detail, verdict, confidence, pid = _row_status(
                store, run.id, e["symbol"], None, result
            )
            excluded = f"Excluded from the screen: {plain('exclusion', e.get('code'))}"
            if e.get("detail"):
                excluded += f" Recorded: {e['detail']}"
            rows.append(
                ResearchRow(
                    None,
                    e["symbol"],
                    workspace.symbol_name(provider, e["symbol"]),
                    None,
                    {},
                    verdict,
                    confidence,
                    st,
                    reason,
                    "; ".join(x for x in (detail, excluded) if x),
                    pid,
                    held=True,
                    market=e.get("market"),
                    stored_currency=e.get("currency"),
                    exclusion=e.get("code"),
                )
            )
            continue
        rows.append(
            ResearchRow(
                None,
                e["symbol"],
                workspace.symbol_name(provider, e["symbol"]),
                None,
                {},
                None,
                None,
                "excluded",
                plain("exclusion", e.get("code")),
                e.get("detail"),
                market=e.get("market"),
                stored_currency=e.get("currency"),
                exclusion=e.get("code"),
            )
        )
    listed = {r.symbol for r in rows}
    for c in store.get_candidates(run.id):
        if c.origin == "held" and c.symbol not in listed:
            st, reason, detail, verdict, confidence, pid = _row_status(
                store, run.id, c.symbol, None, result
            )
            rows.append(
                ResearchRow(
                    None,
                    c.symbol,
                    workspace.symbol_name(provider, c.symbol),
                    None,
                    {},
                    verdict,
                    confidence,
                    st,
                    reason,
                    detail,
                    pid,
                    held=True,
                    market=c.market,
                    stored_currency=c.currency,
                )
            )
            listed.add(c.symbol)
    source = _Guarded(provider)
    rows = _place(rows, source, listing)
    pr = queries.proposer_run(store, run.id)
    rows = _mark(rows, screen_text.entry_markets(pr.config if pr is not None else None))
    total = len(rows)
    counts = {s: sum(1 for r in rows if r.status == s) for s in STATUSES}
    counts[RESEARCH_ONLY] = sum(1 for r in rows if r.research_only)
    # Every country we have display text for, and unknown; each currency present, and
    # unknown. Counts, like the statuses', are of the whole universe.
    countries = {
        country_key(c): (c, sum(1 for r in rows if r.listing == c))
        for c in (*LISTINGS.values(), UNKNOWN)
    }
    found = sorted({r.currency for r in rows if r.currency is not None})
    currencies = {c: sum(1 for r in rows if r.currency == c) for c in found}
    currencies[UNKNOWN_KEY] = sum(1 for r in rows if r.currency is None)
    needle = q.strip().lower()
    if needle:
        rows = [r for r in rows if needle in r.symbol.lower() or needle in (r.name or "").lower()]
    if status in STATUSES:
        rows = [r for r in rows if r.status == status]
    elif status == RESEARCH_ONLY:
        rows = [r for r in rows if r.research_only]
    else:
        status = ""
    if country in countries:
        rows = [r for r in rows if country_key(r.listing) == country]
    else:
        country = ""
    if currency in currencies:
        rows = [r for r in rows if (r.currency or UNKNOWN_KEY) == currency]
    else:
        currency = ""
    rows, sort, direction = workspace.sort_rows(rows, RESEARCH_SORT, sort, direction)
    as_of = workspace.run_as_of(store, run.id)
    found = _prices(rows, source, as_of)
    rows = [replace(r, trend=charts.close_trend(found.get(r.symbol, ()), as_of)) for r in rows]
    heat_map = _heatmap(rows, found, source, as_of, heat, calendars)
    groups = []
    if view == "grouped":
        for _key, (c, _n) in countries.items():
            mine = [r for r in rows if r.listing == c]
            if mine:
                groups.append((c, mine))
    return Research(
        run,
        runs,
        as_of,
        rows,
        total,
        q,
        status,
        sort,
        direction,
        counts,
        country,
        currency,
        view,
        countries,
        currencies,
        groups,
        heat,
        heat_map,
    )


# Home's top movers -------------------------------------------------------------------------


COULD_NOT_READ_MOVERS = "The data source could not be read for the movers."


def run_universe(store: Store, run_id: int) -> list[str]:
    """A run's universe as its screen recorded it, scored then excluded, then any held
    candidate the screen did not list. An entry without a symbol is skipped."""
    screen = queries.screen_run(store, run_id)
    result = screen.result if screen is not None and isinstance(screen.result, dict) else {}
    entries = [*(result.get("scored") or []), *(result.get("excluded") or [])]
    out = [e.get("symbol") for e in entries if isinstance(e, dict)]
    out += [c.symbol for c in store.get_candidates(run_id) if c.origin == "held"]
    return list(dict.fromkeys(s for s in out if isinstance(s, str) and s))


def home_movers(
    store: Store,
    provider: DataProvider | None,
    listing: Callable[[str], Listing] | None,
    today: date,
    period: str = "day",
    calendars: Mapping[str, TradingCalendar] | None = None,
) -> movers.Movers:
    """The top movers among the latest successful run's universe and the symbols held,
    from the data source's closes up to ``today``. Any unexpected error costs the
    panel, with a reason, never the page."""
    period = period if period in heatmap.PERIODS else "day"
    try:
        return _home_movers(store, provider, listing, today, period, calendars)
    except Exception as exc:  # a display aid: never stop Home
        logger.error("top movers failed: %s", type(exc).__name__)
        return movers.Movers(period, problem="The top movers could not be worked out.")


def _home_movers(
    store: Store,
    provider: DataProvider | None,
    listing: Callable[[str], Listing] | None,
    today: date,
    period: str,
    calendars: Mapping[str, TradingCalendar] | None,
) -> movers.Movers:
    if provider is None:
        return movers.Movers(period, problem=NO_DATA)
    run_id = store.latest_succeeded_run_id()
    symbols = run_universe(store, run_id) if run_id is not None else []
    snapshot = store.latest_snapshot()
    symbols += [p.symbol for p in snapshot.positions] if snapshot is not None else []
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        return movers.Movers(period, problem="No successful run and no holding to measure.")
    source = _Guarded(provider)
    places = {s: listing(s) if listing is not None else UNKNOWN for s in symbols}
    listed = [s for s in symbols if places[s].known]
    if getattr(listing, "failed", False):  # every symbol unknown: the read failed
        return movers.Movers(period, problem=COULD_NOT_READ_MOVERS)
    if not listed:
        return movers.Movers(period, problem="The data source lists none of the symbols.")
    found = source.ask("bars", lambda p: p.bars(listed, today))
    entries = [
        heatmap.Entry(
            s,
            source.ask("a name", lambda p, s=s: p.name(s)),
            places[s],
            source.ask("a currency", lambda p, s=s: p.currency(s)),
            (found or {}).get(s, ()),
            None,
        )
        for s in listed
    ]
    if source.failed:
        return movers.Movers(period, problem=COULD_NOT_READ_MOVERS)
    return replace(movers.build(entries, today, period, calendars), asked=len(symbols))


# the Symbol page -------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoreRow:
    run_id: int
    as_of: date | None
    rank: int | None
    combined: float | None
    components: dict[str, float]
    note: str


@dataclass(frozen=True)
class VerdictRow:
    run_id: int
    as_of: date | None
    when: datetime
    mode: str | None
    verdict: str | None
    confidence: Decimal | None
    thesis: str | None
    outcome: str | None
    agreed: bool | None
    explanation: str


@dataclass(frozen=True)
class SymbolView:
    symbol: str
    name: str | None
    as_of: date | None
    chart: charts.Frame | None
    chart_reason: str | None
    scores: list[ScoreRow]
    verdicts: list[VerdictRow]
    proposals: list[tuple[queries.ProposalView, str]]
    position: workspace.PositionRow | None
    note: EquityNote | None


def symbol_view(store: Store, provider: DataProvider | None, symbol: str) -> SymbolView | None:
    """None when neither the store nor the data source knows ``symbol``."""
    sh = workspace.shell(store)
    scores = []
    for r in sorted(queries.all_runs(store), key=lambda r: r.id):
        screen = queries.screen_run(store, r.id)
        if screen is None or not isinstance(screen.result, dict):
            continue
        scored = queries._find(screen.result.get("scored"), symbol)
        excluded = queries._find(screen.result.get("excluded"), symbol)
        if scored is not None:
            note = screen_text.history_note(scored)
            scores.append(
                ScoreRow(
                    r.id,
                    screen.as_of,
                    scored.get("rank"),
                    scored.get("combined"),
                    dict(scored.get("components") or {}),
                    note,
                )
            )
        elif excluded is not None:
            scores.append(
                ScoreRow(
                    r.id,
                    screen.as_of,
                    None,
                    None,
                    {},
                    f"excluded: {plain('exclusion', excluded.get('code'))}",
                )
            )
    verdicts = []
    rows = store.conn.execute(
        "SELECT id FROM analyses WHERE symbol = ? AND (kind = 'outcome' OR kind IS NULL)"
        " ORDER BY id",
        (symbol,),
    ).fetchall()
    for (aid,) in rows:
        a = store.get_analysis(aid)
        agreed = None if a.kind is None else a.outcome == "agreed"
        explanation = (
            plain("verdict", a.verdict) if agreed or a.kind is None else plain("outcome", a.outcome)
        )
        verdicts.append(
            VerdictRow(
                a.run_id,
                workspace.run_as_of(store, a.run_id),
                a.created_at,
                a.mode,
                a.verdict,
                a.confidence,
                a.thesis,
                a.outcome,
                agreed,
                explanation,
            )
        )
    pids = [
        r[0]
        for r in store.conn.execute(
            "SELECT id FROM proposals WHERE symbol = ? ORDER BY id", (symbol,)
        ).fetchall()
    ]
    proposals = []
    for pid in pids:
        v = queries.proposal_view(store, pid)
        proposals.append((v, tab_of(v)))
    snapshot = store.latest_snapshot()
    position = next(
        (r for r in workspace.position_rows(store, snapshot, provider) if r.symbol == symbol),
        None,
    )
    name = workspace.symbol_name(provider, symbol)
    if not (scores or verdicts or proposals or position or name):
        return None
    bars, reason = _bars(provider, symbol, sh.as_of)
    currency = _currency(provider, symbol, position, proposals)
    chart = None if bars is None else charts.price_chart(symbol, bars, sh.as_of, currency)
    note = equity_note(snapshot) if position is not None else None
    return SymbolView(
        symbol, name, sh.as_of, chart, reason, scores, verdicts, proposals, position, note
    )


# Portfolio ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Portfolio:
    note: EquityNote | None
    rows: list[workspace.PositionRow]
    sort: str
    direction: str
    allocation: charts.Bars | None
    loss_at_stops: Decimal | None
    loss_reason: str | None
    loss_pct: Decimal | None
    curve: charts.Frame
    valued_from: datetime | None = None  # the snapshot's time, when valued from it
    allocation_reason: str | None = None  # why there is no allocation chart


def snapshots(store: Store) -> list:
    rows = store.conn.execute("SELECT id FROM account_snapshots ORDER BY taken_at, id").fetchall()
    out = []
    for (sid,) in rows:
        row = store.conn.execute(
            "SELECT taken_at, equity, currency FROM account_snapshots WHERE id = ?", (sid,)
        ).fetchone()
        out.append((datetime.fromisoformat(row[0]), Decimal(row[1]), row[2]))
    return out


def equity_points(store: Store) -> tuple[list[charts.Point], str]:
    snaps = snapshots(store)
    currency = snaps[-1][2] if snaps else "GBP"
    return [charts.Point(t, e) for t, e, c in snaps if c == currency], currency


def portfolio(
    store: Store,
    provider: DataProvider | None,
    sort: str = "symbol",
    direction: str = "asc",
    today: date | None = None,
    spread: holdings.Breakdown | None = None,
    limits: RiskLimits | None = None,
    now: datetime | None = None,
) -> Portfolio:
    """``spread``: the holdings card's breakdown (api/holdings.py). The Allocation chart
    is drawn from it, so both value every holding alike, at the gate's own figures.
    Without one, given the ``limits`` and ``now``, the latest snapshot is measured the
    same way (holdings.measure)."""
    snapshot = store.latest_snapshot()
    if spread is None and snapshot is not None and limits is not None and now is not None:
        state = holdings.snapshot_state(snapshot)
        spread = holdings.measure(state, limits, lambda _s: UNKNOWN, now, snapshot.taken_at)
    rows = workspace.position_rows(store, snapshot, provider)
    if today is not None:
        rows = workspace.with_trends(rows, provider, today)
    rows, sort, direction = workspace.sort_rows(rows, workspace.SORT_KEYS, sort, direction)
    note = equity_note(snapshot)
    alloc = None if spread is None else holdings.allocation(spread)
    alloc_reason = None
    if spread is not None:
        note = holdings.equity_note(spread, snapshot.run_id if snapshot else None)
        if alloc is None:
            alloc_reason = holdings.not_positive(spread)
    loss = reason = pct = None
    if snapshot is not None:
        base = snapshot.currency
        counted_rows = [r for r in rows if r.kind == "counted"]
        if not counted_rows:
            loss, reason = Decimal(0), None
        elif any(r.stop is None for r in counted_rows):
            reason = next(r.levels_reason for r in counted_rows if r.stop is None)
        else:
            figures = {
                c: sum(v, Decimal(0))
                for c, v in workspace.by_currency(
                    (r.currency, r.loss_if_stopped) for r in counted_rows
                ).items()
            }
            if set(figures) - {base}:
                reason = workspace.mixed_reason(figures, base)
            else:
                loss = figures[base]
                whole = snapshot.equity if spread is None else spread.equity  # the cards'
                pct = loss / whole * 100 if whole > 0 else None
    points, currency = equity_points(store)
    return Portfolio(
        note,
        rows,
        sort,
        direction,
        alloc,
        loss,
        reason,
        pct,
        charts.equity_curve(points, currency),
        None if spread is None else spread.from_snapshot,
        alloc_reason,
    )


# Performance ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stat:
    label: str
    value: str | None
    reason: str | None = None


@dataclass(frozen=True)
class BuyRow:
    symbol: str
    name: str | None
    run_id: int
    as_of: date | None
    confidence: Decimal | None
    close_then: Decimal | None
    close_now: Decimal | None
    now_date: date | None
    reason: str | None
    currency: str = "GBP"

    @property
    def change(self) -> Decimal | None:
        if self.close_then is None or self.close_now is None or not self.close_then:
            return None
        return (self.close_now / self.close_then - 1) * 100


@dataclass(frozen=True)
class Performance:
    curve: charts.Frame
    closed: int
    stats: tuple[Stat, ...]
    buys: list[BuyRow]
    latest_as_of: date | None


def _last_close(provider, symbol, as_of):
    bars, reason = _bars(provider, symbol, as_of)
    if bars is None:
        return None, None, reason
    if not bars:
        return None, None, f"No price for {symbol} on or before {as_of}."
    return bars[-1].close, bars[-1].date, None


def performance(store: Store, provider: DataProvider | None) -> Performance:
    from finaethrex.api import format as fmt

    points, currency = equity_points(store)
    basis = workspace.cost_basis(store)
    closed = basis.closed
    n = len(closed)
    enough = n >= MIN_CLOSED_TRADES
    short = (
        f"{n} closed trade{'' if n == 1 else 's'}: not enough data yet (needs {MIN_CLOSED_TRADES})."
    )
    if not basis.has_fills:
        short = f"{short} {workspace.NO_FILLS}"
    wins = [t for t in closed if t.pnl > 0]
    losses = [t for t in closed if t.pnl <= 0]

    def stat(label, value):
        return Stat(label, value if enough else None, None if enough else short)

    def average(label, trades, show):
        """The average in the account's currency; withheld, with each currency's own
        average, when trades in another currency are among them."""
        if not trades:
            return stat(label, fmt.MISSING)
        groups = workspace.by_currency((t.currency, t.pnl) for t in trades)
        figures = {c: sum(v, Decimal(0)) / len(v) for c, v in groups.items()}
        if set(figures) - {currency}:
            if not enough:
                return stat(label, None)
            reason = workspace.mixed_reason(
                figures, currency, "trades", signed=show is not fmt.money
            )
            return Stat(label, None, reason)
        return stat(label, show(figures[currency], currency))

    stats = (
        Stat("Closed trades", f"{n:,}"),
        stat("Win rate", fmt.pct(Decimal(len(wins)) / n * 100) if n else None),
        average("Average win", wins, fmt.money),
        average("Average loss", losses, fmt.signed_money),
    )
    # 'Now' is the newest as_of of any run, not only the latest successful one: a failed
    # run's buys may be newer than that, and must never be measured backwards.
    as_ofs = [workspace.run_as_of(store, r.id) for r in queries.all_runs(store)]
    latest = max((d for d in as_ofs if d is not None), default=None)
    buys = []
    rows = store.conn.execute(
        "SELECT id FROM analyses WHERE kind = 'outcome' AND outcome = 'agreed' AND verdict = 'buy'"
        " ORDER BY id DESC"
    ).fetchall()
    for (aid,) in rows:
        a = store.get_analysis(aid)
        then_as_of = workspace.run_as_of(store, a.run_id)
        then, _, reason = _last_close(provider, a.symbol, then_as_of)
        now, now_date, reason_now = _last_close(provider, a.symbol, latest)
        buys.append(
            BuyRow(
                a.symbol,
                workspace.symbol_name(provider, a.symbol),
                a.run_id,
                then_as_of,
                a.confidence,
                then,
                now,
                now_date,
                reason or reason_now,
                store.get_candidate(a.candidate_id).currency,
            )
        )
    return Performance(charts.equity_curve(points, currency), n, stats, buys, latest)


# Activity -------------------------------------------------------------------------------------

KINDS = ("run", "decision", "order", "fill")


@dataclass(frozen=True)
class Event:
    when: datetime
    kind: str
    title: str
    detail: str
    href: str
    link: str
    status: str = ""  # a badge kind
    symbol: str | None = None  # the share it is about, shown with where it is listed


def activity(store: Store, kind: str = "") -> tuple[list[Event], str]:
    from finaethrex.api import format as fmt

    if kind not in KINDS:
        kind = ""
    events: list[Event] = []
    if kind in ("", "run"):
        for r in queries.all_runs(store):
            flags = queries.run_flags(store, r.id)
            stub = " with the stub analyst" if flags and flags.stub else ""
            as_of = workspace.run_as_of(store, r.id)
            on = f" for {fmt.day(as_of)}" if as_of else ""
            events.append(
                Event(
                    r.started_at,
                    "run",
                    f"Run #{r.id} started{on}{stub}",
                    "",
                    f"/research?run={r.id}",
                    "Its research",
                    "info",
                )
            )
            if r.finished_at is not None:
                failure = store.get_run_failure(r.id)
                if failure:
                    events.append(
                        Event(
                            r.finished_at,
                            "run",
                            f"Run #{r.id} failed at step {failure.step}",
                            failure.error,
                            f"/research?run={r.id}",
                            "Its research",
                            "block",
                        )
                    )
                else:
                    events.append(
                        Event(
                            r.finished_at,
                            "run",
                            f"Run #{r.id} {r.status.value}",
                            "" if r.status is RunStatus.SUCCEEDED else "No failure was recorded.",
                            f"/research?run={r.id}",
                            "Its research",
                            "ok" if r.status is RunStatus.SUCCEEDED else "block",
                        )
                    )
    if kind in ("", "decision"):
        for _aid, pid in store.conn.execute("SELECT id, proposal_id FROM approvals").fetchall():
            t = store.trace(pid)
            a, o = t.approval, t.proposal.order
            word = "Approved" if a.decision is ApprovalDecision.APPROVE else "Rejected"
            events.append(
                Event(
                    a.created_at,
                    "decision",
                    f"{word} {o.side} {o.qty:,} {o.symbol}",
                    a.note or "",
                    f"/proposals/{pid}/trace",
                    "Full trace",
                    "ok" if word == "Approved" else "neutral",
                    o.symbol,
                )
            )
    if kind in ("", "order", "fill"):
        for _oid, pid in store.conn.execute("SELECT id, proposal_id FROM orders").fetchall():
            t = store.trace(pid)
            o = t.proposal.order
            if kind in ("", "order") and t.order is not None:
                events.append(
                    Event(
                        t.order.sent_at,
                        "order",
                        f"Order sent: {o.side} {o.qty:,} {o.symbol}",
                        f"{t.order.mode.value} · {t.order.broker} · {t.order.client_order_id}",
                        f"/proposals/{pid}/trace",
                        "Full trace",
                        "info",
                        o.symbol,
                    )
                )
            if kind in ("", "fill"):
                for f in t.fills:
                    events.append(
                        Event(
                            f.filled_at,
                            "fill",
                            f"Filled {f.side.value} {f.qty:,} {o.symbol} at "
                            f"{fmt.money(f.price, f.currency)}",
                            f"fee {fmt.money(f.fee, f.currency)} · {f.leg.value}",
                            f"/proposals/{pid}/trace",
                            "Full trace",
                            "neutral",
                            o.symbol,
                        )
                    )
    events.sort(key=lambda e: e.when, reverse=True)
    return events, kind


def find_run(store: Store, run_id: Any) -> Run | None:
    try:
        return store.get_run(int(run_id))
    except (StoreError, TypeError, ValueError):
        return None
