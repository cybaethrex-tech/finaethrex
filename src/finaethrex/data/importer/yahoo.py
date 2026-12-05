"""Yahoo Finance through the free, unofficial ``yfinance`` package.

Install it with ``pip install -e ".[yfinance]"``. It scrapes Yahoo's website: it can
break without notice, and Yahoo's terms restrict automated use, so it is a stopgap
until a paid provider is added (see :mod:`finaethrex.data.importer.sources`).

Two halves. :func:`fetch_raw` is the only code that touches the network: it reduces
what yfinance returns to plain JSON-ready values. :func:`convert` is pure, and is what
the offline tests run on saved responses (``tests/fixtures/importer/``).

What the conversion does, and why:

* Prices quoted in pence (GBp) are divided by 100: the data directory refuses pence.
  Every price is written as plain decimal text rounded to 4 places.
* Bars dated on or after the fetch day are dropped (today's bar may be incomplete),
  as are bars on a weekend or a listed holiday, bars with a missing or non-positive
  price, and bars whose high and low do not contain the open and close.
* Fundamentals have no publication date in yfinance. Each period's figures are dated
  ``period_end + 120 days`` (UK listed companies must publish annual results within four
  months), and never later than the fetch day, when they were certainly public. The
  pipeline then cannot see figures before they were published.
  ``roe`` = net income to common holders / stockholders' equity, ``debt_to_equity`` =
  total debt / stockholders' equity, ``market_cap`` = shares x the close on the
  publication date (left out when there is no close by then).
* News is Yahoo's handful of recent stories: title and summary, dated by Yahoo.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from finaethrex.data.importer.sources import Download, SourceError, UniverseEntry

PROVIDER = "yfinance"
PENCE = {"GBp", "GBX", "GBx"}
PRICE_PLACES = Decimal("0.0001")
RATIO_PLACES = Decimal("0.0001")
PUBLICATION_LAG = timedelta(days=120)
EQUITY = "Stockholders Equity"
DEBT = "Total Debt"
SHARES = "Ordinary Shares Number"
NET_INCOME = "Net Income Common Stockholders"
MAX_TEXT = 2000


def fetch_raw(ticker: str, start: date, end: date) -> dict[str, Any]:
    """Everything :func:`convert` needs for ``ticker``, as JSON-ready values. Network."""
    try:
        import yfinance as yf
    except ImportError:
        raise SourceError('yfinance is not installed: pip install -e ".[yfinance]"') from None
    try:
        t = yf.Ticker(ticker)
        hist = t.history(start=start.isoformat(), end=end.isoformat(), auto_adjust=True)
        info = t.info or {}
        balance = t.balance_sheet
        income = t.income_stmt
        news = t.news or []
    except Exception as exc:  # yfinance raises many types; the message is enough here
        raise SourceError(f"{ticker}: yfinance failed: {type(exc).__name__}: {exc}") from None
    return {
        "ticker": ticker,
        "info": {k: info.get(k) for k in ("longName", "shortName", "currency")},
        "history": [
            {
                "date": idx.date().isoformat(),
                **{k.lower(): _num(row[k]) for k in ("Open", "High", "Low", "Close")},
                "volume": _num(row["Volume"]),
            }
            for idx, row in hist.iterrows()
        ],
        "balance_sheet": _statement(balance, (EQUITY, DEBT, SHARES)),
        "income_stmt": _statement(income, (NET_INCOME,)),
        "news": [_story(n) for n in news],
    }


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _statement(frame: Any, rows: tuple[str, ...]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    if frame is None or getattr(frame, "empty", True):
        return out
    for col in frame.columns:
        period = col.date().isoformat()
        out[period] = {r: (_num(frame.at[r, col]) if r in frame.index else None) for r in rows}
    return out


def _story(n: Mapping[str, Any]) -> dict[str, Any]:
    c = n.get("content") or {}
    return {
        "id": c.get("id") or n.get("id"),
        "title": c.get("title"),
        "summary": c.get("summary"),
        "published": c.get("pubDate"),
        "source": (c.get("provider") or {}).get("displayName"),
    }


# conversion (pure) -----------------------------------------------------------------------


def convert(entry: UniverseEntry, raw: Mapping[str, Any], fetched_on: date, calendar) -> Download:
    """The data-directory form of one ticker's raw response. Raises SourceError."""
    currency = (raw.get("info") or {}).get("currency")
    if not isinstance(currency, str) or not currency:
        raise SourceError(f"{raw.get('ticker')}: Yahoo gave no currency")
    scale = Decimal(100) if currency in PENCE else Decimal(1)
    currency = "GBP" if currency in PENCE else currency.upper()
    if len(currency) != 3 or not currency.isalpha():
        raise SourceError(f"{raw.get('ticker')}: unusable currency {currency!r}")

    bars, dropped = [], 0
    for row in raw.get("history") or []:
        bar = _bar(row, scale, fetched_on, calendar)
        if bar is None:
            dropped += 1
        else:
            bars.append(bar)
    bars.sort(key=lambda b: b["date"])
    deduped = [b for i, b in enumerate(bars) if i == 0 or b["date"] != bars[i - 1]["date"]]
    dropped += len(bars) - len(deduped)
    if not deduped:
        raise SourceError(f"{raw.get('ticker')}: no usable daily prices")

    closes = {b["date"]: Decimal(b["close"]) for b in deduped}
    return Download(
        symbol=entry.symbol,
        name=entry.name,
        currency=currency,
        bars=deduped,
        fundamentals=_fundamentals(raw, fetched_on, closes),
        evidence=_evidence(entry.symbol, raw.get("news") or [], fetched_on),
        dropped_bars=dropped,
    )


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _plain(d: Decimal, places: Decimal) -> str:
    q = d.quantize(places, rounding=ROUND_HALF_EVEN).normalize()
    text = format(q, "f")
    return "0" if text in ("-0", "") else text


def _bar(row: Mapping[str, Any], scale: Decimal, fetched_on: date, calendar):
    try:
        day = date.fromisoformat(row["date"])
    except (KeyError, TypeError, ValueError):
        return None
    if day >= fetched_on or not calendar.is_trading_day(day):
        return None
    prices = [_dec(row.get(k)) for k in ("open", "high", "low", "close")]
    volume = _dec(row.get("volume"))
    if any(p is None or p <= 0 for p in prices) or volume is None or volume < 0:
        return None
    o, h, lo, c = (_plain(p / scale, PRICE_PLACES) for p in prices)
    od, hd, ld, cd = (Decimal(x) for x in (o, h, lo, c))
    if ld <= 0 or not (ld <= min(od, cd) and hd >= max(od, cd)):
        return None
    return {
        "date": day.isoformat(),
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "volume": str(int(volume)),
    }


def _fundamentals(raw, fetched_on: date, closes: Mapping[str, Decimal]):
    balance = raw.get("balance_sheet") or {}
    income = raw.get("income_stmt") or {}
    ordered = sorted(closes)
    rows = []
    for period in sorted(balance):
        try:
            period_end = date.fromisoformat(period)
        except ValueError:
            continue
        published = min(period_end + PUBLICATION_LAG, fetched_on)
        b = balance[period] or {}
        equity, debt = _dec(b.get(EQUITY)), _dec(b.get(DEBT))
        shares = _dec(b.get(SHARES))
        net = _dec((income.get(period) or {}).get(NET_INCOME))
        roe = de = cap = None
        if equity is not None and equity != 0:
            if net is not None:
                roe = _plain(net / equity, RATIO_PLACES)
            if debt is not None:
                de = _plain(debt / equity, RATIO_PLACES)
        known = [d for d in ordered if d <= published.isoformat()]
        if shares is not None and shares > 0 and known:
            cap = _plain(shares * closes[known[-1]], Decimal(1))
        if roe is None and de is None and cap is None:
            continue
        rows.append(
            {
                "published_on": published.isoformat(),
                "period_end": period_end.isoformat(),
                "roe": roe,
                "debt_to_equity": de,
                "market_cap": cap,
            }
        )
    # Two periods can land on the same clamped publication day: keep the later period.
    by_day: dict[str, dict] = {}
    for r in rows:
        by_day[r["published_on"]] = r
    return [by_day[d] for d in sorted(by_day)]


def _evidence(symbol: str, news, fetched_on: date):
    out, seen = [], set()
    for n in news:
        title = " ".join(str(n.get("title") or "").split())
        summary = " ".join(str(n.get("summary") or "").split())
        sid = str(n.get("id") or "")
        try:
            published = datetime.fromisoformat(str(n.get("published")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if not title or not sid or published.tzinfo is None:
            continue
        published = published.astimezone(UTC)
        if published.date() > fetched_on:
            continue
        ident = f"{symbol}-yf-{sid[:12]}"
        if ident in seen:
            continue
        seen.add(ident)
        text = title if not summary else f"{title}. {summary}"
        out.append(
            {
                "id": ident,
                "kind": "news",
                "source": " ".join(str(n.get("source") or "Yahoo Finance").split()),
                "published_at": published.isoformat(),
                "text": text[:MAX_TEXT],
            }
        )
    return sorted(out, key=lambda e: (e["published_at"], e["id"]))


class YahooSource:
    name = PROVIDER

    def __init__(self, calendar, today: date | None = None) -> None:
        self.calendar = calendar
        self.today = today or datetime.now(UTC).date()

    def fetch(self, entry: UniverseEntry, start: date, end: date) -> Download:
        ticker = entry.tickers.get(PROVIDER)
        if not ticker:
            raise SourceError(f"{entry.symbol}: no {PROVIDER} ticker in the universe file")
        return convert(entry, fetch_raw(ticker, start, end), self.today, self.calendar)
