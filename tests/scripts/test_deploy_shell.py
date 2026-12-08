"""scripts/deploy.py's real shell commands, run with bash against a temporary folder that
stands in for /opt/finaethrex: the links, renames, tar, md5sum and SQLite steps really
run. Only what needs root or the network is a stand-in on PATH: sudo (dropped), chown,
install's owner flags, systemctl (logged), curl (/login answers 200 unless the linked
release is marked unhealthy) and python3.12 (makes a fake venv). Any command that would
still reach /opt fails the test."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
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
        'if [ "$1" = is-active ]; then echo active; exit 0; fi; '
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
        'if [ -e "$FAKE_BASE/unhealthy-$v" ]; then printf "000\\n"; else printf "200\\n"; fi'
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


def _db_md5(shell) -> str:
    return hashlib.md5((shell.base / "data/finaethrex.db").read_bytes()).hexdigest()


def test_the_database_file_is_never_changed_by_the_tool(shell, tmp_path):
    before = _db_md5(shell)
    _converted(shell, tmp_path)
    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T200100Z").code(NEW, archive, digest)
    _deployer(shell, "20261208T200200Z").rollback()
    assert _db_md5(shell) == before
    # readers of a WAL-mode file may leave an empty -wal and a -shm; nothing else appears
    names = {p.name for p in (shell.base / "data").iterdir()}
    assert names <= {"finaethrex.db", "finaethrex.db-wal", "finaethrex.db-shm"}
    wal = shell.base / "data/finaethrex.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0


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


def test_convert_puts_the_folder_back_when_the_second_rename_fails(shell, tmp_path):
    live_archive, _ = _archive(tmp_path, LIVE)
    listing = tmp_path / "manifest.md5"
    listing.write_text(deploy.manifest(live_archive))
    shell.fail_mv("/opt/finaethrex/app.new /opt/finaethrex/app")
    with pytest.raises(deploy.DeployError, match="original folder again"):
        _deployer(shell, "20261208T200000Z").convert(
            LIVE, listing, hashlib.md5(listing.read_bytes()).hexdigest()
        )
    app = shell.base / "app"
    assert app.is_dir() and not app.is_symlink() and (app / "pyproject.toml").exists()
    assert shell.last_systemctl() == "restart finaethrex"


def test_a_failed_app_rename_leaves_previous_as_it_was(shell, tmp_path):
    _converted(shell, tmp_path)
    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T195000Z").code(NEW, archive, digest)
    shell.fail_mv("/opt/finaethrex/app.new /opt/finaethrex/app")
    with pytest.raises(deploy.DeployError):
        _deployer(shell, "20261208T200000Z").switch(LIVE, NEW)
    assert (_link(shell, "app"), _link(shell, "previous")) == (NEW, LIVE)
    assert not (shell.base / "app.new").exists()


def test_each_release_carries_its_commit(shell, tmp_path):
    _converted(shell, tmp_path)
    archive, digest = _archive(tmp_path, NEW)
    _deployer(shell, "20261208T200100Z").code(NEW, archive, digest)
    for sha in (LIVE, NEW):
        assert (shell.base / f"releases/{sha}/VERSION").read_text() == f"{sha}\n"
