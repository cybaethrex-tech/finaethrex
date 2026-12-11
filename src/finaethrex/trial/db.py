"""The trial database: a copy of the real one, marked so the trial can only ever run on it.

The copy is made with SQLite's backup API (a plain file copy could miss rows still in
the write-ahead log) and is the whole database, unchanged: the store forbids deleting
snapshots, orders, approvals and fills. The trial's account never reads those rows.

A trial database carries two marks, and the trial refuses a database without both:

- ``PRAGMA application_id`` set to :data:`TRIAL_APPLICATION_ID`. Nothing in the store
  reads or sets it; a real database has 0.
- A marker file beside it (``<name>.trial.json``) recording when and from what the copy
  was made, its hash at creation (for audit only: every trial run writes to it after),
  and the last run id copied from the real database. Runs after that one are the
  trial's own.

A stop file beside it (``<name>.trial-stopped``) means the trial stopped early: the
runner refuses every paid run while it exists. Only the owner removes it, by hand.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from finaethrex.store import Store, connect
from finaethrex.store.db import BUSY_TIMEOUT_MS

# "FTRL" in ASCII: a finaethrex trial database. A real database has 0.
TRIAL_APPLICATION_ID = 0x4654524C
MARKER_KIND = "finaethrex-trial"
MARKER_SUFFIX = ".trial.json"
STOP_SUFFIX = ".trial-stopped"
CLOSED_SUFFIX = ".trial-closed"


class TrialRefused(RuntimeError):
    """The trial will not run: nothing was written."""


@dataclass(frozen=True)
class Marker:
    created_at: str
    source: str
    sha256_at_creation: str
    last_copied_run_id: int  # runs after this one are the trial's own


def marker_path(db: Path) -> Path:
    return db.with_name(db.name + MARKER_SUFFIX)


def stop_path(db: Path) -> Path:
    return db.with_name(db.name + STOP_SUFFIX)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def application_id(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA application_id").fetchone()[0]


def create_trial_db(real: Path, dest: Path, *, now: datetime) -> Marker:
    """Copy ``real`` to ``dest`` and mark the copy as a trial database. Refuses to
    overwrite anything, and refuses a source that is itself a trial database."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    real, dest = Path(real), Path(dest)
    if not real.is_file():
        raise TrialRefused(f"no database at {real}")
    for path in (dest, marker_path(dest), stop_path(dest), closed_path(dest)):
        if path.exists():
            raise TrialRefused(f"{path} exists: a trial database is never overwritten")
    source = _read_only(real)
    try:
        if application_id(source) == TRIAL_APPLICATION_ID:
            raise TrialRefused(f"{real} is itself a trial database")
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Created here, empty and private, or not at all: never another's file.
        os.close(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        made: list[Path] = [dest]
        try:
            target = sqlite3.connect(dest)
            try:
                source.backup(target)
                target.execute(f"PRAGMA application_id = {TRIAL_APPLICATION_ID}")
                target.commit()
                last = target.execute("SELECT COALESCE(MAX(id), 0) FROM runs").fetchone()[0]
            finally:
                target.close()
            marker = Marker(
                created_at=now.astimezone(UTC).isoformat(),
                source=str(real.resolve()),
                sha256_at_creation=_sha256(dest),
                last_copied_run_id=last,
            )
            data = {"kind": MARKER_KIND, **marker.__dict__}
            fd = os.open(marker_path(dest), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            made.append(marker_path(dest))
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2, sort_keys=True)
                f.write("\n")
        except BaseException:
            # Only what this call made: the copy (and SQLite's side files for it, which
            # cannot predate it: the copy did not exist) and the marker.
            for path in made:
                path.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm", "-journal"):
                dest.with_name(dest.name + suffix).unlink(missing_ok=True)
            raise
    finally:
        source.close()
    return marker


def read_marker(db: Path) -> Marker:
    path = marker_path(db)
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise TrialRefused(
            f"{db} has no trial marker ({path.name}): not a trial database"
        ) from None
    except (OSError, ValueError) as exc:
        raise TrialRefused(f"{path} cannot be read: {exc}") from exc
    if not isinstance(data, dict) or data.get("kind") != MARKER_KIND:
        raise TrialRefused(f"{path} is not a trial marker")
    try:
        marker = Marker(
            created_at=data["created_at"],
            source=data["source"],
            sha256_at_creation=data["sha256_at_creation"],
            last_copied_run_id=data["last_copied_run_id"],
        )
    except KeyError as exc:
        raise TrialRefused(f"{path} lacks {exc}") from exc
    if type(marker.last_copied_run_id) is not int or marker.last_copied_run_id < 0:
        raise TrialRefused(f"{path}: last_copied_run_id must be a whole number")
    return marker


def open_trial_db(db: Path) -> tuple[Store, Marker]:
    """The trial database's store and marker. Refuses (TrialRefused) any database not
    created as a trial database, before anything is written to it."""
    db = Path(db)
    if not db.is_file():
        raise TrialRefused(f"no database at {db}")
    marker = read_marker(db)
    path = db.resolve()
    probe = _read_only(path)  # read-only: nothing is written to a database refused here
    try:
        found = application_id(probe)
    finally:
        probe.close()
    if found != TRIAL_APPLICATION_ID:
        raise TrialRefused(f"{db} is not marked as a trial database (application_id {found})")
    conn = connect(str(path))
    if application_id(conn) != TRIAL_APPLICATION_ID:  # the same file, still marked
        conn.close()
        raise TrialRefused(f"{db} changed while it was opened")
    return Store(conn), marker


def open_trial_db_read_only(db: Path) -> tuple[Store, Marker]:
    """The trial database for reading only (the Trial page), checked as
    :func:`open_trial_db` checks it. The connection cannot write: a run on the timer may
    be writing at the same time, and the page must never change the trial."""
    db = Path(db)
    if not db.is_file():
        raise TrialRefused(f"no database at {db}")
    marker = read_marker(db)
    conn = sqlite3.connect(
        db.resolve().as_uri() + "?mode=ro",
        uri=True,
        isolation_level=None,
        check_same_thread=False,
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        found = application_id(conn)
        if found != TRIAL_APPLICATION_ID:
            raise TrialRefused(f"{db} is not marked as a trial database (application_id {found})")
        return Store(conn), marker
    except BaseException:
        conn.close()
        raise


def closed_path(db: Path) -> Path:
    """Beside the database itself, whatever path or link names it: a close through one
    name is seen through every other."""
    real = Path(db).resolve()
    return real.with_name(real.name + CLOSED_SUFFIX)


@contextmanager
def trial_lock(db: Path):
    """One run (or close) at a time on a trial database: a lock file beside it."""
    lock = db.with_name(db.name + ".trial-lock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TrialRefused("another trial run is in progress") from None
        yield
    finally:
        os.close(fd)


def close_trial(db: Path, *, reason: str, starting_cash: Decimal, now: datetime) -> Path:
    """Mark a trial closed, once, beside its database: the reason, its starting cash (the
    config moves on to the next trial) and the time. The database and every record stay;
    no run of any kind is made on a closed trial again. Refused while a run is in
    progress. The file appears whole or not at all."""
    db = Path(db)
    if not reason.strip():
        raise TrialRefused("closing a trial needs a reason")
    if not (starting_cash.is_finite() and starting_cash > 0):
        raise TrialRefused(f"the starting cash must be above 0, got {starting_cash}")
    store, _ = open_trial_db_read_only(db)  # refuses a database that is not a trial
    store.conn.close()
    path = closed_path(db)
    with trial_lock(db.resolve()):
        if path.exists():
            raise TrialRefused(f"{db} is already closed ({path.name})")
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(
                    {
                        "closed_at": now.isoformat(),
                        "reason": reason.strip(),
                        "starting_cash": str(starting_cash),
                    },
                    f,
                    indent=1,
                )
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, path)  # whole, and never over another's file
            except FileExistsError:
                raise TrialRefused(f"{db} is already closed ({path.name})") from None
        finally:
            tmp.unlink(missing_ok=True)
    return path


def read_closed(db: Path) -> dict | None:
    """The closed file, checked: a damaged one is refused, never guessed."""
    path = closed_path(db)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise TrialRefused(f"the closed file {path.name} cannot be read: {exc!r}") from None
    try:
        record = {
            "closed_at": datetime.fromisoformat(data["closed_at"]),
            "reason": str(data["reason"]),
            "starting_cash": Decimal(data["starting_cash"]),
        }
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise TrialRefused(f"the closed file {path.name} cannot be read: {exc!r}") from None
    cash = record["starting_cash"]
    if record["closed_at"].tzinfo is None or not (cash.is_finite() and cash > 0):
        raise TrialRefused(f"the closed file {path.name} cannot be read: bad values")
    return record


def check_not_closed(db: Path) -> None:
    path = closed_path(Path(db))
    if path.exists():
        raise TrialRefused(
            f"this trial is closed ({path.name} exists): start runs on the current trial's database"
        )


def check_not_stopped(db: Path) -> None:
    stop = stop_path(Path(db))
    if stop.exists():
        raise TrialRefused(
            f"the trial stopped early ({stop.name} exists): no paid run until the owner "
            "removes it by hand"
        )
