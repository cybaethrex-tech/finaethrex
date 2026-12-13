"""The server's unit files keep the trial apart from the website (docs/trial-server.md)."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from finaethrex.trial.__main__ import parser
from finaethrex.trial.daily import paid_run_allowed
from finaethrex.trial.db import trial_lock
from finaethrex.trial.record import read_stop, write_stop
from finaethrex.trial.summary import make_summary, write_summary
from tests.trial.test_trial_summary import a_view
from tests.trial.test_trial_t2 import CFG, NOW
from tests.trial.test_trial_t3 import WED

ROOT = Path(__file__).resolve().parents[2]
UNITS = ROOT / "deploy" / "trial-server"
LOCAL = ROOT / "deploy" / "trial"


def settings(name: str, folder: Path = UNITS) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in (folder / name).read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            out.setdefault(key, []).append(value)
    return out


@pytest.mark.parametrize("name", ["finaethrex-trial.service", "finaethrex-trial-backup.service"])
def test_each_service_runs_as_the_trial_s_own_user_away_from_the_website(name):
    s = settings(name)
    assert s["User"] == s["Group"] == ["finaethrex-trial"]
    assert s["ProtectSystem"] == ["strict"] and s["NoNewPrivileges"] == ["yes"]
    assert "-/opt/finaethrex" in s["InaccessiblePaths"][0].split()
    assert not any(p.startswith("/opt/finaethrex/") for p in s["ReadWritePaths"][0].split())
    assert "MemoryMax" in s


def test_no_unit_holds_a_key_or_sets_the_environment():
    for unit in UNITS.iterdir():
        text = unit.read_text()
        assert not re.search(r"sk-ant|ANTHROPIC_|LIVE_TRADING|^Environment", text, re.M), unit.name


def test_the_server_s_timer_keeps_the_local_timer_s_times():
    server, local = (settings("finaethrex-trial.timer", f) for f in (UNITS, LOCAL))
    assert server["OnCalendar"] == local["OnCalendar"]
    assert server["Persistent"] == local["Persistent"] == ["true"]


def test_the_commands_in_the_unit_are_ones_the_program_knows():
    s = settings("finaethrex-trial.service")
    daily, summary = (
        parser().parse_args(s[k][0].split(" -m finaethrex.trial ")[1].split())
        for k in ("ExecStart", "ExecStopPost")
    )
    assert (daily.command, summary.command) == ("daily", "summary")
    assert daily.db == summary.db and daily.data == summary.data
    assert summary.group_read and summary.out.parent == Path("/var/lib/finaethrex-trial-summary")
    assert daily.key_file == Path("/var/lib/finaethrex-trial/key/anthropic.key")


def test_only_with_group_read_may_the_group_read_the_summary(tmp_path):
    raw = make_summary(a_view(), made_on=WED)
    for group_read, mode in ((False, 0o600), (True, 0o640)):
        write_summary(tmp_path / "s.json", raw, group_read=group_read)
        assert (tmp_path / "s.json").stat().st_mode & 0o777 == mode


DB = "finaethrex-trial-10000.db"


@pytest.fixture
def served(trial, tmp_path):
    """The trial as it stands on the server, its backups folder, and its scripts."""
    home, dest = tmp_path / "srv" / "trial", tmp_path / "srv" / "backups"
    home.mkdir(parents=True), dest.mkdir()
    for f in trial.parent.glob(trial.name + "*"):
        shutil.copy(f, home / (DB + f.name[len(trial.name) :]))
    env = {
        **os.environ,
        "PYTHON": sys.executable,
        "PYTHONPATH": str(ROOT / "src"),
        "LOCK_WAIT": "0",
    }

    def script(name, *args):
        return subprocess.run([UNITS / name, home, *args], env=env, capture_output=True, text=True)

    return home, dest, script


def test_each_backup_has_its_own_state_files_and_never_the_lock(served):
    home, dest, script = served
    (home / f"{DB}.trial-stopped").write_text("{}")
    (home / f"{DB}.trial-last-report.1.tmp").touch()
    (dest / "finaethrex-trial-10000-old.db.state.tgz").touch()  # its copy was rotated away
    assert script("backup.sh", dest).returncode == 0
    (copy,) = dest.glob("*.db")
    (state,) = dest.glob("*.state.tgz")
    assert state.name == copy.name + ".state.tgz"
    with tarfile.open(state) as tar:
        names = {Path(n).name for n in tar.getnames()}
    assert names == {f"{DB}.trial.json", f"{DB}.trial-stopped"}
    assert state.stat().st_mode & 0o777 == 0o600


def test_neither_script_works_on_a_trial_with_a_run_in_progress(served):
    home, dest, script = served
    assert script("backup.sh", dest).returncode == 0
    (copy,) = dest.glob("*.db")
    with trial_lock(home / DB):
        before = {f.name: f.read_bytes() for f in home.iterdir()}
        assert script("backup.sh", dest).returncode == 1
        done = script("restore.sh", copy)
        assert done.returncode == 1 and "nothing changed" in done.stderr
        assert {f.name: f.read_bytes() for f in home.iterdir()} == before


def test_a_restored_trial_is_the_copy_and_makes_no_paid_run(served):
    home, dest, script = served
    assert script("backup.sh", dest).returncode == 0
    (copy,) = dest.glob("*.db")
    with sqlite3.connect(home / DB) as conn:
        conn.execute("CREATE TABLE later (x)")
    conn.close()
    done = script("restore.sh", copy)
    assert done.returncode == 0, done.stderr
    assert (home / DB).read_bytes() == copy.read_bytes()
    (aside,) = home.parent.glob("set-aside-*")
    assert b"later" in (aside / DB).read_bytes()
    assert "restored from a backup" in read_stop(home / DB)["reasons"][0]
    allowed, why = paid_run_allowed(home / DB, CFG)
    assert not allowed and "stopped early" in why


def test_a_stop_made_after_the_copy_is_kept(served):
    home, dest, script = served
    assert script("backup.sh", dest).returncode == 0
    (copy,) = dest.glob("*.db")
    write_stop(home / DB, ["broke a rule"], NOW)
    assert script("restore.sh", copy).returncode == 0
    assert read_stop(home / DB)["reasons"] == ["broke a rule"]


def test_a_relative_path_restores_and_a_bad_archive_changes_nothing(served, monkeypatch):
    home, dest, script = served
    monkeypatch.chdir(home.parent)
    assert script("backup.sh", "backups").returncode == 0
    (copy,) = dest.glob("*.db")
    done = script("restore.sh", f"backups/{copy.name}")
    assert done.returncode == 0, done.stderr
    assert (home / DB).read_bytes() == copy.read_bytes()
    before = {f.name: f.read_bytes() for f in home.iterdir()}
    Path(f"{copy}.state.tgz").write_bytes(b"not an archive")
    done = script("restore.sh", copy)
    assert done.returncode == 1 and "nothing changed" in done.stderr
    assert {f.name: f.read_bytes() for f in home.iterdir()} == before
    assert not list(home.parent.glob("restoring-*"))


def test_a_closed_trial_is_not_reopened_by_a_restore(served):
    home, dest, script = served
    assert script("backup.sh", dest).returncode == 0
    (copy,) = dest.glob("*.db")
    (home / f"{DB}.trial-closed").write_text("{}")
    done = script("restore.sh", copy)
    assert done.returncode == 1 and "closed" in done.stderr
    assert (home / f"{DB}.trial-closed").exists() and (home / DB).exists()


def test_the_state_goes_with_the_copy_just_made_when_the_clock_was_ahead(served):
    home, dest, script = served
    assert script("backup.sh", dest).returncode == 0
    (first,) = dest.glob("*.db")
    ahead = dest / re.sub(r"-\d{4}-\d\d-\d\dT\d{6}Z", "-2099-01-01T000000Z", first.name)
    first.rename(ahead), Path(f"{first}.state.tgz").rename(f"{ahead}.state.tgz")
    before = Path(f"{ahead}.state.tgz").read_bytes()
    assert script("backup.sh", dest).returncode == 0
    (new,) = set(dest.glob("*.db")) - {ahead}
    assert Path(f"{new}.state.tgz").exists()
    assert Path(f"{ahead}.state.tgz").read_bytes() == before
