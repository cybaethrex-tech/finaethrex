"""Yahoo Finance through the free, unofficial ``yfinance`` package.

Install it with ``pip install -e ".[yfinance]"``. It scrapes Yahoo's website: it can
break without notice, and Yahoo's terms restrict automated use, so it is a stopgap
until a paid provider is added (see :mod:`finaethrex.data.importer.sources`).

Two halves. :func:`fetch_raw` is the only code that touches the network: it reduces
what yfinance returns to plain JSON-ready values, and anything of an unexpected shape
becomes a :class:`SourceError` for that symbol. :func:`convert` is pure, and is what the
offline tests run on saved responses (``tests/fixtures/importer/``).

What the conversion does, and why:

* Two price series. ``open``/``high``/``low``/``close`` are what traded, adjusted for
  splits only (yfinance with ``auto_adjust=False``); ``adj_close`` is Yahoo's close
  adjusted for splits and dividends, for return calculations only.
* yfinance's price repair is on; the bars it changed are counted in the quality report.
* Prices quoted in pence (GBp) are divided by 100: the data directory refuses pence.
  Every price is written as plain decimal text rounded to 4 places.
* Bars dated on or after the fetch day are dropped (today's bar may be incomplete),
  as are bars on a weekend or a listed holiday, bars with a missing or non-positive
  price or adjusted close, and bars whose high and low do not contain the open and close.
* The last bar must agree with Yahoo's own regular-hours quote for that day: its close,
  but for rounding, and its high and low within :data:`RANGE_TOLERANCE_PCT`. For some
  hours after a close Yahoo's daily bar can still hold trades made after hours: on 16 Dec
  2026 at 06:30 London most New York bars for 15 Dec did, and a low that regular trading
  never reached set off three simulated stops. A bar that disagrees, or cannot be
  compared, is refused as :class:`Unsettled`; it is never corrected here.
  The quote's own high and low are not exact. On 19 Dec 2026 they differed from the bar
  for 54 of 167 New York shares, all with the right close, and minute prices sided with
  the bar nearly as often as with the quote. In the 16 Dec case the closes were wrong too.
* A period's figures become known :data:`PUBLICATION_MONTHS` calendar months plus
  :data:`PUBLICATION_DAYS` days after the period ends for a London share (the UK
  deadline for annual results is four months), and :data:`US_PUBLICATION_DAYS` days
  after for a US share (the slowest 10-K deadline, taken for every company: late beats
  look-ahead), unless the source gives a real publication date; never later than the
  fetch day, when they were certainly public. Yahoo gives none.
* Bars are kept on the trading days of the share's own market: a US share trades on a
  UK bank holiday, and not on Thanksgiving.
* ``roe`` = net income to common holders / stockholders' equity, ``debt_to_equity`` =
  total debt / stockholders' equity, ``market_cap`` = shares x the close on the
  publication date (left out when there is no close by then). Yahoo's close is divided
  by every later split but the share count is as reported, so the shares are scaled by
  every split after the period end first; if any of those splits has no usable ratio,
  or the split history is missing, the market cap is left out. Equity at or below zero
  never gives an ROE; debt-to-equity is then written only as its true negative value
  (positive debt over negative equity), which the screener reads as negative equity.
  Either way quality is missing, whatever the debt or earnings say.
* No debt row. Yahoo usually leaves out "Total Debt" for a company with no debt. With
  positive equity, a known sector and none of the other debt rows in :data:`DEBT_ROWS`
  filed either, that counts as debt-to-equity 0 and the row is
  flagged ``debt_assumed_zero``, except in :data:`FINANCIAL_SECTORS` (banks, insurers,
  asset managers), whose balance sheets do not fit the ratio: there, and when the sector
  is unknown, debt-to-equity stays missing. A debt row with no value is missing too.
* News is Yahoo's handful of recent stories: title and summary, dated by Yahoo. A story
  that cannot be used is skipped, and the reason is kept in ``Download.skipped``.
"""

from __future__ import annotations

import calendar as _calendar
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from finaethrex.analyst.models import EvidenceItem, EvidenceKind
from finaethrex.analyst.validate import MAX_EVIDENCE_ITEMS, evidence_item_fault
from finaethrex.data.importer.sources import (
    Download,
    RateDownload,
    SourceError,
    Throttled,
    UniverseEntry,
    Unsettled,
)

PROVIDER = "yfinance"
SOURCE_NAME = "Yahoo Finance"
PENCE = {"GBp", "GBX", "GBx"}
PRICE_PLACES = Decimal("0.0001")
RATE_PLACES = Decimal("0.000001")
# How far the last bar may be from the quote. The close: both are rounded on the way, no
# more. The high and low: the quote's own are often a little off (see above), so only a
# difference that can't be that is refused.
CLOSE_TOLERANCE_PCT = Decimal("0.01")
RANGE_TOLERANCE_PCT = Decimal("1")
QUOTE = {
    "close": "regularMarketPrice",
    "high": "regularMarketDayHigh",
    "low": "regularMarketDayLow",
}
RATIO_PLACES = Decimal("0.0001")
PUBLICATION_MONTHS = 4
PUBLICATION_DAYS = 7
US_PUBLICATION_DAYS = 90
EQUITY = "Stockholders Equity"
DEBT = "Total Debt"
# Any of these filed means the company may have debt, so no debt is never assumed.
DEBT_ROWS = (
    DEBT,
    "Long Term Debt",
    "Current Debt",
    "Long Term Debt And Capital Lease Obligation",
    "Current Debt And Capital Lease Obligation",
    "Capital Lease Obligations",
)
SHARES = "Ordinary Shares Number"
NET_INCOME = "Net Income Common Stockholders"
MAX_TEXT = 2000
FINANCIAL_SECTORS = {"Financial Services"}  # Yahoo's sector for banks, insurers, asset managers


def fetch_raw(ticker: str, start: date, end: date) -> dict[str, Any]:
    """Everything :func:`convert` needs for ``ticker``, as JSON-ready values. Network.
    Raises SourceError for anything it cannot read, never another exception."""
    try:
        import scipy  # noqa: F401  (price repair needs both; fail before any request)
        import sklearn  # noqa: F401
        import yfinance as yf
    except ImportError as exc:
        raise SourceError(
            f"{exc.name} is not installed (yfinance and its price repair need it): "
            'pip install -e ".[yfinance]"'
        ) from None
    _forget_answers(yf)
    try:
        t = yf.Ticker(ticker)
        balance = _statement(t.balance_sheet, (EQUITY, *DEBT_ROWS, SHARES))
        # One request, back to the earliest balance sheet, so its splits cover every period
        # end. raise_errors: a throttled or failed request must fail the symbol, never
        # come back empty and read as "no splits". repair: yfinance fixes the price errors
        # it knows (100x unit mix-ups, bad dividend adjustments) and marks each bar.
        first = min([start, *(date.fromisoformat(p) for p in balance)])
        hist = t.history(
            start=first.isoformat(),
            end=end.isoformat(),
            auto_adjust=False,
            actions=True,
            repair=True,
            raise_errors=True,
        )
        rows = list(hist.iterrows())
        info = t.info or {}
        return {
            "ticker": ticker,
            "info": {k: info.get(k) for k in ("longName", "shortName", "currency", "sector")},
            "quote": {
                "time": _num(info.get("regularMarketTime")),
                "zone": info.get("exchangeTimezoneName"),
                **{k: _num(info.get(name)) for k, name in QUOTE.items()},
            },
            "history": [
                {
                    "date": idx.date().isoformat(),
                    **{k.lower(): _num(row[k]) for k in ("Open", "High", "Low", "Close")},
                    "adj_close": _num(row["Adj Close"]),
                    "volume": _num(row["Volume"]),
                    "repaired": bool(row["Repaired?"]) if "Repaired?" in row else False,
                }
                for idx, row in rows
                if idx.date() >= start
            ],
            "balance_sheet": balance,
            "income_stmt": _statement(t.income_stmt, (NET_INCOME,)),
            "splits": _splits(hist),
            "news": [_story(n) for n in (t.news or [])],
        }
    except Exception as exc:  # yfinance and its frames fail in many ways; one symbol only
        error = Throttled if type(exc).__name__ == "YFRateLimitError" else SourceError
        raise error(f"{ticker}: yfinance failed: {type(exc).__name__}: {exc}") from None


def _forget_answers(yf: Any) -> None:
    """yfinance keeps its last answers for a history that has ended, so asking again for
    prices that were not final would get the same ones back. Each share starts fresh."""
    data = getattr(getattr(yf, "data", None), "YfData", None)
    clear = getattr(getattr(data, "cache_get", None), "cache_clear", None)
    if callable(clear):
        clear()


def fetch_raw_rates(pair: str, start: date, end: date) -> dict[str, Any]:
    """Daily closes of Yahoo's ``<pair>=X`` (e.g. GBPUSD=X: dollars per pound), as
    JSON-ready values. Network. Raises SourceError for anything it cannot read."""
    try:
        import yfinance as yf
    except ImportError as exc:
        raise SourceError(f'{exc.name} is not installed: pip install -e ".[yfinance]"') from None
    ticker = f"{pair}=X"
    try:
        hist = yf.Ticker(ticker).history(
            start=start.isoformat(), end=end.isoformat(), auto_adjust=False, raise_errors=True
        )
        return {
            "ticker": ticker,
            "history": [
                {"date": idx.date().isoformat(), "close": _num(row["Close"])}
                for idx, row in hist.iterrows()
            ],
        }
    except Exception as exc:  # yfinance fails in many ways
        raise SourceError(f"{ticker}: yfinance failed: {type(exc).__name__}: {exc}") from None


def _splits(hist: Any) -> dict[str, float | None] | None:
    """Each split in the history as {day: ratio}; None when the history has no split
    column, so the market caps are left out rather than taken to have no splits."""
    try:
        column = hist["Stock Splits"]
    except KeyError:
        return None
    return {idx.date().isoformat(): _num(v) for idx, v in column.items() if _num(v) != 0}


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
        # A row the statement does not have is left out, not set to None: "no debt row"
        # and "a debt row with no value for this period" mean different things.
        out[period] = {r: _num(frame.at[r, col]) for r in rows if r in frame.index}
    return out


def _story(n: Any) -> Any:
    """A story's fields, or the item as it came when it is not a mapping (it is then
    skipped, with its reason, by :func:`convert`)."""
    if not isinstance(n, Mapping):
        return n
    c = n.get("content") or {}
    if not isinstance(c, Mapping):
        c = {}
    provider = c.get("provider")
    return {
        "id": c.get("id") or n.get("id"),
        "title": c.get("title"),
        "summary": c.get("summary"),
        "published": c.get("pubDate"),
        "source": provider.get("displayName") if isinstance(provider, Mapping) else None,
    }


# conversion (pure) -----------------------------------------------------------------------


def convert(entry: UniverseEntry, raw: Mapping[str, Any], fetched_on: date, calendars) -> Download:
    """The data-directory form of one ticker's raw response; ``calendars`` maps each
    market to its trading calendar. Raises SourceError when the symbol has no usable
    prices; a bad bar or story is dropped, not raised."""
    try:
        calendar = calendars[entry.market]
    except KeyError:
        raise SourceError(
            f"{entry.symbol}: no trading calendar for market {entry.market!r}"
        ) from None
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
    evidence, skipped = _evidence(entry.symbol, raw.get("news") or [], fetched_on)
    fundamentals, splits_applied, caps_left_out = _fundamentals(
        raw, fetched_on, closes, entry.market
    )
    splits = raw.get("splits")
    history = raw.get("history") or []
    return Download(
        symbol=entry.symbol,
        name=entry.name,
        market=entry.market,
        currency=currency,
        bars=deduped,
        fundamentals=fundamentals,
        evidence=evidence,
        dropped_bars=dropped,
        skipped=skipped,
        repaired_bars=sum(
            1 for row in history if isinstance(row, Mapping) and row.get("repaired") is True
        ),
        split_dates=sorted(str(d) for d in splits) if isinstance(splits, Mapping) else [],
        splits_applied=splits_applied,
        market_caps_left_out=caps_left_out,
    )


def check_settled(raw: Mapping[str, Any], download: Download, fetched_on: date) -> None:
    """Raise Unsettled unless the last bar agrees with the regular-hours quote for its
    day: the close, and roughly the high and low. A quote from the fetch day itself (that
    session has opened) says nothing about the bar, which is then at least one session
    old: it passes, as does one a day ahead, which a market east of London can give. A
    quote further ahead than that cannot be right: it is refused. A quote for a day between
    the two means that day's bar is missing or was unusable."""
    ticker = raw.get("ticker")
    last = download.bars[-1]
    quote = raw.get("quote")
    quote = quote if isinstance(quote, Mapping) else {}
    try:
        day = datetime.fromtimestamp(quote["time"], ZoneInfo(quote["zone"])).date()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise Unsettled(
            f"{ticker}: the prices for {last['date']} cannot be checked: no usable quote time"
        ) from None
    if day > fetched_on + timedelta(days=1):
        raise Unsettled(
            f"{ticker}: the prices for {last['date']} cannot be checked: the last quote is "
            f"from {day}, more than a day after {fetched_on}"
        )
    if day >= fetched_on:
        return
    if day > date.fromisoformat(last["date"]):
        raise Unsettled(f"{ticker}: no usable bar yet for {day}, the day of the last quote")
    if day < date.fromisoformat(last["date"]):
        raise Unsettled(f"{ticker}: a bar for {last['date']}, but the last quote is from {day}")
    scale = Decimal(100) if (raw.get("info") or {}).get("currency") in PENCE else Decimal(1)
    for name in QUOTE:
        quoted = _dec(quote.get(name))
        if quoted is None or quoted <= 0:
            raise Unsettled(
                f"{ticker}: the prices for {last['date']} cannot be checked: no quoted {name}"
            )
        # Rounded as the bar is, so a share priced in pennies is not refused for rounding.
        quoted = Decimal(_plain(quoted / scale, PRICE_PLACES))
        tolerance = CLOSE_TOLERANCE_PCT if name == "close" else RANGE_TOLERANCE_PCT
        if abs(Decimal(last[name]) - quoted) * 100 > tolerance * quoted:
            raise Unsettled(
                f"{ticker}: the {name} for {last['date']} is not final: {last[name]} in the "
                f"daily prices, {quoted} in regular trading"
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


def _bar(row: Any, scale: Decimal, fetched_on: date, calendar):
    if not isinstance(row, Mapping):
        return None
    try:
        day = date.fromisoformat(row["date"])
    except (KeyError, TypeError, ValueError):
        return None
    if day >= fetched_on or not calendar.is_trading_day(day):
        return None
    prices = [_dec(row.get(k)) for k in ("open", "high", "low", "close", "adj_close")]
    volume = _dec(row.get("volume"))
    if any(p is None or p <= 0 for p in prices) or volume is None or volume < 0:
        return None
    o, h, lo, c, adj = (_plain(p / scale, PRICE_PLACES) for p in prices)
    od, hd, ld, cd, ad = (Decimal(x) for x in (o, h, lo, c, adj))
    if ld <= 0 or ad <= 0 or not (ld <= min(od, cd) and hd >= max(od, cd)):
        return None
    return {
        "date": day.isoformat(),
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "adj_close": adj,
        "volume": str(int(volume)),
    }


def known_from(period_end: date, market: str) -> date:
    """When a period's figures are taken to be public. US: :data:`US_PUBLICATION_DAYS`
    days after the period end. London: :data:`PUBLICATION_MONTHS` calendar months after
    it (the last day of the month when it has no such day), plus
    :data:`PUBLICATION_DAYS` days."""
    if market == "US":
        return period_end + timedelta(days=US_PUBLICATION_DAYS)
    month = period_end.month - 1 + PUBLICATION_MONTHS
    year, month = period_end.year + month // 12, month % 12 + 1
    day = min(period_end.day, _calendar.monthrange(year, month)[1])
    return date(year, month, day) + timedelta(days=PUBLICATION_DAYS)


def _fundamentals(raw, fetched_on: date, closes: Mapping[str, Decimal], market: str):
    """(rows, the number of splits that scaled a market cap, the number of market caps
    left out because the splits were unknown)."""
    used_splits: set[str] = set()
    caps_left_out = 0
    balance = raw.get("balance_sheet") or {}
    income = raw.get("income_stmt") or {}
    published_dates = raw.get("published") or {}
    ordered = sorted(closes)
    rows = []
    for period in sorted(balance):
        try:
            period_end = date.fromisoformat(period)
        except (TypeError, ValueError):
            continue
        try:
            given = date.fromisoformat(published_dates[period])
        except (KeyError, TypeError, ValueError):
            given = None
        if given is not None and given >= period_end:
            published = min(given, fetched_on)
        else:
            published = min(known_from(period_end, market), fetched_on)
        b = balance[period] or {}
        equity, debt = _dec(b.get(EQUITY)), _dec(b.get(DEBT))
        shares = _dec(b.get(SHARES))
        net = _dec((income.get(period) or {}).get(NET_INCOME))
        roe = de = cap = None
        assumed = False
        if equity is not None and equity > 0:
            if net is not None:
                roe = _plain(net / equity, RATIO_PLACES)
            if debt is not None:
                de = _plain(debt / equity, RATIO_PLACES)
            elif not any(r in b for r in DEBT_ROWS) and _debt_may_be_assumed(raw):
                de, assumed = "0", True
        elif equity is not None and equity < 0 and debt is not None and debt > 0:
            # Negative equity: no ROE, and debt-to-equity only as its true negative value,
            # which the screener reads as negative equity. Quality is missing either way.
            de = _plain(debt / equity, RATIO_PLACES)
        known = [d for d in ordered if d <= published.isoformat()]
        if shares is not None and shares > 0 and known:
            later = _later_splits(raw.get("splits"), period_end)
            if later is None:
                caps_left_out += 1
            else:
                factor = Decimal(1)
                for day, ratio in later:
                    factor *= ratio
                    used_splits.add(day)
                cap = _plain(shares * factor * closes[known[-1]], Decimal(1))
        if roe is None and de is None and cap is None:
            continue
        row = {
            "published_on": published.isoformat(),
            "period_end": period_end.isoformat(),
            "roe": roe,
            "debt_to_equity": de,
            "market_cap": cap,
        }
        if assumed:
            row["debt_assumed_zero"] = True
        rows.append(row)
    # Two periods can land on the same clamped publication day: keep the later period.
    by_day: dict[str, dict] = {}
    for r in rows:
        by_day[r["published_on"]] = r
    return [by_day[d] for d in sorted(by_day)], len(used_splits), caps_left_out


def _debt_may_be_assumed(raw: Mapping[str, Any]) -> bool:
    """Whether a missing debt row may count as no debt: only for a known sector that is
    not a financial one."""
    sector = (raw.get("info") or {}).get("sector")
    return isinstance(sector, str) and bool(sector.strip()) and sector not in FINANCIAL_SECTORS


def _later_splits(splits: Any, period_end: date) -> list[tuple[str, Decimal]] | None:
    """Every split dated after ``period_end`` as (day, ratio): 2 for a 2-for-1, 0.1 for a
    1-for-10. None when the splits are unknown or one of those ratios is unusable."""
    if not isinstance(splits, Mapping):
        return None
    out = []
    for day, ratio in splits.items():
        try:
            after = date.fromisoformat(day) > period_end
        except (TypeError, ValueError):
            return None
        if not after:
            continue
        r = _dec(ratio)
        if r is None or r <= 0:
            return None
        out.append((day, r))
    return out


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _evidence(symbol: str, news, fetched_on: date) -> tuple[list[dict], list[str]]:
    """The stories the analyst would accept, newest :data:`MAX_EVIDENCE_ITEMS` at most,
    and why each other one was left out. Each story is checked with the analyst's own
    per-item rules here, so one it would refuse never stops it for the whole symbol."""
    out, skipped, seen = [], [], set()
    for i, n in enumerate(news, start=1):
        where = f"news item {i}"
        if not isinstance(n, Mapping):
            skipped.append(f"{where}: not a story ({type(n).__name__})")
            continue
        title, summary, sid = _clean(n.get("title")), _clean(n.get("summary")), _clean(n.get("id"))
        if not title or not sid:
            skipped.append(f"{where}: no {'title' if not title else 'id'}")
            continue
        try:
            published = datetime.fromisoformat(str(n.get("published")).replace("Z", "+00:00"))
        except ValueError:
            skipped.append(f"{where}: no usable publication time ({n.get('published')!r})")
            continue
        if published.tzinfo is None:
            skipped.append(f"{where}: publication time has no time zone")
            continue
        published = published.astimezone(UTC)
        if published.date() > fetched_on:
            skipped.append(f"{where}: dated after the download ({published.isoformat()})")
            continue
        ident = f"{symbol}-yf-{sid[:12]}"
        if ident in seen:
            skipped.append(f"{where}: the same story twice ({ident})")
            continue
        text = (title if not summary else f"{title}. {summary}")[:MAX_TEXT]
        source = _clean(n.get("source")) or SOURCE_NAME
        fault = evidence_item_fault(
            EvidenceItem(ident, EvidenceKind.NEWS, source, published, text), "the story"
        )
        if fault is not None:
            skipped.append(f"{where}: the analyst would refuse it: {fault}")
            continue
        seen.add(ident)
        story = {
            "id": ident,
            "kind": "news",
            "source": source,
            "published_at": published.isoformat(),
            "text": text,
        }
        out.append((where, story))
    out.sort(key=lambda w: (w[1]["published_at"], w[1]["id"]))
    extra = max(0, len(out) - MAX_EVIDENCE_ITEMS)
    for where, _ in out[:extra]:
        skipped.append(f"{where}: more than {MAX_EVIDENCE_ITEMS} stories; only the newest are kept")
    return [story for _, story in out[extra:]], skipped


def convert_rates(pair: str, raw: Mapping[str, Any], fetched_on: date) -> RateDownload:
    """The data-directory form of one pair's raw response: weekdays before the fetch
    day (its rate is not final), positive, one per day. Raises SourceError when no rate
    is usable; a bad one is dropped and counted."""
    rows, dropped = {}, 0
    for row in raw.get("history") or []:
        try:
            day = date.fromisoformat(row["date"])
            rate = _dec(row.get("close"))
        except (KeyError, TypeError, ValueError, AttributeError):
            dropped += 1
            continue
        if day >= fetched_on or day.weekday() >= 5 or rate is None or rate <= 0 or day in rows:
            dropped += 1
            continue
        try:
            text = _plain(rate, RATE_PLACES)
        except InvalidOperation:  # too many digits to hold at six places: not a rate
            dropped += 1
            continue
        rows[day] = {"date": day.isoformat(), "rate": text}
    if not rows:
        raise SourceError(f"{raw.get('ticker')}: no usable daily rates")
    return RateDownload(pair, [rows[d] for d in sorted(rows)], dropped)


class YahooSource:
    name = PROVIDER

    def __init__(self, calendars, today: date | None = None) -> None:
        self.calendars = calendars
        self.today = today or datetime.now(UTC).date()

    def fetch(self, entry: UniverseEntry, start: date, end: date) -> Download:
        ticker = entry.tickers.get(PROVIDER)
        if not ticker:
            raise SourceError(f"{entry.symbol}: no {PROVIDER} ticker in the universe file")
        raw = fetch_raw(ticker, start, end)
        download = convert(entry, raw, self.today, self.calendars)
        check_settled(raw, download, self.today)
        return download

    def fetch_rates(self, pair: str, start: date, end: date) -> RateDownload:
        return convert_rates(pair, fetch_raw_rates(pair, start, end), self.today)
