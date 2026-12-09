"""Coinbase Exchange's free public market data: no account, no key.

Four GET requests per pair (product, ticker, 24-hour stats, daily candles), a short pause
between them. Use is under Coinbase's Market Data Terms of Use
(https://www.coinbase.com/legal/market_data), which the Exchange API docs say bind anyone
who calls these endpoints; read them before showing the data to anyone else.

:meth:`CoinbaseSource.fetch` turns the responses into a :class:`Snapshot` and refuses any
of an unexpected shape. Candles come newest first as ``[time, low, high, open, close,
volume]`` with ``time`` the UTC day's start; the day still forming (on or after the
fetch's UTC day) is left out.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from finaethrex.data.crypto import Candle, DataUse, FetchError, Snapshot

BASE_URL = "https://api.exchange.coinbase.com"
# Polite and anonymous: says what is calling, nothing about who.
USER_AGENT = "finaethrex-research/0.1 (read-only market data)"
TIMEOUT_SECONDS = 15
DAY_SECONDS = 86400
# How far ahead of our clock the last trade's time may be and still be believed as
# clock skew. Further ahead, it is a bad time and is ignored for the cutoff.
MAX_SKEW = timedelta(minutes=5)


def http_get(url: str) -> Any:
    """GET a public endpoint and parse its JSON. The only network code here."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code} from {url}") from None
    except urllib.error.URLError as exc:
        raise FetchError(f"network error: {exc.reason}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise FetchError(f"{type(exc).__name__} reading {url}") from None


class CoinbaseSource:
    name = "Coinbase Exchange public market data"
    listed_on = "Coinbase"
    # Owner, 9 Dec 2026: no Coinbase market data goes to the screen, the analyst or the
    # server. Its Market Data Terms (coinbase.com/legal/market_data) bar, without written
    # consent, display outside our organisation and "any other purpose related to the
    # research, development, or operation of artificial intelligence technologies".
    use = DataUse.VIEW_ONLY
    public_display = False  # the same terms: not on the public demo (--crypto-public)
    use_note = (
        "view only, not for analysis: Coinbase's Market Data Terms forbid using it for "
        "anything related to operating AI, or showing it outside our organisation, "
        "without Coinbase's written consent"
    )

    def __init__(
        self,
        get: Callable[[str], Any] = http_get,
        pause: float = 0.4,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._get = get
        self._pause = pause
        self._clock = clock

    def _call(self, path: str) -> Any:
        if self._pause:
            time.sleep(self._pause)
        return self._get(BASE_URL + path)

    def fetch(self, pair: str, now: datetime) -> Snapshot:
        product = _object(self._call(f"/products/{pair}"), "product")
        if product.get("id") != pair:
            raise FetchError(f"the product record is not for {pair}")
        if product.get("quote_currency") != "GBP":
            raise FetchError(f"{pair} is quoted in {product.get('quote_currency')}, not GBP")
        if product.get("status") != "online":
            raise FetchError(f"{pair} is {product.get('status')!s} at the exchange, not online")
        if product.get("trading_disabled") is not False:
            raise FetchError(f"{pair} has trading disabled at the exchange")
        ticker = _object(self._call(f"/products/{pair}/ticker"), "ticker")
        stats = _object(self._call(f"/products/{pair}/stats"), "stats")
        raw = self._call(f"/products/{pair}/candles?granularity={DAY_SECONDS}")
        price_time = _time(ticker.get("time"))
        # A day is complete once it is over when the candles have arrived. The last
        # trade's time counts only when it is a little ahead of our clock (skew): then
        # the exchange has moved on. A thin pair's old last trade never drops days that
        # have since finished, and a trade dated far ahead is not believed.
        cutoff = max(now, self._clock()).astimezone(UTC)
        if cutoff < price_time <= cutoff + MAX_SKEW:
            cutoff = price_time
        before = cutoff.date()
        return Snapshot(
            price=_positive(ticker, "price"),
            price_time=price_time,
            open_24h=_positive(stats, "open"),
            high_24h=_positive(stats, "high"),
            low_24h=_positive(stats, "low"),
            volume_24h=_number(stats, "volume"),
            candles=_candles(raw, before),
        )


def _object(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise FetchError(f"the {what} response is not an object")
    return value


def _number(record: dict, key: str) -> Decimal:
    try:
        value = Decimal(str(record[key]))
    except (KeyError, InvalidOperation):
        raise FetchError(f"no usable {key} in the response") from None
    if not value.is_finite() or value < 0:
        raise FetchError(f"no usable {key} in the response")
    return value


def _positive(record: dict, key: str) -> Decimal:
    value = _number(record, key)
    if value <= 0:
        raise FetchError(f"no usable {key} in the response")
    return value


def _time(value: Any) -> datetime:
    """RFC 3339 with up to nanoseconds; Python keeps microseconds."""
    if not isinstance(value, str) or not value.endswith("Z"):
        raise FetchError("no usable time in the ticker")
    head, _, frac = value[:-1].partition(".")
    try:
        micros = int((frac + "000000")[:6]) if frac else 0
        return datetime.fromisoformat(head).replace(tzinfo=UTC, microsecond=micros)
    except ValueError:
        raise FetchError("no usable time in the ticker") from None


def _candles(raw: Any, before: date) -> tuple[Candle, ...]:
    """The complete days, oldest first: those before ``before``."""
    if not isinstance(raw, list):
        raise FetchError("the candles response is not a list")
    out: dict = {}
    seen: set[date] = set()
    for row in raw:
        try:
            t, low, high, open_, close, volume = row
            day = datetime.fromtimestamp(int(t), UTC)
            prices = [Decimal(str(v)) for v in (open_, high, low, close)]
            vol = Decimal(str(volume))
        except (TypeError, ValueError, InvalidOperation, OverflowError, OSError):
            raise FetchError(f"a candle has the wrong shape: {str(row)[:80]}") from None
        o, h, lo, c = prices
        if day.time() != datetime.min.time() or not all(p.is_finite() and p > 0 for p in prices):
            raise FetchError(f"a candle is not a daily bar: {str(row)[:80]}")
        if not (lo <= min(o, c) and h >= max(o, c)) or not vol.is_finite() or vol < 0:
            raise FetchError(f"a candle's high and low do not hold its prices: {str(row)[:80]}")
        if day.date() in seen:
            raise FetchError(f"the candles give {day.date()} twice")
        seen.add(day.date())
        if day.date() < before:
            out[day.date()] = Candle(day.date(), o, h, lo, c, vol)
    return tuple(out[d] for d in sorted(out))
