"""Build the analyst's evidence packs from the screener's stored scores and the data.

The scores come from the store, from the candidate rows the screener wrote in this run,
so the analyst sees exactly what was logged. Prices, fundamentals and evidence come from
the data provider, already cut at ``as_of``.

Subjects:

* each candidate the screener selected that is not held: mode "new" (buy or avoid);
* each held position: mode "review" (hold or sell), under the screener's row if it
  selected the symbol, otherwise a new candidate row with origin "held" and no scores.

A held position must be reviewable: if the provider has no bars for it, this raises
and the run fails, rather than leaving a position unreviewed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.analyst.analyst import held_candidate
from finaethrex.analyst.models import EvidencePack, Mode, PriceSummary, Subject
from finaethrex.data.provider import DataError, DataProvider, UnknownSymbol
from finaethrex.markets import MarketError, check_listing
from finaethrex.risk import Position
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar, Instrument
from finaethrex.store import Candidate, Store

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


def build_pack(candidate: Candidate, provider: DataProvider, as_of: date) -> EvidencePack:
    symbol = candidate.symbol
    bars = provider.bars([symbol], as_of)[symbol]
    scores, raw = _scores(candidate.scores)
    try:
        price = price_summary(bars, as_of)
    except DataError as exc:
        raise DataError(f"{symbol}: {exc}") from exc
    return EvidencePack(
        symbol=symbol,
        currency=candidate.currency,
        as_of=as_of,
        scores=scores,
        raw_values=raw,
        price=price,
        fundamentals=provider.fundamentals(symbol, as_of),
        evidence=provider.evidence(symbol, as_of),
    )


def build_subjects(
    store: Store,
    run_id: int,
    provider: DataProvider,
    as_of: date,
    held: Iterable[Position],
    *,
    markets: Mapping[str, str | None],
    clock: Callable[[], datetime],
    on_skip: Callable[[str, str], None] | None = None,
) -> tuple[Subject, ...]:
    """Screened candidates (mode new) first, in rank order, then held positions (mode
    review) by symbol. Each holding is reviewed in its own market (``markets``, from
    :func:`holding_markets`), under the screener's row only if that row is in the same
    market, else a new held row (:func:`held_candidate`). So the review, its analysis
    and any exit carry the holding's market (decision 8). A holding with no market is
    not reviewed: the run notes it, Home lists it under Action needed
    (``AccountSnapshot.without_market``), and it can still be exited by hand. A holding
    the screener picked in another market than its own (the run moves held symbols to
    their own market first, so this should not happen) is not reviewed either:
    ``on_skip(symbol, why)`` is told, and nothing fails."""
    positions = sorted(held, key=lambda p: p.symbol)
    held_symbols = {p.symbol for p in positions}
    subjects = [
        Subject(c.id, Mode.NEW, build_pack(c, provider, as_of))
        for c in store.get_candidates(run_id)
        if c.origin == "screener" and c.symbol not in held_symbols
    ]
    screened = {c.symbol: c for c in store.get_candidates(run_id) if c.origin == "screener"}
    for p in positions:
        market = markets.get(p.symbol)
        if market is None:  # cannot be dated on its market's calendar: not reviewed
            continue
        row = screened.get(p.symbol)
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
        subjects.append(Subject(candidate.id, Mode.REVIEW, build_pack(candidate, provider, as_of)))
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
                text = (
                    f"{p.symbol} has no market this run: {exc}. Record the right market "
                    "with: " + CORRECT.format(symbol=p.symbol, market="MARKET")
                )
                notes.append(text)
                issues[p.symbol] = text
                out[p.symbol] = None
                continue
        if kept is not None and listed is not None and listed != kept:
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


def _unpriced(p: Position) -> Position:
    """No price on or before as_of: stale, of unknown date and age."""
    return Position(p.symbol, p.qty, p.last_price, p.currency, stale=True)


def mark_to_market(
    positions: Iterable[Position],
    provider: DataProvider,
    as_of: date,
    calendar: TradingCalendar,
    *,
    max_stale: int,
) -> tuple[Position, ...]:
    """Each position at its last close on or before ``as_of``, with that close's date
    and age in trading days (counted as the screener counts staleness). A position
    whose price is more than ``max_stale`` trading days old is flagged stale and keeps
    its last known price, for display; the gate and sizing count it as zero.

    A position the data source does not list, fails on (any DataError on its currency:
    one bad holding never fails the run, PR #13), or has no bars for on or before
    ``as_of``, cannot be priced: it is flagged stale with no price date, keeps its last
    recorded price for display only, and so counts as zero like any stale holding.

    Raises DataError if the data source prices a position in another currency than
    the position is held in: its close would be stored as a price it is not."""
    out = []
    for p in positions:
        try:
            priced_in = provider.currency(p.symbol)
        except DataError:  # not listed, or the source failed on it: unpriced, not fatal
            out.append(_unpriced(p))
            continue
        if priced_in != p.currency:
            raise DataError(
                f"{p.symbol} is held in {p.currency} but the data source prices it in {priced_in}"
            )
        bars = provider.bars([p.symbol], as_of)[p.symbol]
        if not bars:
            out.append(_unpriced(p))
            continue
        last = bars[-1]
        age = calendar.count_after(last.date, as_of)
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
