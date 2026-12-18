"""The local Trial page (docs/trial.md, section 3): read only, every figure simulated.
Offline: the trial copy of a stub run on the committed sample, and synthetic bars."""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.api import FixedClock
from finaethrex.api import trial_page as trial_page_module
from finaethrex.api.main import build
from finaethrex.api.security import DashboardConfigError
from finaethrex.api.trial_page import page, trial_section
from finaethrex.trial.account import SimulatedAccount
from finaethrex.trial.book import Status, _Data, simulate_book
from finaethrex.trial.view import NOTICE, Proposals, _rows
from tests.api.helpers import login, make_client
from tests.pipeline.helpers import SAMPLE
from tests.trial.test_trial_t2 import NOW, real, trial, trial_run  # noqa: F401
from tests.trial.test_trial_t3 import MON, SETUP, TUE, WED, Data, bar, entry, upto

CONFIG = Path(__file__).resolve().parents[2] / "config"
D = Decimal


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main_part(html: str) -> str:
    return re.search(r"<main.*?</main>", html, flags=re.S).group(0)


def client_for(store, section):
    client = make_client(store, FixedClock(NOW), trial=section)
    assert login(client).status_code == 303
    return client


def two_trades():
    """WIN fills at 99 and hits its 110 target; HLD fills at 99 and is open at 100."""
    bars = {
        "WIN": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "105", "111", "104", "110"),
        ],
        "HLD": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "100", "101", "99", "100"),
        ],
    }
    data = Data(bars)
    book = simulate_book([entry(1, "WIN"), entry(2, "HLD")], data, SETUP, upto(WED))
    return _rows(book, _Data(data, ("WIN", "HLD"), WED), SETUP)


def test_the_page_shows_the_trial_and_never_changes_it(store, trial):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    before = sha(trial)
    with client_for(store, trial_section(CONFIG, trial, SAMPLE)) as c:
        res = c.get("/trial")
    assert res.status_code == 200
    text = main_part(res.text)
    assert NOTICE in res.text
    assert "No figure is a verdict before the measurement period ends" in res.text
    for heading in (
        "Simulated starting cash",
        "Simulated cash now",
        "Simulated account value",
        "Simulated measurement period",
        "Simulated proposals",
        "Simulated open positions",
        "Simulated closed trades",
        "Simulated orders waiting to fill",
        "Simulated fills cancelled for a limit",
    ):
        assert heading in text, heading
    assert "Entries treated as placed without human approval" in text
    assert "Skipped as too small for £10,000.00" in text  # the current trial's cash
    assert "placeholder spreads the owner confirmed, not cited figures" in text
    assert "LSE 0.20%, US 0.05%" in text  # from config/ledger.toml, not the template
    assert 'href="/trial"' in res.text  # the nav link
    assert sha(trial) == before


def test_without_a_trial_there_is_no_page_and_no_link(store):
    with client_for(store, None) as c:
        res = c.get("/trial")
        home = c.get("/")
    assert res.status_code == 404
    assert 'href="/trial"' not in home.text


def test_a_database_that_is_not_a_trial_says_so_instead_of_a_page(real):  # noqa: F811
    view, problem = page(trial_section(CONFIG, real, SAMPLE))
    assert view is None
    assert problem.startswith("The trial database cannot be read:")


def test_a_book_that_cannot_be_worked_out_says_so(store, trial, tmp_path):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    empty = tmp_path / "no_prices"
    empty.mkdir()
    view, problem = page(trial_section(CONFIG, trial, empty))
    assert view is None
    assert problem.startswith("The simulated account cannot be worked out:")
    with client_for(store, trial_section(CONFIG, trial, empty)) as c:
        res = c.get("/trial")
    assert res.status_code == 200 and "The Trial page cannot be shown." in res.text


def test_results_are_in_pounds_and_r_after_costs_then_before():
    rows = two_trades()
    (win,) = rows[Status.CLOSED]
    (hld,) = rows[Status.OPEN]
    # risk per share: limit 100 less stop 95 = 5; London costs: buy 0.6%, sell 0.1%
    assert win.how == "target"
    assert win.result.r_before == D(11) / 5
    assert win.result.r_after == (D(110) * D("0.999") - D(99) * D("1.006")) / 5
    assert win.result.pounds_before == D(11)
    assert win.result.pounds_after == D(110) * D("0.999") - D(99) * D("1.006")
    # open: as if sold at the last close, after the sale's cost
    assert hld.result.r_after == (D(100) * D("0.999") - D(99) * D("1.006")) / 5
    assert hld.result.r_before == D(1) / 5


def test_the_too_small_rate_is_of_the_entries_that_got_to_sizing():
    assert Proposals(0, 0, 0, 0, ()).too_small_rate is None
    assert Proposals(0, 0, 0, 4, ("A", "B", "C", "D")).too_small_rate == 100
    assert Proposals(3, 1, 2, 1, ("A",)).too_small_rate == 25


def test_every_figure_heading_on_the_page_says_simulated(store, trial, monkeypatch):  # noqa: F811
    """With rows in the tables: the synthetic book, through the real template."""
    trial_run(trial, factory=SimulatedAccount)
    section = trial_section(CONFIG, trial, SAMPLE)
    view, _ = page(section)
    rows = two_trades()
    full = replace(view, open=rows[Status.OPEN], closed=rows[Status.CLOSED])
    monkeypatch.setattr(trial_page_module, "page", lambda s: (full, None))
    with client_for(store, section) as c:
        text = main_part(c.get("/trial").text)
    assert "HLD" in text and "WIN" in text
    assert "Result after estimated costs (placeholder spreads)" in text
    assert "+£10.30" in text  # WIN after costs: 109.89 - 99.594
    assert "2.06 R" in text and "2.20 R" in text
    for h in re.findall(r"<h2[^>]*>(.*?)</h2>", text):
        assert h.startswith("Simulated"), h
    for dt in re.findall(r'<div class="tile[^"]*"><dt>(.*?)</dt>', text):
        assert dt.startswith("Simulated"), dt


@pytest.mark.parametrize(
    "kw",
    [{"public_url": "https://example.org"}, {"read_only": True}],
)
def test_the_trial_page_is_refused_on_a_public_or_demo_dashboard(tmp_path, trial, kw):  # noqa: F811
    with pytest.raises(DashboardConfigError, match="local dashboard only"):
        build(
            db=str(tmp_path / "x.db"),
            host="127.0.0.1",
            config_dir=CONFIG,
            environ={"FINAETHREX_DASHBOARD_TOKEN": "t" * 40},
            clock=FixedClock(NOW),
            trial_db=trial,
            trial_data=SAMPLE,
            **kw,
        )


def test_the_trial_page_needs_its_prices_folder(tmp_path, trial):  # noqa: F811
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    with pytest.raises(DashboardConfigError, match="--trial-data"):
        build(
            db=str(tmp_path / "x.db"),
            host="127.0.0.1",
            config_dir=config,
            environ={},
            clock=FixedClock(NOW),
            trial_db=trial,
        )


def test_a_refusal_or_a_damaged_stop_file_shows_the_alert_not_an_error(trial, monkeypatch):  # noqa: F811
    from finaethrex.trial import view as view_module
    from finaethrex.trial.db import TrialRefused, stop_path

    trial_run(trial, factory=SimulatedAccount)
    section = trial_section(CONFIG, trial, SAMPLE)

    def refuse(*a, **k):
        raise TrialRefused("run 3's cost is in GBP but the budget is in USD")

    monkeypatch.setattr(view_module, "trial_spend", refuse)
    view, problem = page(section)
    assert view is None and "cost is in GBP" in problem
    monkeypatch.undo()
    stop_path(trial).write_text('{"reasons": ["x"]}')  # no stopped_at
    view, problem = page(section)
    assert view is None and problem.startswith("The simulated account cannot be worked out")


def test_one_page_reads_one_snapshot(trial, monkeypatch):  # noqa: F811
    """Every read for a page happens in one read transaction, so a run being written at
    the same time is seen whole or not at all."""
    seen = []
    real_view = trial_page_module.trial_view

    def watch(store, *a, **k):
        seen.append(store.conn.in_transaction)
        return real_view(store, *a, **k)

    monkeypatch.setattr(trial_page_module, "trial_view", watch)
    trial_run(trial, factory=SimulatedAccount)
    view, problem = page(trial_section(CONFIG, trial, SAMPLE))
    assert problem is None and seen == [True]


def test_the_trial_page_is_refused_on_an_address_other_machines_can_reach(tmp_path, trial):  # noqa: F811
    with pytest.raises(DashboardConfigError, match="local dashboard only"):
        build(
            db=str(tmp_path / "x.db"),
            host="0.0.0.0",
            config_dir=CONFIG,
            environ={"FINAETHREX_DASHBOARD_TOKEN": "t" * 40},
            clock=FixedClock(NOW),
            trial_db=trial,
            trial_data=SAMPLE,
        )


def test_a_missing_trial_config_is_a_refusal_not_a_crash(tmp_path, trial):  # noqa: F811
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "trial.toml").unlink()
    with pytest.raises(DashboardConfigError, match="trial.toml"):
        build(
            db=str(tmp_path / "x.db"),
            host="127.0.0.1",
            config_dir=config,
            environ={},
            clock=FixedClock(NOW),
            trial_db=trial,
            trial_data=SAMPLE,
        )


def test_the_value_tile_says_what_it_counts(store, trial):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    with client_for(store, trial_section(CONFIG, trial, SAMPLE)) as c:
        text = main_part(c.get("/trial").text)
    assert "since the start: costs paid so far taken off (placeholder spreads)" in text
    assert "positions at their last close, before the cost of selling" in text


def test_a_closed_trade_not_yet_checked_is_labelled_and_not_counted():
    from finaethrex.trial.view import TrialView

    rows = two_trades()
    (win,) = rows[Status.CLOSED]
    undecided = replace(win, undecided=True)
    fields = {f: None for f in TrialView.__dataclass_fields__}
    view = TrialView(**{**fields, "closed": (win, undecided)})
    assert view.closed_count == 1  # only a decided close counts towards the 30


@pytest.mark.parametrize("error", ["store", "arithmetic"])
def test_any_store_or_arithmetic_failure_shows_the_alert(trial, monkeypatch, error):  # noqa: F811
    from decimal import DivisionByZero

    from finaethrex.store import StoreError

    trial_run(trial, factory=SimulatedAccount)

    def fail(*a, **k):
        raise StoreError("a bad row") if error == "store" else DivisionByZero("risk is 0")

    monkeypatch.setattr(trial_page_module, "trial_view", fail)
    view, problem = page(trial_section(CONFIG, trial, SAMPLE))
    assert view is None and problem.startswith("The simulated account cannot be worked out")


def test_the_too_small_rate_counts_entries_the_gate_blocked_after_sizing():
    # 2 placed, 2 sized and then blocked by the gate, 2 sized to zero: 2 of 6
    p = Proposals(2, 0, 2, 2, ("A", "B"), blocked_entries=2)
    assert p.too_small_rate == D(2) * 100 / 6


def test_a_closed_trial_is_listed_separately_with_its_own_cash(store, trial, tmp_path):  # noqa: F811
    from finaethrex.trial.db import close_trial, create_trial_db

    trial_run(trial, factory=SimulatedAccount)
    close_trial(
        trial, reason="whole shares too large for the account", starting_cash=D(1000), now=NOW
    )
    current = tmp_path / "trial2" / "finaethrex-trial-10000.db"
    real_db = trial.parents[1] / "real" / "finaethrex-real.db"
    create_trial_db(real_db, current, now=NOW)
    before = sha(trial)
    section = trial_section(CONFIG, current, SAMPLE, (trial,))
    with client_for(store, section) as c:
        text = main_part(c.get("/trial").text)
    assert "Simulated trials, closed" in text
    closed_part = text.split("Simulated trials, closed", 1)[1]
    assert "£1,000.00" in closed_part  # its own starting cash, not the current trial's
    assert "whole shares too large for the account" in closed_part
    assert "Simulated starting cash" in text and "£10,000.00" in text  # the current trial
    assert sha(trial) == before


def test_without_closed_trials_there_is_no_closed_list(store, trial):  # noqa: F811
    with client_for(store, trial_section(CONFIG, trial, SAMPLE)) as c:
        text = main_part(c.get("/trial").text)
    assert "Simulated trials, closed" not in text


def test_a_closed_trial_needs_the_current_one(tmp_path, trial):  # noqa: F811
    with pytest.raises(ValueError, match="--trial-db"):
        trial_section(CONFIG, None, None, (trial,))


def test_an_unreadable_closed_file_is_a_row_not_a_crash(store, trial, tmp_path):  # noqa: F811
    from finaethrex.trial.db import closed_path, create_trial_db

    closed_path(trial).mkdir()  # cannot be read as a file
    current = tmp_path / "trial2" / "t.db"
    create_trial_db(trial.parents[1] / "real" / "finaethrex-real.db", current, now=NOW)
    with client_for(store, trial_section(CONFIG, current, SAMPLE, (trial,))) as c:
        res = c.get("/trial")
    assert res.status_code == 200 and "cannot be read" in res.text


def test_a_closed_trial_is_never_shown_as_the_current_one(store, trial, tmp_path):  # noqa: F811
    from finaethrex.trial.db import close_trial

    close_trial(trial, reason="closed", starting_cash=D(1000), now=NOW)
    with pytest.raises(ValueError, match="closed"):
        trial_section(CONFIG, trial, SAMPLE)
    with pytest.raises(ValueError, match="both"):
        trial_section(CONFIG, trial, SAMPLE, (trial,))


def test_a_trial_closed_while_the_dashboard_runs_says_so(store, trial):  # noqa: F811
    from finaethrex.trial.db import close_trial

    section = trial_section(CONFIG, trial, SAMPLE)
    close_trial(trial, reason="closed", starting_cash=D(1000), now=NOW)
    view, problem = page(section)
    assert view is None and "closed" in problem


def test_the_closed_list_shows_even_when_the_current_trial_cannot(store, trial, tmp_path):  # noqa: F811
    from finaethrex.trial.db import close_trial

    close_trial(trial, reason="whole shares too large", starting_cash=D(1000), now=NOW)
    section = trial_section(CONFIG, trial.parent / "not-there.db", SAMPLE, (trial,))
    with client_for(store, section) as c:
        text = main_part(c.get("/trial").text)
    assert "The Trial page cannot be shown." in text
    assert "Simulated trials, closed" in text and "whole shares too large" in text


def test_the_result_is_beside_the_index_mix_and_marks_are_shown(store, trial, monkeypatch):  # noqa: F811
    from finaethrex.trial.corrections import CORRECTED
    from finaethrex.trial.index_mix import IndexMix

    trial_run(trial, factory=SimulatedAccount)
    section = trial_section(CONFIG, trial, SAMPLE)
    view, problem = page(section)
    assert problem is None and view.index is not None  # the local page always asks for it
    rows = {k: tuple(replace(r, note=CORRECTED) for r in v) for k, v in two_trades().items()}
    full = replace(
        view,
        open=rows[Status.OPEN],
        closed=rows[Status.CLOSED],
        index=IndexMix(MON, WED, D("-1.50")),
    )
    shown = []
    monkeypatch.setattr(trial_page_module, "page", lambda s: (shown[-1], None))
    with client_for(store, section) as c:
        shown.append(full)
        text = main_part(c.get("/trial").text)
        assert "Simulated result beside the index mix" in text
        assert "\N{MINUS SIGN}1.50%" in text and "This is not a verdict" in text
        assert text.count(CORRECTED) == 2
        shown.append(replace(full, index=IndexMix(MON, WED, None, "no VUKG price on 2 Dec")))
        assert "not available: no VUKG price on 2 Dec" in main_part(c.get("/trial").text)


def test_missing_index_prices_do_not_stop_the_page(store, trial, tmp_path):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    data = tmp_path / "data"
    shutil.copytree(SAMPLE, data, ignore=shutil.ignore_patterns("benchmarks"))
    with client_for(store, trial_section(CONFIG, trial, data)) as c:
        text = main_part(c.get("/trial").text)
    assert "not available: the index prices are missing" in text
    assert "Simulated account value" in text
