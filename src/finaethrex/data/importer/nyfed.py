"""The New York Fed's Markets Data API: SOFR, the dollar cash benchmark.

Free, no key. Its Terms of Use (https://www.newyorkfed.org/privacy/termsofuse) license
use "for your personal or business purposes" and require a notice wherever the data is
presented (:data:`SOFR_NOTICE`, stored with the series).

Two halves: :func:`fetch_text` is the only network code (one request per series, a
generic User-Agent, nothing about the user); :func:`parse_rates` is pure and is what the
offline tests run on a saved response (``tests/fixtures/benchmarks/``).

The CSV has a header row naming ``Effective Date`` (MM/DD/YYYY), ``Rate Type`` and
``Rate (%)``, newest first, one row per US business day. Rows of another rate type and
unusable values are dropped and counted
(:func:`~finaethrex.data.importer.sources.cash_download`).
"""

from __future__ import annotations

import csv
import io
import urllib.request
from datetime import UTC, date, datetime, timedelta

from finaethrex.data.importer.boe import TIMEOUT, USER_AGENT
from finaethrex.data.importer.sources import (
    CashDownload,
    SourceError,
    UniverseEntry,
    cash_download,
)

PROVIDER = "nyfed"
BASE_URL = "https://markets.newyorkfed.org/api/rates/secured"
COLUMNS = ("Effective Date", "Rate Type", "Rate (%)")
# The notice and disclaimer the Terms of Use require with reference rate data, and the
# DTCC Solutions licence note for SOFR from the same section. {publisher} is the legal
# person or company operating the site, filled in at display time from the environment
# (finaethrex.data.benchmarks.notice_text); nothing shows SOFR without it.
SOFR_NOTICE = (
    "The SOFR data is subject to the Terms of Use posted at newyorkfed.org. The New York "
    "Fed is not responsible for publication of the SOFR data by {publisher}, does not "
    "sanction or endorse any particular republication, and has no liability for your use. "
    "SOFR data is calculated using data provided under a license granted to the New York "
    "Fed by DTCC Solutions LLC, an affiliate of The Depository Trust & Clearing "
    "Corporation; Solutions, its affiliates, and third parties from which they obtained "
    "data have no liability for the content of this material. {publisher} is not "
    "affiliated with the New York Fed."
)


def rates_url(code: str, start: date, end: date) -> str:
    """The CSV of the secured rate ``code`` (e.g. sofr) dated start..end (end excluded)."""
    last = end - timedelta(days=1)
    return f"{BASE_URL}/{code}/search.csv?startDate={start.isoformat()}&endDate={last.isoformat()}"


def fetch_text(code: str, start: date, end: date) -> str:
    """The raw CSV text. Network. Raises SourceError for anything it cannot read."""
    request = urllib.request.Request(
        rates_url(code, start, end), headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            return response.read().decode("utf-8")
    except Exception as exc:  # urllib fails in many ways; this series only
        raise SourceError(f"{code}: the New York Fed's API failed: {exc}") from None


def parse_rates(entry: UniverseEntry, text: str, fetched_on: date) -> CashDownload:
    """The benchmarks directory's form of one rate's CSV. Raises SourceError when it is
    not the API's CSV (an error page, say) or has no usable value of that rate."""
    code = entry.tickers.get(PROVIDER, "")
    reader = csv.DictReader(io.StringIO(text))
    if not set(COLUMNS) <= set(reader.fieldnames or ()):
        raise SourceError(f"{code}: the New York Fed sent something other than its CSV")
    return cash_download(
        entry, (_row(r, code) for r in reader), fetched_on, "USD", code, SOFR_NOTICE
    )


def _row(row: dict[str, str], code: str) -> tuple[date | None, str]:
    if (row.get("Rate Type") or "").strip().lower() != code.lower():
        return None, ""
    try:
        day = datetime.strptime((row.get("Effective Date") or "").strip(), "%m/%d/%Y").date()
    except ValueError:
        return None, ""
    return day, (row.get("Rate (%)") or "").strip()


class NyFedSource:
    name = PROVIDER

    def __init__(self, today: date | None = None) -> None:
        self.today = today or datetime.now(UTC).date()

    def fetch_cash(self, entry: UniverseEntry, start: date, end: date) -> CashDownload:
        code = entry.tickers.get(PROVIDER)
        if not code:
            raise SourceError(f"{entry.symbol}: no {PROVIDER} rate code in the universe file")
        return parse_rates(entry, fetch_text(code, start, end), self.today)
