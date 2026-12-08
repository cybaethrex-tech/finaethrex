"""scripts/deploy.py against a fake server that records every command. Offline: nothing
is run over SSH; the fake keeps just enough state (the two symlinks, the release folders,
the database's migration, what each release's /healthz answers) to follow each path."""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from finaethrex.store import connect, load_migrations, migrate

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("deploy", ROOT / "scripts" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
sys.modules["deploy"] = deploy
spec.loader.exec_module(deploy)

A, B, NEW, OLD1, OLD2 = (c * 40 for c in "abcde")
REL = deploy.RELEASES
BACKUP = "/opt/finaethrex/backups/finaethrex-0-2026.db"


class FakeServer:
    def __init__(self, *, app=A, previous=B, releases=(NEW, A, B), migration=12):
        self.links = {deploy.APP: app, deploy.PREVIOUS: previous}
        self.releases = list(releases)  # newest first, as ls -1t
        self.migration = migration
        self.runs = 5
        self.migrations = {}  # release -> newest migration it knows (default 12)
        self.health = {}  # release -> (body, code); default ok with its version
        self.migrate_to = None  # the migration a restart of NEW leaves the database at
        self.incoming = None  # migration of a file copied in as .incoming- (None: as live)
        self.unreadable = False  # the live database does not answer the probe
        self.fail = []  # substrings of commands that fail
        self.md5 = {}  # server path -> md5 answered (default: what was uploaded)
        self.commands: list[str] = []
        self.puts: list[tuple[Path, str]] = []

    # Remote -------------------------------------------------------------------------

    def put(self, local, remote):
        self.puts.append((local, remote))
        self.commands.append(f"PUT {remote}")

    def run(self, command, *, check=True, dry_output=""):
        self.commands.append(command)
        result = self.answer(command)
        if check and result.code != 0:
            raise deploy.DeployError(f"failed: {command}")
        return result

    def answer(self, c):
        ok = deploy.Result
        if any(f in c for f in self.fail):
            return ok(1, "", "failed")
        for link, target in self.links.items():
            if f"if [ -L {link} ]; then readlink" in c:
                return ok(0, f"{REL}/{target}\n" if target else "")
        if "ln -sfnT" in c and "app.new" in c:
            for target, name in re.findall(rf"ln -sfnT {REL}/(\w+) /opt/finaethrex/(\w+)\.new", c):
                self.links[f"/opt/finaethrex/{name}"] = target
            if f"{{ rm -f {deploy.PREVIOUS} &&" in c:
                self.links[deploy.PREVIOUS] = None
            return ok(0)
        if f"ls -1t {REL}" in c:
            return ok(0, "\n".join(self.releases) + "\n")
        if m := re.search(rf"rm -rf -- {REL}/(\w+)$", c.rstrip("'")):
            self.releases.remove(m.group(1))
            return ok(0)
        if c.startswith("md5sum") or "md5sum /" in c:
            path = c.split()[-1].strip("'")
            digest = self.md5.get(path, "goodmd5")
            return ok(0, f"{digest}  {path}\n")
        if "schema_migrations" in c:
            if ".incoming-" in c:
                return ok(0, f"{self.incoming or self.migration} {self.runs}\n")
            if self.unreadable:
                return ok(1, "", "database is locked")
            return ok(0, f"{self.migration} {self.runs}\n")
        if re.search(rf"mv -T {deploy.DB}\.incoming-\S+ {deploy.DB}\b", c):
            if self.incoming is not None:
                self.migration = self.incoming
            self.unreadable = False  # another file is live now
        if "finaethrex-backup" in c and "--dest" in c:
            return ok(0, f"backup ok: {BACKUP} size=1 migration={self.migration} runs=5\n")
        if "grep -c" in c:
            release = re.search(rf"{REL}/(\w+)/src", c).group(1)
            return ok(0, f"{self.migrations.get(release, 12)}\n")
        if "systemctl restart" in c or "systemctl start" in c:
            if self.links[deploy.APP] == NEW and self.migrate_to is not None:
                self.migration = self.migrate_to
            return ok(0)
        if "/healthz" in c:
            app = self.links[deploy.APP]
            body, code = self.health.get(app, (json.dumps({"status": "ok", "version": app}), "200"))
            return ok(0, f"{body}\n{code}")
        if "/login" in c:
            return ok(0, "\n200")
        if c == "cd && pwd":
            return ok(0, "/home/ubuntu\n")
        return ok(0)

    def index(self, needle):
        for i, command in enumerate(self.commands):
            if needle in command:
                return i
        raise AssertionError(f"no command with {needle!r}")

    def has(self, needle):
        return any(needle in command for command in self.commands)


def deployer(server, **kwargs):
    kwargs.setdefault("keep", 3)
    return deploy.Deployer(
        server, stamp="20261208T200000Z", say=lambda _: None, sleep=lambda _: None,
        health_tries=3, **kwargs,
    )  # fmt: skip


def code(server, **kwargs):
    deployer(server, **kwargs).code(NEW, Path("release.tar.gz"), "goodmd5")


# code ----------------------------------------------------------------------------------


def test_a_deploy_installs_checks_and_backs_up_before_it_switches():
    server = FakeServer(releases=(A, B))
    code(server)
    s = server.index
    assert s("PUT") < s("md5sum") < s("-xzf") < s("pip install") < s("--read-only")
    assert s("--read-only") < s("finaethrex-backup --db") < s("app.new") < s("systemctl restart")
    assert s("systemctl restart") < s("/healthz")
    assert server.links == {deploy.APP: NEW, deploy.PREVIOUS: A}
    assert A in server.releases and not server.has(f"rm -rf -- {REL}/{A}")
    # the switch is a rename of a new link over the old one
    assert f"mv -T /opt/finaethrex/app.new {deploy.APP}" in server.commands[s("app.new")]
    assert json.dumps({"sha": NEW, "previous": A, "backup": BACKUP, "migration": 12}) in (
        server.commands[s(".deploy.json")].replace("'\"'\"'", "'")
    )


def test_the_install_runs_as_the_service_user_in_its_own_shell():
    server = FakeServer()
    code(server)
    install = server.commands[server.index("pip install")]
    assert install.startswith("sudo -H -u finaethrex bash -o pipefail -ec ")
    assert f"cd {REL}/{NEW} && python3.12 -m venv .venv" in install


def test_a_failed_install_switches_nothing():
    server = FakeServer()
    server.fail = ["pip install"]
    with pytest.raises(deploy.DeployError, match=f"Nothing was switched: {A} is still live"):
        code(server)
    assert not server.has("app.new") and not server.has("systemctl")
    assert not server.has("finaethrex-backup --db")
    assert server.links[deploy.APP] == A


def test_a_backup_that_does_not_say_ok_switches_nothing():
    server = FakeServer()
    server.fail = ["finaethrex-backup --db"]
    with pytest.raises(deploy.DeployError, match="Nothing was switched"):
        code(server)
    assert not server.has("app.new")


def test_an_upload_with_the_wrong_md5_stops_before_anything_changes():
    server = FakeServer()
    server.md5 = {"/home/ubuntu/finaethrex-upload/20261208T200000Z/release.tar.gz": "other"}
    with pytest.raises(deploy.DeployError, match="not the file that was built"):
        code(server)
    assert not server.has("tar -C") and not server.has("systemctl")


def test_a_failed_health_check_switches_back_without_touching_the_database():
    server = FakeServer()
    server.health[NEW] = ('{"status": "unavailable"}', "503")
    with pytest.raises(deploy.DeployError, match=f"{A} is live again; database untouched"):
        code(server)
    assert server.links == {deploy.APP: A, deploy.PREVIOUS: B}
    assert not server.has("systemctl stop")
    assert server.index("app.new") < server.index("systemctl restart")
    restarts = [c for c in server.commands if "systemctl restart" in c]
    assert len(restarts) == 2  # into the new release, and back into the old one


def test_the_wrong_version_answering_counts_as_a_failure():
    server = FakeServer()
    server.health[NEW] = (json.dumps({"status": "ok", "version": A}), "200")
    with pytest.raises(deploy.DeployError, match="did not answer ok"):
        code(server)
    assert server.links[deploy.APP] == A


def test_when_migrations_ran_the_pre_deploy_backup_is_restored():
    server = FakeServer(migration=11)
    server.migrate_to = 12
    server.incoming = 11
    server.health[NEW] = ("", "000")
    with pytest.raises(deploy.DeployError, match=f"database restored from {BACKUP}"):
        code(server)
    s = server.index
    assert server.links[deploy.APP] == A and server.migration == 11
    # switched back first, then stop, set the migrated file aside with its -wal/-shm,
    # copy the backup in (the backup itself is kept), start
    # the backup is copied in beside the live file before anything is stopped
    assert s("app.new") < s(f"-m 640 {BACKUP}") < s("systemctl stop")
    assert s("systemctl stop") < s(".replaced-20261208T200000Z") < s("systemctl start")


def test_a_database_newer_than_the_release_is_refused_before_switching():
    server = FakeServer(migration=13)
    with pytest.raises(deploy.DeployError, match="knows 12"):
        code(server)
    assert not server.has("app.new")


def test_the_live_and_previous_release_cannot_be_deployed_over():
    with pytest.raises(deploy.DeployError, match="already live"):
        deployer(FakeServer(app=NEW)).code(NEW, Path("x"), "goodmd5")
    with pytest.raises(deploy.DeployError, match="use `rollback`"):
        deployer(FakeServer(previous=NEW)).code(NEW, Path("x"), "goodmd5")


def test_a_plain_app_folder_must_be_converted_first():
    server = FakeServer()
    server.answer = lambda c: deploy.Result(0, "NOTLINK\n")
    with pytest.raises(deploy.DeployError, match="convert"):
        code(server)


# pruning -------------------------------------------------------------------------------


@pytest.mark.parametrize("keep", [2, 3])
def test_pruning_keeps_the_newest_and_never_the_current_or_previous(keep):
    # previous (B) is the oldest folder on disk: it is kept all the same
    server = FakeServer(app=A, releases=(A, NEW, OLD1, OLD2, B))
    server.links[deploy.APP] = NEW
    server.links[deploy.PREVIOUS] = B
    deployer(server, keep=keep).prune()
    assert NEW in server.releases and B in server.releases
    assert len(server.releases) == max(keep, 2)
    assert OLD2 not in server.releases


def test_keep_below_two_is_refused():
    with pytest.raises(deploy.DeployError):
        deployer(FakeServer(), keep=1)


# rollback ------------------------------------------------------------------------------


def test_rollback_swaps_current_and_previous():
    server = FakeServer()
    deployer(server).rollback()
    assert server.links == {deploy.APP: B, deploy.PREVIOUS: A}
    assert server.index("app.new") < server.index("systemctl restart")


def test_rollback_refuses_a_database_the_previous_code_does_not_know():
    server = FakeServer(migration=12)
    server.migrations[B] = 11
    with pytest.raises(deploy.DeployError, match="--restore-db"):
        deployer(server).rollback()
    assert not server.has("app.new")


def test_rollback_with_a_backup_restores_it():
    server = FakeServer()
    server.migrations[B] = 11
    server.incoming = 11
    deployer(server).rollback(BACKUP)
    assert server.links[deploy.APP] == B and server.migration == 11
    assert server.index("app.new") < server.index("systemctl stop")


def test_rollback_restores_only_from_the_server_backup_or_data_folders():
    with pytest.raises(deploy.DeployError, match="--restore-db /etc/passwd"):
        deployer(FakeServer()).rollback("/etc/passwd")


# convert -------------------------------------------------------------------------------


def convert_server():
    server = FakeServer()
    base = server.answer

    def answer(c):
        if "then echo link; elif [ -d" in c:
            return deploy.Result(0, "dir\n")
        return base(c)

    server.answer = answer
    return server


def test_convert_checks_the_live_code_then_copies_and_switches():
    server = convert_server()
    deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    s = server.index
    assert s("md5sum --quiet -c") < s(f"cp -a -T {deploy.APP} {REL}/{A}") < s("--read-only")
    assert s("--read-only") < s("finaethrex-backup --db") < s("app.pre-release-")
    switch = server.commands[s("app.pre-release-")]
    assert switch.index("ln -sfnT") < switch.index("mv -T /opt/finaethrex/app /opt")
    assert not server.has(f"rm -rf {deploy.APP}") and not server.has(
        "rm -rf -- /opt/finaethrex/app"
    )


def test_convert_puts_the_folder_back_if_the_release_does_not_start():
    server = convert_server()
    server.health[A] = ("", "000")
    with pytest.raises(deploy.DeployError, match="original folder again"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    back = server.index(
        "mv -T /opt/finaethrex/app.pre-release-20261208T200000Z /opt/finaethrex/app"
    )
    assert server.index("app.new") < back < len(server.commands) - 1
    assert "systemctl restart" in server.commands[back + 1]


def test_convert_refuses_live_code_that_is_not_the_commit():
    server = convert_server()
    server.fail = ["md5sum --quiet -c"]
    with pytest.raises(deploy.DeployError):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    assert not server.has("cp -a")


def test_convert_runs_once():
    with pytest.raises(deploy.DeployError, match="not a plain folder"):
        deployer(FakeServer()).convert(A, Path("m"), "goodmd5")


# data ----------------------------------------------------------------------------------

COPY = (Path("finaethrex.db"), "goodmd5", 12, 5)


def test_data_checks_the_upload_then_stops_backs_up_checkpoints_and_swaps():
    server = FakeServer()
    deployer(server).data(COPY, (Path("m.tgz"), "goodmd5"), None)
    s = server.index
    stamp = "20261208T200000Z"
    assert s("PUT") < s("md5sum /home") < s(f"finaethrex.db.incoming-{stamp}")
    assert s("schema_migrations") < s("systemctl stop")  # the copy is read on the server first
    assert s("systemctl stop") < s("finaethrex-backup --db") < s("wal_checkpoint")
    remove = s("rm -f /opt/finaethrex/data/finaethrex.db-wal")
    assert s("wal_checkpoint") < remove
    assert f"mv -T {deploy.DB} {deploy.DB}.prev-{stamp}" in server.commands[remove]
    assert remove < s(f"mv -T {deploy.DB}.incoming-{stamp} {deploy.DB}")
    assert s(f"{deploy.MARKET}.prev-{stamp}") < s(f"mv -T {deploy.MARKET}.new-{stamp}")
    assert s(f"mv -T {deploy.MARKET}.new-") < s("systemctl start") < s("/healthz")


def test_data_with_the_wrong_md5_on_the_server_never_stops_the_service():
    server = FakeServer()
    server.md5 = {"/home/ubuntu/finaethrex-upload/20261208T200000Z/finaethrex.db": "stale"}
    with pytest.raises(deploy.DeployError, match="not the file that was built"):
        deployer(server).data(COPY, None, None)
    assert not server.has("systemctl")


def test_data_at_another_migration_than_the_live_code_is_not_uploaded():
    server = FakeServer()
    with pytest.raises(deploy.DeployError, match="at migration 10; the live code"):
        deployer(server).data((Path("f.db"), "goodmd5", 10, 5), None, None)
    assert server.puts == []


def test_data_that_reads_differently_on_the_server_is_removed_unused():
    server = FakeServer()
    server.runs = 4
    with pytest.raises(deploy.DeployError, match="service was not stopped"):
        deployer(server).data(COPY, None, None)
    assert not server.has("systemctl") and server.has("rm -rf -- /opt/finaethrex/data/fin")


def test_unhealthy_new_data_is_replaced_by_the_previous_files():
    server = FakeServer()
    server.health[A] = ("", "000")
    with pytest.raises(deploy.DeployError, match="previous data back"):
        deployer(server).data(COPY, (Path("m.tgz"), "goodmd5"), None)
    s = server.index
    stamp = "20261208T200000Z"
    # the new file goes to .failed- and the previous one back, decided on the server
    undo = server.commands[s(f"mv -T {deploy.DB}.prev-{stamp}$s {deploy.DB}$s")]
    assert undo.index(f".failed-{stamp}") < undo.index(f"mv -T {deploy.DB}.prev-{stamp}$s")
    back = s(f"mv -T {deploy.MARKET}.prev-{stamp} {deploy.MARKET}")
    starts = [i for i, c in enumerate(server.commands) if "systemctl start" in c]
    assert s(f"mv -T {deploy.DB}.prev-{stamp}$s") < back < starts[-1]


# local ---------------------------------------------------------------------------------


def test_the_database_copy_is_made_with_backup_and_checked(tmp_path):
    source = tmp_path / "source.db"
    conn = connect(source)
    migrate(conn, datetime(2026, 12, 1, tzinfo=UTC))
    conn.close()
    copy, version, runs = deploy.build_db_copy(source, tmp_path)
    assert copy == tmp_path / "finaethrex.db"
    assert (version, runs) == (load_migrations()[-1].version, 0)
    with sqlite3.connect(copy) as check:
        assert check.execute("pragma journal_mode").fetchone()[0] == "delete"


def test_the_work_folder_is_new_and_never_under_the_temp_folder(tmp_path, monkeypatch):
    with pytest.raises(deploy.DeployError, match="use a folder of your own"):
        deploy.work_folder(Path(deploy.tempfile.gettempdir()) / "x", "s")
    monkeypatch.setattr(deploy.tempfile, "gettempdir", lambda: "/nonexistent-temp")
    assert deploy.work_folder(tmp_path, "s") == tmp_path.resolve() / "s"
    with pytest.raises(FileExistsError):
        deploy.work_folder(tmp_path, "s")


def test_the_manifest_lists_every_file_of_the_archive(tmp_path):
    import tarfile

    (tmp_path / "a.txt").write_text("hello")
    archive = tmp_path / "r.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(tmp_path / "a.txt", arcname="src/a.txt")
    assert deploy.manifest(archive) == "5d41402abc4b2a76b9719d911017c592  ./src/a.txt\n"


# dry run -------------------------------------------------------------------------------


def test_dry_run_prints_every_remote_command_and_runs_none(monkeypatch, capsys, tmp_path):
    real_run = deploy.subprocess.run
    called = []

    def run(args, *a, **kw):
        called.append(args[0])
        assert args[0] == "git", "only local git reads may run"
        return real_run(args, *a, **kw)

    monkeypatch.setattr(deploy.subprocess, "run", run)
    work = tmp_path / "work"
    argv = ["--host", "h", "--key", "k", "--dry-run", "--work", str(work)]
    assert deploy.main([*argv, "code", "--commit", "HEAD", "--allow-unmerged"]) == 0
    out = capsys.readouterr().out
    assert "[dry-run] scp:" in out and "pip install" in out and "systemctl restart" in out
    assert "app.new" in out and "finaethrex-backup" in out
    assert not work.exists()
    assert set(called) <= {"git"}
    for command in ("rollback", "status"):
        assert deploy.main([*argv, command]) == 0
    assert deploy.main([*argv, "data", "--db", "x.db", "--market-data", "m"]) == 0
    assert "wal_checkpoint" in capsys.readouterr().out
    assert not work.exists()


def test_a_rollback_that_fails_says_so_and_names_the_backup():
    server = FakeServer(migration=11)
    server.migrate_to = 12
    server.incoming = 11
    server.health[NEW] = ("", "000")
    server.fail = [f"-m 640 {BACKUP}"]
    with pytest.raises(deploy.DeployError, match=f"ROLLBACK FAILED TOO.*{BACKUP}"):
        code(server)


# review of #62 ---------------------------------------------------------------------------


def test_restore_copies_the_backup_in_before_stopping_so_a_failed_copy_stops_nothing():
    server = FakeServer()
    server.incoming = 11
    server.fail = [f"-m 640 {BACKUP}"]
    with pytest.raises(deploy.DeployError):
        deployer(server).restore_db(BACKUP, 11)
    assert not server.has("systemctl stop") and not server.has(".replaced-")


def test_a_restore_that_fails_after_the_stop_puts_the_live_file_back_and_starts():
    server = FakeServer()
    server.incoming = 11
    server.fail = [f"mv -T {deploy.DB}.incoming-"]
    with pytest.raises(deploy.DeployError, match="put back"):
        deployer(server).restore_db(BACKUP, 11)
    s = server.index
    back = s(f"mv -T {deploy.DB}.replaced-20261208T200000Z$s {deploy.DB}$s")
    assert s("systemctl stop") < back < s("systemctl start")


def test_a_backup_at_the_wrong_migration_is_refused_before_stopping():
    server = FakeServer()
    server.incoming = 10
    with pytest.raises(deploy.DeployError, match="migration 10"):
        deployer(server).restore_db(BACKUP, 11)
    assert not server.has("systemctl stop")


@pytest.mark.parametrize(
    "path",
    [
        deploy.DB,
        "/opt/finaethrex/backups/../data/finaethrex.db",
        "/opt/finaethrex/data/finaethrex.db-wal",
        "/opt/finaethrex/data/other.db",
        "/etc/passwd",
    ],
)
def test_restore_db_accepts_only_backups_and_kept_files(path):
    server = FakeServer()
    with pytest.raises(deploy.DeployError, match="--restore-db"):
        deployer(server).rollback(path)
    assert not server.has("app.new")


def test_restore_db_accepts_a_kept_previous_file():
    path = "/opt/finaethrex/data/finaethrex.db.prev-20261201T100000Z"
    assert deploy.restore_source(path) == path
    assert (
        deploy.restore_source("/opt/finaethrex/backups/./x.db")
        == BACKUP.rsplit("/", 1)[0] + "/x.db"
    )


def test_rollback_checks_the_backup_before_switching():
    server = FakeServer()
    server.migrations[B] = 11
    server.incoming = 12  # the backup is newer than the previous code
    with pytest.raises(deploy.DeployError, match="knows 11"):
        deployer(server).rollback(BACKUP)
    assert not server.has("app.new") and not server.has("systemctl stop")


def test_rollback_with_a_missing_backup_switches_nothing():
    server = FakeServer()
    server.fail = [f"test -f {BACKUP}"]
    with pytest.raises(deploy.DeployError):
        deployer(server).rollback(BACKUP)
    assert not server.has("app.new")


def test_an_unhealthy_rollback_switches_back():
    server = FakeServer()
    server.health[B] = ("", "000")
    with pytest.raises(deploy.DeployError, match=f"switched back to {A}"):
        deployer(server).rollback()
    assert server.links == {deploy.APP: A, deploy.PREVIOUS: B}


def test_convert_puts_the_folder_back_when_the_switch_fails_half_way():
    server = convert_server()
    server.fail = ["mv -T /opt/finaethrex/app.new /opt/finaethrex/app"]
    with pytest.raises(deploy.DeployError, match="original folder"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    back = server.index(
        "mv -T /opt/finaethrex/app.pre-release-20261208T200000Z /opt/finaethrex/app"
    )
    assert back < server.index("systemctl restart")


def test_convert_puts_the_folder_back_when_the_restart_fails():
    server = convert_server()
    server.fail = ["systemctl restart"]
    with pytest.raises(deploy.DeployError, match="original folder"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    assert server.has("mv -T /opt/finaethrex/app.pre-release-20261208T200000Z /opt/finaethrex/app")


def test_data_recovery_keeps_going_after_a_failed_step_and_reports_it():
    server = FakeServer()
    server.health[A] = ("", "000")
    server.fail = [f"mv -T {deploy.DB}.prev-20261208T200000Z$s {deploy.DB}$s"]
    with pytest.raises(deploy.DeployError, match="COULD NOT"):
        deployer(server).data(COPY, (Path("m.tgz"), "goodmd5"), None)
    s = server.index
    assert s(f"mv -T {deploy.DB}.prev-") < s(
        f"mv -T {deploy.MARKET}.prev-20261208T200000Z {deploy.MARKET}"
    )
    starts = [i for i, c in enumerate(server.commands) if "systemctl start" in c]
    assert starts[-1] > s(f"mv -T {deploy.DB}.prev-")


def test_an_unreadable_database_after_a_failed_deploy_is_not_overwritten():
    server = FakeServer()
    server.health[NEW] = ("", "000")
    original = server.answer

    def answer(c):
        if "systemctl restart" in c and server.links[deploy.APP] == NEW:
            server.unreadable = True
        return original(c)

    server.answer = answer
    with pytest.raises(deploy.DeployError, match=f"could not be read.*NOT restored.*{BACKUP}"):
        code(server)
    assert not server.has(f"-m 640 {BACKUP}") and not server.has(".replaced-")
    assert server.links[deploy.APP] == A


def test_the_backup_is_the_last_step_before_the_switch():
    server = FakeServer()
    code(server)
    s = server.index
    between = server.commands[s("finaethrex-backup --db") + 1 : s("app.new")]
    assert len(between) == 1 and ".deploy.json" in between[0]


def test_a_database_that_cannot_be_read_stops_a_deploy_before_the_switch():
    server = FakeServer()
    server.unreadable = True
    with pytest.raises(deploy.DeployError, match="could not be read"):
        code(server)
    assert not server.has("app.new")


def test_a_database_that_cannot_be_read_stops_a_rollback():
    server = FakeServer()
    server.unreadable = True
    with pytest.raises(deploy.DeployError, match="could not be read"):
        deployer(server).rollback()
    assert not server.has("app.new")


def test_releases_are_checked_with_their_own_interpreter():
    server = FakeServer()
    deployer(server).check_release(B)
    (command,) = server.commands
    assert f"{REL}/{B}/.venv/bin/python -m finaethrex.api.main --help" in command
    assert f"{REL}/{B}/.venv/bin/python -c" in command


# review of #62, round 2 ------------------------------------------------------------------


def test_a_failed_app_switch_puts_previous_back_in_the_same_command():
    server = FakeServer()
    deployer(server).switch(NEW, A)
    (command,) = [c for c in server.commands if "app.new" in c]
    main, _, recovery = command.partition("|| {")
    assert main.index("previous.new") < main.index("app.new")
    assert 'ln -sfnT "$old"' in recovery and "exit 1" in recovery


def test_a_rollback_with_a_restore_does_not_need_the_live_database_to_answer():
    server = FakeServer()
    server.unreadable = True  # e.g. the file is damaged: that is why it is restored
    server.migrations[B] = 11
    server.incoming = 11
    deployer(server).rollback(BACKUP)
    assert server.links[deploy.APP] == B and server.migration == 11


def test_a_rollback_whose_switch_fails_drops_the_staged_copy_and_stops_nothing():
    server = FakeServer()
    server.incoming = 12
    server.fail = ["mv -T /opt/finaethrex/app.new /opt/finaethrex/app"]
    with pytest.raises(deploy.DeployError, match="look for"):
        deployer(server).rollback(BACKUP)
    assert server.has(f"rm -f -- {deploy.DB}.incoming-")
    assert not server.has("systemctl stop")


def test_an_unreadable_database_is_its_own_error_type():
    server = FakeServer()
    server.health[NEW] = ("", "000")
    original = server.answer

    def answer(c):
        if "systemctl restart" in c and server.links[deploy.APP] == NEW:
            server.unreadable = True
        return original(c)

    server.answer = answer
    with pytest.raises(deploy.NotRestored):
        code(server)


def test_the_restore_source_is_checked_on_the_server_for_links_and_the_live_file():
    server = FakeServer()
    server.incoming = 11
    deployer(server).restore_db(BACKUP, 11)
    check = server.commands[server.index(f"test -f {BACKUP}")]
    assert f"test ! -L {BACKUP}" in check and f'"$(realpath -m {deploy.DB})"' in check
    s = server.index
    # the copy (and any -wal) is checkpointed before its migration is read
    assert s(f"-m 640 {BACKUP}") < s("wal_checkpoint") < s("select max(version)")
