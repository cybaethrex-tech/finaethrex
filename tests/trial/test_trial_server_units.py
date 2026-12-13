"""The server's unit files keep the trial apart from the website (docs/trial-server.md)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from finaethrex.trial.__main__ import parser
from finaethrex.trial.db import trial_lock
from finaethrex.trial.summary import make_summary, write_summary
from tests.trial.test_trial_summary import a_view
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


def test_no_backup_is_made_while_a_run_is_in_progress(served):
    home, dest, script = served
    with trial_lock(home / DB):
        assert script("backup.sh", dest).returncode == 1
    assert list(dest.iterdir()) == []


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
