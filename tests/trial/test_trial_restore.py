"""Putting a backup of the trial back: it is never left running unstopped, half made, or
with anything that was there lost."""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import zlib
from pathlib import Path

import pytest

from finaethrex.trial import restore
from finaethrex.trial.__main__ import main
from finaethrex.trial.daily import paid_run_allowed
from finaethrex.trial.db import TrialRefused, open_trial_db, stop_path, trial_lock
from finaethrex.trial.record import read_stop, write_stop
from finaethrex.trial.restore import RESTORED, restore_trial
from tests.trial.test_trial_t2 import CFG, CONFIGS, NOW

DB = "finaethrex-trial-10000.db"
BACKUP = Path(__file__).resolve().parents[2] / "deploy" / "trial-server" / "backup.sh"


@pytest.fixture
def served(trial, tmp_path):
    """The trial as on the server, and a backup of it made before its last change."""
    home, dest = tmp_path / "srv" / "trial", tmp_path / "srv" / "backups"
    home.mkdir(parents=True), dest.mkdir()
    for f in trial.parent.glob(trial.name + "*"):
        shutil.copy(f, home / (DB + f.name[len(trial.name) :]))
    (home / f"{DB}.trial-last-report").write_text("2026-12-04")
    copy = back_up(home, dest)
    later(home / DB)
    (home / f"{DB}.trial-last-report").write_text("2026-12-05")
    return home / DB, copy


def back_up(home: Path, dest: Path) -> Path:
    src = str(BACKUP.parents[2] / "src")
    env = {**os.environ, "PYTHON": sys.executable, "PYTHONPATH": src, "LOCK_WAIT": "0"}
    before = set(dest.glob("*.db"))
    subprocess.run([BACKUP, home, dest], env=env, check=True, capture_output=True)
    (copy,) = set(dest.glob("*.db")) - before
    return copy


def later(db: Path) -> None:
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("CREATE TABLE later (x)")
    conn.close()


def files(db: Path) -> dict[str, bytes]:
    return {
        f.name: f.read_bytes()
        for f in db.parent.iterdir()
        if f.is_file() and not f.name.endswith(".trial-lock")
    }


def set_aside(db: Path) -> list[Path]:
    return sorted(db.parent.glob("set-aside-*"))


def check_restored(db: Path, copy: Path, *reasons: str) -> None:
    assert db.read_bytes() == copy.read_bytes()
    assert (db.parent / f"{DB}.trial-last-report").read_text() == "2026-12-04"
    assert read_stop(db)["reasons"] == [*reasons, RESTORED]
    allowed, why = paid_run_allowed(db, CFG, NOW.date(), CONFIGS.proposer.zone)
    assert not allowed and "stopped early" in why
    assert not list(db.parent.glob(".restoring-*"))
    store, _ = open_trial_db(db)
    store.conn.close()


def test_a_restored_trial_is_the_copy_stopped_and_what_was_there_is_kept(served):
    db, copy = served
    before = files(db)
    done = restore_trial(db, copy, now=NOW)
    check_restored(db, copy)
    assert set_aside(db) == [done.set_aside]
    assert {f.name: f.read_bytes() for f in done.set_aside.iterdir()} == before
    assert all(f.stat().st_mode & 0o077 == 0 for f in db.parent.iterdir() if DB in f.name)


def test_rows_still_in_the_write_ahead_log_are_set_aside_with_the_database(served):
    db, copy = served
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("INSERT INTO later VALUES (7)")
    conn.commit()
    done = restore_trial(db, copy, now=NOW)
    conn.close()
    check_restored(db, copy)
    kept = sqlite3.connect(done.set_aside / DB)
    assert kept.execute("SELECT x FROM later").fetchall() == [(7,)]
    kept.close()


def test_a_missing_database_is_restored(served):
    db, copy = served
    db.unlink()
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy)


def test_an_empty_folder_is_restored(served, tmp_path):
    _, copy = served
    empty = tmp_path / "rebuilt" / "trial"
    empty.mkdir(parents=True)
    assert restore_trial(empty / DB, copy, now=NOW).set_aside is None
    check_restored(empty / DB, copy)


def test_every_stop_reason_is_kept_the_live_one_and_the_archive_s(served):
    db, _ = served
    write_stop(db, ["fell 15%"], NOW)
    (db.parent / f"{DB}.trial-last-report").write_text("2026-12-04")
    copy = back_up(db.parent, db.parent.parent / "backups2")
    stop_path(db).unlink()
    write_stop(db, ["broke a rule"], NOW)
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy, "broke a rule", "fell 15%")


def test_a_stop_file_found_only_in_a_set_aside_folder_is_kept(served):
    db, copy = served
    folder = db.parent / "set-aside-20261201T000000Z-x"
    folder.mkdir()
    write_stop(db, ["broke a rule"], NOW)
    for f in db.parent.glob(f"{DB}*"):
        f.rename(folder / f.name)
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy, "broke a rule")


@pytest.mark.parametrize("text", ["", "{}", "[]", '{"reasons": "x"}', '{"reasons": []}'])
def test_a_stop_file_that_cannot_be_read_is_a_reason_of_its_own(served, text):
    db, copy = served
    stop_path(db).write_text(text)
    restore_trial(db, copy, now=NOW)
    first, last = read_stop(db)["reasons"]
    assert "could not be read" in first and last == RESTORED


class Killed(BaseException):
    """As a kill or a power cut: nothing after it runs, not even a clean-up."""


def test_cut_short_at_any_step_the_trial_is_never_unstopped_and_a_second_try_works(
    served, monkeypatch, tmp_path
):
    db, copy = served
    write_stop(db, ["broke a rule"], NOW)
    was = files(db)
    real = {name: getattr(os, name) for name in ("link", "unlink", "replace")}
    steps = 0
    while True:
        steps += 1
        home = tmp_path / f"cut-{steps}"
        home.mkdir()
        for name, data in was.items():
            (home / name).write_bytes(data)
        here, left = home / DB, [steps]

        def step(name, left=left):
            def call(*args, **kw):
                left[0] -= 1
                if left[0] <= 0:
                    raise Killed
                return real[name](*args, **kw)

            return call

        with monkeypatch.context() as m:
            for name in real:
                m.setattr(os, name, step(name))
            m.setattr(restore.shutil, "rmtree", lambda *a, **k: None)
            try:
                restore_trial(here, copy, now=NOW)
            except Killed:
                pass
            else:
                break
        assert "broke a rule" in read_stop(here)["reasons"]
        kept = {f.name: f.read_bytes() for d in set_aside(here) for f in d.iterdir()}
        assert {**kept, **files(here)}.keys() >= was.keys()
        if not here.exists():
            assert kept == was  # all of it was set aside first
        else:
            assert here.read_bytes() in (was[DB], copy.read_bytes())
        restore_trial(here, copy, now=NOW)
        check_restored(here, copy, "broke a rule")
        assert any((d / DB).exists() for d in set_aside(here))
    assert steps > 8


def test_a_failure_while_swapping_says_to_run_it_again(served, monkeypatch):
    db, copy = served
    real = os.replace

    def fails(src, dest):
        if Path(dest).name == DB:
            raise OSError("no space")
        real(src, dest)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fails)
        with pytest.raises(TrialRefused, match="cut short: no space. Run it again"):
            restore_trial(db, copy, now=NOW)
    assert not db.exists() and read_stop(db)["reasons"] == [RESTORED]
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy)


def refused(db: Path, copy: Path, match: str) -> None:
    before = files(db)
    with pytest.raises(TrialRefused, match=match) as exc:
        restore_trial(db, copy, now=NOW)
    if "in progress" not in str(exc.value):
        assert "nothing changed" in str(exc.value).lower()
    assert files(db) == before
    assert not set_aside(db) and not list(db.parent.glob(".restoring-*"))


def test_it_refuses_during_a_run_and_on_a_closed_trial(served):
    db, copy = served
    with trial_lock(db):
        refused(db, copy, "in progress")
    (db.parent / f"{DB}.trial-closed").write_text("{}")
    refused(db, copy, "closed")


def archive(copy: Path, *members: tuple[str, bytes]) -> None:
    with tarfile.open(f"{copy}.state.tgz", "w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_a_backup_that_is_not_whole_changes_nothing(served, trial):
    db, copy = served
    marker = (db.parent / f"{DB}.trial.json").read_bytes()
    state, good = Path(f"{copy}.state.tgz"), copy.read_bytes()
    whole = state.read_bytes()
    state.write_bytes(b"not an archive")
    refused(db, copy, "nothing changed")
    state.write_bytes(whole[: len(whole) // 2])
    refused(db, copy, "nothing changed")
    archive(copy)
    refused(db, copy, "no trial marker")
    for name in ("../x", f"/{DB}.trial.json", f"{DB}", f"{DB}.trial-lock"):
        archive(copy, (f"{DB}.trial.json", marker), (name, b"x"))
        refused(db, copy, "holds")
    state.write_bytes(whole)
    copy.write_bytes(good[:4096])
    refused(db, copy, "nothing changed")
    conn = sqlite3.connect(copy := copy.with_name("plain.db"))
    conn.execute("CREATE TABLE x (y)")
    conn.close()
    Path(f"{copy}.state.tgz").write_bytes(whole)
    refused(db, copy, "not marked as a trial database")
    refused(db, copy.with_name("none.db"), "no .*none.db")
    refused(db, db, "own database")


def test_another_user_s_folder_is_refused(served, monkeypatch):
    db, copy = served
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    refused(db, copy, "another user")


def test_the_command_restores_and_says_why_the_trial_is_stopped(served, monkeypatch):
    db, copy = served
    write_stop(db, ["broke a rule"], NOW)
    monkeypatch.chdir(copy.parent)  # a relative path, as it may be typed
    out, err = io.StringIO(), io.StringIO()
    argv = ["restore", "--db", str(db), "--copy", copy.name]
    assert main(argv, clock=lambda: NOW, out=out, err=err) == 0, err.getvalue()
    check_restored(db, copy, "broke a rule")
    for part in ("set-aside-", "STOPPED", "broke a rule", RESTORED):
        assert part in out.getvalue()
    assert main([*argv[:-1], "none.db"], clock=lambda: NOW, out=out, err=err) == 2
    assert "nothing changed" in err.getvalue()


def test_a_backup_still_works_after_a_restore_and_holds_the_stop(served):
    db, copy = served
    restore_trial(db, copy, now=NOW)
    again = back_up(db.parent, db.parent.parent / "backups2")
    with tarfile.open(f"{again}.state.tgz") as tar:
        stop = json.load(tar.extractfile(f"./{DB}.trial-stopped"))
    assert stop["reasons"] == [RESTORED]


def test_a_state_archive_damaged_anywhere_changes_nothing(served):
    db, _ = served
    write_stop(db, ["broke a rule"], NOW)
    copy = back_up(db.parent, db.parent.parent / "backups2")
    stop_path(db).unlink()
    state = Path(f"{copy}.state.tgz")
    whole = state.read_bytes()
    harmless = 0
    for at in range(len(whole)):
        state.write_bytes(whole[:at] + bytes([whole[at] ^ 1]) + whole[at + 1 :])
        try:
            same = gzip.decompress(state.read_bytes()) == gzip.decompress(whole)
        except (OSError, EOFError, zlib.error):
            same = False
        if same:  # an unused bit, such as the header's date: nothing is lost
            harmless += 1
        else:
            refused(db, copy, "nothing changed")
    assert harmless < 20 < len(whole)  # the header, and padding bits
    state.write_bytes(whole)
    restore_trial(db, copy, now=NOW)
    assert read_stop(db)["reasons"] == ["broke a rule", RESTORED]


def put_away(db: Path) -> None:
    folder = db.parent / "set-aside-by-hand"
    folder.mkdir()
    for f in db.parent.glob(f"{DB}*"):
        f.rename(folder / f.name)


@pytest.mark.parametrize("left", [None, b"", "copy"])
def test_files_put_away_by_hand_keep_the_trial_stopped_and_closed(served, left):
    """With no live trial beside them: no database, an empty one, or one with no marker."""
    db, copy = served
    write_stop(db, ["broke a rule"], NOW)
    (db.parent / f"{DB}.trial-closed").write_text('{"reason": "done"}')
    put_away(db)
    if left is not None:
        db.write_bytes(copy.read_bytes() if left == "copy" else left)
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy, "broke a rule")
    assert (db.parent / f"{DB}.trial-closed").read_text() == '{"reason": "done"}'


def test_a_closed_trial_s_own_backup_restores_closed_even_when_cut_short(served, monkeypatch):
    db, _ = served
    (db.parent / f"{DB}.trial-closed").write_text("{}")
    (db.parent / f"{DB}.trial-last-report").write_text("2026-12-04")
    copy = back_up(db.parent, db.parent.parent / "backups2")
    for f in list(db.parent.glob(f"{DB}*")):
        f.unlink()
    real = os.replace

    def fails(src, dest):
        if Path(dest).name == DB:
            raise OSError("no space")
        real(src, dest)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fails)
        with pytest.raises(TrialRefused, match="Run it again"):
            restore_trial(db, copy, now=NOW)
    restore_trial(db, copy, now=NOW)
    check_restored(db, copy)
    assert (db.parent / f"{DB}.trial-closed").exists()


def test_a_link_to_the_database_is_refused(served):
    """A run through the link would look for the stop file beside the link."""
    db, copy = served
    link = db.parent.parent / "current.db"
    link.symlink_to(db)
    with pytest.raises(TrialRefused, match="is a link"):
        restore_trial(link, copy, now=NOW)
    refused(db, copy.with_name("none.db"), "none.db")
