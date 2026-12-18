"""Put a backup of the trial back (docs/trial-server.md, section 8).

A backup is the pair ``deploy/trial-server/backup.sh`` makes under the trial's lock: a
checked copy of the database, and beside it ``<copy>.state.tgz`` with the small files that
belong to it (the marker, the last report's date, any stop file).

The trial is always left stopped: paid runs made after the copy are not in it, so the
budget would not count them. The stop file keeps every reason found, in the trial's
folder, in the archive and, with no live trial, in the set-aside folders.

It can be cut short at any moment and run again:

1. The whole replacement is prepared and checked in a folder of its own.
2. Every live file gets a second name (a hard link) in a set-aside folder. Nothing that
   was there is ever deleted.
3. The stop file goes in before anything is taken away; it is never missing after that.
4. The old names are removed, the database's first; the new files go in, the database
   last. Cut short in between, there is no database, so no run of any kind.

A database that is missing from the start (a deleted file, a rebuilt server) is the same
case with less to set aside. A closed trial is refused while its database is there; a lost
one can be restored, and comes back closed.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from finaethrex.store.backup import source_id
from finaethrex.store.codec import encode_ts
from finaethrex.trial.db import (
    CLOSED_SUFFIX,
    MARKER_SUFFIX,
    STOP_SUFFIX,
    TrialRefused,
    closed_path,
    open_trial_db_read_only,
    trial_lock,
)
from finaethrex.trial.record import RESTORED

STATE_SUFFIX = ".state.tgz"
LOCK_SUFFIX = ".trial-lock"
# What reading a damaged backup can raise.
UNREADABLE = (OSError, EOFError, sqlite3.Error, tarfile.TarError, zlib.error, ValueError)
MAX_STATE_BYTES = 1 << 20  # unpacked; the state files are a few hundred bytes each


@dataclass(frozen=True)
class Restored:
    set_aside: Path | None  # None: there was nothing to set aside
    reasons: tuple[str, ...]  # why the trial is stopped, the restore last


def restore_trial(db: Path, copy: Path, *, now: datetime) -> Restored:
    """Replace the trial database ``db`` with the backup ``copy`` and its state files.
    Refuses (TrialRefused, nothing changed) while a run is in progress, on a closed
    trial that is still there, or with a backup that is not whole."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if Path(db).is_symlink():  # its stop file would be looked for beside the link
        raise TrialRefused(f"{db} is a link: give the database itself. Nothing changed")
    db, copy = Path(db).resolve(), Path(copy).resolve()
    folder = db.parent
    if not folder.is_dir():
        raise TrialRefused(f"no folder {folder}: nothing changed")
    if folder.stat().st_uid != os.geteuid():
        raise TrialRefused(f"{folder} is another user's: run this as that user. Nothing changed")
    if copy == db:
        raise TrialRefused("the copy is the trial's own database: nothing changed")
    for path in (copy, _beside(copy, STATE_SUFFIX)):
        if not path.is_file():
            raise TrialRefused(f"no {path}: nothing changed")
    with trial_lock(db):
        if _is_live(db) and closed_path(db).exists():
            raise TrialRefused("the trial is closed, and stays closed: nothing changed")
        for left in folder.glob(f".restoring-{source_id(db)}-*"):  # a killed restore's
            shutil.rmtree(left)
        new = Path(tempfile.mkdtemp(prefix=f".restoring-{source_id(db)}-", dir=folder))
        try:
            try:
                reasons = _prepare(new, db, copy, now)
                aside = _set_aside(db, now)
            except (
                OSError,
                EOFError,
                sqlite3.Error,
                tarfile.TarError,
                zlib.error,
                ValueError,
            ) as exc:
                raise TrialRefused(f"{exc}: nothing changed") from exc
            except TrialRefused as exc:
                raise TrialRefused(f"{exc}: nothing changed") from exc
            try:
                _swap(new, db)
            except OSError as exc:
                where = "" if aside is None else f" What was there is in {aside}."
                raise TrialRefused(
                    f"the restore was cut short: {exc}. Run it again.{where}"
                ) from exc
        finally:
            shutil.rmtree(new, ignore_errors=True)
    return Restored(aside, reasons)


def _beside(db: Path, suffix: str) -> Path:
    return db.with_name(db.name + suffix)


def _is_live(db: Path) -> bool:
    """Whether there is a trial here to lose: a database, not empty, with its marker. A
    damaged one counts."""
    return db.is_file() and db.stat().st_size > 0 and _beside(db, MARKER_SUFFIX).exists()


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _live_files(db: Path) -> list[Path]:
    """The database first, then SQLite's side files and the trial's, never the lock."""
    own = (f"{db.name}-", f"{db.name}.trial")
    rest = sorted(
        p
        for p in db.parent.iterdir()
        if p.name.startswith(own) and p.name != db.name + LOCK_SUFFIX and not p.is_dir()
    )
    return [db, *rest] if db.exists() else rest


def _prepare(new: Path, db: Path, copy: Path, now: datetime) -> tuple[str, ...]:
    """The whole replacement in ``new``, checked as a run checks it; its stop reasons."""
    # Unpacked whole first, which checks its checksum: tarfile takes a damaged entry for the
    # end of the archive, and a stop file after it would be lost without a word.
    with gzip.open(_beside(copy, STATE_SUFFIX)) as f:
        state = f.read(MAX_STATE_BYTES + 1)
    if len(state) > MAX_STATE_BYTES:
        raise TrialRefused(f"{copy.name}{STATE_SUFFIX} is too large to be the state files")
    with tarfile.open(fileobj=io.BytesIO(state), mode="r:") as tar:
        for member in tar:
            name = member.name.removeprefix("./")
            if (
                not member.isfile()
                or "/" in name
                or not name.startswith(f"{db.name}.trial")
                or name.endswith(LOCK_SUFFIX)
            ):
                raise TrialRefused(f"{copy.name}{STATE_SUFFIX} holds {member.name!r}")
            _write(new / name, tar.extractfile(member).read())
    if not _beside(new / db.name, MARKER_SUFFIX).exists():
        raise TrialRefused(f"{copy.name}{STATE_SUFFIX} holds no trial marker")
    with copy.open("rb") as src, _create(new / db.name) as dest:
        shutil.copyfileobj(src, dest)
        dest.flush()
        os.fsync(dest.fileno())
    store, _ = open_trial_db_read_only(new / db.name)  # refuses one that is not a trial's
    try:
        found = [r[0] for r in store.conn.execute("PRAGMA integrity_check")]
    finally:
        store.conn.close()
    if found != ["ok"]:
        raise TrialRefused(f"{copy} is damaged: {'; '.join(found[:3])}")

    stops = [_beside(db, STOP_SUFFIX), _beside(new / db.name, STOP_SUFFIX)]
    if not _is_live(db):
        # Files put away with a lost database, by hand or by an earlier restore: the trial
        # keeps their stop reasons, and one that was closed comes back closed.
        stops += sorted(db.parent.glob(f"set-aside-*/{db.name}{STOP_SUFFIX}"))
        closed = [p for p in (closed_path(db),) if p.exists()]
        closed += sorted(db.parent.glob(f"set-aside-*/{db.name}{CLOSED_SUFFIX}"), reverse=True)
        kept = _beside(new / db.name, CLOSED_SUFFIX)
        if closed and not kept.exists():  # the archive's own, if it has one, is the same
            _write(kept, closed[0].read_bytes())
    reasons = (*_reasons(stops), RESTORED)
    stop = {"stopped_at": encode_ts(now, "now"), "reasons": list(reasons)}
    path = _beside(new / db.name, STOP_SUFFIX)
    path.unlink(missing_ok=True)
    _write(path, json.dumps(stop, indent=1).encode())
    _sync(new)
    return reasons


def _reasons(stops: Iterable[Path]) -> tuple[str, ...]:
    """Every reason in these stop files once, but the restore's own. One that cannot be
    read is a reason too: it is never dropped."""
    found: dict[str, None] = {}
    for path in stops:
        if not path.exists():
            continue
        try:
            listed = json.loads(path.read_text())["reasons"]
            if not isinstance(listed, list) or not all(isinstance(r, str) for r in listed):
                raise ValueError("its reasons are not a list of sentences")
            if not listed:
                raise ValueError("it gives no reason")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            listed = [f"an earlier stop file could not be read ({type(exc).__name__}: {exc})"]
        found.update(dict.fromkeys(listed))
    found.pop(RESTORED, None)
    return tuple(found)


def _create(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _write(path: Path, data: bytes) -> None:
    with _create(path) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _set_aside(db: Path, now: datetime) -> Path | None:
    """A second name for every live file, in a folder of its own."""
    files = _live_files(db)
    if not files:
        return None
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    aside = Path(tempfile.mkdtemp(prefix=f"set-aside-{stamp}-", dir=db.parent))
    try:
        for path in files:
            os.link(path, aside / path.name, follow_symlinks=False)
        _sync(aside)
        _sync(db.parent)
    except OSError:
        shutil.rmtree(aside)  # second names only: the files themselves are in place
        raise
    return aside


def _swap(new: Path, db: Path) -> None:
    stop = _beside(db, STOP_SUFFIX)
    os.replace(new / stop.name, stop)
    _sync(db.parent)
    for path in _live_files(db):
        if path != stop:
            path.unlink()
    _sync(db.parent)
    for path in sorted(new.glob(f"{db.name}.trial*")):
        os.replace(path, db.with_name(path.name))
    _sync(db.parent)
    os.replace(new / db.name, db)
    _sync(db.parent)
