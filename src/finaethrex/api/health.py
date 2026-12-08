"""What GET /healthz reports: the code's version, and whether the database opens at the
migration this code expects.

``REVISION`` is filled in by ``git archive`` (``export-subst`` in .gitattributes), so a
release built by scripts/deploy.py reports its commit; a checkout reports the package
version instead.
"""

from __future__ import annotations

import sqlite3
from importlib import metadata
from pathlib import Path

from finaethrex.store import load_migrations
from finaethrex.store.db import is_memory

REVISION = "$Format:%H$"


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


def database_ok(db_path: str | None, conn: sqlite3.Connection) -> bool:
    """True if the database opens and is at the code's latest migration.

    A file database is opened afresh, read-only, so a file that was replaced, removed or
    left behind by a migration fails here even though the app's own connection is still
    open. Without a file (tests, ``:memory:``) the app's connection is read."""
    try:
        if db_path is None or is_memory(db_path):
            return _migration(conn) == expected_migration()
        uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        fresh = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            return _migration(fresh) == expected_migration()
        finally:
            fresh.close()
    except sqlite3.Error:
        return False
