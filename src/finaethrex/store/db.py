"""Connections and numbered migrations.

Migrations are SQL files named ``NNNN_name.sql`` (``0001_initial.sql``), numbered from 1
with no gaps. Each one runs in its own transaction and is recorded in
``schema_migrations`` with the SHA-256 of its text. :func:`migrate` refuses to run if an
applied migration was edited, if the database has migrations this code does not know,
or if the numbering has gaps. A migration file must not contain BEGIN or COMMIT.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from finaethrex.store.codec import encode_ts

MIGRATION_RE = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")

_BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY CHECK (typeof(version) = 'integer' AND version > 0),
    name       TEXT NOT NULL,
    sha256     TEXT NOT NULL CHECK (length(sha256) = 64),
    applied_at TEXT NOT NULL
)
"""


class MigrationError(RuntimeError):
    """The migrations on disk and the database disagree, or a migration failed."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


BUSY_TIMEOUT_MS = 5000


class ConnectionSetupError(RuntimeError):
    """A pragma the store depends on did not take effect."""


def is_memory(path: str | Path) -> bool:
    """True for an in-memory (``:memory:``) or private temporary (``""``) database."""
    return isinstance(path, str) and path in (":memory:", "")


def connect(path: str | Path = ":memory:", *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a connection with the pragmas the store depends on.

    Transactions are explicit (``isolation_level=None``). Foreign keys are enforced, and
    recursive triggers are on so that ``INSERT OR REPLACE`` fires the append-only
    DELETE triggers. Every connection waits up to 5 s for a lock; file databases also
    use WAL so readers do not block the writer. Each setting is read back and checked.
    Does not migrate: call :func:`migrate`.

    ``check_same_thread=False`` lets a connection made on one thread be used on another,
    as a web server does. The caller must then make sure only one thread uses it at a
    time (the dashboard holds a lock around every use).
    """
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=check_same_thread)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        require_pragma(conn, "busy_timeout", BUSY_TIMEOUT_MS)
        if not is_memory(path):
            conn.execute("PRAGMA journal_mode = WAL")
            require_pragma(conn, "journal_mode", "wal")
        check_pragmas(conn)
    except Exception:
        conn.close()
        raise
    return conn


def require_pragma(conn: sqlite3.Connection, name: str, expected: object) -> None:
    actual = conn.execute(f"PRAGMA {name}").fetchone()[0]
    if isinstance(actual, str):
        actual = actual.lower()
    if actual != expected:
        raise ConnectionSetupError(f"PRAGMA {name} is {actual!r}, expected {expected!r}")


def check_pragmas(conn: sqlite3.Connection) -> None:
    for pragma in ("foreign_keys", "recursive_triggers"):
        if conn.execute(f"PRAGMA {pragma}").fetchone()[0] != 1:
            raise MigrationError(f"PRAGMA {pragma} must be ON for this connection")


def load_migrations(source: Traversable | Path | None = None) -> tuple[Migration, ...]:
    """Read migrations from ``source`` (default: the packaged ``migrations`` folder)."""
    root = source if source is not None else resources.files("finaethrex.store") / "migrations"
    found: dict[int, Migration] = {}
    for entry in root.iterdir():
        if not entry.name.endswith(".sql"):
            continue
        match = MIGRATION_RE.fullmatch(entry.name)
        if match is None:
            raise MigrationError(f"migration file {entry.name!r} is not named NNNN_name.sql")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"two migration files have number {version:04d}")
        found[version] = Migration(version, match.group(2), entry.read_text(encoding="utf-8"))
    versions = sorted(found)
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration numbers must run 1..n without gaps, got {versions}")
    return tuple(found[v] for v in versions)


def applied_versions(conn: sqlite3.Connection) -> dict[int, str]:
    """Applied migration version -> recorded SHA-256."""
    conn.execute(_BOOTSTRAP)
    return dict(conn.execute("SELECT version, sha256 FROM schema_migrations").fetchall())


def migrate(
    conn: sqlite3.Connection,
    now: datetime,
    migrations: tuple[Migration, ...] | None = None,
) -> tuple[int, ...]:
    """Apply pending migrations in order; return the versions applied."""
    check_pragmas(conn)
    if conn.in_transaction:
        raise MigrationError("migrate() must not run inside an open transaction")
    applied_at = encode_ts(now, "now")
    migrations = load_migrations() if migrations is None else migrations
    known = {m.version: m for m in migrations}
    applied = applied_versions(conn)

    unknown = sorted(set(applied) - set(known))
    if unknown:
        raise MigrationError(f"database has migrations this code does not know: {unknown}")
    if sorted(applied) != list(range(1, len(applied) + 1)):
        raise MigrationError(f"applied migrations have gaps: {sorted(applied)}")
    for version, sha in applied.items():
        if known[version].sha256 != sha:
            raise MigrationError(
                f"migration {version:04d}_{known[version].name} was edited after it was applied"
            )

    done = []
    for migration in migrations:
        if migration.version in applied:
            continue
        try:
            # executescript leaves the explicit transaction open, so the bookkeeping row
            # below commits atomically with the migration itself.
            conn.executescript("BEGIN;\n" + migration.sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, sha256, applied_at)"
                " VALUES (?, ?, ?, ?)",
                (migration.version, migration.name, migration.sha256, applied_at),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(
                f"migration {migration.version:04d}_{migration.name} failed: {exc}"
            ) from exc
        done.append(migration.version)
    return tuple(done)
