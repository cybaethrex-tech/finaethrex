"""T5: the summary for the server's page, its check and the command that makes it.
Offline: the trial copy of a stub run, and synthetic bars."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from finaethrex.trial.__main__ import main
from finaethrex.trial.account import SimulatedAccount
from finaethrex.trial.book import Status, _Data, simulate_book
from finaethrex.trial.db import close_trial
from finaethrex.trial.summary import SummaryRefused, make_summary, parse, write_summary
from finaethrex.trial.view import Proposals, TrialView, _rows
from tests.pipeline.helpers import SAMPLE
from tests.trial.test_trial_t2 import CFG, NOW, trial_run
from tests.trial.test_trial_t3 import MON, SETUP, TUE, WED, Data, bar, entry, upto

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
D = Decimal


def a_view(**changes) -> TrialView:
    """WIN bought at 99 and sold at its 110 target, HLD bought at 99 and held at 100, WAIT
    waiting, and one fill cancelled for two limits."""
    flat = [bar(MON, "101", "101", "100", "100.5")]
    bars = {
        "WIN": [*flat, bar(TUE, "99", "101", "98", "100"), bar(WED, "105", "111", "104", "110")],
        "HLD": [*flat, bar(TUE, "99", "101", "98", "100"), bar(WED, "100", "101", "99", "100")],
        "WAIT": [
            *flat,
            bar(TUE, "101", "102", "100.5", "101"),
            bar(WED, "101", "102", "101", "101"),
        ],
    }
    data = Data(bars)
    placed = [entry(1, "WIN"), entry(2, "HLD"), entry(3, "WAIT")]
    book = simulate_book(placed, data, SETUP, upto(WED))
    rows = _rows(book, _Data(data, tuple(bars), WED), SETUP)
    cancelled = replace(
        rows[Status.WAITING][0],
        symbol="BRK.B.US",
        market="US",
        entry_date=TUE,
        how="cancelled: would break position count, cash buffer",
    )
    view = TrialView(
        started=MON,
        upto=upto(WED),
        runs=1,
        starting_cash=D(1000),
        cash=D("750"),
        value=D("1012.5"),
        waiting=rows[Status.WAITING],
        open=rows[Status.OPEN],
        closed=rows[Status.CLOSED],
        cancelled_at_fill=(cancelled,),
        never_filled={"not filled": 1, "replaced by a later order": 2},
        proposals=Proposals(3, 0, 0, 1, ("LLY.US",)),
        spend=SimpleNamespace(paid_runs=1, total=D("2.255880")),
        trial_config=CFG,
        stop=None,
        placeholder_spreads=True,
        spreads={},
    )
    return replace(view, **changes)


def good() -> dict:
    return json.loads(make_summary(a_view(), made_on=WED))


def test_the_summary_says_the_results_in_percent():
    s = parse(make_summary(a_view(), made_on=WED, earlier=((a_view(value=D(900)), WED),)))
    assert s["account_change"] == D("1.25")
    assert (s["starting_cash"], s["cash"]) == (D("1000.00"), D("750.00"))
    assert s["analyst_cost"] == D("2.26")
    (win,) = s["closed"]
    # paid 99 x 1.006 = 99.594, received 110 x 0.999 = 109.89
    assert win["after_costs"] == D("10.34") and win["before_costs"] == D("11.11")
    assert (win["symbol"], win["how"], win["sold"]) == ("WIN", "target", WED)
    (hld,) = s["open"]
    assert hld["after_costs"] == D("0.31") and hld["before_costs"] == D("1.01")
    assert s["cancelled_at_fill"][0]["limits"] == ["position count", "cash buffer"]
    assert s["never_filled"] == 3
    assert s["proposals"]["too_small_rate"] == D("25.00")
    assert s["earlier_trials"][0]["account_change"] == D("-10.00")


def test_a_foreign_trade_s_percent_is_of_the_pounds_paid():
    bars = {
        "US.US": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "99", "101", "98", "99"),
        ]
    }
    rates = {"GBPUSD": {MON: D("1.25"), TUE: D("1.25"), WED: D("1.00")}}
    data = Data(bars, rates)
    book = simulate_book([entry(1, "US.US", market="US")], data, SETUP, upto(WED))
    (row,) = _rows(book, _Data(data, ("US.US",), WED), SETUP)[Status.OPEN]
    assert row.result.pct_before == 25  # the same price, and a dollar worth 25% more pounds


def test_no_price_value_or_free_text_is_in_the_summary():
    """The only money is the trial's own cash, the analyst's cost, what each buy cost and
    the most a waiting order could (owner, 13 Dec 2026)."""
    stop = {"reasons": ["the account fell to £8,400.12"], "stopped_at": "2026-12-02"}
    raw = make_summary(a_view(stop=stop), made_on=WED).decode()
    assert json.loads(raw)["stopped_early"] is True
    assert re.findall(r"(?:GBP|USD) [0-9.]+", raw) == [
        "GBP 1000.00",
        "GBP 750.00",
        "USD 2.26",
        f"USD {CFG.approved_total_cost:.2f}",
        "GBP 99.59",  # HLD: 1 share, with its estimated costs
        "GBP 99.59",  # WIN
        "GBP 100.00",  # WAIT: 1 share at its limit
    ]
    for leak in ("8,400", "£", "1012", "LLY", "109.89", "110"):
        assert leak not in raw, leak


def _set(path, value):
    def change(s):
        *parents, last = path
        for key in parents:
            s = s[key]
        s[last] = value

    return change


@pytest.mark.parametrize(
    "path, value",
    [
        (("account_change",), "431.55"),  # a price is not a percentage without its sign
        (("account_change",), 1.25),
        (("account_change",), "£1.25"),
        (("account_change",), "10000.00%"),  # out of range
        (("account_change",), "1.25%\n"),
        (("account_change",), "NaN%"),
        (("account_change",), None),
        (("account_change",), "GBP 110.00"),  # money, but not in this place
        (("cash",), "750.00"),
        (("cash",), "USD 750.00"),
        (("cash",), "GBP -1.00"),
        (("cash",), 750),
        (("closed", 0, "after_costs"), "GBP 110.00"),
        (("runs",), 10000),  # more than any count here
        (("runs",), 431.55),
        (("runs",), "1"),
        (("runs",), True),
        (("runs",), -1),
        (("simulated",), False),
        (("simulated",), 1),
        (("version",), 4),
        (("version",), 2),  # with marks it did not have
        (("index_mix",), "-0.21%"),  # never on the website
        (("open", 0, "note"), "bought at 110"),
        (("version",), True),
        (("version",), 1),  # with amounts it did not have
        (("open", 0, "shares"), 0),
        (("open", 0, "shares"), "1"),
        (("open", 0, "shares"), 1.5),
        (("open", 0, "invested"), "USD 99.59"),  # pounds only
        (("open", 0, "invested"), None),
        (("open", 0, "price"), "GBP 99.00"),
        (("waiting", 0, "at_most"), "EUR 100.00"),
        (("waiting", 0, "at_most"), 100),
        (("started",), "2026-13-01"),
        (("started",), "20261201"),
        (("closed", 0, "how"), "sold at 110 GBP"),
        (("closed", 0, "symbol"), "WIN 110"),
        (("closed", 0, "symbol"), "GBP110"),
        (("closed", 0, "market"), "£"),
        (("closed", 0, "price"), "1.00%"),  # a key it does not know
        (("cancelled_at_fill", 0, "limits"), ["cash 900"]),
        (("open",), {}),
        (("note",), "the account holds £10,000"),
    ],
)
def test_anything_else_is_refused_and_not_repeated(path, value):
    s = good()
    _set(path, value)(s)
    with pytest.raises(SummaryRefused) as refused:
        parse(json.dumps(s).encode())
    assert "110" not in str(refused.value) and "£" not in str(refused.value)


def test_a_missing_key_a_repeated_key_and_bad_json_are_refused():
    s = good()
    del s["simulated"]
    for raw in (
        json.dumps(s).encode(),
        make_summary(a_view(), made_on=WED).replace(b'"runs": 1', b'"runs": 431, "runs": 1', 1),
        b"not json",
        b"[" * 100_000,
        "£".encode(),
        b" " * (1 << 20) + b"{}",
    ):
        with pytest.raises(SummaryRefused):
            parse(raw)


def test_a_summary_that_would_not_pass_is_never_written(tmp_path):
    bad = replace(a_view().closed[0], symbol="WIN 110")
    with pytest.raises(SummaryRefused):
        make_summary(a_view(closed=(bad,)), made_on=WED)
    out = tmp_path / "summary.json"
    with pytest.raises(SummaryRefused):
        write_summary(out, b"{}")
    assert list(tmp_path.iterdir()) == []


def test_the_command_writes_a_checked_private_file_and_changes_no_database(trial, tmp_path, capsys):
    trial_run(trial, factory=SimulatedAccount)
    before = hashlib.sha256(trial.read_bytes()).hexdigest()
    out = tmp_path / "summary.json"
    argv = ["summary", "--db", str(trial), "--data", str(SAMPLE), "--out", str(out)]
    argv += ["--config-dir", str(CONFIG)]
    assert main(argv, clock=lambda: NOW) == 0
    s = parse(out.read_bytes())
    assert s["runs"] == 1 and s["simulated"] is True
    assert out.stat().st_mode & 0o777 == 0o600
    assert hashlib.sha256(trial.read_bytes()).hexdigest() == before


def test_the_command_refuses_a_closed_trial_as_the_current_one(trial, tmp_path, capsys):
    close_trial(trial, reason="closed", starting_cash=D(1000), now=NOW)
    out = tmp_path / "summary.json"
    argv = ["summary", "--db", str(trial), "--data", str(SAMPLE), "--out", str(out)]
    assert main([*argv, "--config-dir", str(CONFIG)], clock=lambda: NOW) == 2
    assert "closed" in capsys.readouterr().err and not out.exists()


def test_the_command_refuses_prices_it_cannot_read(trial, tmp_path, capsys):
    trial_run(trial, factory=SimulatedAccount)
    out = tmp_path / "summary.json"
    empty = tmp_path / "none"
    empty.mkdir()
    argv = ["summary", "--db", str(trial), "--data", str(empty), "--out", str(out)]
    assert main([*argv, "--config-dir", str(CONFIG)], clock=lambda: NOW) == 2
    assert "refused" in capsys.readouterr().err and not out.exists()


def test_made_on_is_a_date_in_the_summary():
    assert parse(make_summary(a_view(), made_on=date(2026, 12, 13)))["made_on"].day == 13


def test_the_shares_and_the_pounds_paid_are_the_book_s():
    row = a_view().open[0]
    dear = replace(row, qty=7, paid=D("697.158"))
    order = replace(a_view().waiting[0], currency="USD", market="US", qty=2, limit=D("431.55"))
    s = parse(make_summary(a_view(open=(dear,), waiting=(order,)), made_on=WED))
    assert (s["open"][0]["shares"], s["open"][0]["invested"]) == (7, D("697.16"))
    assert (s["waiting"][0]["shares"], s["waiting"][0]["at_most"]) == (2, ("USD", D("863.10")))
    (win,) = s["closed"]
    assert (win["shares"], win["invested"]) == (1, D("99.59"))


def version_2(s: dict) -> dict:
    """As the trial wrote it before the marks."""
    for kind in ("open", "closed", "waiting", "cancelled_at_fill"):
        for row in s[kind]:
            del row["note"]
    return {**s, "version": 2}


def version_1(s: dict) -> dict:
    """As the trial wrote it before the amounts: the website may still find one."""
    s = version_2(s)
    for row in (*s["open"], *s["closed"]):
        del row["shares"], row["invested"]
    for row in s["waiting"]:
        del row["shares"], row["at_most"]
    return {**s, "version": 1}


def test_a_summary_from_before_the_amounts_is_still_read():
    s = parse(json.dumps(version_1(good())).encode())
    assert s["open"][0]["shares"] is None and s["open"][0]["invested"] is None
    assert s["waiting"][0]["at_most"] is None and s["cash"] == D("750.00")
    with pytest.raises(SummaryRefused):  # and a version 2 without them is refused
        parse(json.dumps({**version_1(good()), "version": 2}).encode())
