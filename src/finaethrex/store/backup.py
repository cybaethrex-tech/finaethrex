"""Dated, verified copies of the database.

``python -m finaethrex.store.backup --db PATH --dest DIR [--keep 14]`` (also installed as
``finaethrex-backup``) makes one consistent copy of the database at ``PATH`` in ``DIR``,
named ``<stem>-<source id>-<UTC yyyy-mm-ddTHHMMSSZ>.db``, and keeps the newest ``--keep``
copies of that database. The source id (8 hex digits of the hash of its resolved path)
keeps two databases with the same file name apart.

The source is opened read-only and copied with SQLite's online backup API, so the copy is
one consistent snapshot even while the dashboard or the pipeline is writing (WAL mode).
The copy is written to a temporary file in ``DIR`` and checked before it gets its final
name: it must pass ``PRAGMA integrity_check`` and ``PRAGMA foreign_key_check``, and its
highest migration must equal the source's. A copy that fails is deleted and the command
exits non-zero, having added nothing; older copies are only deleted after a new one has
passed, and the new copy is never one of them (if the clock is behind the newest copy,
the line ends with a warning). Files in ``DIR`` that do not match the naming pattern are
never touched.

Each copy gets a ``.json`` sidecar with its size, migration version and the row counts of
the main tables. See docs/backup-and-restore.md for scheduling and restoring.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_KEEP = 14
MAIN_TABLES = ("runs", "proposals", "approvals", "orders", "fills", "account_snapshots")
STAMP_FORMAT = "%Y-%m-%dT%H%M%SZ"


class BackupError(RuntimeError):
    """The backup could not be made, or the copy failed its checks."""


@dataclass(frozen=True)
class BackupResult:
    path: str
    size_bytes: int
    migration_version: int
    row_counts: dict[str, int]
    created_at: str
    source: str
    deleted: tuple[str, ...] = ()
    clock_behind: bool = False

    def line(self) -> str:
        counts = " ".join(f"{name}={count}" for name, count in self.row_counts.items())
        line = (
            f"backup ok: {self.path} size={self.size_bytes} migration={self.migration_version}"
            f" {counts} kept_deleted={len(self.deleted)}"
        )
        if self.clock_behind:
            line += (
                " WARNING: the clock is behind the newest backup; this copy was kept anyway,"
                " check the system clock"
            )
        return line


def source_id(db: Path) -> str:
    """Eight hex digits that tell apart databases with the same file name."""
    return hashlib.sha256(str(db.resolve()).encode()).hexdigest()[:8]


def backup_name_re(stem: str, source: str) -> re.Pattern[str]:
    """The names this tool gives copies of one database (stem + source id), nothing else."""
    return re.compile(
        rf"{re.escape(stem)}-{re.escape(source)}-(\d{{4}}-\d{{2}}-\d{{2}}T\d{{6}}Z)\.db"
    )


def _open_read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _migration_version(conn: sqlite3.Connection) -> int:
    try:
        (version,) = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
    except sqlite3.Error as exc:
        raise BackupError(f"schema_migrations is not readable: {exc}") from exc
    if version is None:
        raise BackupError("schema_migrations is empty")
    return int(version)


def _resolved(path: Path) -> Path:
    """``path`` with symlinks resolved, through its nearest existing ancestor."""
    existing = path
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    return existing.resolve() / path.relative_to(existing)


def inside_git_work_tree(path: Path) -> Path | None:
    """The work tree root that contains ``path`` (or would, once created), if any.

    Checks both the path as written and where its symlinks lead."""
    for start in (path, _resolved(path)):
        for candidate in (start, *start.parents):
            if (candidate / ".git").exists():
                return candidate
    return None


def verify(path: Path, expected_version: int) -> dict[str, int]:
    """Check a copy opens and is sound; return the row counts of the main tables."""
    try:
        conn = _open_read_only(path)
    except sqlite3.Error as exc:
        raise BackupError(f"the copy does not open: {exc}") from exc
    try:
        try:
            integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                raise BackupError(f"integrity_check failed: {'; '.join(integrity[:5])}")
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise BackupError(f"foreign_key_check found {len(broken)} broken reference(s)")
            version = _migration_version(conn)
            if version != expected_version:
                raise BackupError(
                    f"the copy is at migration {version}, the source at {expected_version}"
                )
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_schema")}
            missing = [name for name in MAIN_TABLES if name not in tables]
            if missing:
                raise BackupError(f"the copy has no table {', '.join(missing)}")
            return {
                name: conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in MAIN_TABLES
            }
        except sqlite3.Error as exc:
            raise BackupError(f"the copy could not be read: {exc}") from exc
    finally:
        conn.close()


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove(path: Path) -> None:
    for leftover in (path, Path(f"{path}-journal"), Path(f"{path}-wal"), Path(f"{path}-shm")):
        leftover.unlink(missing_ok=True)


def prune(dest: Path, pattern: re.Pattern[str], new: Path, keep: int) -> tuple[str, ...]:
    """Keep ``new`` and the newest ``keep - 1`` other copies; delete the rest (and sidecars)."""
    others = sorted(
        (
            p
            for p in dest.iterdir()
            if p.is_file() and pattern.fullmatch(p.name) and p.name != new.name
        ),
        key=lambda p: p.name,
        reverse=True,
    )
    deleted = []
    for old in others[keep - 1 :]:
        old.unlink()
        Path(f"{old}.json").unlink(missing_ok=True)
        deleted.append(old.name)
    return tuple(deleted)


def _clear_stale_temps(dest: Path, pattern: re.Pattern[str]) -> None:
    """Delete temp files a killed run of this source left (``.<copy name>[.json].tmp``)."""
    for p in dest.iterdir():
        name = p.name
        if not (name.startswith(".") and name.endswith(".tmp")):
            continue
        inner = name[1:-4].removesuffix(".json")
        if p.is_file() and pattern.fullmatch(inner):
            p.unlink()


def make_backup(
    db: Path,
    dest: Path,
    *,
    keep: int = DEFAULT_KEEP,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BackupResult:
    """Copy ``db`` into ``dest``, verify the copy, then prune old copies."""
    if keep < 1:
        raise BackupError("--keep must be at least 1")
    if not db.is_file():
        raise BackupError(f"no database at {db}")
    dest = dest.expanduser().absolute()
    repo = inside_git_work_tree(dest)
    if repo is not None:
        raise BackupError(
            f"{dest} is inside the git work tree {repo}; keep backups outside it,"
            " e.g. ~/finaethrex-backups/"
        )
    if not dest.exists():
        dest.mkdir(mode=0o700, parents=True)
        dest.chmod(0o700)
    if not dest.is_dir():
        raise BackupError(f"{dest} is not a directory")

    stem = db.stem
    pattern = backup_name_re(stem, source_id(db))
    _clear_stale_temps(dest, pattern)
    newest = max((p.name for p in dest.iterdir() if pattern.fullmatch(p.name)), default=None)
    created = now().astimezone(UTC)
    final = dest / f"{stem}-{source_id(db)}-{created.strftime(STAMP_FORMAT)}.db"
    if final.exists():
        raise BackupError(f"{final} already exists")
    sidecar = Path(f"{final}.json")
    temp = dest / f".{final.name}.tmp"
    temp_sidecar = dest / f".{sidecar.name}.tmp"
    linked = False

    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        try:
            source = _open_read_only(db)
        except sqlite3.Error as exc:
            raise BackupError(f"could not open {db} read-only: {exc}") from exc
        try:
            # The version and the pages come from one read transaction: one snapshot.
            source.execute("BEGIN")
            expected = _migration_version(source)
            copy = sqlite3.connect(temp)
            try:
                source.backup(copy)  # one step, inside the open read transaction
                # The source's WAL flag comes across with the pages; make the copy one file.
                copy.execute("PRAGMA journal_mode = DELETE")
            finally:
                copy.close()
        except sqlite3.Error as exc:
            raise BackupError(f"the copy failed: {exc}") from exc
        finally:
            source.close()
        counts = verify(temp, expected)
        temp.chmod(0o600)
        _fsync(temp)

        result = BackupResult(
            path=str(final),
            size_bytes=temp.stat().st_size,
            migration_version=expected,
            row_counts=counts,
            created_at=created.strftime(STAMP_FORMAT),
            source=str(db.absolute()),
        )
        fd = os.open(temp_sidecar, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            record = asdict(result)
            del record["deleted"], record["clock_behind"]  # known only after pruning
            json.dump(record, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.link(temp, final)  # fails rather than overwrite a copy with the same name
        linked = True
        os.replace(temp_sidecar, sidecar)
        temp.unlink()
        _fsync(dest)
    except BaseException:
        _remove(temp)
        temp_sidecar.unlink(missing_ok=True)
        if linked:
            final.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
        raise

    clock_behind = newest is not None and newest > final.name
    deleted = prune(dest, pattern, final, keep)
    return BackupResult(**{**asdict(result), "deleted": deleted, "clock_behind": clock_behind})


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="finaethrex-backup",
        description="Make a consistent, verified, dated copy of the database.",
    )
    parser.add_argument("--db", type=Path, required=True, help="database to copy (read only)")
    parser.add_argument("--dest", type=Path, required=True, help="folder for the copies")
    parser.add_argument(
        "--keep", type=int, default=DEFAULT_KEEP, help=f"copies to keep (default {DEFAULT_KEEP})"
    )
    args = parser.parse_args(argv)
    try:
        result = make_backup(args.db, args.dest, keep=args.keep)
    except (BackupError, OSError) as exc:
        print(f"backup FAILED: {exc}", file=sys.stderr)
        return 1
    print(result.line())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
