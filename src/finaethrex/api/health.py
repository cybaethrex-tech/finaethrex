"""What GET /healthz reports: the code's version, and whether the database opens at the
migration this code expects.

``REVISION`` is filled in by ``git archive`` (``export-subst`` in .gitattributes), so a
release built by scripts/deploy.py reports its commit; a checkout reports the package
version instead.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import nullcontext
from importlib import metadata
from pathlib import Path
from time import monotonic

from finaethrex.store import load_migrations
from finaethrex.store.db import is_memory

REVISION = "$Format:%H$"
TIMEOUT = 3.0  # seconds the whole probe may take before /healthz answers 503
WARN_EVERY = 60.0  # seconds between two warnings about failed probes

logger = logging.getLogger(__name__)
_last_warning: float | None = None
_warning_lock = threading.Lock()


def version() -> str:
    """The commit this release was archived from, or the package version."""
    if not REVISION.startswith("$"):
        return REVISION
    try:
        return metadata.version("finaethrex")
    except metadata.PackageNotFoundError:
        return "unknown"


def expected_migration() -> int:
    return load_migrations()[-1].version


def _migration(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
    return None if row is None else row[0]


def database_ok(
    db_path: str | None, conn: sqlite3.Connection | None, lock: threading.RLock | None = None
) -> bool:
    """True if the database opens and is at the code's latest migration. Never raises.

    A file database is opened afresh, read-only, without ``lock`` or the app's
    connection, so a file that was replaced, removed or left behind by a migration fails
    here even though the app's own connection is still open. Without a file (tests,
    ``:memory:``) the app's connection ``conn`` is read, holding ``lock``."""
    try:
        if db_path is None or is_memory(db_path):
            with lock if lock is not None else nullcontext():
                return _migration(conn) == expected_migration()
        uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        fresh = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            return _migration(fresh) == expected_migration()
        finally:
            fresh.close()
    except Exception:  # a probe: any failure (sqlite, a bad migration folder) is "not ok"
        return False


def warn_failure() -> None:
    """Log a failed probe as a warning, at most once a minute (the checker may poll)."""
    global _last_warning
    with _warning_lock:
        now = monotonic()
        if _last_warning is not None and now - _last_warning < WARN_EVERY:
            return
        _last_warning = now
    logger.warning("healthz: the database is not open at the expected migration")
