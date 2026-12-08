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
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from finaethrex.store import connect, load_migrations, migrate
from tests.scripts.test_deploy import ROOT, deploy

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="GNU ln -T and mv -T")

NEW, NEWER = "1" * 40, "2" * 40
LIVE = "7a94638" + "0" * 33
MIGRATIONS = len(load_migrations())

SHIMS = {
    # Keeps whether the service is stopped, so `is-active` answers as systemd would.
    "systemctl": (
        'echo "$@" >> "$FAKE_LOG"; down="$FAKE_FAILS/../service-stopped"\n'
        'if [ "$1" = is-active ]; then\n'
        '  if [ -e "$down" ]; then [ "$2" = -q ] || echo inactive; exit 3; fi\n'
        '  [ "$2" = -q ] || echo active; exit 0; fi\n'
        'if [ "$1" = restart ] && [ -e "$FAKE_BASE/fail-restart" ]; then exit 1; fi\n'
        # one-shot: fails the next `systemctl <verb>` once
        'if [ -e "$FAKE_FAILS/systemctl-$1" ]; then rm "$FAKE_FAILS/systemctl-$1"; exit 1; fi\n'
        'case "$1" in stop) touch "$down";; start|restart) rm -f "$down";; esac'
    ),
    "runuser": 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"',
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
    assert shell.restarts() == restarts + 1  # into the new one; back with stop and start
    assert shell.last_systemctl().startswith("is-active")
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


# the database steps a person runs by hand (review of a935070) -----------------------------

STAMP = "20261208T200000Z"
DB_ = "/opt/finaethrex/data/finaethrex.db"


def _rows(path: Path, sql: str):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as check:
        return check.execute(sql).fetchall()


def _live_with_pending_wal(shell, tmp_path) -> None:
    """The live database as a running service leaves it: its last commit is only in
    its -wal."""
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
    data.chmod(0o750)  # as on the server: only root and finaethrex get in


def _sums(shell, prefix="finaethrex.db") -> dict[str, str]:
    data = shell.base / "data"
    return {
        s: hashlib.md5((data / f"{prefix}{s}").read_bytes()).hexdigest()
        for s in ("", "-wal")
        if (data / f"{prefix}{s}").exists()
    }


def _backup_file(shell, count=None) -> str:
    folder = shell.base / "backups/deploy"
    folder.mkdir(parents=True, exist_ok=True)
    conn = connect(folder / "kept.db")
    migrate(conn, datetime(2026, 12, 1, tzinfo=UTC), load_migrations()[:count] if count else None)
    conn.execute("pragma journal_mode=delete")
    conn.close()
    return "/opt/finaethrex/backups/deploy/kept.db"


def _run(shell, script: str):
    return shell.run(f"sudo bash -c {shlex.quote(script)}", check=False)


def test_the_printed_restore_steps_put_the_backup_in_place_and_keep_the_set(shell, tmp_path):
    _converted(shell, tmp_path)
    _live_with_pending_wal(shell, tmp_path)
    live = _sums(shell)
    printed = deploy.manual_restore(_backup_file(shell), MIGRATIONS)
    command = printed.split("run on the server:\n  ", 1)[1].split("\nthen from this machine")[0]
    assert command.startswith("sudo bash -c ")  # the exact command a person pastes
    done = shell.run(command, check=False)
    assert done.code == 0, done.out + done.err
    data = shell.base / "data"
    assert _rows(data / "finaethrex.db", "select max(version) from schema_migrations") == [
        (MIGRATIONS,)
    ]
    (failed,) = [p.name for p in data.glob("finaethrex.db.failed-*") if p.name[-4:] != "-wal"]
    assert _sums(shell, failed) == live  # the old file and its -wal moved as a set
    assert not (data / "finaethrex.db-wal").exists()
    assert "stopped and disabled" in done.out
    assert shell.last_systemctl() == "disable -q finaethrex"


def test_the_printed_steps_move_nothing_if_the_stop_fails(shell, tmp_path):
    _converted(shell, tmp_path)
    _live_with_pending_wal(shell, tmp_path)
    live = _sums(shell)
    shell.fail_systemctl("stop")
    done = _run(shell, deploy.restore_script(_backup_file(shell), MIGRATIONS))
    assert done.code != 0 and "stop failed: nothing moved" in done.out
    assert _sums(shell) == live and not list((shell.base / "data").glob("*.failed-*"))


def test_the_printed_steps_refuse_a_backup_at_another_migration_before_stopping(shell, tmp_path):
    _converted(shell, tmp_path)
    live = _sums(shell)
    done = _run(shell, deploy.restore_script(_backup_file(shell, count=10), MIGRATIONS))
    assert done.code != 0 and "not 12" in done.out.replace(str(MIGRATIONS), "12")
    assert _sums(shell) == live and "stop" not in shell.log.read_text().split()[-2:]


def test_the_printed_steps_never_install_next_to_a_left_over_wal(shell, tmp_path):
    _converted(shell, tmp_path)
    _live_with_pending_wal(shell, tmp_path)
    shell.fail_mv(f"{DB_}-wal ")
    done = _run(shell, deploy.restore_script(_backup_file(shell), MIGRATIONS))
    assert done.code != 0
    data = shell.base / "data"
    assert (data / "finaethrex.db-wal").exists()  # the -wal that could not be moved
    assert not (data / "finaethrex.db").exists()  # and no backup installed beside it


def test_the_printed_steps_run_from_any_folder_without_cd():
    script = deploy.restore_script("/opt/finaethrex/backups/deploy/x.db", 12)
    assert "cd " not in script
    for line in script.splitlines()[1:]:
        for word in re.findall(r"(?<![\w$])/opt/\S+", line):
            assert word.startswith("/opt/finaethrex/")


def _doc_block(name: str) -> str:
    text = (ROOT / "docs/deploy-demo.md").read_text()
    match = re.search(
        rf"<!-- server-block: {name} -->\n```bash\nsudo bash <<'EOF'\n"
        r"(set -euo pipefail\n.*?)\nEOF\n```",
        text,
        re.S,
    )
    assert match, f"docs/deploy-demo.md has no server block {name!r}"
    return match.group(1)


def _filled(shell, name: str, **values: str) -> str:
    script = _doc_block(name).replace("/home/ubuntu", str(shell.home))
    for key, value in values.items():
        script, n = re.subn(rf"^{key}=\S*", f"{key}={value}", script, flags=re.M)
        assert n == 1, key
    return script


def _uploads(shell, tmp_path, t: str) -> dict[str, str]:
    """What section 4 has you build and upload: a whole copy and the market data."""
    src = _db(tmp_path / "laptop.db")
    copy = shell.home / f"finaethrex-{t}.db"
    with sqlite3.connect(src) as s, sqlite3.connect(copy) as d:
        s.backup(d)
        d.execute("pragma journal_mode=delete")
    market = tmp_path / "market_data"
    market.mkdir()
    (market / "universe.json").write_text('{"new": true}')
    tgz = shell.home / f"market_data-{t}.tgz"
    with tarfile.open(tgz, "w:gz") as tar:
        tar.add(market, arcname="market_data")
    md5 = {p: hashlib.md5(p.read_bytes()).hexdigest() for p in (copy, tgz)}
    return {"DB_MD5": md5[copy], "MD_MD5": md5[tgz], "MIGRATION": str(MIGRATIONS), "RUNS": "0"}


@pytest.fixture
def server(shell, tmp_path):
    _converted(shell, tmp_path)
    (shell.base / "data/market_data").mkdir()
    (shell.base / "data/market_data/universe.json").write_text('{"old": true}')
    _live_with_pending_wal(shell, tmp_path)
    return shell


def _marker(path: Path):
    return _rows(path, "select x from marker")


def test_the_documented_replace_installs_and_keeps_the_previous_set(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert done.code == 0, done.out + done.err
    data = server.base / "data"
    assert hashlib.md5((data / "finaethrex.db").read_bytes()).hexdigest() == values["DB_MD5"]
    # the previous file with its own -wal (the backup step may have checkpointed it)
    assert _marker(data / f"finaethrex.db.prev-{STAMP}") == [("only in the wal",)]
    assert not (data / "finaethrex.db-wal").exists()
    assert list((server.base / "backups/manual").glob("*.db"))
    assert json.loads((data / "market_data/universe.json").read_text()) == {"new": True}
    assert (data / f"market_data.prev-{STAMP}/universe.json").exists()


@pytest.mark.parametrize("wrong", ["DB_MD5", "MIGRATION"])
def test_the_documented_replace_changes_nothing_on_a_wrong_upload(server, tmp_path, wrong):
    live = _sums(server)
    values = _uploads(server, tmp_path, STAMP)
    values[wrong] = "0" * 32 if wrong == "DB_MD5" else "10"
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert done.code != 0 and "nothing changed" in done.out
    assert _sums(server) == live and "stop" not in server.log.read_text()


def test_the_documented_replace_moves_nothing_if_the_stop_fails(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    server.fail_systemctl("stop")
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert done.code != 0 and "stop failed: nothing moved" in done.out
    data = server.base / "data"
    assert _marker(data / "finaethrex.db") == [("only in the wal",)]
    assert not list(data.glob("*.prev-*")) and (server.home / f"finaethrex-{STAMP}.db").exists()


def test_the_documented_put_back_restores_the_previous_set(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    assert _run(server, _filled(server, "replace", T=STAMP, **values)).code == 0
    done = _run(server, _filled(server, "put-back", T=STAMP, BACKUP=""))
    assert done.code == 0, done.out + done.err
    data = server.base / "data"
    # the commit that was only in the old file's -wal is there again
    assert _rows(data / "finaethrex.db", "select x from marker") == [("only in the wal",)]
    assert json.loads((data / "market_data/universe.json").read_text()) == {"old": True}
    assert server.last_systemctl() == "start finaethrex"


def test_the_documented_put_back_can_install_a_backup(server, tmp_path):
    done = _run(server, _filled(server, "put-back", T=STAMP, BACKUP=_backup_file(server)))
    assert done.code == 0, done.out + done.err
    data = server.base / "data"
    assert _rows(
        data / "finaethrex.db", "select count(*) from sqlite_schema where name = 'marker'"
    ) == [(0,)]
    assert list(data.glob("finaethrex.db.failed-*"))


@pytest.mark.parametrize("case", ["no .prev set", "stop fails", "backup too new"])
def test_the_documented_put_back_moves_nothing_unless_it_can_finish(server, tmp_path, case):
    live = _sums(server)
    backup = ""
    if case == "stop fails":
        server.fail_systemctl("stop")
        backup = _backup_file(server)
    if case == "backup too new":
        folder = server.base / "backups/deploy"
        folder.mkdir(parents=True, exist_ok=True)
        _db(folder / "new.db")
        conn = sqlite3.connect(folder / "new.db")
        conn.execute("pragma journal_mode=delete")
        conn.execute(
            "insert into schema_migrations values (99, 'future', ?, '2026-12-08T00:00:00Z')",
            ("0" * 64,),
        )
        conn.commit()
        conn.close()
        backup = "/opt/finaethrex/backups/deploy/new.db"
    done = _run(server, _filled(server, "put-back", T=STAMP, BACKUP=backup))
    assert done.code != 0 and "nothing moved" in done.out
    assert _sums(server) == live and not list((server.base / "data").glob("*.failed-*"))


# review of #62 (8cdf56a) ----------------------------------------------------------------


def test_the_put_back_checks_a_file_with_a_wal_only_as_the_service_user():
    for name in ("put-back", "replace"):
        for line in _doc_block(name).splitlines():
            if "mode=ro" in line:
                assert line.lstrip().startswith("with_wal()") and "runuser -u finaethrex" in line


def _older_backup(shell) -> str:
    return _backup_file(shell, count=MIGRATIONS - 1)


def test_the_put_back_of_an_older_backup_says_starting_will_migrate_it(server, tmp_path):
    done = _run(server, _filled(server, "put-back", T="", BACKUP=_older_backup(server)))
    assert done.code == 0, done.out + done.err
    assert "migrates this database" in done.out and "rollback" not in done.out
    assert server.last_systemctl().startswith("is-active")  # stopped, not started


def _record(server, backup: str) -> None:
    """The live release's .deploy.json, as the tool writes it (paths as the shell sees them)."""
    release = Path(os.readlink(server.base / "app"))
    local = backup.replace("/opt/finaethrex", str(server.base))
    record = {"sha": "x", "previous": "y", "backup": local, "migration": MIGRATIONS - 1}
    (release / ".deploy.json").write_text(json.dumps(record) + "\n")


def test_the_put_back_after_a_failed_deploy_disables_and_says_rollback(server, tmp_path):
    backup = _older_backup(server)
    _record(server, backup)
    done = _run(server, _filled(server, "put-back", T="", BACKUP=backup))
    assert done.code == 0, done.out + done.err
    assert "rollback" in done.out and server.last_systemctl() == "disable -q finaethrex"


def test_the_put_back_matches_the_deploy_record_by_backup_path(server, tmp_path):
    _record(server, "/opt/finaethrex/backups/deploy/another.db")  # same migration, other file
    done = _run(server, _filled(server, "put-back", T="", BACKUP=_older_backup(server)))
    assert done.code == 0, done.out + done.err
    assert "migrates this database" in done.out and "rollback" not in done.out


def test_the_put_back_of_a_prev_set_ignores_the_deploy_record(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    values["MIGRATION"] = str(MIGRATIONS)
    assert _run(server, _filled(server, "replace", T=STAMP, **values)).code == 0
    _record(server, "")
    done = _run(server, _filled(server, "put-back", T=STAMP, BACKUP=""))
    assert done.code == 0, done.out + done.err
    assert "disable" not in server.log.read_text().split("stop finaethrex")[-1]


def test_the_put_back_refuses_a_prev_file_without_its_wal_beside_a_live_wal(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    assert _run(server, _filled(server, "replace", T=STAMP, **values)).code == 0
    data = server.base / "data"
    (data / f"finaethrex.db.prev-{STAMP}-wal").unlink(missing_ok=True)
    (data / "finaethrex.db-wal").write_bytes(b"")
    live = _sums(server)
    done = _run(server, _filled(server, "put-back", T=STAMP, BACKUP=""))
    assert done.code != 0 and "nothing moved" in done.out
    assert _sums(server) == live and not list(data.glob("*.failed-*"))


def test_the_replace_stops_if_the_backup_does_not_say_backup_ok(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    release = Path(os.readlink(server.base / "app"))
    fake = release / ".venv/bin/finaethrex-backup"
    fake.write_text("#!/bin/sh\necho 'something else'\n")
    live = _sums(server)
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert done.code != 0 and "nothing changed" in done.out
    assert _sums(server) == live and "stop" not in server.log.read_text()


def test_the_put_back_refuses_a_replacement_with_no_migration_number(server, tmp_path):
    live = _sums(server)
    folder = server.base / "backups/deploy"
    folder.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(folder / "empty.db") as conn:
        conn.execute("create table schema_migrations (version integer)")
        conn.execute("create table runs (id integer)")
    done = _run(
        server, _filled(server, "put-back", T="", BACKUP="/opt/finaethrex/backups/deploy/empty.db")
    )
    assert done.code != 0 and "no migration number" in done.out and "nothing moved" in done.out
    assert _sums(server) == live


def test_a_replace_that_fails_after_the_stop_says_what_was_moved(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    server.fail_mv("market_data ")
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert done.code != 0 and "Moved aside so far:" in done.out
    assert f"finaethrex.db.prev-{STAMP}" in done.out


def test_a_replace_that_fails_before_the_stop_has_no_trap_message(server, tmp_path):
    values = _uploads(server, tmp_path, STAMP)
    server.fail_systemctl("stop")
    done = _run(server, _filled(server, "replace", T=STAMP, **values))
    assert "Moved aside" not in done.out and "stop failed: nothing moved" in done.out
