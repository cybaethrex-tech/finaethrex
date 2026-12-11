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
