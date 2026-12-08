"""Deploy the read-only demo from this machine: release folders, a symlink switch, rollback.

    python scripts/deploy.py --host <server-ip> --key <key>.pem [--dry-run] <command>

Commands (docs/deploy-demo.md §3, §4 and §9 say when to use which):

- ``convert --commit 7a94638``: once. Turns the plain /opt/finaethrex/app folder into the
  first release (a copy in releases/<sha>) and makes app a symlink to it.
- ``code --commit <sha>``: installs that commit in releases/<sha> beside the running one,
  backs up the database, switches the app symlink, restarts and checks /healthz. On a
  failure after the switch it switches back, restores the database if migrations ran,
  and restarts the old release.
- ``data [--db FILE] [--market-data DIR]``: replaces the database and/or market data,
  keeping the previous ones as dated files, and puts them back if the check fails.
- ``rollback [--restore-db SERVER_FILE]``: switches to the previous release.
- ``status``: shows the releases and the symlinks. Changes nothing.

``--dry-run`` prints every remote command and runs none (nothing is built locally
either). The host, key and user always come from the command line: nothing about the
server is stored in the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import shlex
import sqlite3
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
MARKET = f"{DATA}/market_data"
BACKUPS = f"{BASE}/backups"
SERVICE = "finaethrex"
SERVICE_USER = "finaethrex"
PORT = 8000
UPLOADS = "finaethrex-upload"  # in the SSH user's home on the server
DEFAULT_KEEP = 3
REPO = Path(__file__).resolve().parents[1]
DEFAULT_WORK = REPO / "deploy-work"  # gitignored
SHA_RE = re.compile(r"[0-9a-f]{40}")
KEPT_DB_RE = re.compile(re.escape(DB) + r"\.(prev|replaced)-\d{8}T\d{6}Z")
q = shlex.quote

# Run on the server as the service user with the system python: "<migration> <runs>".
DB_INFO = (
    'import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True); '
    'print(c.execute("select max(version) from schema_migrations").fetchone()[0], '
    'c.execute("select count(*) from runs").fetchone()[0])'
)
# After the service is stopped: fold the write-ahead log into the file and leave WAL mode,
# so the file is whole on its own and its -wal/-shm can go.
CHECKPOINT = (
    "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); "
    'busy = c.execute("pragma wal_checkpoint(TRUNCATE)").fetchone()[0]; '
    'mode = c.execute("pragma journal_mode=delete").fetchone()[0]; c.close(); '
    'sys.exit(0 if busy == 0 and mode == "delete" else 1)'
)


class DeployError(RuntimeError):
    """A step failed. The message says what state the server was left in."""


class NotRestored(DeployError):
    """A failed deploy was switched back, but the database was left as it was."""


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
        done = subprocess.run(
            ["ssh", *self.options, self.target, command],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        result = Result(done.returncode, done.stdout, done.stderr)
        if check and result.code != 0:
            raise DeployError(f"failed ({result.code}): {command}\n{result.err.strip()}")
        return result

    def put(self, local: Path, remote: str) -> None:
        done = subprocess.run(
            ["scp", "-q", *self.options, str(local), f"{self.target}:{remote}"],
            capture_output=True,
            text=True,
            timeout=1800,
        )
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


def restore_source(path: str) -> str:
    """A database file ``--restore-db`` may copy in: a .db file directly in the backups
    folder, or a kept ``finaethrex.db.prev-``/``.replaced-`` file. Never the live one."""
    norm = posixpath.normpath(path)
    if (posixpath.dirname(norm) == BACKUPS and norm.endswith(".db")) or KEPT_DB_RE.fullmatch(norm):
        return norm
    raise DeployError(
        f"--restore-db {path}: give a .db file in {BACKUPS}/ or a kept "
        f"{DB}.prev-<time> or .replaced-<time> file, not the live database"
    )


def md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def stamp_now() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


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


def is_merged(sha: str) -> bool:
    done = subprocess.run(
        ["git", "-C", str(REPO), "merge-base", "--is-ancestor", sha, "origin/main"]
    )
    return done.returncode == 0


def work_folder(base: Path, stamp: str) -> Path:
    """A new folder for this run's files, never under the system temp folder: on 8 Dec
    2026 an older database left in /tmp was uploaded instead of the one just made."""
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


def db_info(conn: sqlite3.Connection) -> tuple[int, int]:
    version = conn.execute("select max(version) from schema_migrations").fetchone()[0]
    runs = conn.execute("select count(*) from runs").fetchone()[0]
    return int(version), int(runs)


def build_db_copy(source: Path, folder: Path) -> tuple[Path, int, int]:
    """Copy ``source`` (opened read-only) with SQLite's backup, which includes changes
    still in its write-ahead log, into ``folder``; check it; return (copy, migration,
    runs)."""
    if not source.is_file():
        raise DeployError(f"{source} is not a file")
    copy = folder / "finaethrex.db"
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    try:
        src.backup(dst)
        dst.execute("pragma journal_mode=delete")
        if dst.execute("pragma integrity_check").fetchall() != [("ok",)]:
            raise DeployError(f"the copy of {source} fails integrity_check")
        want, got = db_info(src), db_info(dst)
        if want != got:
            raise DeployError(f"the copy has (migration, runs) {got}, the source {want}")
    finally:
        src.close()
        dst.close()
    return copy, got[0], got[1]


def build_market_archive(folder: Path, market: Path) -> Path:
    if not market.is_dir():
        raise DeployError(f"{market} is not a folder")
    path = folder / "market_data.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        tar.add(market, arcname="market_data")
    return path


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
            self._home = self.run("cd && pwd", dry_output="/home/<user>").out.strip()
        return self._home

    def db_migration(self, path: str = DB) -> tuple[int, int] | None:
        """(migration, runs) of a database on the server, or None if it does not open."""
        done = self.run(
            as_service(f"python3 -c {q(DB_INFO)} {q(path)}"), dry_output="<n> <runs>", check=False
        )
        try:
            version, runs = done.out.split()
            return int(version), int(runs)
        except ValueError:
            return (0, 0) if self.dry else None

    def require_db(self, path: str = DB) -> tuple[int, int]:
        """Like db_migration, but a database that does not answer stops the tool."""
        info = self.db_migration(path)
        if info is None:
            raise DeployError(f"the database {path} could not be read; stopping here")
        return info

    def attempt(self, command: str, errors: list[str]) -> bool:
        """For recovery: run, and on failure note it and carry on."""
        result = self.run(command, check=False)
        if result.code:
            errors.append(f"{command} ({result.err.strip() or result.code})")
        return result.code == 0

    def release_migrations(self, release: str) -> int:
        """The newest migration a release's code knows (they are numbered 1..n)."""
        folder = f"{RELEASES}/{release}/src/finaethrex/store/migrations"
        out = self.run(
            as_service(f"ls -1 {q(folder)} | grep -c '^[0-9]\\{{4\\}}_.*\\.sql$'"),
            dry_output="<n>",
        ).out.strip()
        if self.dry and out == "<n>":
            return 0
        return int(out)

    # steps --------------------------------------------------------------------------

    def upload(self, local: Path, name: str, digest: str) -> str:
        """Upload to a new folder in the SSH user's home and check its md5 there."""
        folder = f"{self.home()}/{UPLOADS}/{self.stamp}"
        target = f"{folder}/{name}"
        self.run(f"mkdir -p {q(folder)}")
        self.remote.put(local, target)
        self.check_md5(target, digest, sudo=False)
        return target

    def check_md5(self, path: str, digest: str, *, sudo: bool = True) -> None:
        command = f"md5sum {q(path)}"
        out = self.run(root(command) if sudo else command, dry_output=f"{digest}  {path}").out
        found = out.split()[0] if out.split() else ""
        if found != digest:
            raise DeployError(
                f"md5 of {path} on the server is {found or 'missing'}, here {digest}: "
                "not the file that was built. Nothing was changed."
            )

    def backup(self) -> tuple[str, int]:
        """Back up the database with the installed backup command; (path, migration)."""
        out = self.run(
            as_service(f"{APP}/.venv/bin/finaethrex-backup --db {DB} --dest {BACKUPS}"),
            dry_output=f"backup ok: {BACKUPS}/<backup>.db size=0 migration=0 runs=0",
        ).out
        match = re.search(r"^backup ok: (\S+) .*\bmigration=(\d+)", out, re.M)
        if match is None:
            raise DeployError(f"the backup did not print 'backup ok': {out.strip()}")
        return match.group(1), int(match.group(2))

    def check_release(self, release: str) -> None:
        """With the release's own interpreter: a copied venv's scripts start
        /opt/finaethrex/app/.venv/bin/python, which may be another release's."""
        python = f"{RELEASES}/{release}/.venv/bin/python"
        self.run(
            as_service(
                f"{python} -m finaethrex.api.main --help | grep -q -- --read-only"
                f" && {python} -c 'import finaethrex.store.backup'"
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

    def healthy(self, version: str | None) -> bool:
        """Ask /healthz until it answers. With ``version`` it must answer ok with that
        version. Without, a release older than /healthz (it redirects to /login) passes
        if /login answers 200."""
        ok = json.dumps({"status": "ok", "version": version or "<any>"})
        for attempt in range(self.health_tries):
            if attempt:
                self.sleep(2)
            body, code = self._get("healthz", f"{ok}\n200")
            if code == "200":
                try:
                    answer = json.loads(body)
                except ValueError:
                    answer = None
                if self.dry or (
                    isinstance(answer, dict)
                    and answer.get("status") == "ok"
                    and (version is None or answer.get("version") == version)
                ):
                    return True
                self.say(f"  /healthz answered {body.strip()[:200]}")
                return False
            if code in ("303", "404"):  # up, but code from before /healthz
                return version is None and self._get("login", "\n200")[1] == "200"
        return False

    def _get(self, path: str, dry_output: str) -> tuple[str, str]:
        out = self.run(
            f"curl -s --max-time 3 -w '\\n%{{http_code}}' http://127.0.0.1:{PORT}/{path}; true",
            dry_output=dry_output,
        ).out
        body, _, code = out.rpartition("\n")
        return body, code.strip()

    def set_aside_command(self, label: str) -> tuple[str, str]:
        """Rename the database and its -wal/-shm together (so they stay a pair)."""
        name = f"{DB}.{label}-{self.stamp}"
        loop = f"for s in '' -wal -shm; do if [ -e {DB}$s ]; then mv -T {DB}$s {name}$s; fi; done"
        return root(loop), name

    def set_aside(self, label: str) -> str:
        command, name = self.set_aside_command(label)
        self.run(command)
        return name

    def stage_restore(self, source: str) -> tuple[str, int]:
        """Copy ``source`` in beside the live database (nothing is stopped yet), with its
        -wal if it has one, fold that in (checkpoint) and read the migration; (the copy's
        name, its migration). A kept ``.replaced-`` file can have commits only in its
        -wal: copying the main file alone would lose them."""
        incoming = f"{DB}.incoming-{self.stamp}"
        src, wal = q(source), q(f"{source}-wal")
        self.run(
            root(
                f"test -f {src} && test ! -L {src}"
                f' && [ "$(realpath -m {src})" != "$(realpath -m {DB})" ]'
            )
        )
        own = f"-o {SERVICE_USER} -g {SERVICE_USER} -m 640"
        try:
            self.run(
                root(
                    f"install {own} {src} {incoming}"
                    f" && if [ -e {wal} ]; then install {own} {wal} {incoming}-wal; fi"
                )
            )
            self.run(as_service(f"python3 -c {q(CHECKPOINT)} {incoming}"))
            info = self.db_migration(incoming)
            if info is None:
                raise DeployError("it does not open")
        except DeployError as exc:
            self.drop_staged(incoming)
            raise DeployError(
                f"{source} could not be copied, checkpointed and read ({exc}); nothing was stopped"
            ) from exc
        return incoming, info[0]

    def drop_staged(self, incoming: str, errors: list[str] | None = None) -> None:
        """Remove a staged copy and its -wal/-shm, if it is still there."""
        self.attempt(
            root(f"rm -f -- {incoming} {incoming}-wal {incoming}-shm"),
            errors if errors is not None else [],
        )

    def restore_db(self, source: str, expected: int) -> None:
        """Put ``source`` in place of the live database; it must be at ``expected``."""
        incoming, version = self.stage_restore(source)
        if not self.dry and version != expected:
            self.drop_staged(incoming)
            raise DeployError(
                f"{source} is at migration {version}, expected {expected}; nothing was stopped"
            )
        self.swap_in(incoming, version, source)

    def undo_swap(self, incoming: str, aside: str, failed: str, errors: list[str]) -> None:
        """Put the database that was live (set aside as ``aside``) back, whatever step a
        swap reached, deciding from the files on the server, not from what this run
        believes happened:

        - ``aside`` there and the staged ``incoming`` gone: the copy was moved in, so the
          file at DB (with its -wal/-shm) goes to ``failed``;
        - then each of ``aside``, ``-wal``, ``-shm`` that exists goes back to DB if
          nothing is there; a database is never parted from its -wal/-shm;
        - any staged copy left is removed. Run with the service stopped."""
        loop = "for s in '' -wal -shm; do"
        self.attempt(
            root(
                f"if [ -e {aside} ] && [ ! -e {incoming} ]; then {loop}"
                f" if [ -e {DB}$s ]; then mv -T {DB}$s {failed}$s; fi; done; fi;"
                f" {loop} if [ -e {aside}$s ] && [ ! -e {DB}$s ]; then"
                f" mv -T {aside}$s {DB}$s; fi; done;"
                f" rm -f -- {incoming} {incoming}-wal {incoming}-shm; test -e {DB}"
            ),
            errors,
        )

    def swap_in(self, incoming: str, version: int, source: str) -> None:
        """Stop, set the live database aside, move the staged copy in, check, start. On a
        failure at any step the database that was live goes back and the service is
        started."""
        aside = f"{DB}.replaced-{self.stamp}"
        try:
            self.run(root(f"systemctl stop {SERVICE}"))
            self.set_aside("replaced")
            # Never pair the copy with a -wal/-shm left by another file.
            self.run(
                root(
                    f"test ! -e {DB} && test ! -e {DB}-wal && test ! -e {DB}-shm"
                    f" && rm -f {incoming}-wal {incoming}-shm && mv -T {incoming} {DB}"
                )
            )
            info = self.db_migration()
            if not self.dry and (info is None or info[0] != version):
                raise DeployError(f"the restored database reads {info}, expected {version}")
            self.run(root(f"systemctl start {SERVICE}"))
        except DeployError as exc:
            errors: list[str] = []
            self.attempt(root(f"systemctl stop {SERVICE}"), errors)
            self.undo_swap(incoming, aside, f"{DB}.failed-restore-{self.stamp}", errors)
            self.attempt(root(f"systemctl start {SERVICE}"), errors)
            raise DeployError(
                f"restoring {source} failed: {exc}\n"
                + (
                    "the database that was live is put back and the service started"
                    if not errors
                    else f"COULD NOT put the live database back (look for {aside}): "
                    + "; ".join(errors)
                )
            ) from exc
        self.say(f"  restored {source}; the replaced database is kept as {aside}")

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
        self.run(f"rm -rf -- {q(f'{self.home()}/{UPLOADS}/{self.stamp}')}")

    # commands ---------------------------------------------------------------------

    def code(self, sha: str, archive: Path, digest: str) -> None:
        current, previous = self.current(), self.previous()
        release = f"{RELEASES}/{sha}"
        if sha == current:
            raise DeployError(f"{sha} is already live")
        if sha == previous:
            raise DeployError(f"{sha} is the previous release: use `rollback`")
        self.say(f"1. upload {archive.name} (live: {current})")
        staged = self.upload(archive, "release.tar.gz", digest)
        self.say(f"2. install in {release} (the running release is not touched)")
        try:
            self.run(
                root(
                    f"rm -rf -- {release} && install -d -o {SERVICE_USER} -g {SERVICE_USER}"
                    f" -m 750 {RELEASES} {release}"
                    f" && tar -C {release} --no-same-owner -xzf {q(staged)}"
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
            known = self.release_migrations(sha)
            info = self.require_db()
            if info[0] > known:
                raise DeployError(f"the database is at migration {info[0]}, {sha} knows {known}")
            # As late as possible: the last step before the switch.
            self.say("4. back up the database")
            backup, before = self.backup()
            self.say(f"  {backup} (migration {before})")
            record = {"sha": sha, "previous": current, "backup": backup, "migration": before}
            self.run(as_service(f"printf '%s\\n' {q(json.dumps(record))} > {release}/.deploy.json"))
        except DeployError as exc:
            raise DeployError(f"{exc}\nNothing was switched: {current} is still live.") from exc
        self.say(f"5. switch {APP} -> {release}, restart, check /healthz")
        try:
            self.switch(sha, current)
            self.run(root(f"systemctl restart {SERVICE}"))
            if not self.healthy(sha):
                raise DeployError("/healthz did not answer ok with the new version")
        except DeployError as exc:
            self.back_out(current, previous, before, backup, exc)
        self.say("6. tidy up")
        self.prune()
        self.clean_upload()
        self.say(f"DONE: {sha} is live; {current} is the previous release; backup {backup}")

    def back_out(
        self, current: str, previous: str | None, before: int, backup: str, cause: Exception
    ) -> None:
        self.say(f"FAILED: {cause}\nSwitching back to {current}")
        try:
            self.switch(current, previous)
            after = self.db_migration()
            if after is None and not self.dry:
                # Locked, or the probe failed: that is not proof of a migration, and a
                # restore could lose writes. Leave the file alone and say so.
                self.run(root(f"systemctl restart {SERVICE}"))
                back = self.healthy(None)
                raise NotRestored(
                    f"deploy failed: {cause}\nswitched back to {current} "
                    f"({'healthy' if back else 'NOT healthy: journalctl -u finaethrex'}); "
                    "the database could not be read, so it was NOT restored; the backup "
                    f"from just before the switch is {backup}"
                )
            # The backup was made at migration `before`; a different number now means the
            # new code migrated it, and the old code would refuse it ("database has
            # migrations this code does not know").
            restored = after is not None and after[0] != before
            if restored:
                self.say(f"  the database is at {after}, was {before}: restoring {backup}")
                self.restore_db(backup, before)
            else:
                self.run(root(f"systemctl restart {SERVICE}"))
            back = self.healthy(None)
        except NotRestored:
            raise
        except DeployError as exc:
            raise DeployError(
                f"deploy failed: {cause}\nTHE ROLLBACK FAILED TOO: {exc}\nCheck `status`; "
                f"the old release is {current}, the backup from before the switch {backup}"
            ) from exc
        state = "is live again" if back else "DID NOT COME BACK: see journalctl -u finaethrex"
        raise DeployError(
            f"deploy failed: {cause}\n{current} {state}"
            + (f"; database restored from {backup}" if restored else "; database untouched")
        )

    def rollback(self, restore: str | None = None) -> None:
        """Switch to the previous release, and optionally put a database file in place.
        Everything is checked before the switch; any failure after it puts the database
        that was live back and switches back."""
        current, previous = self.current(), self.previous()
        if previous is None:
            raise DeployError(f"there is no previous release ({PREVIOUS} is missing)")
        source = None if restore is None else restore_source(restore)
        self.check_release(previous)
        known = self.release_migrations(previous)
        incoming = version = None
        if source is not None:
            # The live database is not read: it may be why a restore is needed.
            incoming, version = self.stage_restore(source)
            if not self.dry and version > known:
                self.drop_staged(incoming)
                raise DeployError(
                    f"{source} is at migration {version} but {previous} knows {known}"
                )
        else:
            info = self.require_db()
            if not self.dry and info[0] > known:
                raise DeployError(
                    f"the database is at migration {info[0]} but {previous} knows {known}: "
                    f"give --restore-db with the backup in {RELEASES}/{current}/.deploy.json"
                )
        self.say(f"switch {APP} -> {previous} (previous becomes {current})")
        aside = f"{DB}.replaced-{self.stamp}"
        swapped = False
        try:
            self.switch(previous, current)
            if incoming is not None:
                self.swap_in(incoming, version, source)
                swapped = True
            else:
                self.run(root(f"systemctl restart {SERVICE}"))
            if not self.healthy(None):
                raise DeployError(f"{previous} is not healthy")
        except DeployError as exc:
            errors: list[str] = []
            if incoming is not None:
                if swapped:  # swap_in's own failures put the live file back already
                    self.attempt(root(f"systemctl stop {SERVICE}"), errors)
                    self.undo_swap(incoming, aside, f"{DB}.failed-restore-{self.stamp}", errors)
                else:
                    self.drop_staged(incoming, errors)
            try:
                self.switch(current, previous)
            except DeployError as err:
                errors.append(str(err))
            self.attempt(root(f"systemctl restart {SERVICE}"), errors)
            back = not errors and self.healthy(None)
            note = "" if incoming is None else f"; the database that was live is at {DB}"
            raise DeployError(
                f"rollback failed: {exc}\nswitched back to {current}"
                + (
                    f" (healthy){note}"
                    if back
                    else f" (NOT healthy or errors; look for {aside}): {'; '.join(errors)}"
                )
            ) from exc
        self.say(f"DONE: {previous} is live; {current} is kept as the previous release")

    def convert(self, sha: str, listing: Path, digest: str) -> None:
        release = f"{RELEASES}/{sha}"
        kind = self.run(
            root(f"if [ -L {APP} ]; then echo link; elif [ -d {APP} ]; then echo dir; fi"),
            dry_output="dir",
        ).out.strip()
        if kind != "dir":
            raise DeployError(f"{APP} is not a plain folder ({kind or 'missing'}): nothing to do")
        self.run(root(f"test ! -e {release}"))
        self.say(f"1. check that {APP} is commit {sha}")
        staged = self.upload(listing, "manifest.md5", digest)
        self.run(root(f"cd {APP} && md5sum --quiet -c {q(staged)}"))
        self.say(f"2. copy it to {release} and check it")
        self.run(
            root(
                f"install -d -o {SERVICE_USER} -g {SERVICE_USER} -m 750 {RELEASES}"
                f" && cp -a -T {APP} {release}"
            )
        )
        self.check_release(sha)
        self.say("3. back up the database")
        backup, _ = self.backup()
        self.say(f"  {backup}")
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
            if not self.healthy(None):
                raise DeployError("not healthy")
        except DeployError as exc:
            self.say(f"FAILED: {exc}; putting the folder back")
            errors: list[str] = []
            self.attempt(
                root(
                    f"rm -f {BASE}/app.new; if [ -L {APP} ]; then rm {APP}; fi;"
                    f" if [ ! -e {APP} ]; then mv -T {old} {APP}; fi"
                ),
                errors,
            )
            self.attempt(root(f"systemctl restart {SERVICE}"), errors)
            raise DeployError(
                f"convert failed: {exc}\n"
                + (
                    f"{APP} is the original folder again"
                    if not errors
                    else f"putting the original folder back hit errors: {'; '.join(errors)}"
                )
            ) from exc
        self.clean_upload()
        self.say(f"DONE: {APP} -> {release}. Delete {old} once the next deploy has worked.")

    def data(
        self,
        db: tuple[Path, str, int, int] | None,
        market: tuple[Path, str] | None,
        expect: int | None,
    ) -> None:
        """``db``: (local copy, md5, migration, runs); ``market``: (archive, md5)."""
        current = self.current()
        if db is not None:
            want = expect if expect is not None else self.release_migrations(current)
            if not self.dry and db[2] != want:
                raise DeployError(
                    f"the copy is at migration {db[2]}; the live code ({current}) expects "
                    f"{want}. Nothing was uploaded."
                )
        incoming = f"{DB}.incoming-{self.stamp}"
        new_market = f"{MARKET}.new-{self.stamp}"
        self.say("1. upload and check md5")
        staged_db = None if db is None else self.upload(db[0], "finaethrex.db", db[1])
        staged_market = None if market is None else self.upload(market[0], "market.tgz", market[1])
        self.say("2. install beside the live files")
        try:
            if db is not None:
                self.run(
                    root(
                        f"install -o {SERVICE_USER} -g {SERVICE_USER} -m 640 {q(staged_db)}"
                        f" {incoming}"
                    )
                )
                self.check_md5(incoming, db[1])
                info = self.db_migration(incoming)
                if not self.dry and info != (db[2], db[3]):
                    raise DeployError(f"on the server the copy reads {info}, here {db[2:]}")
            if market is not None:
                self.run(
                    root(
                        f"install -d -o {SERVICE_USER} -g {SERVICE_USER} -m 750 {new_market}"
                        f" && tar -C {new_market} --strip-components=1 --no-same-owner"
                        f" -xzf {q(staged_market)}"
                        f" && chown -R {SERVICE_USER}:{SERVICE_USER} {new_market}"
                    )
                )
        except DeployError as exc:
            self.run(root(f"rm -rf -- {incoming} {incoming}-wal {incoming}-shm {new_market}"))
            raise DeployError(f"{exc}\nNothing was changed; the service was not stopped.") from exc
        self.say("3. stop, keep the previous files, install, start")
        prev_db, prev_market = f"{DB}.prev-{self.stamp}", f"{MARKET}.prev-{self.stamp}"
        try:
            self.run(root(f"systemctl stop {SERVICE}"))
            if db is not None:
                backup, _ = self.backup()
                self.say(f"  backup: {backup}")
                # Checkpointed and out of WAL mode, so its -wal/-shm hold nothing.
                self.run(as_service(f"python3 -c {q(CHECKPOINT)} {DB}"))
                self.run(root(f"rm -f {DB}-wal {DB}-shm && mv -T {DB} {prev_db}"))
                self.run(
                    root(
                        f"test ! -e {DB} && test ! -e {DB}-wal && test ! -e {DB}-shm"
                        f" && rm -f {incoming}-wal {incoming}-shm && mv -T {incoming} {DB}"
                    )
                )
                info = self.db_migration()
                if not self.dry and info != (db[2], db[3]):
                    raise DeployError(f"the installed database reads {info}")
            if market is not None:
                self.run(root(f"if [ -e {MARKET} ]; then mv -T {MARKET} {prev_market}; fi"))
                self.run(root(f"mv -T {new_market} {MARKET}"))
            self.run(root(f"systemctl start {SERVICE}"))
            if not self.healthy(None):
                raise DeployError("the service is not healthy with the new data")
        except DeployError as exc:
            self.say(f"FAILED: {exc}\nPutting the previous files back")
            # Best effort, every step tried; what to move is read from the files there.
            errors: list[str] = []
            self.attempt(root(f"systemctl stop {SERVICE}"), errors)
            if db is not None:
                self.undo_swap(incoming, prev_db, f"{DB}.failed-{self.stamp}", errors)
            if market is not None:
                self.attempt(
                    root(
                        f"if [ -e {prev_market} ]; then"
                        f" if [ ! -e {new_market} ] && [ -e {MARKET} ]; then"
                        f" mv -T {MARKET} {MARKET}.failed-{self.stamp}; fi;"
                        f" if [ ! -e {MARKET} ]; then mv -T {prev_market} {MARKET}; fi; fi;"
                        f" rm -rf -- {new_market}"
                    ),
                    errors,
                )
            self.attempt(root(f"systemctl start {SERVICE}"), errors)
            state = "is healthy" if self.healthy(None) else "IS NOT HEALTHY: journalctl"
            put_back = (
                "previous data back"
                if not errors
                else "COULD NOT put everything back: " + "; ".join(errors)
            )
            raise DeployError(f"data deploy failed: {exc}\n{put_back}; service {state}") from exc
        self.say("4. tidy up")
        self.prune_dated()
        self.clean_upload()
        self.say("DONE: new data is live; the previous files are kept with .prev-<date>")

    def prune_dated(self) -> None:
        out = self.run(root(f"ls -1t {DATA}"), dry_output="").out
        for prefix in ("finaethrex.db.prev-", "market_data.prev-"):
            pattern = re.compile(re.escape(prefix) + r"\d{8}T\d{6}Z")
            names = [n for n in out.split() if pattern.fullmatch(n)]
            for name in names[self.keep :]:
                self.run(root(f"rm -rf -- {DATA}/{name}"))

    def status(self) -> None:
        self.say(f"app -> {self.current()}\nprevious -> {self.previous()}")
        self.say(self.run(root(f"ls -1t {RELEASES}"), dry_output="").out.strip())
        self.say(f"database (migration, runs): {self.db_migration()}")


# command line ------------------------------------------------------------------------


def main(argv: list[str] | None = None, remote: Remote | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True, help="the server's address")
    parser.add_argument("--key", required=True, help="the SSH key file")
    parser.add_argument("--user", default="ubuntu", help="the SSH user (default ubuntu)")
    parser.add_argument("--dry-run", action="store_true", help="print, run nothing")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="releases to keep")
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK, help="local work folder")
    commands = parser.add_subparsers(dest="command", required=True)
    code = commands.add_parser("code", help="install and switch to a commit")
    code.add_argument("--commit", required=True)
    code.add_argument("--allow-unmerged", action="store_true", help="not on origin/main")
    convert = commands.add_parser("convert", help="once: the app folder becomes a release")
    convert.add_argument("--commit", required=True, help="the live commit (7a94638)")
    data = commands.add_parser("data", help="replace the database and/or market data")
    data.add_argument("--db", type=Path, help="the local database to copy (opened read-only)")
    data.add_argument("--market-data", type=Path, help="the local market_data folder")
    data.add_argument("--expect-migration", type=int, help="default: the live code's newest")
    back = commands.add_parser("rollback", help="switch to the previous release")
    back.add_argument("--restore-db", help="a backup on the server to put in place too")
    commands.add_parser("status", help="show the releases; changes nothing")
    args = parser.parse_args(argv)

    if remote is None:
        remote = DryRun() if args.dry_run else SshRemote(args.host, args.key, args.user)
    try:
        deployer = Deployer(remote, dry_run=args.dry_run, keep=args.keep)
        if args.command in ("code", "convert"):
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
        elif args.command == "data":
            if args.db is None and args.market_data is None:
                raise DeployError("give --db, --market-data or both")
            db = market = None
            if args.dry_run:
                db = None if args.db is None else (Path("<work>/finaethrex.db"), "<md5>", 0, 0)
                market = None if args.market_data is None else (Path("<work>/m.tgz"), "<md5>")
            else:
                folder = work_folder(args.work, deployer.stamp)
                if args.db is not None:
                    copy, version, runs = build_db_copy(args.db, folder)
                    print(f"local copy {copy}: integrity ok, migration {version}, runs {runs}")
                    db = (copy, md5(copy), version, runs)
                if args.market_data is not None:
                    tgz = build_market_archive(folder, args.market_data)
                    market = (tgz, md5(tgz))
            deployer.data(db, market, args.expect_migration)
        elif args.command == "rollback":
            deployer.rollback(args.restore_db)
        else:
            deployer.status()
    except DeployError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
