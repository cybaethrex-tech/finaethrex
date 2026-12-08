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
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from finaethrex.data.benchmarks import BENCHMARKS_DIR
from finaethrex.data.files import (
    BARS_DIR,
    BARS_HEADER,
    EVIDENCE_DIR,
    FUNDAMENTALS,
    FX_DIR,
    MANIFEST,
    RATES_HEADER,
    load_directory,
    load_rates,
)
from finaethrex.data.importer.sources import Download, RateDownload
from finaethrex.data.provider import DataError
from finaethrex.data.quality import QUALITY

LOCK_SUFFIX = ".import-lock"


class ImportLocked(RuntimeError):
    """Another import is writing the same data directory."""


@contextmanager
def data_lock(data: Path) -> Iterator[None]:
    """Hold the data directory's import lock, or raise ImportLocked at once. The screened
    import and the benchmarks import both take it, so their swaps never race. The lock
    file sits beside the directory (``.<name>.import-lock``), not inside it: the swap
    renames the directory, and a lock inside would move with the old copy. It is never
    deleted (deleting a lock file lets two holders lock different files)."""
    try:
        import fcntl
    except ImportError:
        raise ImportLocked("the import lock needs a POSIX system (fcntl); none here") from None
    data = Path(data).resolve()  # one lock however the directory is named (".", a symlink)
    path = data.parent / f".{data.name}{LOCK_SUFFIX}"
    data.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ImportLocked(
                f"another import is writing {data}; nothing written: try again when it ends"
            ) from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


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
    downloads: Iterable[Download],
    out: Path,
    *,
    replace: bool,
    report: dict | None = None,
    warn: Callable[[str], None] = lambda message: None,
    rates: Iterable[RateDownload] = (),
) -> int:
    """Write ``downloads`` and ``rates`` to ``out``, with ``report`` as quality.json; returns
    the number of symbols. Raises DataError (and leaves ``out`` untouched) if the result
    would not load, FileExistsError if ``out`` exists and ``replace`` is false.

    The new directory is built beside ``out`` and swapped in. If anything fails or is
    interrupted during the swap, the previous ``out`` is put back. Once the new data is
    in place, a failure to delete the previous copy is passed to ``warn``, not raised:
    the download succeeded. A copy left beside ``out`` by an earlier run is never
    deleted, because it may be the only good one. ``out/benchmarks/`` (written by
    :mod:`finaethrex.data.importer.benchmarks`) is copied into the new directory. The
    whole build, check, copy and swap holds :func:`data_lock`: ImportLocked if another
    import holds it."""
    out = Path(out).resolve()  # swap the real directory, never a symlink to it
    downloads = sorted(downloads, key=lambda d: d.symbol)
    if not downloads:
        raise ValueError("nothing to write: no symbol was downloaded")
    if out.exists() and not replace:
        raise FileExistsError(f"{out} exists: pass --replace to overwrite it")
    out.parent.mkdir(parents=True, exist_ok=True)
    with data_lock(out):  # one import at a time, from the build through the swap
        fresh = Path(tempfile.mkdtemp(prefix=f".{out.name}.new-", dir=out.parent))
        old = None
        try:
            _write(downloads, fresh)
            _write_rates(list(rates), fresh)
            load_directory(fresh)  # the pipeline's own checks, before anything is replaced
            _, rate_errors = load_rates(fresh)
            if rate_errors:
                raise DataError("; ".join(rate_errors.values()))
            if report is not None:
                _json(fresh / QUALITY, report)
            if (out / BENCHMARKS_DIR).is_dir():  # fetched separately, never screened: kept
                shutil.copytree(out / BENCHMARKS_DIR, fresh / BENCHMARKS_DIR, symlinks=True)
            if out.exists():
                old = Path(tempfile.mkdtemp(prefix=f".{out.name}.old-", dir=out.parent))
                old.rmdir()  # only its unique name is wanted
                out.rename(old)
            fresh.rename(out)
        except BaseException:
            if old is not None and old.exists() and not out.exists():
                old.rename(out)  # put the previous copy back
            shutil.rmtree(fresh, ignore_errors=True)
            raise
    if old is not None:
        try:
            shutil.rmtree(old)
        except OSError as exc:
            warn(f"the new data is in place, but the previous copy {old} could not be "
                 f"deleted ({exc}); remove it yourself")  # fmt: skip
    return len(downloads)


def _write(downloads: list[Download], root: Path) -> None:
    (root / BARS_DIR).mkdir()
    (root / EVIDENCE_DIR).mkdir()
    manifest = {
        "symbols": {
            d.symbol: {"name": d.name, "currency": d.currency, "market": d.market}
            for d in downloads
        }
    }
    _json(root / MANIFEST, manifest)
    _json(root / FUNDAMENTALS, {d.symbol: d.fundamentals for d in downloads if d.fundamentals})
    for d in downloads:
        with open(root / BARS_DIR / f"{d.symbol}.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=BARS_HEADER, lineterminator="\n")
            w.writeheader()
            w.writerows(d.bars)
        _json(root / EVIDENCE_DIR / f"{d.symbol}.json", d.evidence)


def _write_rates(rates: list[RateDownload], root: Path) -> None:
    if not rates:
        return
    (root / FX_DIR).mkdir()
    for r in rates:
        with open(root / FX_DIR / f"{r.pair}.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=RATES_HEADER, lineterminator="\n")
            w.writeheader()
            w.writerows(r.rows)


def _json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
