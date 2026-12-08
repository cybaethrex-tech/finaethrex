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
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from finaethrex.analyst.analyst import held_candidate
from finaethrex.analyst.models import EvidencePack, Mode, PriceSummary, Subject
from finaethrex.data.provider import DataError, DataProvider, UnknownSymbol
from finaethrex.markets import MarketError, check_listing
from finaethrex.risk import Position
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.screener.models import Bar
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
) -> tuple[Subject, ...]:
    """Screened candidates (mode new) first, in rank order, then held positions (mode
    review) by symbol. Writes a candidate row for each held symbol the screener did not
    select, in the holding's own market (``markets``, from :func:`holding_markets`), so
    the review, its analysis and any exit carry the holding's market (decision 8). A
    holding with no market is not reviewed: the snapshot lists it (``without_market``)
    and it can still be exited by hand."""
    positions = sorted(held, key=lambda p: p.symbol)
    held_symbols = {p.symbol for p in positions}
    subjects = [
        Subject(c.id, Mode.NEW, build_pack(c, provider, as_of))
        for c in store.get_candidates(run_id)
        if c.origin == "screener" and c.symbol not in held_symbols
    ]
    for p in positions:
        market = markets.get(p.symbol)
        if market is None:  # cannot be dated on its market's calendar: not reviewed
            continue
        candidate = held_candidate(store, run_id, p.symbol, p.currency, clock(), market=market)
        subjects.append(Subject(candidate.id, Mode.REVIEW, build_pack(candidate, provider, as_of)))
    return tuple(subjects)


CORRECT = "finaethrex-correct-market --db DB --symbol {symbol} --market {market} --reason '...'"


def holding_markets(
    positions: Iterable[Position],
    provider: DataProvider,
    stored: Mapping[str, str | None],
    *,
    corrections: Mapping[str, str] | None = None,
) -> tuple[dict[str, str | None], tuple[str, ...]]:
    """Each holding's market, and run notes. The market is stamped once:

    * a correction (``corrections``, the latest per symbol, made by hand with
      finaethrex-correct-market) is authoritative: it is used even when the data source
      lists the symbol elsewhere, and that disagreement becomes a note;
    * otherwise the market the previous snapshot stored (``stored``), which the data
      source must agree with: if it lists the holding in another market this raises
      DataError naming the correction command;
    * otherwise the data source's listing. A symbol it does not list (UnknownSymbol)
      keeps the stored market, or None. Any other DataError from it propagates.

    Every market is checked against the symbol and currency (``markets.check_listing``)
    here, in the packs step, before any analyst call."""
    corrections = corrections or {}
    out: dict[str, str | None] = {}
    notes: list[str] = []
    for p in positions:
        corrected = corrections.get(p.symbol)
        kept = corrected or stored.get(p.symbol)
        try:
            listed = provider.market(p.symbol)
        except UnknownSymbol:  # not listed by the data source; any other error fails
            listed = None
        if kept is not None and listed is not None and listed != kept:
            if corrected is None:
                raise DataError(
                    f"{p.symbol} is held in the {kept} market but the data source lists it "
                    f"in {listed}. Record a correction to the right market: if the data "
                    f"source is right, --market {listed}; if the data source is wrong, "
                    f"--market {kept}. A correction takes precedence over the data source: "
                    + CORRECT.format(symbol=p.symbol, market="MARKET")
                )
            notes.append(
                f"{p.symbol}: the recorded correction to {corrected} is used, but the data "
                f"source lists it in {listed}"
            )
        market = kept or listed
        if market is not None:
            try:
                check_listing(p.symbol, market, p.currency, "holding")
            except MarketError as exc:
                raise DataError(
                    f"{exc}. Record the right market with: "
                    + CORRECT.format(symbol=p.symbol, market="MARKET")
                ) from exc
        out[p.symbol] = market
    return out, tuple(notes)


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

    A position the data source does not list, or has no bars for on or before
    ``as_of``, cannot be priced: it is flagged stale with no price date, keeps its last
    recorded price for display only, and so counts as zero like any stale holding.

    Raises DataError if the data source prices a position in another currency than
    the position is held in: its close would be stored as a price it is not."""
    out = []
    for p in positions:
        try:
            priced_in = provider.currency(p.symbol)
        except DataError:  # not listed by the data source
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
