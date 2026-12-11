"""The trial's state as text (``status --data``): offline, synthetic bars and the sample."""

from __future__ import annotations

from finaethrex.trial.__main__ import main
from finaethrex.trial.account import SimulatedAccount
from finaethrex.trial.book import account_value, simulate_book
from finaethrex.trial.record import write_stop
from finaethrex.trial.state import book_lines
from tests.trial.test_trial_t2 import NOW, trial_run
from tests.trial.test_trial_t3 import MON, SETUP, TUE, WED, Data, bar, entry, upto


def mixed_book():
    bars = {
        "WIN": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),  # fills at 99
            bar(WED, "105", "111", "104", "110"),  # target 110
        ],
        "HLD": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),  # fills at 99
            bar(WED, "100", "101", "99", "100"),  # still open at 100
        ],
        "WAIT": [bar(MON, "101", "101", "100.5", "100.5")]
        + [bar(d, "102", "103", "101", "102") for d in (TUE, WED)],  # never back to 100
    }
    data = Data(bars)
    placed = [entry(1, "WIN"), entry(2, "HLD", qty=2), entry(3, "WAIT")]
    return simulate_book(placed, data, SETUP, upto(WED)), data


def test_the_state_lists_cash_waiting_open_closed_and_the_value():
    book, data = mixed_book()
    text = "\n".join(book_lines(book, data, SETUP, WED))
    # cash: 1000 - 99 x 1.006 - 2 x 99 x 1.006 + 110 x 0.999 = 811.108
    assert "Simulated cash: £811.11 (started at £1,000.00)" in text
    assert "Simulated waiting orders: 1\n  WAIT buy 1 at 100 GBP, stop 95, target 110" in text
    # sold at the close, as a closed trade is: 2 x 100 x 0.999 - 2 x 99 x 1.006 = 0.612
    assert "Simulated open positions: 1\n  HLD 2 bought 2026-12-01 at 99" in text
    assert "last close 100 (2026-12-02), stop 95, target 110: +£0.61 after costs" in text
    # 110 x 0.999 - 99 x 1.006 = 10.296
    assert "Simulated closed trades: 1\n  WIN 1 bought 2026-12-01 at 99, sold 2026-12-02" in text
    assert "(target): +£10.30 after costs" in text
    assert "0 not filled, 0 cancelled, 0 replaced" in text
    assert account_value(book, data, SETUP, WED) == book.cash + 200
    assert text.endswith("Simulated account value: £1,011.11")


def test_every_heading_with_a_figure_says_simulated():
    book, data = mixed_book()
    lines = book_lines(book, data, SETUP, WED)
    assert lines[0].startswith("SIMULATED with paper money")
    for line in lines[1:]:
        if not line.startswith("  ") and "£" in line:
            assert line.startswith("Simulated"), line


def test_the_command_says_when_no_trial_run_has_finished(trial, capsys):
    from tests.pipeline.helpers import SAMPLE

    assert main(["status", "--db", str(trial), "--data", str(SAMPLE)]) == 0
    out = capsys.readouterr().out
    assert "No trial run has finished yet." in out
    assert "Simulated cash: £10,000.00" in out  # config/trial.toml: trial 2


def test_the_command_prints_the_book_after_a_run(trial, capsys):
    from tests.pipeline.helpers import SAMPLE

    trial_run(trial, factory=SimulatedAccount)
    assert main(["status", "--db", str(trial), "--data", str(SAMPLE)]) == 0
    out = capsys.readouterr().out
    assert "paid runs" in out
    assert "Trial runs finished: 1" in out
    assert "Simulated account value: £" in out


def test_without_data_the_command_prints_only_the_runs(trial, capsys):
    assert main(["status", "--db", str(trial)]) == 0
    assert "Simulated" not in capsys.readouterr().out


def test_a_state_that_cannot_be_worked_out_still_shows_the_budget_and_stop(trial, capsys):
    trial_run(trial, factory=SimulatedAccount)
    write_stop(trial, ["a test stop"], NOW)
    empty = trial.parent / "no_prices"
    empty.mkdir()
    code = main(["status", "--db", str(trial), "--data", str(empty)])
    captured = capsys.readouterr()
    assert code == 2
    assert "paid runs" in captured.out and "STOPPED EARLY" in captured.out
    assert "a test stop" in captured.out
    assert "the simulated account cannot be shown" in captured.err


def test_a_run_without_a_pipeline_record_is_refused_not_a_crash(trial, capsys, monkeypatch):
    from finaethrex.store import Store
    from tests.pipeline.helpers import SAMPLE

    trial_run(trial, factory=SimulatedAccount)
    # pipeline_runs is append-only, so a missing row is a damaged database: stand it in
    monkeypatch.setattr(Store, "get_pipeline_run", lambda self, run_id: None)
    assert main(["status", "--db", str(trial), "--data", str(SAMPLE)]) == 2
    assert "has no pipeline record" in capsys.readouterr().err


def test_a_missing_ledger_config_is_refused_not_a_crash(trial, tmp_path, capsys):
    import shutil

    from tests.pipeline.helpers import SAMPLE

    config = tmp_path / "config"
    shutil.copytree("config", config)
    (config / "ledger.toml").unlink()
    argv = ["status", "--db", str(trial), "--data", str(SAMPLE), "--config-dir", str(config)]
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert "paid runs" in captured.out
    assert "ledger config not found" in captured.err
