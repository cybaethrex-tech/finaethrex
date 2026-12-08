"""The Bank of England's statistical database: SONIA (series IUDSOIA), a cash benchmark.

Free, no key. Reproduction is under the UK Open Government Licence v3.0, with the
Bank's attribution statement shown beside the figures
(:data:`finaethrex.data.benchmarks.SONIA_ATTRIBUTION`); see
https://www.bankofengland.co.uk/legal ("Bank of England Database").

Two halves, as for Yahoo: :func:`fetch_text` is the only network code (one request per
series, a generic User-Agent, nothing about the user); :func:`parse_series` is pure and
is what the offline tests run on a saved response (``tests/fixtures/benchmarks/``).

The CSV (``CSVF=TN``) is ``DATE,<code>`` then ``01 Oct 2026,3.7331``: percent a year,
one row per London business day. A value dated on or after the fetch day, on a weekend,
repeated, or not plain positive decimal text is dropped and counted.
"""

from __future__ import annotations

import csv
import io
import re
import urllib.request
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

from finaethrex.data.importer.sources import CashDownload, SourceError, UniverseEntry

PROVIDER = "boe"
BASE_URL = "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp"
USER_AGENT = "Mozilla/5.0 (compatible; research-data-client)"
PLAIN_RATE = re.compile(r"(0|[1-9][0-9]*)(\.[0-9]+)?")
TIMEOUT = 30


def series_url(code: str, start: date, end: date) -> str:
    """The CSV of ``code`` dated start..end (end excluded)."""
    query = {
        "csv.x": "yes",
        "Datefrom": f"{start:%d/%b/%Y}",
        "Dateto": f"{end - timedelta(days=1):%d/%b/%Y}",
        "SeriesCodes": code,
        "CSVF": "TN",
        "UsingCodes": "Y",
        "VPD": "Y",
        "VFD": "N",
    }
    return f"{BASE_URL}?{urlencode(query, safe='/')}"


def fetch_text(code: str, start: date, end: date) -> str:
    """The raw CSV text. Network. Raises SourceError for anything it cannot read."""
    request = urllib.request.Request(
        series_url(code, start, end), headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            return response.read().decode("utf-8")
    except Exception as exc:  # urllib fails in many ways; this series only
        raise SourceError(f"{code}: the Bank of England's database failed: {exc}") from None


def parse_series(entry: UniverseEntry, text: str, fetched_on: date) -> CashDownload:
    """The benchmarks directory's form of one series' CSV. Raises SourceError when it is
    not that series (an error page, say) or has no usable value."""
    code = entry.tickers.get(PROVIDER, "")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or [c.strip() for c in rows[0]] != ["DATE", code]:
        raise SourceError(f"{code}: the Bank of England sent something other than its CSV")
    out: dict[date, dict[str, str]] = {}
    dropped = 0
    for row in rows[1:]:
        try:
            day = datetime.strptime(row[0].strip(), "%d %b %Y").date()
            value = row[1].strip()
        except (IndexError, ValueError):
            dropped += 1
            continue
        usable = PLAIN_RATE.fullmatch(value) and value.strip("0.") != ""
        if not usable or day >= fetched_on or day.weekday() >= 5 or day in out:
            dropped += 1
            continue
        out[day] = {"date": day.isoformat(), "rate": value}
    if not out:
        raise SourceError(f"{code}: no usable daily values")
    rows_out = [out[d] for d in sorted(out)]
    return CashDownload(entry.symbol, entry.name, entry.market, "GBP", rows_out, dropped)


class BoeSource:
    name = PROVIDER

    def __init__(self, today: date | None = None) -> None:
        self.today = today or datetime.now(UTC).date()

    def fetch_cash(self, entry: UniverseEntry, start: date, end: date) -> CashDownload:
        code = entry.tickers.get(PROVIDER)
        if not code:
            raise SourceError(f"{entry.symbol}: no {PROVIDER} series code in the universe file")
        return parse_series(entry, fetch_text(code, start, end), self.today)
