"""scripts/deploy.py against a fake server that records every command. Offline: nothing
is run over SSH; the fake keeps just enough state (the two symlinks, the release folders,
the database's migration, how each release answers the check) to follow each path."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("deploy", ROOT / "scripts" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
sys.modules["deploy"] = deploy
spec.loader.exec_module(deploy)

A, B, NEW, OLD1, OLD2 = (c * 40 for c in "abcde")
REL = deploy.RELEASES
BACKUP = "/opt/finaethrex/backups/deploy/finaethrex-0-2026.db"


class FakeServer:
    def __init__(self, *, app=A, previous=B, releases=(NEW, A, B), migration=12):
        self.links = {deploy.APP: app, deploy.PREVIOUS: previous}
        self.releases = list(releases)  # newest first, as ls -1t
        self.migration = migration
        self.migrations = {}  # release -> newest migration it knows (default 12)
        self.health = {}  # release -> (is-active, /login code); default ("active", "200")
        self.migrate_to = None  # the migration a restart of NEW leaves the database at
        self.unreadable = False  # the database does not answer the probe
        self.fail = []  # substrings of commands that fail
        self.md5 = {}  # server path -> md5 answered (default: what was uploaded)
        self.stopped = False
        self.backup_path = BACKUP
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
        if c.startswith("md5sum"):
            path = c.split()[-1].strip("'")
            return ok(0, f"{self.md5.get(path, 'goodmd5')}  {path}\n")
        if "schema_migrations" in c:
            if self.unreadable:
                return ok(1, "", "database is locked")
            return ok(0, f"{self.migration} 5\n")
        if "finaethrex-backup" in c and "--dest" in c:
            path = self.backup_path
            return ok(0, f"backup ok: {path} size=1 migration={self.migration} runs=5\n")
        if "sort -n | tail -1" in c:
            release = re.search(rf"{REL}/(\w+)/src", c).group(1)
            return ok(0, f"{self.migrations.get(release, 12):04d}\n")
        if "systemctl stop" in c:
            self.stopped = True
            return ok(0)
        if "systemctl restart" in c or "systemctl start" in c:
            if self.links[deploy.APP] == NEW and self.migrate_to is not None:
                self.migration = self.migrate_to
            return ok(0)
        if "systemctl is-active" in c:
            app = self.links[deploy.APP]
            state, code = self.health.get(app, ("active", "200"))
            return ok(0, f"{state}\n{code}\n{app}\n")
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

    def touches_the_database(self):
        """Any command that could move, copy over or delete the database file."""
        db = re.escape(deploy.DB)
        return [c for c in self.commands if re.search(rf"\b(mv|cp|install|rm)\b[^;&|]*{db}", c)]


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
    assert s("systemctl restart") < s("systemctl is-active")
    assert server.links == {deploy.APP: NEW, deploy.PREVIOUS: A}
    assert A in server.releases and not server.has(f"rm -rf -- {REL}/{A}")
    assert f"mv -T /opt/finaethrex/app.new {deploy.APP}" in server.commands[s("app.new")]
    assert server.touches_the_database() == []


def test_the_release_gets_a_version_file_with_its_commit():
    server = FakeServer()
    code(server)
    install = server.commands[server.index("-xzf")]
    assert f"{NEW} > {REL}/{NEW}/VERSION" in install
    check = server.commands[server.index("--read-only")]
    assert f"cat {REL}/{NEW}/VERSION" in check


def test_the_backup_is_the_last_step_before_the_switch():
    server = FakeServer()
    code(server)
    s = server.index
    between = server.commands[s("finaethrex-backup --db") + 1 : s("app.new")]
    assert len(between) == 2 and "test -f" in between[0] and ".deploy.json" in between[1]
    record = between[1].replace("'\"'\"'", "'")
    assert json.dumps({"sha": NEW, "previous": A, "backup": BACKUP, "migration": 12}) in record


def test_the_install_runs_as_the_service_user_in_its_own_shell():
    server = FakeServer()
    code(server)
    install = server.commands[server.index("pip install")]
    assert install.startswith("sudo -H -u finaethrex bash -o pipefail -ec ")
    assert f"cd {REL}/{NEW} && python3.12 -m venv .venv" in install


def test_releases_are_checked_with_their_own_interpreter():
    server = FakeServer()
    deployer(server).check_release(B)
    (command,) = server.commands
    assert f"{REL}/{B}/.venv/bin/python -m finaethrex.api.main --help" in command
    assert f"{REL}/{B}/.venv/bin/python -c" in command


@pytest.mark.parametrize("step", ["pip install", "--read-only", "finaethrex-backup --db"])
def test_a_failure_before_the_switch_switches_nothing(step):
    server = FakeServer()
    server.fail = [step]
    with pytest.raises(deploy.DeployError, match=f"Nothing was switched: {A} is still live"):
        code(server)
    assert not server.has("app.new") and not server.has("systemctl")
    assert server.links[deploy.APP] == A


def test_an_upload_with_the_wrong_md5_stops_before_anything_changes():
    server = FakeServer()
    server.md5 = {"/home/ubuntu/finaethrex-upload/20261208T200000Z/release.tar.gz": "other"}
    with pytest.raises(deploy.DeployError, match="not the file that was built"):
        code(server)
    assert not server.has("tar -C") and not server.has("systemctl")


def test_a_database_newer_than_the_release_is_refused_before_switching():
    server = FakeServer(migration=13)
    with pytest.raises(deploy.DeployError, match="knows 12"):
        code(server)
    assert not server.has("app.new")


def test_a_database_that_cannot_be_read_stops_a_deploy_before_the_switch():
    server = FakeServer()
    server.unreadable = True
    with pytest.raises(deploy.DeployError, match="could not be read"):
        code(server)
    assert not server.has("app.new")


def test_a_failed_check_switches_back_when_the_old_release_knows_the_database():
    server = FakeServer()
    server.health[NEW] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match=f"{A} is live again; database untouched"):
        code(server)
    assert server.links == {deploy.APP: A, deploy.PREVIOUS: B}
    # restarted into the new release; stopped, then started back on the old one
    assert len([c for c in server.commands if "systemctl restart" in c]) == 1
    assert server.index("systemctl stop") < server.index("systemctl start")
    assert server.touches_the_database() == []


def test_the_wrong_release_answering_counts_as_a_failure():
    server = FakeServer()
    original = server.answer

    def answer(c):
        if "systemctl is-active" in c:
            return deploy.Result(0, f"active\n200\n{A}\n")  # the link still names A
        return original(c)

    server.answer = answer
    with pytest.raises(deploy.DeployError, match="not healthy"):
        code(server)


def test_after_a_migration_the_new_release_stays_and_the_manual_steps_are_printed():
    server = FakeServer(migration=11)
    server.migrations[A] = 11
    server.migrate_to = 12
    server.health[NEW] = ("failed", "000")
    with pytest.raises(deploy.DeployError) as raised:
        code(server)
    message = str(raised.value)
    assert f"{NEW} is left linked" in message and "migration 12" in message
    assert BACKUP in message and "(migration 11)" in message
    assert deploy.restore_script(BACKUP, 11) in message.replace("'\"'\"'", "'")
    assert "rollback" in message
    # nothing restored, and the code is not switched back
    assert server.links[deploy.APP] == NEW and server.touches_the_database() == []
    assert len([c for c in server.commands if "app.new" in c]) == 1


def test_an_unreadable_database_after_a_failed_check_is_left_alone():
    server = FakeServer()
    server.health[NEW] = ("failed", "000")
    original = server.answer

    def answer(c):
        if "systemctl restart" in c and server.links[deploy.APP] == NEW:
            server.unreadable = True
        return original(c)

    server.answer = answer
    with pytest.raises(deploy.DeployError, match=f"could not be read.*\n.*{BACKUP}"):
        code(server)
    assert server.links[deploy.APP] == NEW and server.touches_the_database() == []


def test_a_switch_back_that_fails_says_so_and_names_the_backup():
    server = FakeServer()
    server.health[NEW] = ("failed", "000")
    original = server.answer
    switches = []

    def answer(c):
        if "app.new" in c:
            switches.append(c)
            if len(switches) == 2:
                return deploy.Result(1, "", "lost connection")
        return original(c)

    server.answer = answer
    with pytest.raises(deploy.DeployError, match=f"SWITCH BACK FAILED TOO(.|\n)*{BACKUP}"):
        code(server)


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


def test_a_failed_app_switch_puts_previous_back_in_the_same_command():
    server = FakeServer()
    deployer(server).switch(NEW, A)
    (command,) = [c for c in server.commands if "app.new" in c]
    main, _, recovery = command.partition("|| {")
    assert main.index("previous.new") < main.index("app.new")
    assert 'ln -sfnT "$old"' in recovery and "exit 1" in recovery


def test_the_check_is_over_ssh_without_any_new_endpoint():
    server = FakeServer()
    assert deployer(server).healthy(A)
    (command,) = server.commands
    assert "systemctl is-active finaethrex" in command
    assert "http://127.0.0.1:8000/login" in command and "healthz" not in command
    assert f"cat {deploy.APP}/VERSION" in command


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
    assert server.touches_the_database() == []


def test_rollback_refuses_a_database_the_previous_code_does_not_know():
    server = FakeServer(migration=12)
    server.migrations[B] = 11
    with pytest.raises(deploy.DeployError, match="by hand first"):
        deployer(server).rollback()
    assert not server.has("app.new")


def test_rollback_refuses_a_database_that_cannot_be_read():
    server = FakeServer()
    server.unreadable = True
    with pytest.raises(deploy.DeployError, match="could not be read"):
        deployer(server).rollback()
    assert not server.has("app.new")


def test_an_unhealthy_rollback_switches_back_when_current_can_run_on_the_database():
    server = FakeServer()  # the database is at 12, the newest migration A has
    server.health[B] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match=f"{A} is live again; database untouched"):
        deployer(server).rollback()
    assert server.links == {deploy.APP: A, deploy.PREVIOUS: B}
    s = server.index
    probe = max(i for i, c in enumerate(server.commands) if "schema_migrations" in c)
    assert s("systemctl restart") < s("systemctl stop") < probe < s("systemctl start")


def test_an_unhealthy_switch_back_after_a_rollback_is_stopped():
    server = FakeServer()
    server.health[B] = ("failed", "000")
    server.health[A] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match="did not come up either.*left stopped"):
        deployer(server).rollback()
    assert server.commands[-1].count("systemctl stop") == 1


def test_an_unhealthy_rollback_on_a_database_current_does_not_expect_stays_stopped():
    server = FakeServer(migration=11)  # a backup was put back; A would migrate it again
    server.migrations[B] = 11
    server.health[B] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match="left stopped"):
        deployer(server).rollback()
    # not back to A: the database may be a backup older than A expects
    assert server.links == {deploy.APP: B, deploy.PREVIOUS: A}
    stop = server.index("systemctl stop")
    assert "! systemctl is-active -q" in server.commands[stop]
    assert not any("restart" in c or "start" in c.split() for c in server.commands[stop + 1 :])


def test_a_rollback_whose_switch_fails_stops_nothing():
    server = FakeServer()
    server.fail = ["mv -T /opt/finaethrex/app.new /opt/finaethrex/app"]
    with pytest.raises(deploy.DeployError, match="nothing was stopped"):
        deployer(server).rollback()
    assert not server.has("systemctl stop") and not server.has("systemctl restart")


def test_the_tool_has_no_database_or_data_commands():
    with pytest.raises(SystemExit):
        deploy.main(["--host", "h", "--key", "k", "rollback", "--restore-db", BACKUP])
    with pytest.raises(SystemExit):
        deploy.main(["--host", "h", "--key", "k", "data", "--db", "x.db"])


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
    assert f"{A} > {REL}/{A}/VERSION" in server.commands[s("cp -a -T")]
    assert s("--read-only") < s("finaethrex-backup --db") < s("app.pre-release-")
    switch = server.commands[s("app.pre-release-")]
    assert switch.index("ln -sfnT") < switch.index("mv -T /opt/finaethrex/app /opt")
    assert not server.has("rm -rf -- /opt/finaethrex/app")
    assert server.touches_the_database() == []


@pytest.mark.parametrize(
    "fail",
    ["mv -T /opt/finaethrex/app.new /opt/finaethrex/app", "systemctl restart"],
)
def test_convert_puts_the_folder_back_when_the_switch_or_restart_fails(fail):
    server = convert_server()
    server.fail = [fail]
    with pytest.raises(deploy.DeployError, match="original folder"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    assert server.has("mv -T /opt/finaethrex/app.pre-release-20261208T200000Z /opt/finaethrex/app")


def test_convert_puts_the_folder_back_if_the_release_does_not_start():
    server = convert_server()
    server.health[A] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match="original folder again"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    back = server.index(
        "mv -T /opt/finaethrex/app.pre-release-20261208T200000Z /opt/finaethrex/app"
    )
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


# local ---------------------------------------------------------------------------------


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
    for command in ("rollback", "status"):
        assert deploy.main([*argv, command]) == 0
    assert deploy.main([*argv, "convert", "--commit", "HEAD"]) == 0
    assert "app.pre-release-" in capsys.readouterr().out
    assert not work.exists()
    assert set(called) <= {"git"}


# review of #62 (a935070) ----------------------------------------------------------------

UPLOAD = "/home/ubuntu/finaethrex-upload/20261208T200000Z"


def _failing_after_restart(server, *, unreadable=False):
    server.health[NEW] = ("failed", "000")
    original = server.answer

    def answer(c):
        if "systemctl restart" in c and server.links[deploy.APP] == NEW and unreadable:
            server.unreadable = True
        return original(c)

    server.answer = answer


def test_a_failed_check_stops_the_service_before_reading_the_migration():
    server = FakeServer()
    _failing_after_restart(server)
    with pytest.raises(deploy.DeployError):
        code(server)
    s = server.index
    stop = s("systemctl stop")
    assert "! systemctl is-active -q finaethrex" in server.commands[stop]
    probes = [i for i, c in enumerate(server.commands) if "schema_migrations" in c]
    assert probes[-1] > stop > s("systemctl restart")
    # back to the old release with a start, not a restart of whatever runs
    assert server.links[deploy.APP] == A and s("app.new") < stop < len(server.commands)


def test_if_the_stop_fails_nothing_else_is_done_and_the_steps_are_printed():
    server = FakeServer()
    _failing_after_restart(server)
    server.fail = ["systemctl stop"]
    with pytest.raises(deploy.DeployError, match="could not be stopped") as raised:
        code(server)
    stop = server.index("systemctl stop")
    assert not any("schema_migrations" in c for c in server.commands[stop:])
    assert server.links[deploy.APP] == NEW
    assert BACKUP in str(raised.value) and "sudo bash -c" in str(raised.value)


def test_after_a_migration_the_service_stays_stopped():
    server = FakeServer(migration=11)
    server.migrations[A] = 11
    server.migrate_to = 12
    _failing_after_restart(server)
    with pytest.raises(deploy.DeployError, match="service is stopped"):
        code(server)
    stop = server.index("systemctl stop")
    assert not any("systemctl start" in c or "restart" in c for c in server.commands[stop:])


@pytest.mark.parametrize("path", ["migrated", "unreadable", "switch back fails"])
def test_every_failure_after_the_switch_names_the_backup_and_the_steps(path):
    server = FakeServer(migration=11 if path == "migrated" else 12)
    if path == "migrated":
        server.migrations[A] = 11
        server.migrate_to = 12
    _failing_after_restart(server, unreadable=path == "unreadable")
    if path == "switch back fails":
        original = server.answer
        switches = []

        def answer(c):
            if "app.new" in c:
                switches.append(c)
                if len(switches) == 2:
                    return deploy.Result(1, "", "lost connection")
            return original(c)

        server.answer = answer
    if path == "not back":
        server.health[A] = ("failed", "000")
    with pytest.raises(deploy.DeployError) as raised:
        code(server)
    message = str(raised.value)
    assert BACKUP in message and "sudo bash -c" in message and "rollback" in message


def test_the_printed_steps_use_absolute_paths_and_stop_at_the_first_failure():
    script = deploy.restore_script(BACKUP, 11)
    assert "cd " not in script and script.startswith("set -euo pipefail")
    assert f"DB={deploy.DB};" in script and f"B={BACKUP};" in script
    assert "! systemctl is-active -q finaethrex" in script
    assert script.index("is-active") < script.index("mv -T")
    assert script.index("still there") < script.index("install -o")


def test_the_highest_migration_number_is_read_not_a_count():
    server = FakeServer()
    server.migrations[A] = 14
    assert deployer(server).release_migrations(A) == 14
    assert "sort -n | tail -1" in server.commands[-1]


def test_the_deploy_backup_goes_to_its_own_folder_and_must_exist():
    server = FakeServer()
    code(server)
    backup = server.commands[server.index("finaethrex-backup --db")]
    assert f"--dest {deploy.BACKUPS}/deploy" in backup
    assert server.index("finaethrex-backup --db") + 1 == server.index(f"test -f {BACKUP}")


def test_the_upload_folder_is_cleaned_even_when_the_deploy_fails():
    server = FakeServer()
    server.fail = ["pip install"]
    with pytest.raises(deploy.DeployError):
        code(server)
    assert server.commands[-1] == f"rm -rf -- {UPLOAD}"


def test_a_failed_tidy_up_after_a_healthy_switch_is_only_a_warning():
    server = FakeServer()
    said = []
    server.fail = ["ls -1t"]
    deploy.Deployer(
        server, stamp="20261208T200000Z", say=said.append, sleep=lambda _: None, health_tries=3
    ).code(NEW, Path("release.tar.gz"), "goodmd5")
    assert server.links[deploy.APP] == NEW
    done = next(i for i, line in enumerate(said) if line.startswith("DONE"))
    assert any(line.startswith("WARNING") for line in said[done:])


def test_convert_removes_a_half_made_copy_when_a_check_fails():
    server = convert_server()
    server.fail = ["--read-only"]
    with pytest.raises(deploy.DeployError, match="half-made copy is removed"):
        deployer(server).convert(A, Path("manifest.md5"), "goodmd5")
    cleanup = server.commands[server.index(f"rm -rf -- {REL}/{A}")]
    assert f"test ! -L {deploy.APP}" in cleanup  # only while nothing links to it
    assert not server.has("app.new")


def test_status_shows_the_live_release_newest_migration():
    server = FakeServer()
    said = []
    deploy.Deployer(server, say=said.append).status()
    assert f"app -> {A} (newest migration 12)" in said


def test_fetch_main_fetches_origin_main(monkeypatch):
    calls = []
    monkeypatch.setattr(deploy, "git", lambda *a: calls.append(a) or "")
    deploy.fetch_main()
    assert calls == [("fetch", "-q", "origin", "main")]


# review of #62 (8cdf56a) ----------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/opt/finaethrex/backups/deploy/x;touch${IFS}/p.db",
        "/opt/finaethrex/backups/deploy/$(reboot).db",
        "/opt/finaethrex/backups/deploy/`id`.db",
        "/opt/finaethrex/backups/deploy/../../data/finaethrex.db",
        "/opt/finaethrex/backups/finaethrex-0-2026.db",
    ],
)
def test_a_backup_path_that_is_not_a_plain_name_is_refused_before_the_switch(path):
    server = FakeServer()
    server.backup_path = path
    with pytest.raises(deploy.DeployError, match="refusing the backup path"):
        code(server)
    assert not server.has("app.new") and not server.has(".deploy.json")
    assert not any(path in c for c in server.commands if "finaethrex-backup" not in c)
    with pytest.raises(deploy.DeployError, match="refusing"):
        deploy.manual_restore(path, 12)


def test_the_backup_path_is_quoted_in_the_printed_script(monkeypatch):
    monkeypatch.setattr(deploy, "q", lambda value: f"<{value}>")
    assert f"B=<{BACKUP}>;" in deploy.restore_script(BACKUP, 12)


def test_a_home_folder_with_shell_characters_is_refused():
    server = FakeServer()
    original = server.answer
    server.answer = lambda c: (
        deploy.Result(0, "/home/x;rm -rf /\n") if c == "cd && pwd" else original(c)
    )
    with pytest.raises(deploy.DeployError, match="refusing the home folder"):
        code(server)
    assert not any("rm -rf /" in c for c in server.commands)


def test_a_failed_switch_does_not_stop_the_old_release():
    server = FakeServer()
    server.fail = ["mv -T /opt/finaethrex/app.new /opt/finaethrex/app"]
    with pytest.raises(deploy.DeployError, match="nothing was stopped"):
        code(server)
    assert server.links[deploy.APP] == A
    assert not server.has("systemctl stop") and not server.has("systemctl restart")


def test_a_successful_switch_back_does_not_send_anyone_to_restore():
    server = FakeServer()
    server.health[NEW] = ("failed", "000")
    with pytest.raises(deploy.DeployError) as raised:
        code(server)
    message = str(raised.value)
    assert "live again; database untouched" in message
    assert "sudo bash -c" not in message and "rollback" not in message


def test_the_printed_steps_disable_the_service_and_say_to_enable_it_after_rollback():
    printed = deploy.manual_restore(BACKUP, 11)
    script = deploy.restore_script(BACKUP, 11)
    assert script.index("is-active") < script.index("systemctl disable -q finaethrex")
    assert script.index("systemctl disable") < script.index("mv -T")
    assert printed.index("rollback") < printed.index("sudo systemctl enable finaethrex")


# review of #62 (ba24664) ----------------------------------------------------------------


def test_did_not_come_back_does_not_send_anyone_to_restore():
    server = FakeServer()
    server.health[NEW] = ("failed", "000")
    server.health[A] = ("failed", "000")
    with pytest.raises(deploy.DeployError, match="DID NOT COME BACK") as raised:
        code(server)
    assert "sudo bash -c" not in str(raised.value)


@pytest.mark.parametrize(
    "error", [deploy.subprocess.TimeoutExpired("ssh", 1800), OSError("no ssh binary")]
)
def test_ssh_timeouts_and_os_errors_become_deploy_errors(monkeypatch, error):
    def run(*a, **k):
        raise error

    monkeypatch.setattr(deploy.subprocess, "run", run)
    remote = deploy.SshRemote("h", "k", "u")
    with pytest.raises(deploy.DeployError):
        remote.run("true")
    assert remote.run("true", check=False).code == 255
    with pytest.raises(deploy.DeployError):
        remote.put(Path("x"), "y")


def test_origin_main_is_fetched_before_the_commit_is_resolved(monkeypatch, tmp_path):
    order = []
    monkeypatch.setattr(deploy, "fetch_main", lambda: order.append("fetch"))
    monkeypatch.setattr(deploy, "resolve_commit", lambda c: order.append("resolve") or NEW)
    monkeypatch.setattr(deploy, "is_merged", lambda sha: order.append("merged") or True)
    monkeypatch.setattr(deploy.Deployer, "code", lambda *a: None)
    argv = ["--host", "h", "--key", "k", "--dry-run", "--work", str(tmp_path / "w")]
    assert deploy.main([*argv, "code", "--commit", "origin/main"]) == 0
    assert order == ["fetch", "resolve", "merged"]


def test_the_health_wait_can_be_set(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(deploy.Deployer, "status", lambda self: seen.append(self.health_tries))
    argv = ["--host", "h", "--key", "k", "--dry-run"]
    assert deploy.main([*argv, "status"]) == 0
    assert deploy.main([*argv, "--health-wait", "300", "status"]) == 0
    assert seen == [30, 150]
