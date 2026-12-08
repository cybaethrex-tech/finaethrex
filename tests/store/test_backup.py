"""The backup command: consistent, verified, dated copies; never writes to the source."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from finaethrex.store import Store, connect, migrate
from finaethrex.store import backup as backup_module
from finaethrex.store.backup import BackupError, backup_name_re, main, make_backup
from tests.store.helpers import T0, build_proposal


def clock(start=T0):
    """A fake clock that moves on one day per call."""
    state = {"t": start}

    def now():
        current = state["t"]
        state["t"] = current + timedelta(days=1)
        return current

    return now


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "src" / "finaethrex-real.db"
    path.parent.mkdir()
    conn = connect(path)
    migrate(conn, T0)
    store = Store(conn)
    build_proposal(store)
    store.start_run(T0)
    conn.close()
    return path


def dump(path: Path) -> list[str]:
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def copies(dest: Path, stem: str = "finaethrex-real") -> list[Path]:
    pattern = backup_name_re(stem)
    return sorted(p for p in dest.iterdir() if pattern.fullmatch(p.name))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_copy_matches_the_source_and_records_what_is_in_it(source, tmp_path):
    dest = tmp_path / "backups"
    result = make_backup(source, dest, now=clock())

    copy = Path(result.path)
    assert copy.name == "finaethrex-real-2026-11-23T090000Z.db"
    assert dump(copy) == dump(source)
    assert result.row_counts["runs"] == 2
    assert result.row_counts["proposals"] == 1
    assert set(result.row_counts) == set(backup_module.MAIN_TABLES)
    sidecar = json.loads(Path(f"{copy}.json").read_text())
    assert sidecar["size_bytes"] == copy.stat().st_size
    assert sidecar["migration_version"] == result.migration_version
    assert sidecar["row_counts"] == result.row_counts
    # One self-contained file: no WAL or journal left beside it, and no temp file.
    assert sorted(p.name for p in dest.iterdir()) == [copy.name, f"{copy.name}.json"]


def test_the_copy_is_at_the_sources_migration_version(source, tmp_path):
    conn = connect(source)
    (expected,) = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
    conn.close()
    result = make_backup(source, tmp_path / "backups", now=clock())
    assert result.migration_version == expected


def test_a_copy_taken_during_a_write_is_one_consistent_snapshot(source, tmp_path):
    writer = connect(source)
    writer.execute("PRAGMA wal_autocheckpoint = 0")  # keep committed frames in the WAL
    Store(writer).start_run(T0)  # committed, still only in the WAL
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO runs (started_at, status) SELECT started_at, status FROM runs")
    try:
        assert Path(f"{source}-wal").stat().st_size > 0
        result = make_backup(source, tmp_path / "backups", now=clock())
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    # The committed run (in the WAL) is in the copy; the uncommitted rows are not.
    assert result.row_counts["runs"] == 3


def test_keeps_exactly_the_newest_copies_and_nothing_else_is_touched(source, tmp_path):
    dest = tmp_path / "backups"
    dest.mkdir(mode=0o700)
    unrelated = [
        dest / "notes.txt",
        dest / "finaethrex-2026-01-01T000000Z.db",  # another database's copy
        dest / "finaethrex-real-old.db",  # not this tool's naming
    ]
    for path in unrelated:
        path.write_text("keep me")
    now = clock()
    for _ in range(16):
        result = make_backup(source, dest, now=now)

    kept = copies(dest)
    assert len(kept) == 14
    assert kept[-1].name == Path(result.path).name
    assert kept[0].name == "finaethrex-real-2026-11-25T090000Z.db"  # the two oldest went
    assert all(Path(f"{p}.json").exists() for p in kept)
    assert len(list(dest.glob("*.json"))) == 14
    assert all(p.read_text() == "keep me" for p in unrelated)
    assert len(result.deleted) == 1


def test_keep_is_configurable_from_the_command_line(source, tmp_path, capsys):
    dest = tmp_path / "backups"
    now = clock()
    for _ in range(4):
        make_backup(source, dest, keep=2, now=now)
    assert len(copies(dest)) == 2
    assert main(["--db", str(source), "--dest", str(dest), "--keep", "2"]) == 0
    assert capsys.readouterr().out.startswith("backup ok: ")
    assert len(copies(dest)) == 2


def test_a_failed_check_keeps_older_copies_and_exits_non_zero(
    source, tmp_path, monkeypatch, capsys
):
    dest = tmp_path / "backups"
    now = clock()
    for _ in range(3):
        make_backup(source, dest, now=now)
    before = {p.name: sha(p) for p in dest.iterdir()}

    real_verify = backup_module.verify

    def corrupt_then_verify(path, expected):
        data = bytearray(path.read_bytes())
        page = 4096
        data[page : page * 3] = b"\xff" * (page * 2)  # wreck the second and third pages
        path.write_bytes(bytes(data))
        return real_verify(path, expected)

    monkeypatch.setattr(backup_module, "verify", corrupt_then_verify)
    assert main(["--db", str(source), "--dest", str(dest), "--keep", "1"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("backup FAILED: ")

    assert {p.name: sha(p) for p in dest.iterdir()} == before  # nothing deleted or left over


def test_the_check_rejects_a_copy_at_another_migration_or_not_a_database(source, tmp_path):
    result = make_backup(source, tmp_path / "backups", now=clock())
    copy = Path(result.path)
    assert backup_module.verify(copy, result.migration_version) == result.row_counts
    with pytest.raises(BackupError, match="migration"):
        backup_module.verify(copy, result.migration_version + 1)
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database" * 100)
    with pytest.raises(BackupError):
        backup_module.verify(junk, result.migration_version)


def test_refuses_a_destination_inside_a_git_work_tree(source, tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    dest = repo / "backups" / "daily"
    assert main(["--db", str(source), "--dest", str(dest)]) == 1
    assert "inside the git work tree" in capsys.readouterr().err
    assert not (repo / "backups").exists()


def test_never_writes_to_the_source(source, tmp_path):
    before = (sha(source), source.stat().st_mtime_ns)
    siblings = {p.name for p in source.parent.iterdir()}
    make_backup(source, tmp_path / "backups", now=clock())
    assert (sha(source), source.stat().st_mtime_ns) == before
    # A WAL reader needs SQLite's own -wal/-shm beside the database (the dashboard keeps
    # them there anyway); nothing else appears and no data is written to the WAL.
    added = {p.name for p in source.parent.iterdir()} - siblings
    assert added <= {f"{source.name}-wal", f"{source.name}-shm"}
    wal = Path(f"{source}-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_the_folder_is_private_and_each_copy_is_owner_only(source, tmp_path):
    dest = tmp_path / "new" / "backups"
    result = make_backup(source, dest, now=clock())
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(result.path).stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(f"{result.path}.json").stat().st_mode) == 0o600


def test_a_missing_source_fails_clearly(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "nope.db"), "--dest", str(tmp_path / "b")]) == 1
    assert "no database at" in capsys.readouterr().err
    assert not (tmp_path / "b").exists()
