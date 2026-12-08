"""scripts/deploy.py's real shell commands, run with bash against a temporary folder that
stands in for /opt/finaethrex: the links, renames, tar, md5sum and SQLite steps really
run. Only what needs root or the network is a stand-in on PATH: sudo (dropped), chown,
install's owner flags, systemctl (logged), curl (answers for the linked release) and
python3.12 (makes a fake venv). Any command that would still reach /opt fails the test."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from finaethrex.store import connect, load_migrations, migrate
from tests.scripts.test_deploy import deploy

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="GNU ln -T and mv -T")

NEW, NEWER = "1" * 40, "2" * 40
LIVE = "7a94638" + "0" * 33
MIGRATIONS = len(load_migrations())

SHIMS = {
    "systemctl": (
        'echo "$@" >> "$FAKE_LOG"; '
        'if [ "$1" = restart ] && [ -e "$FAKE_BASE/fail-restart" ]; then exit 1; fi; '
        # one-shot: fails the next `systemctl <verb>` once
        'if [ -e "$FAKE_FAILS/systemctl-$1" ]; then rm "$FAKE_FAILS/systemctl-$1"; exit 1; fi'
    ),
    # one-shot: an mv whose arguments contain a line of $FAKE_FAILS/mv fails once
    "mv": (
        'if [ -f "$FAKE_FAILS/mv" ]; then while IFS= read -r pat; do\n'
        '  if [ -n "$pat" ] && [[ "$*" == *"$pat"* ]]; then\n'
        '    grep -vxF -- "$pat" "$FAKE_FAILS/mv" > "$FAKE_FAILS/mv.n" || true\n'
        '    /bin/mv "$FAKE_FAILS/mv.n" "$FAKE_FAILS/mv"; exit 1; fi\n'
        'done < "$FAKE_FAILS/mv"; fi\n'
        'exec /bin/mv "$@"'
    ),
    "chown": "exit 0",
    "install": (
        'args=(); while [ $# -gt 0 ]; do case "$1" in -o|-g) shift 2;; '
        '*) args+=("$1"); shift;; esac; done; exec /usr/bin/install "${args[@]}"'
    ),
    "curl": (
        'v=$(basename "$(readlink "$FAKE_BASE/app")")\n'
        'case "$*" in *healthz*)\n'
        '  if [ -e "$FAKE_BASE/unhealthy-$v" ]; then printf "\\n000"\n'
        '  else printf \'{"status": "ok", "version": "%s"}\\n200\' "$v"; fi;;\n'
        '*) printf "\\n200";; esac'
    ),
    "python3.12": 'mkdir -p .venv/bin && cp "$FAKE_VENV"/* .venv/bin/',
}
VENV = {
    "pip": "exit 0",
    "python": 'if [ "$1" = -m ]; then echo "usage: main [--read-only]"; fi',
    "finaethrex-dashboard": 'echo "usage: finaethrex-dashboard [--read-only]"',
    "finaethrex-backup": (
        "exec python3 -c '\n"
        "import os, sqlite3, sys\n"
        "a = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
        'os.makedirs(a["--dest"], exist_ok=True)\n'
        'd = os.path.join(a["--dest"], "b%d.db" % len(os.listdir(a["--dest"])))\n'
        'c = sqlite3.connect(d); sqlite3.connect(a["--db"]).backup(c)\n'
        'v = c.execute("select max(version) from schema_migrations").fetchone()[0]\n'
        'print(f"backup ok: {d} size=1 migration={v} runs=0")\n'
        '\' "$@"'
    ),
}


def _scripts(folder: Path, scripts: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in scripts.items():
        path = folder / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)


class LocalShell:
    def __init__(self, tmp: Path):
        self.base = tmp / "server"
        self.home = tmp / "home"
        self.log = tmp / "systemctl.log"
        self.fails = tmp / "fails"
        self.fails.mkdir()
        for folder in (self.base / "data", self.home):
            folder.mkdir(parents=True)
        _scripts(tmp / "bin", SHIMS)
        _scripts(tmp / "venv", VENV)
        self.env = {
            **os.environ,
            "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "FAKE_BASE": str(self.base),
            "FAKE_LOG": str(self.log),
            "FAKE_FAILS": str(self.fails),
            "FAKE_VENV": str(tmp / "venv"),
        }

    def local(self, text: str) -> str:
        out = text.replace("/opt/finaethrex", str(self.base))
        out = re.sub(r"^sudo (-H -u finaethrex )?", "", out)
        assert "/opt/finaethrex" not in out and "sudo" not in out, out
        return out

    def run(self, command, *, check=True, dry_output=""):
        done = subprocess.run(
            ["bash", "-c", self.local(command)],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.home,
            timeout=60,
        )
        # Paths in answers read as the server's, as they would there.
        out = done.stdout.replace(str(self.base), "/opt/finaethrex")
        result = deploy.Result(done.returncode, out, done.stderr)
        if check and result.code:
            raise deploy.DeployError(f"failed: {command}\n{done.stderr}")
        return result

    def put(self, local, remote):
        shutil.copy(local, self.local(remote))

    def fail_mv(self, pattern: str) -> None:
        """The next mv whose arguments contain ``pattern`` (server paths) fails."""
        with (self.fails / "mv").open("a") as handle:
            handle.write(self.local(pattern) + "\n")

    def fail_systemctl(self, verb: str) -> None:
        (self.fails / f"systemctl-{verb}").touch()

    def last_systemctl(self) -> str:
        return self.log.read_text().strip().splitlines()[-1]

    def restarts(self) -> int:
        return self.log.read_text().count("restart") if self.log.exists() else 0


def _tree(folder: Path, marker: str) -> None:
    migrations = folder / "src/finaethrex/store/migrations"
    migrations.mkdir(parents=True)
    for n in range(1, MIGRATIONS + 1):
        (migrations / f"{n:04d}_m.sql").write_text("-- x\n")
    (folder / "pyproject.toml").write_text(f"# {marker}\n")


def _archive(tmp: Path, marker: str) -> tuple[Path, str]:
    tree = tmp / f"tree-{marker}"
    _tree(tree, marker)
    archive = tmp / f"{marker}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for path in sorted(tree.rglob("*")):
            tar.add(path, arcname=str(path.relative_to(tree)), recursive=False)
    return archive, hashlib.md5(archive.read_bytes()).hexdigest()


def _db(path: Path) -> Path:
    conn = connect(path)
    migrate(conn, datetime(2026, 12, 1, tzinfo=UTC))
    conn.close()
    return path


def _deployer(shell, stamp):
    return deploy.Deployer(shell, stamp=stamp, say=lambda _: None, sleep=lambda _: None)


@pytest.fixture
def shell(tmp_path):
    shell = LocalShell(tmp_path)
    # Today's server: a plain app folder with its venv, and a database.
    app = shell.base / "app"
    _tree(app, LIVE)
    shutil.copytree(tmp_path / "venv", app / ".venv/bin")
    _db(shell.base / "data/finaethrex.db")
    return shell


def _link(shell, name):
    return os.readlink(shell.base / name).rsplit("/", 1)[-1]


def test_convert_then_deploy_then_a_failed_deploy_then_rollback(shell, tmp_path):
    live_archive, _ = _archive(tmp_path, LIVE)
    listing = tmp_path / "manifest.md5"
    listing.write_text(deploy.manifest(live_archive))
    digest = hashlib.md5(listing.read_bytes()).hexdigest()
    _deployer(shell, "20261208T200000Z").convert(LIVE, listing, digest)
    assert _link(shell, "app") == LIVE
    assert (shell.base / "app.pre-release-20261208T200000Z/pyproject.toml").exists()
    assert (shell.base / f"releases/{LIVE}/.venv/bin/finaethrex-dashboard").exists()

    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T200100Z").code(NEW, archive, digest)
    assert (_link(shell, "app"), _link(shell, "previous")) == (NEW, LIVE)
    record = json.loads((shell.base / f"releases/{NEW}/.deploy.json").read_text())
    assert record["previous"] == LIVE and record["migration"] == MIGRATIONS
    assert Path(record["backup"]).exists()
    assert not (shell.home / "finaethrex-upload/20261208T200100Z").exists()

    archive, digest = _archive(tmp_path, NEWER)
    (shell.base / f"unhealthy-{NEWER}").touch()
    restarts = shell.restarts()
    with pytest.raises(deploy.DeployError, match=f"{NEW} is live again; database untouched"):
        _deployer(shell, "20261208T200200Z").code(NEWER, archive, digest)
    assert (_link(shell, "app"), _link(shell, "previous")) == (NEW, LIVE)
    assert shell.restarts() == restarts + 2
    assert (shell.base / f"releases/{LIVE}").is_dir()

    _deployer(shell, "20261208T200300Z").rollback()
    assert (_link(shell, "app"), _link(shell, "previous")) == (LIVE, NEW)


def test_the_live_folder_must_be_the_commit_named(shell, tmp_path):
    other, _ = _archive(tmp_path, "something-else")
    listing = tmp_path / "manifest.md5"
    listing.write_text(deploy.manifest(other))
    digest = hashlib.md5(listing.read_bytes()).hexdigest()
    with pytest.raises(deploy.DeployError):
        _deployer(shell, "20261208T200000Z").convert(LIVE, listing, digest)
    assert (shell.base / "app").is_dir() and not (shell.base / "app").is_symlink()
    assert not (shell.base / "releases" / LIVE).exists()


def _converted(shell, tmp_path):
    live_archive, _ = _archive(tmp_path, LIVE)
    listing = tmp_path / "manifest.md5"
    listing.write_text(deploy.manifest(live_archive))
    _deployer(shell, "20261208T190000Z").convert(
        LIVE, listing, hashlib.md5(listing.read_bytes()).hexdigest()
    )


def _data_inputs(tmp_path):
    copy, version, runs = deploy.build_db_copy(_db(tmp_path / "laptop.db"), tmp_path)
    market = tmp_path / "market_data"
    market.mkdir()
    (market / "universe.json").write_text('{"new": true}')
    tgz = deploy.build_market_archive(tmp_path, market)
    db = (copy, hashlib.md5(copy.read_bytes()).hexdigest(), version, runs)
    return db, (tgz, hashlib.md5(tgz.read_bytes()).hexdigest())


def test_data_swaps_in_the_new_files_and_keeps_the_old(shell, tmp_path):
    _converted(shell, tmp_path)
    data = shell.base / "data"
    (data / "market_data").mkdir()
    (data / "market_data/universe.json").write_text('{"old": true}')
    old_md5 = hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest()
    db, market = _data_inputs(tmp_path)
    _deployer(shell, "20261208T200000Z").data(db, market, None)
    assert hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest() == db[1]
    assert (data / "finaethrex.db.prev-20261208T200000Z").exists()
    assert not (data / "finaethrex.db-wal").exists() and not (data / "finaethrex.db-shm").exists()
    assert json.loads((data / "market_data/universe.json").read_text()) == {"new": True}
    assert (data / "market_data.prev-20261208T200000Z/universe.json").exists()
    prev = data / "finaethrex.db.prev-20261208T200000Z"
    assert old_md5 != db[1] and prev.stat().st_size > 0
    assert not list(data.glob("*.incoming-*"))


def test_unhealthy_data_is_put_back(shell, tmp_path):
    _converted(shell, tmp_path)
    data = shell.base / "data"
    (data / "market_data").mkdir()
    (data / "market_data/universe.json").write_text('{"old": true}')
    db, market = _data_inputs(tmp_path)
    (shell.base / f"unhealthy-{LIVE}").touch()
    with pytest.raises(deploy.DeployError, match="previous data back"):
        _deployer(shell, "20261208T200000Z").data(db, market, None)
    assert hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest() != db[1]
    assert (data / "finaethrex.db.failed-20261208T200000Z").exists()
    assert json.loads((data / "market_data/universe.json").read_text()) == {"old": True}
    assert (data / "market_data.failed-20261208T200000Z").is_dir()


def test_convert_puts_the_folder_back_when_the_restart_fails(shell, tmp_path):
    live_archive, _ = _archive(tmp_path, LIVE)
    listing = tmp_path / "manifest.md5"
    listing.write_text(deploy.manifest(live_archive))
    (shell.base / "fail-restart").touch()
    with pytest.raises(deploy.DeployError, match="original folder"):
        _deployer(shell, "20261208T200000Z").convert(
            LIVE, listing, hashlib.md5(listing.read_bytes()).hexdigest()
        )
    app = shell.base / "app"
    assert app.is_dir() and not app.is_symlink() and (app / "pyproject.toml").exists()
    assert not (shell.base / "app.new").exists()


def test_restore_db_stages_then_swaps_the_files(shell, tmp_path):
    _converted(shell, tmp_path)
    data = shell.base / "data"
    backup = shell.base / "backups/kept.db"
    backup.parent.mkdir(exist_ok=True)
    _db(backup)
    (data / "finaethrex.db-wal").write_bytes(b"junk")  # a side file travels with its database
    live = hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest()
    _deployer(shell, "20261208T200000Z").restore_db("/opt/finaethrex/backups/kept.db", MIGRATIONS)
    stamp = "20261208T200000Z"
    # the copy is checkpointed on the way in, so compare what it holds, not its bytes
    with sqlite3.connect(f"file:{data / 'finaethrex.db'}?mode=ro", uri=True) as check:
        assert check.execute("select max(version) from schema_migrations").fetchone()[0] == (
            MIGRATIONS
        )
    assert hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest() != live
    assert hashlib.md5((data / f"finaethrex.db.replaced-{stamp}").read_bytes()).hexdigest() == live
    assert (data / f"finaethrex.db.replaced-{stamp}-wal").read_bytes() == b"junk"
    assert backup.exists() and not list(data.glob("*.incoming-*"))
    with sqlite3.connect(data / "finaethrex.db") as check:
        assert check.execute("pragma integrity_check").fetchone()[0] == "ok"


def test_a_backup_at_the_wrong_migration_leaves_everything_running(shell, tmp_path):
    _converted(shell, tmp_path)
    backup = shell.base / "backups/old.db"
    backup.parent.mkdir(exist_ok=True)
    conn = connect(backup)
    migrate(conn, datetime(2026, 12, 1, tzinfo=UTC), load_migrations()[:10])
    conn.close()
    stops = shell.log.read_text().count("stop")
    with pytest.raises(deploy.DeployError, match="migration 10"):
        _deployer(shell, "20261208T200000Z").restore_db("/opt/finaethrex/backups/old.db", 12)
    assert shell.log.read_text().count("stop") == stops
    assert not list((shell.base / "data").glob("*.incoming-*"))


# round 2 of the review: every failure point leaves the live database whole --------------

STAMP = "20261208T200000Z"


def _live_with_pending_wal(shell, tmp_path) -> dict[str, str]:
    """Make the server's live database a WAL-mode file whose last commit is only in its
    -wal (as a running service leaves it); return the md5 of the main file and -wal."""
    work = tmp_path / "live-src"
    work.mkdir()
    _db(work / "live.db")
    conn = sqlite3.connect(work / "live.db")
    conn.execute("pragma wal_autocheckpoint=0")
    conn.execute("create table marker (x)")
    conn.execute("insert into marker values ('only in the wal')")
    conn.commit()
    data = shell.base / "data"
    for suffix in ("", "-wal"):
        shutil.copyfile(work / f"live.db{suffix}", data / f"finaethrex.db{suffix}")
    conn.close()
    (data / "finaethrex.db-shm").unlink(missing_ok=True)
    return {
        s: hashlib.md5((data / f"finaethrex.db{s}").read_bytes()).hexdigest() for s in ("", "-wal")
    }


def _assert_live_intact(shell, sums):
    data = shell.base / "data"
    for suffix, digest in sums.items():
        assert hashlib.md5((data / f"finaethrex.db{suffix}").read_bytes()).hexdigest() == digest
    with sqlite3.connect(f"file:{data / 'finaethrex.db'}?mode=ro", uri=True) as check:
        assert check.execute("select x from marker").fetchone() == ("only in the wal",)
    assert not list(data.glob("*.incoming-*"))


def _backup(shell) -> str:
    folder = shell.base / "backups"
    folder.mkdir(exist_ok=True)
    _db(folder / "kept.db")
    return "/opt/finaethrex/backups/kept.db"


DB_ = "/opt/finaethrex/data/finaethrex.db"


@pytest.mark.parametrize(
    "fault",
    [
        ("systemctl", "stop"),
        ("mv", f"{DB_} {DB_}.replaced-{STAMP}"),  # the main file is not set aside
        ("mv", f"{DB_}-wal {DB_}.replaced-{STAMP}-wal"),  # main aside, -wal not
        ("mv", f"{DB_}.incoming-{STAMP} {DB_}"),  # the copy is not moved in
    ],
)
def test_a_restore_that_fails_at_any_step_leaves_the_live_database_whole(shell, tmp_path, fault):
    _converted(shell, tmp_path)
    sums = _live_with_pending_wal(shell, tmp_path)
    source = _backup(shell)
    kind, what = fault
    shell.fail_systemctl(what) if kind == "systemctl" else shell.fail_mv(what)
    with pytest.raises(deploy.DeployError):
        _deployer(shell, STAMP).restore_db(source, MIGRATIONS)
    _assert_live_intact(shell, sums)
    assert shell.last_systemctl() == "start finaethrex"


def test_a_restore_whose_start_fails_puts_the_live_database_back(shell, tmp_path):
    _converted(shell, tmp_path)
    sums = _live_with_pending_wal(shell, tmp_path)
    shell.fail_systemctl("start")
    with pytest.raises(deploy.DeployError, match="put back"):
        _deployer(shell, STAMP).restore_db(_backup(shell), MIGRATIONS)
    _assert_live_intact(shell, sums)
    assert (shell.base / f"data/finaethrex.db.failed-restore-{STAMP}").exists()
    assert shell.last_systemctl() == "start finaethrex"


def test_an_unhealthy_rollback_with_a_restore_puts_the_live_database_back(shell, tmp_path):
    _converted(shell, tmp_path)
    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T195000Z").code(NEW, archive, digest)
    sums = _live_with_pending_wal(shell, tmp_path)
    (shell.base / f"unhealthy-{LIVE}").touch()  # the previous release does not come up
    with pytest.raises(deploy.DeployError, match=f"switched back to {NEW}"):
        _deployer(shell, STAMP).rollback(_backup(shell))
    _assert_live_intact(shell, sums)
    assert (_link(shell, "app"), _link(shell, "previous")) == (NEW, LIVE)


def test_restoring_a_kept_file_keeps_the_commits_in_its_wal(shell, tmp_path):
    _converted(shell, tmp_path)
    _live_with_pending_wal(shell, tmp_path)
    data = shell.base / "data"
    kept = "finaethrex.db.replaced-20261201T100000Z"
    for suffix in ("", "-wal"):
        shutil.copyfile(data / f"finaethrex.db{suffix}", data / f"{kept}{suffix}")
    _db(tmp_path / "other.db")
    for suffix in ("", "-wal", "-shm"):
        (data / f"finaethrex.db{suffix}").unlink(missing_ok=True)
    shutil.copyfile(tmp_path / "other.db", data / "finaethrex.db")
    _deployer(shell, STAMP).restore_db(f"/opt/finaethrex/data/{kept}", MIGRATIONS)
    with sqlite3.connect(f"file:{data / 'finaethrex.db'}?mode=ro", uri=True) as check:
        assert check.execute("select x from marker").fetchone() == ("only in the wal",)
    assert (data / f"{kept}-wal").exists()  # the kept pair is left as it was


def test_a_symlinked_restore_source_is_refused(shell, tmp_path):
    _converted(shell, tmp_path)
    folder = shell.base / "backups"
    folder.mkdir(exist_ok=True)
    (folder / "link.db").symlink_to(shell.base / "data/finaethrex.db")
    with pytest.raises(deploy.DeployError):
        _deployer(shell, STAMP).restore_db("/opt/finaethrex/backups/link.db", MIGRATIONS)
    assert not (shell.base / f"data/finaethrex.db.replaced-{STAMP}").exists()
    assert "stop" not in shell.last_systemctl()


def test_a_failed_app_rename_leaves_previous_as_it_was(shell, tmp_path):
    _converted(shell, tmp_path)
    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T195000Z").code(NEW, archive, digest)
    shell.fail_mv("/opt/finaethrex/app.new /opt/finaethrex/app")
    with pytest.raises(deploy.DeployError):
        _deployer(shell, STAMP).switch(LIVE, NEW)
    assert (_link(shell, "app"), _link(shell, "previous")) == (NEW, LIVE)
    assert not (shell.base / "app.new").exists()


@pytest.mark.parametrize(
    "fault",
    [
        ("systemctl", "stop"),
        ("mv", f"{DB_} {DB_}.prev-{STAMP}"),
        ("mv", f"{DB_}.incoming-{STAMP} {DB_}"),
        ("mv", "/opt/finaethrex/data/market_data /opt/finaethrex/data/market_data.prev-"),
        ("mv", f"/opt/finaethrex/data/market_data.new-{STAMP} /opt/finaethrex/data/market_data"),
        ("systemctl", "start"),
    ],
)
def test_a_data_deploy_that_fails_at_any_step_leaves_the_live_files(shell, tmp_path, fault):
    _converted(shell, tmp_path)
    data = shell.base / "data"
    (data / "market_data").mkdir()
    (data / "market_data/universe.json").write_text('{"old": true}')
    live = hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest()
    db, market = _data_inputs(tmp_path)
    kind, what = fault
    shell.fail_systemctl(what) if kind == "systemctl" else shell.fail_mv(what)
    with pytest.raises(deploy.DeployError):
        _deployer(shell, STAMP).data(db, market, None)
    # the live database may have been checkpointed (same data, other bytes): compare rows
    assert hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest() != db[1] or live == db[1]
    with sqlite3.connect(f"file:{data / 'finaethrex.db'}?mode=ro", uri=True) as check:
        assert check.execute("select max(version) from schema_migrations").fetchone()[0]
    assert json.loads((data / "market_data/universe.json").read_text()) == {"old": True}
    assert not list(data.glob("*.incoming-*")) and not list(data.glob("market_data.new-*"))
    assert shell.last_systemctl() == "start finaethrex"
