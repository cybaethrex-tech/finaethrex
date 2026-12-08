"""Deploy the read-only demo's code from this machine: release folders, an atomic symlink
switch, and rollback.

    python scripts/deploy.py --host <server-ip> --key <key>.pem [--dry-run] <command>

Commands (docs/deploy-demo.md §3 and §9):

- ``convert --commit 7a94638``: once. Turns the plain /opt/finaethrex/app folder into the
  first release (a copy in releases/<sha>) and makes app a symlink to it.
- ``code --commit <sha>``: installs that commit in releases/<sha> beside the running one,
  backs up the database (a copy into backups/, with the installed backup command),
  switches the app symlink, restarts and checks the service. On a failed check it
  switches back if the previous release knows the database's migration; otherwise it
  leaves the new release in place and prints the manual restore steps.
- ``rollback``: switches to the previous release; refused if the database is at a
  migration the previous release does not know.
- ``status``: shows the links, the releases and the database's migration.

The tool never moves, replaces or restores the database and never deploys market data:
those follow the manual procedure in docs/deploy-demo.md §4.

``--dry-run`` prints every remote command and runs none (nothing is built locally
either). The host, key and user always come from the command line: nothing about the
server is stored in the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

BASE = "/opt/finaethrex"
RELEASES = f"{BASE}/releases"
APP = f"{BASE}/app"
PREVIOUS = f"{BASE}/previous"
DATA = f"{BASE}/data"
DB = f"{DATA}/finaethrex.db"
BACKUPS = f"{BASE}/backups"
# The deploy's own backups: a folder of their own, so the scheduled backups' rotation
# (--keep in backups/) never deletes the one a failed deploy points to.
DEPLOY_BACKUPS = f"{BACKUPS}/deploy"
# Values read back from the server go into commands run as root or printed for a person
# to paste: each is checked against a strict pattern first, and quoted as well.
BACKUP_RE = re.compile(r"/opt/finaethrex/backups/deploy/[A-Za-z0-9._-]+\.db")
HOME_RE = re.compile(r"/[A-Za-z0-9._/-]+")
SERVICE = "finaethrex"
SERVICE_USER = "finaethrex"
PORT = 8000
UPLOADS = "finaethrex-upload"  # in the SSH user's home on the server
DEFAULT_KEEP = 3
DEFAULT_HEALTH_WAIT = 60  # seconds the check waits for the service to answer
REPO = Path(__file__).resolve().parents[1]
DEFAULT_WORK = REPO / "deploy-work"  # gitignored
SHA_RE = re.compile(r"[0-9a-f]{40}")
q = shlex.quote

# Run as root on a file with no -wal (a backup, a fresh copy): "ok|damaged <migration>
# <runs>"; exit 1 unless whole. immutable=1 opens it without creating side files.
CHECK = (
    'import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?immutable=1", uri=True); '
    'ok = c.execute("pragma integrity_check").fetchone()[0]; '
    'print(ok if ok == "ok" else "damaged", '
    'c.execute("select max(version) from schema_migrations").fetchone()[0], '
    'c.execute("select count(*) from runs").fetchone()[0]); sys.exit(ok != "ok")'
)
STOP = (
    f"systemctl stop {SERVICE} && ! systemctl is-active -q {SERVICE}"
    ' || { echo "stop failed: nothing moved"; exit 1; }'
)
# Run on the server as the service user with the system python, read-only:
# "<migration> <runs>".
DB_INFO = (
    'import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True); '
    'print(c.execute("select max(version) from schema_migrations").fetchone()[0], '
    'c.execute("select count(*) from runs").fetchone()[0])'
)


class DeployError(RuntimeError):
    """A step failed. The message says what state the server was left in."""


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""
    err: str = ""


class Remote(Protocol):
    def run(self, command: str, *, check: bool = True, dry_output: str = "") -> Result: ...

    def put(self, local: Path, remote: str) -> None: ...


class SshRemote:
    """Runs each command with ``ssh``; never prompts (BatchMode)."""

    def __init__(self, host: str, key: str, user: str) -> None:
        self.target = f"{user}@{host}"
        self.options = ["-i", key, "-o", "BatchMode=yes"]

    def run(self, command: str, *, check: bool = True, dry_output: str = "") -> Result:
        try:
            done = subprocess.run(
                ["ssh", *self.options, self.target, command],
                capture_output=True,
                text=True,
                timeout=1800,
            )
            result = Result(done.returncode, done.stdout, done.stderr)
        except (subprocess.TimeoutExpired, OSError) as exc:
            # as ssh reports a lost connection, so every caller handles it the same way
            result = Result(255, "", f"ssh did not finish: {exc}")
        if check and result.code != 0:
            raise DeployError(f"failed ({result.code}): {command}\n{result.err.strip()}")
        return result

    def put(self, local: Path, remote: str) -> None:
        try:
            done = subprocess.run(
                ["scp", "-q", *self.options, str(local), f"{self.target}:{remote}"],
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise DeployError(f"upload of {local} failed: {exc}") from exc
        if done.returncode != 0:
            raise DeployError(f"upload of {local} failed: {done.stderr.strip()}")


class DryRun:
    """Prints each command instead of running it, and answers with a placeholder."""

    def __init__(self, out: Callable[[str], None] = print) -> None:
        self.out = out

    def run(self, command: str, *, check: bool = True, dry_output: str = "") -> Result:
        self.out(f"  [dry-run] ssh: {command}")
        return Result(0, dry_output)

    def put(self, local: Path, remote: str) -> None:
        self.out(f"  [dry-run] scp: {local} -> {remote}")


def root(command: str) -> str:
    return f"sudo bash -o pipefail -ec {q(command)}"


def as_service(command: str) -> str:
    """The service user, in its own shell: /opt/finaethrex is mode 750, so a ``cd`` there
    as the SSH user fails, which once left the commands after it running elsewhere."""
    return f"sudo -H -u {SERVICE_USER} bash -o pipefail -ec {q(command)}"


def md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def stamp_now() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def safe_backup(path: str) -> str:
    """A backup path from the server's output, accepted only if it is plainly a file in
    backups/deploy/ (it is put into a root script and printed for a person to run)."""
    if not BACKUP_RE.fullmatch(path):
        raise DeployError(
            f"refusing the backup path {path!r}: not a file name in {DEPLOY_BACKUPS}/"
        )
    return path


def restore_script(backup: str, before: int) -> str:
    """A script, run as root on the server, that puts ``backup`` in place of the database:
    absolute paths (no cd), stops at the first failure, checks the backup before anything
    is moved, moves nothing unless the service is stopped, moves the database and its
    -wal/-shm aside as a set, installs only if none of them is left, and checks the
    result. It leaves the service stopped: ``rollback`` starts the previous release."""
    check = f"python3 -c {q(CHECK)}"
    each = 'for s in "" -wal -shm; do if [ -e "$DB$s" ]; then'
    safe_backup(backup)
    lines = [
        "set -euo pipefail",
        f"DB={DB}; B={q(backup)}; F=$(date -u +%Y%m%dT%H%M%SZ)",
        'test -f "$B" && test ! -L "$B" && test ! -e "$B-wal"'
        ' || { echo "$B is not a plain backup file: nothing moved"; exit 1; }',
        f'out=$({check} "$B") || {{ echo "$B is damaged or unreadable: nothing moved"; exit 1; }}',
        f'set -- $out; [ "$2" = {int(before)} ]'
        f' || {{ echo "$B is at migration $2, not {int(before)}: nothing moved"; exit 1; }}',
        STOP,
        # so a reboot cannot start the failing release on the restored backup
        f"systemctl disable -q {SERVICE}",
        f'{each} mv -T "$DB$s" "$DB.failed-$F$s"; fi; done',
        f'{each} echo "$DB$s is still there: not installing"; exit 1; fi; done',
        f'install -o {SERVICE_USER} -g {SERVICE_USER} -m 640 "$B" "$DB"',
        f'out=$({check} "$DB"); set -- $out; [ "$2" = {before} ]',
        f'echo "restored $B (migration {before}); the replaced files are $DB.failed-$F*;'
        ' the service is stopped and disabled: enable it again after rollback"',
    ]
    return "\n".join(lines) + "\n"


def manual_restore(backup: str, before: int) -> str:
    """The exact steps to put the pre-deploy backup back by hand, then roll back."""
    return (
        "To put the database back (docs/deploy-demo.md §4), run on the server:\n"
        f"  sudo bash -c {q(restore_script(backup, before))}\n"
        "then from this machine: python scripts/deploy.py ... rollback\n"
        f"and then on the server: sudo systemctl enable {SERVICE}"
    )


# local -------------------------------------------------------------------------------


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def resolve_commit(commit: str) -> str:
    try:
        return git("rev-parse", "--verify", f"{commit}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise DeployError(f"{commit!r} is not a commit here: {exc.stderr.strip()}") from exc


def fetch_main() -> None:
    """Bring origin/main up to date, before a commit is resolved or checked against it."""
    try:
        git("fetch", "-q", "origin", "main")
    except subprocess.CalledProcessError as exc:
        raise DeployError(f"git fetch origin main failed: {exc.stderr.strip()}") from exc


def is_merged(sha: str) -> bool:
    done = subprocess.run(
        ["git", "-C", str(REPO), "merge-base", "--is-ancestor", sha, "origin/main"]
    )
    return done.returncode == 0


def work_folder(base: Path, stamp: str) -> Path:
    """A new folder for this run's files, never under the system temp folder: on 8 Dec
    2026 an older file left in /tmp was uploaded instead of the one just made."""
    resolved = base.resolve()
    temp = Path(tempfile.gettempdir()).resolve()
    if resolved == temp or temp in resolved.parents:
        raise DeployError(f"--work {base} is under {temp}: use a folder of your own")
    folder = resolved / stamp
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def build_archive(sha: str, folder: Path) -> Path:
    path = folder / f"release-{sha}.tar.gz"
    git("archive", "--format=tar.gz", "-o", str(path), sha)
    return path


def manifest(archive: Path) -> str:
    """``md5sum -c`` lines for every file in a release archive."""
    lines = []
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            if member.isfile():
                data = tar.extractfile(member).read()
                lines.append(f"{hashlib.md5(data).hexdigest()}  ./{member.name}")
    return "\n".join(lines) + "\n"


# the deployer ------------------------------------------------------------------------


class Deployer:
    def __init__(
        self,
        remote: Remote,
        *,
        dry_run: bool = False,
        keep: int = DEFAULT_KEEP,
        stamp: str | None = None,
        say: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
        health_tries: int = 30,
    ) -> None:
        if keep < 2:
            raise DeployError("--keep must be at least 2: the current and the previous")
        self.remote = remote
        self.dry = dry_run
        self.keep = keep
        self.stamp = stamp or stamp_now()
        self.say = say
        self.sleep = sleep
        self.health_tries = health_tries
        self._home: str | None = None

    # reading the server -----------------------------------------------------------

    def run(self, command: str, dry_output: str = "", check: bool = True) -> Result:
        return self.remote.run(command, check=check, dry_output=dry_output)

    def _release(self, link: str, placeholder: str) -> str | None:
        """The release sha a symlink points at; None if there is no such link."""
        out = self.run(
            root(
                f"if [ -L {link} ]; then readlink {link}; elif [ -e {link} ]; then echo NOTLINK; fi"
            ),
            dry_output=f"{RELEASES}/{placeholder}",
        ).out.strip()
        if not out:
            return None
        name = out.removeprefix(f"{RELEASES}/")
        if out == "NOTLINK" or not (SHA_RE.fullmatch(name) or (self.dry and name == placeholder)):
            raise DeployError(f"{link} is not a link to a release ({out}); has `convert` been run?")
        return name

    def current(self) -> str:
        sha = self._release(APP, "<current>")
        if sha is None:
            raise DeployError(f"{APP} does not exist")
        return sha

    def previous(self) -> str | None:
        return self._release(PREVIOUS, "<previous>")

    def home(self) -> str:
        if self._home is None:
            home = self.run("cd && pwd", dry_output="/home/user").out.strip()
            if not HOME_RE.fullmatch(home):
                raise DeployError(f"refusing the home folder {home!r} the server reported")
            self._home = home
        return self._home

    def db_migration(self) -> int | None:
        """The database's migration, read-only; None if it does not answer."""
        done = self.run(as_service(f"python3 -c {q(DB_INFO)} {DB}"), dry_output="0 0", check=False)
        try:
            return int(done.out.split()[0])
        except (ValueError, IndexError):
            return None

    def require_db(self) -> int:
        version = self.db_migration()
        if version is None:
            raise DeployError(f"the database {DB} could not be read; stopping here")
        return version

    def release_migrations(self, release: str) -> int:
        """The highest migration number a release's code has."""
        folder = f"{RELEASES}/{release}/src/finaethrex/store/migrations"
        out = self.run(
            as_service(
                f"ls -1 {q(folder)} | sed -n 's/^\\([0-9]\\{{4\\}}\\)_.*\\.sql$/\\1/p'"
                " | sort -n | tail -1"
            ),
            dry_output="0",
        ).out.strip()
        try:
            return int(out)
        except ValueError as exc:
            raise DeployError(f"no migrations found in {folder}") from exc

    # steps --------------------------------------------------------------------------

    def upload(self, local: Path, name: str, digest: str) -> str:
        """Upload to a new folder in the SSH user's home and check its md5 there."""
        folder = f"{self.home()}/{UPLOADS}/{self.stamp}"
        target = f"{folder}/{name}"
        self.run(f"mkdir -p {q(folder)}")
        self.remote.put(local, target)
        out = self.run(f"md5sum {q(target)}", dry_output=f"{digest}  {target}").out
        found = out.split()[0] if out.split() else ""
        if found != digest:
            raise DeployError(
                f"md5 of {target} on the server is {found or 'missing'}, here {digest}: "
                "not the file that was built. Nothing was changed."
            )
        return target

    def backup(self) -> tuple[str, int]:
        """A copy of the database into backups/, made by the installed backup command
        (it only reads the database); (path, migration)."""
        out = self.run(
            as_service(f"{APP}/.venv/bin/finaethrex-backup --db {DB} --dest {DEPLOY_BACKUPS}"),
            dry_output=f"backup ok: {DEPLOY_BACKUPS}/dry-run.db size=0 migration=0 runs=0",
        ).out
        match = re.search(r"^backup ok: (\S+) .*\bmigration=(\d+)", out, re.M)
        if match is None:
            raise DeployError(f"the backup did not print 'backup ok': {out.strip()}")
        path = safe_backup(match.group(1))
        self.run(root(f"test -f {q(path)}"))
        return path, int(match.group(2))

    def check_release(self, release: str) -> None:
        """With the release's own interpreter (a copied venv's scripts start
        /opt/finaethrex/app/.venv/bin/python, which may be another release's), and its
        VERSION file must name it."""
        folder = f"{RELEASES}/{release}"
        python = f"{folder}/.venv/bin/python"
        self.run(
            as_service(
                f"{python} -m finaethrex.api.main --help | grep -q -- --read-only"
                f" && {python} -c 'import finaethrex.store.backup'"
                f' && test "$(cat {folder}/VERSION)" = {release}'
            )
        )

    def switch(self, release: str, previous: str | None) -> None:
        """Point ``previous`` and then ``app`` at releases, each with a rename (atomic).
        If ``app`` cannot be switched, ``previous`` is put back as it was, so the release
        it named is not left unprotected from pruning."""
        if previous is None:
            set_previous = f"rm -f {PREVIOUS}"
        else:
            set_previous = (
                f"ln -sfnT {RELEASES}/{previous} {BASE}/previous.new"
                f" && mv -T {BASE}/previous.new {PREVIOUS}"
            )
        self.run(
            root(
                f"old=$(readlink {PREVIOUS} || true); {{ {set_previous}"
                f" && ln -sfnT {RELEASES}/{release} {BASE}/app.new"
                f" && mv -T {BASE}/app.new {APP}; }} || {{ rm -f {BASE}/app.new;"
                f' if [ -n "$old" ]; then ln -sfnT "$old" {BASE}/previous.new'
                f" && mv -T {BASE}/previous.new {PREVIOUS}; else rm -f {PREVIOUS}; fi; exit 1; }}"
            )
        )

    def healthy(self, release: str) -> bool:
        """Over SSH, until it holds: the service is active, /login answers 200 on the
        server, and the release ``app`` links to is ``release`` (its VERSION file)."""
        command = root(
            f"systemctl is-active {SERVICE} || true;"
            f" curl -s -o /dev/null --max-time 3 -w '%{{http_code}}\\n'"
            f" http://127.0.0.1:{PORT}/login || true;"
            f" cat {APP}/VERSION 2>/dev/null || echo none"
        )
        answer: list[str] = []
        for attempt in range(self.health_tries):
            if attempt:
                self.sleep(2)
            answer = self.run(command, dry_output=f"active\n200\n{release}").out.split()
            if answer == ["active", "200", release]:
                return True
            if answer[2:3] not in ([release], ["none"], []):  # another release is linked
                break
        self.say(f"  check answered {answer}")
        return False

    def prune(self) -> None:
        """Keep the newest ``keep`` releases, always including current and previous."""
        protect = {self.current(), self.previous()} - {None}
        out = self.run(root(f"ls -1t {RELEASES}"), dry_output="").out
        names = [n for n in out.split() if SHA_RE.fullmatch(n)]
        kept = [n for n in names if n in protect]
        for name in names:
            if name in protect:
                continue
            if len(kept) < self.keep:
                kept.append(name)
            else:
                self.say(f"  removing old release {name}")
                self.run(root(f"rm -rf -- {RELEASES}/{name}"))

    def clean_upload(self) -> None:
        """Best effort, never raises: the upload folder is only a staging copy."""
        if self._home is not None:
            self.run(f"rm -rf -- {q(f'{self._home}/{UPLOADS}/{self.stamp}')}", check=False)

    # commands ---------------------------------------------------------------------

    def code(self, sha: str, archive: Path, digest: str) -> None:
        current, previous = self.current(), self.previous()
        release = f"{RELEASES}/{sha}"
        if sha == current:
            raise DeployError(f"{sha} is already live")
        if sha == previous:
            raise DeployError(f"{sha} is the previous release: use `rollback`")
        self.say(f"1. upload {archive.name} (live: {current})")
        try:
            self._code(sha, release, archive, digest, current, previous)
        finally:
            self.clean_upload()

    def _code(
        self, sha: str, release: str, archive: Path, digest: str, current: str, previous: str | None
    ) -> None:
        try:
            staged = self.upload(archive, "release.tar.gz", digest)
            self.say(f"2. install in {release} (the running release is not touched)")
            self.run(
                root(
                    f"rm -rf -- {release} && install -d -o {SERVICE_USER} -g {SERVICE_USER}"
                    f" -m 750 {RELEASES} {release}"
                    f" && tar -C {release} --no-same-owner -xzf {q(staged)}"
                    f" && printf '%s\\n' {sha} > {release}/VERSION"
                    f" && chown -R {SERVICE_USER}:{SERVICE_USER} {release}"
                )
            )
            self.run(
                as_service(
                    f"cd {release} && python3.12 -m venv .venv && .venv/bin/pip install -q ."
                )
            )
            self.say("3. check it offers --read-only")
            self.check_release(sha)
            known_new = self.release_migrations(sha)
            known_old = self.release_migrations(current)
            version = self.require_db()
            if not self.dry and version > known_new:
                raise DeployError(
                    f"the database is at migration {version}, {sha} knows {known_new}"
                )
            # The last step before the switch, so the backup is as recent as it can be.
            self.say("4. back up the database (a copy into backups/)")
            backup, before = self.backup()
            self.say(f"  {backup} (migration {before})")
            record = {"sha": sha, "previous": current, "backup": backup, "migration": before}
            self.run(as_service(f"printf '%s\\n' {q(json.dumps(record))} > {release}/.deploy.json"))
        except DeployError as exc:
            raise DeployError(f"{exc}\nNothing was switched: {current} is still live.") from exc
        self.say(f"5. switch {APP} -> {release}, restart, check")
        try:
            self.switch(sha, current)
        except DeployError as exc:
            raise DeployError(
                f"deploy failed: the switch did not happen ({exc}); {current} is still linked and"
                f" running, nothing was stopped. Check `status`. The backup is {backup}."
            ) from exc
        try:
            self.run(root(f"systemctl restart {SERVICE}"))
            if not self.healthy(sha):
                raise DeployError(f"the service is not healthy on {sha}")
        except DeployError as exc:
            self.back_out(sha, current, previous, known_old, backup, before, exc)
        self.say(f"DONE: {sha} is live; {current} is the previous release; backup {backup}")
        try:
            self.prune()
        except DeployError as exc:
            self.say(f"WARNING: removing old releases failed (the deploy is done): {exc}")

    def back_out(
        self,
        sha: str,
        current: str,
        previous: str | None,
        known_old: int,
        backup: str,
        before: int,
        cause: Exception,
    ) -> None:
        """After a failed check. The tool never restores the database. It stops the
        service first (a failing release may still be migrating), then reads the
        database's migration: if the old release knows it, it switches back and starts;
        otherwise it leaves the new release linked and the service stopped (the old code
        would refuse the database, so starting it could not bring the site up). Every
        message names the backup and gives the manual restore steps."""
        self.say(f"FAILED: {cause}")
        steps = (
            f"The backup from just before the switch is {backup} (migration {before}).\n"
            + manual_restore(backup, before)
        )
        if self.run(root(STOP), check=False).code:
            raise DeployError(
                f"deploy failed: {cause}\nthe service could not be stopped, so nothing else "
                f"was done: {sha} is linked.\n{steps}"
            )
        version = self.db_migration()
        if not self.dry and (version is None or version > known_old):
            state = "could not be read" if version is None else f"is at migration {version}"
            raise DeployError(
                f"deploy failed: {cause}\n{sha} is left linked and the service is stopped: the "
                f"database {state} and {current} knows up to {known_old}, so it could not "
                f"start either.\n{steps}"
            )
        self.say(f"  the database is at migration {version}: switching back to {current}")
        try:
            self.switch(current, previous)
            self.run(root(f"systemctl start {SERVICE}"))
            back = self.healthy(current)
        except DeployError as exc:
            raise DeployError(
                f"deploy failed: {cause}\nTHE SWITCH BACK FAILED TOO: {exc}\nCheck `status`.\n"
                f"{steps}"
            ) from exc
        if back:
            raise DeployError(
                f"deploy failed: {cause}\n{current} is live again; database untouched"
            )
        raise DeployError(
            f"deploy failed: {cause}\n{current} DID NOT COME BACK: see journalctl -u finaethrex"
            f"; database untouched (at migration {version}, which {current} knows), so there"
            " is nothing to restore."
        )

    def rollback(self) -> None:
        """Switch to the previous release; any failure after the switch switches back."""
        current, previous = self.current(), self.previous()
        if previous is None:
            raise DeployError(f"there is no previous release ({PREVIOUS} is missing)")
        self.check_release(previous)
        known = self.release_migrations(previous)
        version = self.require_db()
        if not self.dry and version > known:
            raise DeployError(
                f"the database is at migration {version} but {previous} knows {known}: put "
                f"back the backup named in {RELEASES}/{current}/.deploy.json by hand first "
                "(the steps a failed deploy prints, or docs/deploy-demo.md §4)"
            )
        self.say(f"switch {APP} -> {previous} (previous becomes {current})")
        try:
            self.switch(previous, current)
        except DeployError as exc:
            raise DeployError(
                f"rollback failed: the switch did not happen ({exc}); {current} is still linked"
                " and nothing was stopped. Check `status`."
            ) from exc
        try:
            self.run(root(f"systemctl restart {SERVICE}"))
            if not self.healthy(previous):
                raise DeployError(f"{previous} is not healthy")
        except DeployError as exc:
            self.rollback_failed(current, previous, exc)
        self.say(f"DONE: {previous} is live; {current} is kept as the previous release")

    def rollback_failed(self, current: str, previous: str, cause: Exception) -> None:
        """``previous`` failed its check after the switch. Stop, then go back to
        ``current`` only if the database is at the migration it was running on (its newest);
        if a backup was put back for this rollback, ``current`` would migrate it again,
        so the service is left stopped."""
        head = f"rollback failed: {cause}\n"
        if self.run(root(STOP), check=False).code:
            raise DeployError(
                f"{head}{APP} -> {previous}; THE SERVICE COULD NOT BE STOPPED. "
                "See journalctl -u finaethrex and `status`."
            )
        version = self.db_migration()
        try:
            expected = self.release_migrations(current)
        except DeployError:
            expected = None
        if version is None or version != expected:
            state = "could not be read" if version is None else f"is at migration {version}"
            raise DeployError(
                f"{head}{APP} -> {previous}; the service is stopped and left stopped: the "
                f"database {state} and {current} runs on {expected}, so starting it is not "
                "safe either. See journalctl -u finaethrex and `status`."
            )
        self.say(f"  the database is at migration {version}: switching back to {current}")
        try:
            self.switch(current, previous)
            self.run(root(f"systemctl start {SERVICE}"))
            back = self.healthy(current)
            problem = "it is not healthy"
        except DeployError as exc:
            back, problem = False, str(exc)
        if back:
            raise DeployError(f"{head}{current} is live again; database untouched")
        stopped = not self.run(root(STOP), check=False).code
        raise DeployError(
            f"{head}switched back, but {current} did not come up either ({problem}); "
            + ("the service is left stopped." if stopped else "THE SERVICE COULD NOT BE STOPPED.")
            + " See journalctl -u finaethrex and `status`."
        )

    def convert(self, sha: str, listing: Path, digest: str) -> None:
        release = f"{RELEASES}/{sha}"
        kind = self.run(
            root(f"if [ -L {APP} ]; then echo link; elif [ -d {APP} ]; then echo dir; fi"),
            dry_output="dir",
        ).out.strip()
        if kind != "dir":
            raise DeployError(f"{APP} is not a plain folder ({kind or 'missing'}): nothing to do")
        self.run(root(f"test ! -e {release}"))
        try:
            self._convert(sha, release, listing, digest)
        finally:
            self.clean_upload()

    def _convert(self, sha: str, release: str, listing: Path, digest: str) -> None:
        self.say(f"1. check that {APP} is commit {sha}")
        staged = self.upload(listing, "manifest.md5", digest)
        self.run(root(f"cd {APP} && md5sum --quiet -c {q(staged)}"))
        self.say(f"2. copy it to {release} and check it")
        try:
            self.run(
                root(
                    f"install -d -o {SERVICE_USER} -g {SERVICE_USER} -m 750 {RELEASES}"
                    f" && cp -a -T {APP} {release}"
                    f" && printf '%s\\n' {sha} > {release}/VERSION"
                    f" && chown {SERVICE_USER}:{SERVICE_USER} {release}/VERSION"
                )
            )
            self.check_release(sha)
            self.say("3. back up the database (a copy into backups/deploy/)")
            backup, _ = self.backup()
            self.say(f"  {backup}")
        except DeployError as exc:
            # Nothing links to the copy yet (app is still the folder): remove it, so a
            # second try starts clean.
            self.run(root(f"test -d {APP} && test ! -L {APP} && rm -rf -- {release}"), check=False)
            raise DeployError(
                f"{exc}\nNothing was switched; the half-made copy is removed."
            ) from exc
        old = f"{BASE}/app.pre-release-{self.stamp}"
        self.say(f"4. switch: {APP} -> {release}; the folder is kept as {old}")
        # A folder cannot be renamed over by a link, so there are two renames, a moment
        # apart; the running service is not affected (its files are already open).
        try:
            self.run(
                root(
                    f"ln -sfnT {release} {BASE}/app.new && mv -T {APP} {old}"
                    f" && mv -T {BASE}/app.new {APP}"
                )
            )
            self.run(root(f"systemctl restart {SERVICE}"))
            if not self.healthy(sha):
                raise DeployError("not healthy")
        except DeployError as exc:
            self.say(f"FAILED: {exc}; putting the folder back")
            errors = []
            for command in (
                root(
                    f"rm -f {BASE}/app.new; if [ -L {APP} ]; then rm {APP}; fi;"
                    f" if [ ! -e {APP} ]; then mv -T {old} {APP}; fi"
                ),
                root(f"systemctl restart {SERVICE}"),
            ):
                result = self.run(command, check=False)
                if result.code:
                    errors.append(f"{command} ({result.err.strip() or result.code})")
            raise DeployError(
                f"convert failed: {exc}\n"
                + (
                    f"{APP} is the original folder again"
                    if not errors
                    else f"putting the original folder back hit errors: {'; '.join(errors)}"
                )
            ) from exc
        self.say(f"DONE: {APP} -> {release}. Delete {old} once the next deploy has worked.")

    def status(self) -> None:
        current = self.current()
        self.say(f"app -> {current} (newest migration {self.release_migrations(current)})")
        self.say(f"previous -> {self.previous()}")
        self.say(self.run(root(f"ls -1t {RELEASES}"), dry_output="").out.strip())
        self.say(f"database migration: {self.db_migration()}")


# command line ------------------------------------------------------------------------


def main(argv: list[str] | None = None, remote: Remote | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True, help="the server's address")
    parser.add_argument("--key", required=True, help="the SSH key file")
    parser.add_argument("--user", default="ubuntu", help="the SSH user (default ubuntu)")
    parser.add_argument("--dry-run", action="store_true", help="print, run nothing")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="releases to keep")
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK, help="local work folder")
    parser.add_argument(
        "--health-wait",
        type=int,
        default=DEFAULT_HEALTH_WAIT,
        help=f"seconds to wait for the service to answer (default {DEFAULT_HEALTH_WAIT})",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    code = commands.add_parser("code", help="install and switch to a commit")
    code.add_argument("--commit", required=True)
    code.add_argument("--allow-unmerged", action="store_true", help="not on origin/main")
    convert = commands.add_parser("convert", help="once: the app folder becomes a release")
    convert.add_argument("--commit", required=True, help="the live commit (7a94638)")
    commands.add_parser("rollback", help="switch to the previous release")
    commands.add_parser("status", help="show the releases; changes nothing")
    args = parser.parse_args(argv)

    if remote is None:
        remote = DryRun() if args.dry_run else SshRemote(args.host, args.key, args.user)
    try:
        deployer = Deployer(
            remote,
            dry_run=args.dry_run,
            keep=args.keep,
            health_tries=max(1, args.health_wait // 2),
        )
        if args.command in ("code", "convert"):
            if args.command == "code" and (not args.allow_unmerged or "origin/" in args.commit):
                fetch_main()
            sha = resolve_commit(args.commit)
            if args.command == "code" and not args.allow_unmerged and not is_merged(sha):
                raise DeployError(f"{sha} is not on origin/main (--allow-unmerged to deploy it)")
            if args.dry_run:
                archive = Path(f"<work>/release-{sha}.tar.gz")
                listing, digest = Path("<work>/manifest.md5"), "<md5>"
            else:
                folder = work_folder(args.work, deployer.stamp)
                archive = build_archive(sha, folder)
                listing = folder / "manifest.md5"
                listing.write_text(manifest(archive))
                digest = md5(archive if args.command == "code" else listing)
            if args.command == "code":
                deployer.code(sha, archive, digest)
            else:
                deployer.convert(sha, listing, digest)
        elif args.command == "rollback":
            deployer.rollback()
        else:
            deployer.status()
    except DeployError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
