"""A closed trial (owner, 11 Dec 2026): its database and records stay, marked closed with
a reason, and no run of any kind is made on it again."""

from __future__ import annotations

import json
import os
import stat
from decimal import Decimal

import pytest

from finaethrex.trial.__main__ import main
from finaethrex.trial.db import TrialRefused, close_trial, closed_path, read_closed
from tests.trial.test_trial_t2 import NOW, counts, trial_run

REASON = "whole shares too large for the account"


def test_closing_records_the_reason_the_cash_and_the_time_once(trial):
    path = close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    assert path == closed_path(trial)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    record = read_closed(trial)
    assert record == {"closed_at": NOW, "reason": REASON, "starting_cash": Decimal(1000)}
    with pytest.raises(TrialRefused, match="already closed"):
        close_trial(trial, reason="again", starting_cash=Decimal(5), now=NOW)
    assert json.loads(path.read_text())["reason"] == REASON  # unchanged


def test_a_closed_trial_is_never_run_again_and_nothing_is_written(trial):
    close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    tables = ("runs", "analyses", "proposals", "orders", "approvals", "fills")
    before = counts(trial, tables)
    with pytest.raises(TrialRefused, match="closed"):
        trial_run(trial)
    assert counts(trial, tables) == before


def test_a_reason_is_required(trial):
    with pytest.raises(TrialRefused, match="reason"):
        close_trial(trial, reason="  ", starting_cash=Decimal(1000), now=NOW)
    assert read_closed(trial) is None


def test_the_command_closes_a_trial_and_status_says_so(trial, capsys):
    argv = ["close", "--db", str(trial), "--reason", REASON, "--starting-cash", "1000"]
    assert main(argv, clock=lambda: NOW) == 0
    assert main(["status", "--db", str(trial)]) == 0
    out = capsys.readouterr().out
    assert f"CLOSED on 2026-11-29: {REASON} (started with 1000)" in out


def test_the_command_refuses_a_database_that_is_not_a_trial(real, capsys):
    argv = ["close", "--db", str(real), "--reason", REASON, "--starting-cash", "1000"]
    assert main(argv, clock=lambda: NOW) == 2
    assert read_closed(real) is None


@pytest.mark.parametrize(
    "text", ["", "{", '{"reason": "r"}', '{"closed_at": "x", "reason": "r", "starting_cash": "1"}']
)
def test_a_damaged_closed_file_is_a_refusal_not_a_crash(trial, text, capsys):
    closed_path(trial).write_text(text)
    with pytest.raises(TrialRefused, match="closed file"):
        read_closed(trial)
    assert main(["status", "--db", str(trial)]) == 2
    assert "closed file" in capsys.readouterr().err


def test_status_of_a_closed_trial_uses_its_own_starting_cash(trial, capsys):
    from tests.pipeline.helpers import SAMPLE

    trial_run(trial)
    close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    assert main(["status", "--db", str(trial), "--data", str(SAMPLE)]) == 0
    out = capsys.readouterr().out
    assert "Simulated cash: £1,000.00 (started at £1,000.00)" in out


@pytest.mark.parametrize("cash", ["1,000", "NaN", "-5", "0", "Infinity"])
def test_a_bad_starting_cash_is_refused_before_anything_is_written(trial, cash, capsys):
    argv = ["close", "--db", str(trial), "--reason", REASON, "--starting-cash", cash]
    with pytest.raises(SystemExit) as exit_:
        main(argv, clock=lambda: NOW)
    assert exit_.value.code == 2
    assert not closed_path(trial).exists()


def test_a_failed_write_leaves_the_trial_open(trial, monkeypatch):
    import finaethrex.trial.db as db_module

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(db_module.json, "dump", broken)
    with pytest.raises(OSError, match="disk full"):
        close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    monkeypatch.undo()
    assert not closed_path(trial).exists()
    assert list(trial.parent.glob("*.tmp")) == []
    close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)  # works now
    assert read_closed(trial)["reason"] == REASON


def test_a_trial_is_not_closed_while_a_run_is_in_progress(trial):
    from finaethrex.trial.db import trial_lock

    with trial_lock(trial.resolve()):
        with pytest.raises(TrialRefused, match="in progress"):
            close_trial(trial, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    assert not closed_path(trial).exists()


def test_a_new_trial_never_takes_over_an_old_closed_file(real, tmp_path):
    from finaethrex.trial.db import create_trial_db

    dest = tmp_path / "again" / "t.db"
    dest.parent.mkdir()
    closed_path(dest).write_text("{}")
    with pytest.raises(TrialRefused, match="never overwritten"):
        create_trial_db(real, dest, now=NOW)


def test_a_trial_named_through_a_link_elsewhere_is_never_closed_or_run(trial, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = elsewhere / "linked.db"
    link.symlink_to(trial)
    with pytest.raises(TrialRefused, match="no trial marker"):
        close_trial(link, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    with pytest.raises(TrialRefused, match="no trial marker"):
        trial_run(link)
    assert closed_path(link) == closed_path(trial)  # one closed file, whatever the name


def test_a_close_through_a_linked_folder_closes_the_same_trial(trial, tmp_path):
    link = tmp_path / "linked"
    link.symlink_to(trial.parent, target_is_directory=True)
    close_trial(link / trial.name, reason=REASON, starting_cash=Decimal(1000), now=NOW)
    assert read_closed(trial) is not None
    with pytest.raises(TrialRefused, match="closed"):
        trial_run(trial)
