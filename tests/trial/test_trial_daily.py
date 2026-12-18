"""The timer's daily step (owner, 11 Dec 2026): a paid run while the budget allows one,
otherwise a free update that makes no analyst call, and a plain-words report after each.
Offline: the trial copy of a stub run on the committed sample, and synthetic bars."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.trial import daily as daily_module
from finaethrex.trial.__main__ import main
from finaethrex.trial.account import SimulatedAccount
from finaethrex.trial.book import Status, simulate_book
from finaethrex.trial.daily import FREE, PAID, daily, plain_report
from finaethrex.trial.db import TrialRefused, close_trial, stop_path
from finaethrex.trial.keyfile import KeyFileError
from finaethrex.trial.record import RESTORED, read_stop, write_stop
from tests.pipeline.helpers import AS_OF, CONFIGS, SAMPLE, Ticker, stub_client
from tests.trial.test_trial_t2 import CFG, LEDGER, NOW, counts, trial_run
from tests.trial.test_trial_t3 import MON, SETUP, THU, TUE, WED, Data, bar, entry, upto

MARKETS_BASE = "LSE"
PAID_TABLES = ("runs", "analyses", "analyst_runs", "proposals", "risk_verdicts")
SPENT = replace(CFG, approved_paid_runs=0)  # every approved paid run used (a stub run is free)


class NoCall:
    """An analyst client that must never be made: a free update reads no key."""

    def __init__(self):
        self.made = 0

    def __call__(self):
        self.made += 1
        raise AssertionError("a free update made an analyst client")


def step(trial, cfg, *, client=None, imported=None):
    return daily(
        trial,
        data_dir=SAMPLE,
        configs=CONFIGS,
        trial_config=cfg,
        client=client or NoCall(),
        import_prices=imported or (lambda: None),
        clock=Ticker(NOW),
        ledger_config=LEDGER,
    )


def test_once_the_paid_runs_are_used_up_the_update_is_free_and_calls_no_analyst(trial):
    trial_run(trial, factory=SimulatedAccount)
    before = counts(trial, PAID_TABLES)
    client, imports = NoCall(), []
    done = step(trial, SPENT, client=client, imported=lambda: imports.append(1))
    assert done.kind == FREE and "ask the owner" in done.why
    assert client.made == 0  # the key file is never read
    assert imports == [1]  # the prices are still updated
    assert counts(trial, PAID_TABLES) == before  # no run, no analysis, no cost
    assert done.as_of == AS_OF
    assert any(line.startswith("Account value: ") for line in done.report)


def test_a_total_that_another_run_could_pass_also_means_a_free_update(trial):
    trial_run(trial, factory=SimulatedAccount)
    tight = replace(CFG, approved_total_cost=Decimal("2.99"))  # spent + the $3 cap > $2.99
    assert step(trial, tight).kind == FREE


def test_a_day_that_is_not_an_approved_date_gets_a_free_update(trial):
    trial_run(trial, factory=SimulatedAccount)
    done = step(trial, replace(CFG, paid_run_dates=(NOW.date() + timedelta(days=2),)))
    assert done.kind == FREE and "not an approved paid-run date" in done.why
    assert done.problem is None


def test_a_trial_stopped_early_gets_free_updates_only(trial):
    write_stop(trial, ["a test stop"], NOW)
    done = step(trial, CFG)
    assert done.kind == FREE and "stopped early" in done.why


def test_a_closed_trial_gets_nothing(trial):
    close_trial(trial, reason="closed for the test", starting_cash=Decimal(1000), now=NOW)
    with pytest.raises(TrialRefused, match="closed"):
        step(trial, SPENT)


def test_while_the_budget_allows_the_step_is_a_paid_run_and_reports_what_it_placed(
    trial, monkeypatch
):
    real = daily_module.run_trial
    monkeypatch.setattr(
        daily_module,
        "run_trial",
        lambda *a, **k: real(*a, **{**k, "analyst": "stub"}, rerun=True, as_of=AS_OF),
    )
    done = step(trial, CFG, client=lambda: stub_client())
    assert done.kind == PAID and done.run_id is not None
    text = "\n".join(done.report)
    assert "Placed by this run, without human approval:" in text
    assert text.count("  buy ") >= 1


def test_the_report_is_kept_beside_the_database(trial):
    done = step(trial, replace(CFG, approved_paid_runs=0))
    kept = trial.parent / "reports" / f"{trial.stem}-{done.as_of.isoformat()}.txt"
    assert kept.read_text().splitlines() == list(done.report)
    assert oct(kept.stat().st_mode & 0o777) == "0o600"


def test_the_command_runs_a_free_update_without_a_key_file(trial, tmp_path, capsys, monkeypatch):
    # the committed config approves 3 paid runs: make this trial's budget spent instead
    monkeypatch.setattr("finaethrex.trial.__main__.load_trial_config", lambda p: SPENT)
    monkeypatch.setattr("finaethrex.trial.__main__._importer", lambda *a: lambda: None)
    trial_run(trial, factory=SimulatedAccount)
    missing = tmp_path / "no.key"
    argv = ["daily", "--db", str(trial), "--data", str(SAMPLE), "--key-file", str(missing)]
    assert main(argv, clock=Ticker(NOW)) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"free update for {AS_OF.isoformat()}")
    assert "Account value: " in out


# the report in plain words ---------------------------------------------------------------


def book_and_data():
    bars = {
        "WIN": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),  # bought at 99
            bar(WED, "105", "111", "104", "110"),  # sold at the 110 target
        ],
        "HLD": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),  # bought at 99, still held
            bar(WED, "100", "101", "99", "100"),
        ],
        "WAIT": [bar(MON, "101", "101", "100.5", "100.5")]
        + [bar(d, "102", "103", "101", "102") for d in (TUE, WED)],
    }
    data = Data(bars)
    placed = [entry(1, "WIN"), entry(2, "HLD", qty=2), entry(3, "WAIT")]
    return simulate_book(placed, data, SETUP, upto(WED)), data, placed


def test_the_report_says_what_was_bought_sold_and_waiting_and_the_value():
    book, data, _ = book_and_data()
    text = "\n".join(plain_report(book, data, SETUP, WED, None))
    assert "Bought: \n  1 WIN at 99 GBP on 1 Dec 2026" in text
    assert "  2 HLD at 99 GBP on 1 Dec 2026" in text
    # 110 x 0.999 - 99 x 1.006 = 10.296
    assert "Sold: \n  1 WIN at 110 GBP on 2 Dec 2026 (target): a gain of £10.30" in text
    assert "Waiting to fill: 1\n  buy 1 WAIT at 100 GBP or lower (placed 30 Nov 2026)" in text
    assert "Holding: 2 HLD." in text
    # cash 1000 - 3 x 99.594 + 109.89 = 811.108, plus 2 x 100 held = 1011.108
    assert "Account value: £1,011.11, up £11.11 (1.11%) since the start of £1,000.00." in text
    assert "positions at their last close, before the cost of selling." in text


def test_the_report_tells_only_what_happened_since_the_last_one():
    book, data, placed = book_and_data()
    then = simulate_book(placed, data, SETUP, upto(WED))
    text = "\n".join(plain_report(book, data, SETUP, THU, then))
    assert "Bought: nothing." in text and "Sold: nothing." in text
    assert "Holding: 2 HLD." in text  # what is held is always said


def test_a_loss_is_said_as_a_loss():
    bars = {
        "LOSE": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "97", "98", "94", "95"),  # stop at 95
        ]
    }
    data = Data(bars)
    book = simulate_book([entry(1, "LOSE")], data, SETUP, upto(WED))
    text = "\n".join(plain_report(book, data, SETUP, WED, None))
    assert "(stop): a loss of £4.69" in text  # 95 x 0.999 - 99 x 1.006 = -4.689
    assert "down £4.69 (0.47%)" in text


# review round 1 -----------------------------------------------------------------------


def test_a_second_report_for_the_same_day_never_replaces_the_first(trial):
    first = step(trial, SPENT)
    second = step(trial, SPENT)
    folder = trial.parent / "reports"
    one = folder / f"{trial.stem}-{first.as_of.isoformat()}.txt"
    two = folder / f"{trial.stem}-{second.as_of.isoformat()}-2.txt"
    assert sorted(folder.iterdir()) == sorted([one, two])
    assert one.read_text().splitlines() == list(first.report)


def test_a_refused_paid_run_still_gets_the_update_and_says_why(trial, monkeypatch):
    def refused(db, **k):
        write_stop(db, ["a 15% fall from the high"], NOW)
        raise TrialRefused("the trial stopped early: a 15% fall from the high")

    monkeypatch.setattr(daily_module, "run_trial", refused)
    done = step(trial, CFG)
    assert done.kind == FREE and "paid run refused" in done.problem
    assert done.stopped == ("a 15% fall from the high",)  # stopped by this step
    assert any(line.startswith("Account value: ") for line in done.report)


def test_a_report_that_fails_after_a_paid_run_still_gives_the_run_and_its_cost(trial, monkeypatch):
    from finaethrex.trial.book import SimulationError

    real = daily_module.run_trial
    monkeypatch.setattr(
        daily_module,
        "run_trial",
        lambda *a, **k: real(*a, **{**k, "analyst": "stub"}, rerun=True, as_of=AS_OF),
    )

    def broken(*a, **k):
        raise SimulationError("no rate for USD")

    monkeypatch.setattr(daily_module, "_report", broken)
    done = step(trial, CFG, client=lambda: stub_client())
    assert done.kind == PAID and done.run_id is not None
    assert "the report could not be made" in done.problem and "no rate" in done.problem


def test_a_stop_already_in_place_is_said_once_not_failed_every_day(trial):
    write_stop(trial, ["a test stop"], NOW)
    done = step(trial, CFG)
    assert done.stopped == () and done.problem is None
    assert "stopped early" in done.why


def test_a_trial_closed_while_waiting_for_the_lock_gets_no_update(trial, monkeypatch):
    from contextlib import contextmanager

    real_lock = daily_module._one_run_at_a_time

    @contextmanager
    def closing(db):
        close_trial(trial, reason="closed", starting_cash=Decimal(1000), now=NOW)
        with real_lock(db):
            yield

    monkeypatch.setattr(daily_module, "_one_run_at_a_time", closing)
    with pytest.raises(TrialRefused, match="closed"):
        step(trial, SPENT)
    assert not (trial.parent / "reports").exists()


def test_a_free_update_refuses_prices_that_do_not_reach_its_day(trial):
    from datetime import timedelta

    from finaethrex.trial.book import SimulationError

    trial_run(trial, factory=SimulatedAccount)  # places entries on the sample's symbols
    later = NOW + timedelta(days=7)  # past the sample's last bar
    with pytest.raises(SimulationError, match="no bar on"):
        daily(
            trial,
            data_dir=SAMPLE,
            configs=CONFIGS,
            trial_config=SPENT,
            client=NoCall(),
            import_prices=lambda: None,
            clock=Ticker(later),
            ledger_config=LEDGER,
        )


def test_a_damaged_cost_record_is_refused_not_turned_into_a_free_update(trial, monkeypatch):
    def damaged(*a, **k):
        raise TrialRefused("run 4's cost is in GBP, the trial counts USD")

    monkeypatch.setattr("finaethrex.trial.budget.trial_spend", damaged)
    with pytest.raises(TrialRefused, match="in GBP"):
        step(trial, CFG)


def test_a_fill_not_yet_checked_is_said_so_and_its_cancellation_said_later():
    book, data, placed = book_and_data()
    (hld,) = [t for t in book.trades if t.entry.order.symbol == "HLD"]
    unchecked = replace(hld, undecided=True)
    early = replace(book, trades=tuple(unchecked if t is hld else t for t in book.trades))
    text = "\n".join(plain_report(early, data, SETUP, WED, None))
    assert "Filled, not yet checked against the limits (prices incomplete): 2 HLD" in text
    assert "  2 HLD at 99" not in text  # not said as bought
    cancelled = replace(
        hld, status=Status.LIMIT_CANCELLED, cancelled="cancelled: would break the cash buffer"
    )
    later = replace(book, trades=tuple(cancelled if t is hld else t for t in book.trades))
    text = "\n".join(plain_report(later, data, SETUP, THU, early))
    assert "Not bought: HLD, cancelled: would break the cash buffer" in text


def test_an_empty_last_report_marker_means_everything_is_said_again(trial):
    first = step(trial, SPENT)
    trial.with_name(trial.name + ".trial-last-report").write_text("")
    again = step(trial, SPENT)
    assert again.report == first.report


def test_a_paid_run_that_fails_midway_still_gets_the_update(trial, monkeypatch):
    def timed_out(db, **k):
        raise TimeoutError("the analyst step timed out")

    monkeypatch.setattr(daily_module, "run_trial", timed_out)
    done = step(trial, CFG)
    assert done.kind == FREE and done.problem.startswith("paid run failed: the analyst")
    assert "spent so far: " in done.problem
    assert any(line.startswith("Account value: ") for line in done.report)


# review round 3 -----------------------------------------------------------------------


def test_when_the_update_after_a_failed_paid_run_fails_too_both_are_said(trial, monkeypatch):
    def timed_out(db, **k):
        raise TimeoutError("the analyst step timed out")

    def no_update(*a, **k):
        raise TrialRefused("another trial run is in progress")

    monkeypatch.setattr(daily_module, "run_trial", timed_out)
    monkeypatch.setattr(daily_module, "free_update", no_update)
    done = step(trial, CFG)
    assert done.problem.startswith("paid run failed: the analyst step timed out")
    assert "spent so far: " in done.problem
    assert "the update after it failed too" in done.problem and "in progress" in done.problem
    assert done.as_of == AS_OF


def test_the_update_after_a_failed_paid_run_does_not_import_again(trial, monkeypatch):
    imports = []

    def failed(db, *, import_prices, **k):
        import_prices()
        raise TimeoutError("the analyst step timed out")

    monkeypatch.setattr(daily_module, "run_trial", failed)
    step(trial, CFG, imported=lambda: imports.append(1))
    assert imports == [1]


def test_a_paid_run_whose_report_fails_is_dated_by_its_session(trial, monkeypatch):
    from finaethrex.trial.book import SimulationError

    real = daily_module.run_trial
    monkeypatch.setattr(
        daily_module,
        "run_trial",
        lambda *a, **k: real(*a, **{**k, "analyst": "stub"}, rerun=True, as_of=AS_OF),
    )

    def broken(*a, **k):
        raise SimulationError("no rate for USD")

    monkeypatch.setattr(daily_module, "_report", broken)
    done = step(trial, CFG, client=lambda: stub_client())
    assert done.as_of == AS_OF  # the run's session, not the day it started (UTC)


def test_status_follows_the_free_updates_not_only_the_paid_runs(trial, monkeypatch):
    from finaethrex.trial.updated import latest_upto, read_update

    trial_run(trial, factory=SimulatedAccount)
    done = step(trial, SPENT)
    assert read_update(trial)[MARKETS_BASE] == done.as_of
    earlier = {m: d for m, d in read_update(trial).items()}
    stale = {m: d.replace(day=1) for m, d in earlier.items()}
    assert latest_upto(trial, stale) == earlier  # the later of the two, per market
    trial.with_name(trial.name + ".trial-last-update").write_text("{")
    assert latest_upto(trial, stale) == stale  # a damaged record is ignored, not fatal


def test_a_paid_run_refused_before_its_import_still_updates_on_today_s_prices(trial):
    """A missing key file stops a paid run before the import: the update makes it."""
    trial_run(trial, factory=SimulatedAccount)
    imports = []

    def no_key():
        raise KeyFileError("cannot open the key file")

    done = step(trial, CFG, client=no_key, imported=lambda: imports.append(1))
    assert done.kind == FREE and "cannot open the key file" in done.problem
    assert imports == [1]
    assert any(line.startswith("Account value: ") for line in done.report)


def test_a_paid_run_that_failed_in_its_import_is_not_imported_twice(trial):
    trial_run(trial, factory=SimulatedAccount)
    imports = []

    def broken():
        imports.append(1)
        raise OSError("no network")

    done = step(trial, CFG, client=lambda: object(), imported=broken)
    assert "no network" in done.problem and imports == [1]


def test_a_stop_found_while_a_restore_holds_the_trial_is_recorded_and_said_once(trial, monkeypatch):
    write_stop(trial, [RESTORED], NOW)
    assert step(trial, CFG).stopped == ()  # nothing found: the restore's reason stays alone
    assert read_stop(trial)["reasons"] == [RESTORED]
    monkeypatch.setattr(daily_module, "early_stop_reasons", lambda *a: ["fell 16%"])
    assert step(trial, CFG).stopped == ("fell 16%",)
    assert read_stop(trial)["reasons"] == ["fell 16%", RESTORED]
    assert stop_path(trial).stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(daily_module, "early_stop_reasons", lambda *a: ["fell 17%"])
    assert step(trial, CFG).stopped == ()
    assert read_stop(trial)["reasons"] == ["fell 16%", RESTORED]


def test_a_stop_file_that_cannot_be_read_is_left_as_it_is(trial, monkeypatch):
    stop_path(trial).write_text("{")
    monkeypatch.setattr(daily_module, "early_stop_reasons", lambda *a: ["fell 16%"])
    assert step(trial, SPENT).stopped == ()
    assert stop_path(trial).read_text() == "{"
