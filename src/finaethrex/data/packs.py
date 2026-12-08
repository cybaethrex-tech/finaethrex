"""Build the analyst's evidence packs from the screener's stored scores and the data.

The scores come from the store, from the candidate rows the screener wrote in this run,
so the analyst sees exactly what was logged. Prices, fundamentals and evidence come from
the data provider, cut at the date of the symbol's own market (:func:`market_day`): the
run's date for London, the market's date in ``market_dates`` for another (design
section 7, decision 10). Held positions are marked the same way, on their market's
calendar.

Subjects, in the order the analyst calls them (:func:`analysis_order`, decision 14):

* each held position first, by symbol: mode "review" (hold or sell), under the
  screener's row if it selected the symbol, otherwise a new candidate row with origin
  "held" and no scores;
* then each candidate the screener selected that is not held: mode "new" (buy or
  avoid), the markets interleaved in proportion to their share of the selection.

A held position must be reviewable: if the provider has no bars for it, this raises
and the run fails, rather than leaving a position unreviewed.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

from finaethrex.analyst.analyst import held_candidate
from finaethrex.analyst.models import EvidencePack, Mode, PriceSummary, Subject
from finaethrex.data.provider import DataError, DataProvider, UnknownSymbol
from finaethrex.markets import BASE_MARKET, MarketError, check_listing
from finaethrex.risk import Position
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar, Instrument
from finaethrex.store import Candidate, Store, StoreError

ONE_MONTH_BARS = 21
ONE_YEAR_BARS = 252
YEAR = timedelta(days=365)
PLACES = 6


def _change(bars: Sequence[Bar], back: int) -> float | None:
    if len(bars) <= back:
        return None
    then = bars[-1 - back].close
    return round(float(bars[-1].close / then - 1), PLACES) + 0.0


def price_summary(bars: Sequence[Bar], as_of: date) -> PriceSummary:
    """The last close on or before ``as_of``, its 52-week range and 1- and 12-month
    changes (by bar count: 21 and 252 bars back; None with too little history)."""
    known = [b for b in bars if b.date <= as_of]
    if not known:
        raise DataError(f"no bars on or before {as_of}")
    last = known[-1]
    year = [b for b in known if b.date > as_of - YEAR]
    if not year:
        raise DataError(f"no bars in the year before {as_of}: the last is {last.date}")
    return PriceSummary(
        last_date=last.date,
        last_close=last.close,
        high_52w=max(b.high for b in year),
        low_52w=min(b.low for b in year),
        change_1m=_change(known, ONE_MONTH_BARS),
        change_12m=_change(known, ONE_YEAR_BARS),
    )


def _scores(stored: Any) -> tuple[dict[str, float], dict[str, Any]]:
    """The component scores plus the combined score, and the raw values, from a stored
    candidate row (``screener.candidate_scores``). Empty for a held-only row."""
    if not isinstance(stored, Mapping) or not stored:
        return {}, {}
    scores = dict(stored.get("components", {}))
    if "combined" in stored:
        scores["combined"] = stored["combined"]
    return scores, dict(stored.get("raw", {}))


def market_day(market: str | None, as_of: date, market_dates: Mapping[str, date]) -> date:
    """The date ``market`` is read as of in a run for ``as_of``: the run's own date for
    London, else the market's in ``market_dates``. A market without one (the rerun of a
    run recorded before markets had their own dates) is read at the run's date, as the
    universe and the screen read it. Raises DataError for no market: nothing is dated
    by guessing one."""
    if not isinstance(market, str):
        raise DataError(f"no market to date by: {market!r}")
    return as_of if market == BASE_MARKET else market_dates.get(market, as_of)


def build_pack(
    candidate: Candidate,
    provider: DataProvider,
    as_of: date,
    *,
    eligible: int | None = None,
    review: bool = False,
) -> EvidencePack:
    """The pack for ``candidate`` as knowable on ``as_of``, its market's date: bars,
    the 52-week range, fundamentals and evidence are all cut there. A candidate the
    screener ranked carries its market rank, of ``eligible`` in its market. A review
    (``review``) goes ahead without the rank when either is unknown: a missed review
    could leave a sell unmade."""
    symbol = candidate.symbol
    if candidate.market is None:
        raise DataError(f"{symbol} has no market, so its pack cannot be dated")
    try:
        market_rank = _market_rank(candidate, required=False)
    except DataError:
        if not review:
            raise
        market_rank = None
    if market_rank is not None and eligible is None and review:
        market_rank = None
    if market_rank is not None and eligible is None:
        raise DataError(
            f"{symbol}: the number eligible in the {candidate.market} market is unknown"
        )
    bars = provider.bars([symbol], as_of)[symbol]
    scores, raw = _scores(candidate.scores)
    try:
        price = price_summary(bars, as_of)
    except DataError as exc:
        raise DataError(f"{symbol}: {exc}") from exc
    return EvidencePack(
        symbol=symbol,
        market=candidate.market,
        currency=candidate.currency,
        as_of=as_of,
        scores=scores,
        raw_values=raw,
        price=price,
        fundamentals=provider.fundamentals(symbol, as_of),
        evidence=provider.evidence(symbol, as_of),
        market_rank=market_rank,
        market_eligible=None if market_rank is None else eligible,
    )


def subject_pack(
    candidate: Candidate,
    provider: DataProvider,
    as_of: date,
    market_dates: Mapping[str, date],
    eligible: Mapping[str, int],
    *,
    review: bool = False,
) -> EvidencePack:
    """``candidate``'s pack at its market's date in a run for ``as_of``, with its market
    rank of ``eligible[market]``."""
    if candidate.market is None:
        raise DataError(f"{candidate.symbol} has no market, so its pack cannot be dated")
    day = market_day(candidate.market, as_of, market_dates)
    return build_pack(
        candidate, provider, day, eligible=eligible.get(candidate.market), review=review
    )


def _market_rank(candidate: Candidate, *, required: bool = True) -> int | None:
    """The screener's rank of ``candidate`` within its market (``market_rank``, PR 4.4)."""
    scores = candidate.scores if isinstance(candidate.scores, Mapping) else {}
    rank = scores.get("market_rank")
    if rank is None and not required:
        return None
    if isinstance(rank, bool) or not isinstance(rank, int):
        raise DataError(f"{candidate.symbol} has no market rank, so it cannot be ordered")
    return rank


def _rank(candidate: Candidate) -> int:
    rank = candidate.scores.get("rank") if isinstance(candidate.scores, Mapping) else None
    if isinstance(rank, bool) or not isinstance(rank, int):
        raise DataError(f"{candidate.symbol} has no screener rank, so it cannot be ordered")
    return rank


def eligible_by_market(store: Store, run_id: int) -> dict[str, int]:
    """How many shares of each market the run's screen found eligible (PR 4.4's
    ``markets`` summary); empty when the run has no screen."""
    try:
        result = store.get_screen_run(run_id).result
    except StoreError:
        return {}
    markets = result.get("markets") if isinstance(result, Mapping) else None
    if not isinstance(markets, Mapping):
        return {}
    out = {}
    for market, summary in markets.items():
        count = summary.get("eligible") if isinstance(summary, Mapping) else None
        if isinstance(count, int) and not isinstance(count, bool):
            out[market] = count  # a malformed entry is left out: no rank text for it
    return out


def analysis_order(candidates: Iterable[Candidate]) -> tuple[Candidate, ...]:
    """Screened candidates in the order the analyst calls them (decision 14).

    For a candidate ``x`` in market ``m``: ``s_m`` is the number of candidates from
    ``m`` here, ``i`` is ``x``'s place (1-based) among them by the screener's
    ``market_rank``, and the sort key is ``(Fraction(2i - 1, 2 s_m), rank, symbol)``,
    ``rank`` being the overall rank. Each market keeps its own order and the markets
    are spread through the list in proportion, so a budget cut of the last ``c`` falls
    on each market's lowest-ranked, within 1 of ``c * s_m / S`` from each."""
    by_market: dict[str, list[tuple[int, str, Candidate]]] = {}
    for c in candidates:
        if c.market is None:
            raise DataError(f"{c.symbol} has no market, so it cannot be ordered")
        by_market.setdefault(c.market, []).append((_market_rank(c), c.symbol, c))
    keyed = []
    for members in by_market.values():
        members.sort(key=lambda m: m[:2])
        size = len(members)
        for i, (_, symbol, c) in enumerate(members, start=1):
            keyed.append(((Fraction(2 * i - 1, 2 * size), _rank(c), symbol), c))
    keyed.sort(key=lambda k: k[0])
    return tuple(c for _, c in keyed)


def build_subjects(
    store: Store,
    run_id: int,
    provider: DataProvider,
    as_of: date,
    held: Iterable[Position],
    *,
    markets: Mapping[str, str | None],
    market_dates: Mapping[str, date],
    clock: Callable[[], datetime],
    on_skip: Callable[[str, str], None] | None = None,
    on_drop: Callable[[str, str], None] | None = None,
    unreviewed: Iterable[str] = (),
) -> tuple[Subject, ...]:
    """Held positions (mode review) first, by symbol, then the screened candidates
    (mode new) in :func:`analysis_order`. Each pack is cut at its market's date
    (:func:`market_day`). Each holding is reviewed in its own market (``markets``, from
    :func:`holding_markets`), under the screener's row only if that row is in the same
    market, else a new held row (:func:`held_candidate`). So the review, its analysis
    and any exit carry the holding's market (decision 8). A holding with no market is
    not reviewed: the run notes it, Home lists it under Action needed
    (``AccountSnapshot.without_market``), and it can still be exited by hand. A holding
    the screener picked in another market than its own (the run moves held symbols to
    their own market first, so this should not happen) is not reviewed either:
    ``on_skip(symbol, why)`` is told, and nothing fails. One bad screened candidate
    never fails the run either: one that cannot be ordered or packed is left out and
    ``on_drop(symbol, why)`` is told. A held symbol left out of ``held`` because it is
    not to be reviewed (``unreviewed``: stale, or unpriced, e.g. priced by the data
    source in another currency than it is held in) is not analysed as a new candidate
    either, even when the screener picks it.

    Reviews come first so that a budget stop never falls on one while a screened share
    is still waiting: a missed review could leave a sell unmade."""

    eligible = eligible_by_market(store, run_id)

    def pack(candidate: Candidate, *, review: bool = False) -> EvidencePack:
        return subject_pack(candidate, provider, as_of, market_dates, eligible, review=review)

    def drop(candidate: Candidate, exc: DataError) -> None:
        if on_drop is not None:
            on_drop(candidate.symbol, f"{candidate.symbol} was not analysed this run: {exc}")

    positions = sorted(held, key=lambda p: p.symbol)
    unreviewed = set(unreviewed) - {p.symbol for p in positions}
    held_symbols = {p.symbol for p in positions} | unreviewed
    rows = {c.symbol: c for c in store.get_candidates(run_id) if c.origin == "screener"}
    subjects = []
    for p in positions:
        market = markets.get(p.symbol)
        if market is None:  # cannot be dated on its market's calendar: not reviewed
            continue
        row = rows.get(p.symbol)
        if row is not None and row.market != market:
            # Its one candidate row is in the wrong market, and a review there would
            # lose the sell: skip only this holding, and say so.
            if on_skip is not None:
                on_skip(
                    p.symbol,
                    f"{p.symbol} was screened in {row.market} but is held in {market}, so "
                    "it was not reviewed this run; it can still be exited by hand",
                )
            continue
        candidate = held_candidate(store, run_id, p.symbol, p.currency, clock(), market=market)
        subjects.append(Subject(candidate.id, Mode.REVIEW, pack(candidate, review=True)))
    orderable = []
    for c in store.get_candidates(run_id):
        if c.origin == "screener" and c.symbol in unreviewed and on_drop is not None:
            on_drop(
                c.symbol,
                f"{c.symbol} was picked by the screener but is held and not reviewed this "
                "run (see its note), so it is not analysed as a new candidate either",
            )
        if c.origin != "screener" or c.symbol in held_symbols:
            continue
        try:
            analysis_order([c])  # its market, rank and market rank
        except DataError as exc:
            drop(c, exc)
            continue
        orderable.append(c)
    for c in analysis_order(orderable):
        try:
            subjects.append(Subject(c.id, Mode.NEW, pack(c)))
        except DataError as exc:
            drop(c, exc)
    return tuple(subjects)


def own_markets(
    symbols: Iterable[str],
    stored: Mapping[str, str | None],
    corrections: Mapping[str, str],
    bought: Mapping[str, str],
) -> dict[str, str]:
    """Each held symbol's own market, where it has one: its latest correction, else the
    market the previous snapshot stored, else the market of the proposal it was bought
    through. A symbol with none is left out (the data source's listing decides it)."""
    out = {}
    for symbol in symbols:
        market = corrections.get(symbol) or stored.get(symbol) or bought.get(symbol)
        if market is not None:
            out[symbol] = market
    return out


def apply_holding_markets(
    universe: Iterable[Instrument], own: Mapping[str, str]
) -> tuple[tuple[Instrument, ...], tuple[str, ...]]:
    """The universe with each held symbol in its own market (``own``, from
    :func:`own_markets`), and a note for each one moved. So when the screener picks a
    held share, its row, the review, the analysis and any exit are all in the holding's
    market, and its sell is proposed (owner, 2026-12-08). A market that does not fit the
    symbol and its currency is not applied: a note, never a failure (the packs step
    then leaves that holding without a market and lists it)."""
    out, notes = [], []
    for i in universe:
        market = own.get(i.symbol)
        if market is not None and market != i.market:
            try:
                check_listing(i.symbol, market, i.currency, "holding")
            except MarketError as exc:
                notes.append(f"{i.symbol}: its recorded market is not applied: {exc}")
            else:
                notes.append(
                    f"{i.symbol}: screened in {market}, the holding's own market; the data "
                    f"source lists it in {i.market}"
                )
                i = replace(i, market=market)
        out.append(i)
    return tuple(out), tuple(notes)


CORRECT = "finaethrex-correct-market --db DB --symbol {symbol} --market {market} --reason '...'"


def holding_markets(
    positions: Iterable[Position],
    provider: DataProvider,
    stored: Mapping[str, str | None],
    *,
    corrections: Mapping[str, str] | None = None,
    bought: Mapping[str, str] | None = None,
    mismatched: Collection[str] = (),
    on_unfit: Callable[[str, str], None] | None = None,
) -> tuple[dict[str, str | None], tuple[str, ...], dict[str, str]]:
    """Each holding's market, run notes, and issues for Home's Action needed (by
    symbol). Nothing here fails the run: one bad holding never does (owner).

    * The holding's own market (:func:`own_markets`: a correction, else the stored
      market, else the market of the proposal it was bought through) is used whenever
      it fits the symbol and currency, even when the data source lists the holding
      elsewhere. That disagreement is a note naming both markets and the correction
      command, and an issue; for a corrected holding (already put right by hand) only a
      note.
    * An own market that does not fit leaves the holding without one: a note and an
      issue naming the correction command.
    * Only a holding with no own market takes the data source's listing. A symbol it
      does not list (UnknownSymbol) has no market; any other DataError from the lookup
      also leaves it without one, with the error in a note.

    A holding in ``mismatched`` (the data source prices it in another currency than it
    is held in: :func:`held_currency_mismatches`) raises no market issue and no
    market note: its currency issue is the only one. It keeps its own market (else the
    listing) when that fits the currency it is held in; when it does not (a US share
    held in pounds: the store refuses that pair), it has no market and
    ``on_unfit(symbol, market)`` is told, so the currency issue can say so.

    A holding with no market is not reviewed and is listed on Home from the snapshot
    (``AccountSnapshot.without_market``). Every market is checked against the symbol and
    currency (``markets.check_listing``) here, in the packs step, before any analyst call."""
    corrections = corrections or {}
    positions = list(positions)
    own = own_markets((p.symbol for p in positions), stored, corrections, bought or {})
    out: dict[str, str | None] = {}
    notes: list[str] = []
    issues: dict[str, str] = {}
    for p in positions:
        kept = own.get(p.symbol)
        try:
            listed = provider.market(p.symbol)
        except UnknownSymbol:  # not listed by the data source
            listed = None
        except DataError as exc:
            listed = None
            notes.append(
                f"{p.symbol}: the data source failed to give its market ({exc}); "
                + (f"its own market {kept} is used" if kept else "it has no market")
            )
        market = kept or listed
        if market is not None:
            try:
                check_listing(p.symbol, market, p.currency, "holding")
            except MarketError as exc:
                if p.symbol in mismatched:  # the currency issue says it all
                    if on_unfit is not None:
                        on_unfit(p.symbol, market)
                    out[p.symbol] = None
                    continue
                text = (
                    f"{p.symbol} has no market this run: {exc}. Record the right market "
                    "with: " + CORRECT.format(symbol=p.symbol, market="MARKET")
                )
                notes.append(text)
                issues[p.symbol] = text
                out[p.symbol] = None
                continue
        if (
            kept is not None
            and listed is not None
            and listed != kept
            and p.symbol not in mismatched
        ):
            corrected = corrections.get(p.symbol)
            if corrected is not None:
                notes.append(
                    f"{p.symbol}: the recorded correction to {corrected} is used, but the "
                    f"data source lists it in {listed}"
                )
            else:
                text = (
                    f"{p.symbol} is held in the {kept} market but the data source lists it "
                    f"in {listed}; {kept} is used. Record a correction to the right market: "
                    f"if the data source is right, --market {listed}; if the data source is "
                    f"wrong, --market {kept}. A correction takes precedence over the data "
                    "source: " + CORRECT.format(symbol=p.symbol, market="MARKET")
                )
                notes.append(text)
                issues[p.symbol] = text
        out[p.symbol] = market
    return out, tuple(notes), issues


def held_currencies(
    positions: Iterable[Position], provider: DataProvider
) -> dict[str, str | DataError]:
    """Each holding's currency as the data source gives it, or the DataError it raised
    (UnknownSymbol for one it does not list). Looked up once per run, so every step
    that asks gets the same answer."""
    out: dict[str, str | DataError] = {}
    for p in positions:
        try:
            out[p.symbol] = provider.currency(p.symbol)
        except DataError as exc:
            out[p.symbol] = exc
    return out


def held_currency_mismatches(
    positions: Iterable[Position], currencies: Mapping[str, str | DataError]
) -> dict[str, str]:
    """Each holding the data source prices in another currency than it is held in, with
    the reason, by symbol (``currencies`` from :func:`held_currencies`). Such a holding is
    not failed on (owner, 2026-12-08: the rule of PR #13): :func:`mark_to_market` leaves
    it unpriced, so it counts as zero and is not reviewed, and the run notes it and lists
    it under Action needed. A data-source failure is not a mismatch (it leaves the
    holding unpriced too, with its own note)."""
    out = {}
    for p in positions:
        priced_in = currencies[p.symbol]
        if isinstance(priced_in, DataError):
            continue
        if priced_in != p.currency:
            out[p.symbol] = (
                f"{p.symbol} is held in {p.currency} but the data source prices it in "
                f"{priced_in}, so it is not priced (counted as zero in the equity used for "
                f"risk) or reviewed this run. Check the holding's currency against the data "
                f"source's listing and put right whichever is wrong; meanwhile it can still "
                f"be exited by hand, in {p.currency}"
            )
    return out


def _unpriced(p: Position) -> Position:
    """No price on or before as_of: stale, of unknown date and age."""
    return Position(p.symbol, p.qty, p.last_price, p.currency, stale=True)


def marking_notes(
    markets: Mapping[str, str | None], calendars: Mapping[str, TradingCalendar]
) -> tuple[str, ...]:
    """A run note for each holding whose market has no calendar in ``calendars``: it is
    left unpriced by :func:`mark_to_market`, and so not reviewed."""
    return tuple(
        f"{symbol}: no calendar for market {market}, so it is not priced (counted as "
        "zero) or reviewed; it can still be exited by hand"
        for symbol, market in sorted(markets.items())
        if market is not None and market not in calendars
    )


def mark_to_market(
    positions: Iterable[Position],
    provider: DataProvider,
    as_of: date,
    calendars: Mapping[str, TradingCalendar],
    *,
    markets: Mapping[str, str | None],
    market_dates: Mapping[str, date],
    max_stale: int,
    currencies: Mapping[str, str | DataError] | None = None,
) -> tuple[Position, ...]:
    """Each position at its last close on or before its market's date
    (:func:`market_day`), with that close's date and age in trading days on its
    market's calendar (counted as the screener counts staleness). The market is the
    holding's own (``markets``, from :func:`holding_markets`), never worked out from
    the symbol. A position whose price is more than ``max_stale`` trading days old is
    flagged stale and keeps its last known price, for display; the gate and sizing
    count it as zero.

    A position the data source does not list, fails on (any DataError on its currency:
    one bad holding never fails the run, PR #13), or has no bars for on or before its
    market's date, cannot be priced: it is flagged stale with no price date, keeps its
    last recorded price for display only, and so counts as zero like any stale holding.

    A position the data source prices in another currency than it is held in is left
    unpriced the same way: its close would be stored as a price it is not, and one bad
    holding must not fail the run (the owner, PR #13; :func:`held_currency_mismatches`
    gives the reason). ``currencies`` is :func:`held_currencies`, looked up once per run
    (looked up here when not given). A position with no
    market is marked at the run's earliest market date (no market is read past its
    own) on London's calendar, and one whose market has no calendar in ``calendars`` is left
    unpriced (:func:`marking_notes` says why)."""
    positions = list(positions)
    if currencies is None:
        currencies = held_currencies(positions, provider)
    out = []
    for p in positions:
        market = markets.get(p.symbol)
        if currencies[p.symbol] != p.currency:  # a DataError, or another currency
            out.append(_unpriced(p))
            continue
        if market is None:
            # No market to date it by. One bad holding must not fail the run (the
            # owner, PR #13): it is marked at the run's earliest market date, so no
            # market is read past its own date, and aged on London's calendar. Its
            # review is skipped with a run note and Home lists it under Action needed.
            market, day = BASE_MARKET, min([as_of, *market_dates.values()])
        else:
            day = market_day(market, as_of, market_dates)
        calendar = calendars.get(market)
        if calendar is None:  # cannot be aged: unpriced, with a run note (marking_notes)
            out.append(_unpriced(p))
            continue
        bars = provider.bars([p.symbol], day)[p.symbol]
        if not bars:
            out.append(_unpriced(p))
            continue
        last = bars[-1]
        age = calendar.count_after(last.date, day)
        out.append(
            Position(
                p.symbol,
                p.qty,
                Decimal(last.close),
                p.currency,
                stale=age > max_stale,
                price_date=last.date,
                price_age=age,
            )
        )
    return tuple(out)
