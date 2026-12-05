"""The dashboard's data source.

The dashboard runs for days while the pipeline refreshes the data directory, so a
:class:`FileDataProvider` read once would go on showing the old prices under the new
run's date. :class:`DashboardDataSource` checks the directory at the start of each
request (one ``stat`` per file) and reads it again when anything has changed. Its cache
of as_of cuts is bounded, as each run date the dashboard shows would otherwise keep a
full copy of the data.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path

from finaethrex.analyst.models import EvidenceItem, FundamentalsSnapshot
from finaethrex.data.files import BARS_DIR, EVIDENCE_DIR, FUNDAMENTALS, MANIFEST, FileDataProvider
from finaethrex.screener.models import Bar, Instrument

MAX_CUTS = 4

Fingerprint = tuple[tuple[str, int, int], ...]


def fingerprint(root: Path) -> Fingerprint:
    """(path, mtime_ns, size) for every file the provider reads; missing files are left out."""
    paths = [root / MANIFEST, root / FUNDAMENTALS]
    for sub in (BARS_DIR, EVIDENCE_DIR):
        try:
            paths.extend(sorted((root / sub).iterdir()))
        except OSError:
            pass
    out = []
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        out.append((str(path.relative_to(root)), st.st_mtime_ns, st.st_size))
    return tuple(out)


class DashboardDataSource:
    """A data provider over a directory that is read again when the directory changes."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._seen: Fingerprint | None = None
        self.current = FileDataProvider(self.root, max_cuts=MAX_CUTS)

    def refresh(self) -> None:
        """Called once per request: start again from the files if any of them changed."""
        seen = fingerprint(self.root)
        if seen != self._seen:
            self._seen = seen
            self.current = FileDataProvider(self.root, max_cuts=MAX_CUTS)

    def name(self, symbol: str) -> str:
        return self.current.name(symbol)

    def currency(self, symbol: str) -> str:
        return self.current.currency(symbol)

    def bars(self, symbols: Iterable[str], as_of: date) -> dict[str, tuple[Bar, ...]]:
        return self.current.bars(symbols, as_of)

    def universe(self, as_of: date) -> tuple[Instrument, ...]:
        return self.current.universe(as_of)

    def fundamentals(self, symbol: str, as_of: date) -> tuple[FundamentalsSnapshot, ...]:
        return self.current.fundamentals(symbol, as_of)

    def evidence(self, symbol: str, as_of: date) -> tuple[EvidenceItem, ...]:
        return self.current.evidence(symbol, as_of)
