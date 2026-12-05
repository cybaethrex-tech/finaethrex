"""Write downloads as a data directory, all or nothing.

The directory is built beside the target, checked with the same loader the pipeline
uses (:func:`finaethrex.data.files.load_directory`), and only then moved into place. A
download that the pipeline would refuse is never left where the pipeline would read it.
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path

from finaethrex.data.files import (
    BARS_DIR,
    BARS_HEADER,
    EVIDENCE_DIR,
    FUNDAMENTALS,
    MANIFEST,
    load_directory,
)
from finaethrex.data.importer.sources import Download

REPORT = "import_report.json"


def check_download(download: Download) -> None:
    """Raise DataError if this one symbol's data would not load. Run on each download
    before writing, so one bad symbol is skipped instead of failing the directory."""
    tmp = Path(tempfile.mkdtemp(prefix=".check-"))
    try:
        _write([download], tmp)
        load_directory(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_directory(
    downloads: Iterable[Download], out: Path, *, replace: bool, report: dict | None = None
) -> int:
    """Write ``downloads`` to ``out``, with ``report`` as import_report.json; returns
    the number of symbols. Raises DataError (and leaves ``out`` untouched) if the result
    would not load, FileExistsError if ``out`` exists and ``replace`` is false."""
    downloads = sorted(downloads, key=lambda d: d.symbol)
    if not downloads:
        raise ValueError("nothing to write: no symbol was downloaded")
    if out.exists() and not replace:
        raise FileExistsError(f"{out} exists: pass --replace to overwrite it")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        _write(downloads, tmp)
        load_directory(tmp)  # the pipeline's own checks, before anything is replaced
        if report is not None:
            _json(tmp / REPORT, report)
        if out.exists():
            old = out.with_name(f".{out.name}-old")
            shutil.rmtree(old, ignore_errors=True)
            out.rename(old)
            tmp.rename(out)
            shutil.rmtree(old)
        else:
            tmp.rename(out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return len(downloads)


def _write(downloads: list[Download], root: Path) -> None:
    (root / BARS_DIR).mkdir()
    (root / EVIDENCE_DIR).mkdir()
    manifest = {"symbols": {d.symbol: {"name": d.name, "currency": d.currency} for d in downloads}}
    _json(root / MANIFEST, manifest)
    _json(root / FUNDAMENTALS, {d.symbol: d.fundamentals for d in downloads if d.fundamentals})
    for d in downloads:
        with open(root / BARS_DIR / f"{d.symbol}.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=BARS_HEADER, lineterminator="\n")
            w.writeheader()
            w.writerows(d.bars)
        _json(root / EVIDENCE_DIR / f"{d.symbol}.json", d.evidence)


def _json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
