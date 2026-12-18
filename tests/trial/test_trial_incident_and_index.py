"""The mark on orders placed on prices later corrected, and the index mix beside the
trial's result (docs/trial.md, sections 2, 3 and 6). Offline: synthetic prices."""

from __future__ import annotations

import json
import shutil
from dataclasses import fields, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.data.benchmarks import BENCHMARKS_DIR
from finaethrex.data.files import BARS_HEADER
from finaethrex.trial import __main__ as cli
from finaethrex.trial import view as view_module
from finaethrex.trial.account import SimulatedAccount
from finaethrex.trial.corrections import (
    CORRECTED,
    FILE,
    Correction,
    CorrectionsError,
    load_corrections,
    mark_for,
)
from finaethrex.trial.db import open_trial_db_read_only
from finaethrex.trial.index_mix import index_mix
from finaethrex.trial.summary import make_summary, parse
from finaethrex.trial.view import trial_view
from tests.pipeline.helpers import SAMPLE
from tests.trial.test_trial_summary import CONFIG, a_view, good, version_2
from tests.trial.test_trial_t2 import CFG, NOW, real, trial, trial_run  # noqa: F401
from tests.trial.test_trial_t3 import MON, SETUP, TUE, WED, Data, bar, entry, upto

D = Decimal
TRIAL_2 = "2026-12-11T18:50:31.960991+00:00"


# the mark -------------------------------------------------------------------------------


def test_the_committed_record_marks_the_four_orders_of_run_5_and_no_other():
    record = load_corrections(CONFIG / FILE)
    marked = {12: "COST.US", 13: "V.US", 14: "ADP.US", 15: "ABNB.US"}
    for proposal, symbol in marked.items():
        assert mark_for(record, TRIAL_2, 5, proposal, symbol) == CORRECTED
    assert mark_for(record, TRIAL_2, 5, 11, "HSX") is None
    assert mark_for(record, TRIAL_2, 3, 15, "ABNB.US") is None  # another run
    assert mark_for(record, "2026-12-09T00:00:00+00:00", 5, 15, "ABNB.US") is None  # trial 1
    assert mark_for(record, TRIAL_2, 5, 15, "V.US") is None  # the record is about another share


def test_no_file_marks_nothing_and_a_bad_one_is_refused(tmp_path):
    assert load_corrections(tmp_path / FILE) == ()
    for text in (
        "x = 1",
        "[[correction]]\nrun = 5",
        "not toml",
        '[[correction]]\ntrial = "t"\nrun = "5"\nprices_of = 2026-12-15\nproposals = {}',
    ):
        (tmp_path / FILE).write_text(text)
        with pytest.raises(CorrectionsError):
            load_corrections(tmp_path / FILE)


def _bars():
    flat = bar(MON, "101", "101", "100", "100.5")
    buy = bar(TUE, "99", "101", "98", "100")
    return {
        "WIN": [flat, buy, bar(WED, "105", "111", "104", "110")],
        "HLD": [flat, buy, bar(WED, "100", "101", "99", "100")],
        "WAIT": [
            flat,
            bar(TUE, "101", "102", "100.5", "101"),
            bar(WED, "101", "102", "101", "101"),
        ],
    }


def _full_view(db, monkeypatch, **kw):
    """The real view of a trial database, its orders and prices the synthetic ones."""
    placed = [entry(1, "WIN"), entry(2, "HLD"), entry(3, "WAIT")]
    monkeypatch.setattr(view_module, "placed_orders", lambda *a: placed)
    monkeypatch.setattr(view_module, "latest_upto", lambda *a: upto(WED))
    store, marker = open_trial_db_read_only(db)
    try:
        return trial_view(store, marker, Data(_bars()), SETUP, CFG, db, **kw)
    finally:
        store.conn.close()


def _record(db):
    store, marker = open_trial_db_read_only(db)
    store.conn.close()
    return tuple(
        Correction(marker.created_at, n, MON, {n: s})
        for n, s in ((1, "WIN"), (2, "HLD"), (3, "WAIT"))
    )


def test_every_figure_is_the_same_with_and_without_the_mark(trial, monkeypatch):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    before = trial.read_bytes()
    plain = _full_view(trial, monkeypatch)
    marked = _full_view(trial, monkeypatch, corrections=_record(trial))
    for f in fields(plain):
        a, b = getattr(plain, f.name), getattr(marked, f.name)
        if f.name in ("open", "closed", "waiting"):
            assert len(b) == 1 and b[0].note == CORRECTED and a[0].note is None
            b = tuple(replace(r, note=None) for r in b)
        assert a == b, f.name
    assert trial.read_bytes() == before

    # and in the summary, whose only difference is the note
    one, two = (json.loads(make_summary(v, made_on=WED)) for v in (plain, marked))
    assert two["open"][0]["note"] == CORRECTED
    assert version_2(one) == version_2(two)


def test_a_cancelled_fill_keeps_its_mark_in_the_summary():
    view = a_view()
    row = replace(view.cancelled_at_fill[0], note=CORRECTED)
    s = parse(make_summary(replace(view, cancelled_at_fill=(row,)), made_on=WED))
    assert s["cancelled_at_fill"][0]["note"] == CORRECTED


def test_the_summary_command_marks_nothing_when_the_record_is_bad(trial, tmp_path, capsys):  # noqa: F811
    trial_run(trial, factory=SimulatedAccount)
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / FILE).write_text("not toml")
    out = tmp_path / "summary.json"
    argv = ["summary", "--db", str(trial), "--data", str(SAMPLE), "--out", str(out)]
    assert cli.main([*argv, "--config-dir", str(config)], clock=lambda: NOW) == 0
    assert "no order is marked" in capsys.readouterr().err and out.exists()


# the index mix --------------------------------------------------------------------------


def _set(root: Path, uk: dict[date, str], us: dict[date, str]) -> Path:
    """A data directory with the two trackers; every price is close = adj_close."""
    folder = root / BENCHMARKS_DIR
    (folder / "bars").mkdir(parents=True)
    entries = {
        "VUKG": {"name": "UK", "currency": "GBP", "market": "LSE", "role": "index"},
        "IVV.US": {"name": "US", "currency": "USD", "market": "US", "role": "index"},
    }
    (folder / "manifest.json").write_text(json.dumps({"benchmarks": entries}))
    for symbol, prices in (("VUKG", uk), ("IVV.US", us)):
        rows = [f"{d},{p},{p},{p},{p},{p},1000" for d, p in sorted(prices.items())]
        text = "\n".join([",".join(BARS_HEADER), *rows]) + "\n"
        (folder / "bars" / f"{symbol}.csv").write_text(text)
    return root


UK = {MON: "100", TUE: "102", WED: "101"}
US = {MON: "500", TUE: "490", WED: "505"}
RATES = {"GBPUSD": {MON: D("1.25"), TUE: D("1.28"), WED: D("1.30")}}


def _mix(root, rates=RATES, end=WED):
    return index_mix(Data(rates=rates), root, SETUP.calendars, MON, upto(end))


def test_the_mix_is_70_30_in_pounds_rebalanced_daily(tmp_path):
    mix = _mix(_set(tmp_path, UK, US))
    uk = [D(102) / 100, D(101) / 102]
    us = [(D(490) / D("1.28")) / (D(500) / D("1.25")), (D(505) / D("1.30")) / (D(490) / D("1.28"))]
    level = D(1)
    for a, b in zip(uk, us, strict=True):
        level *= D("0.7") * a + D("0.3") * b
    assert (mix.start, mix.end, mix.reason) == (MON, WED, None)
    assert abs(mix.change_pct - (level - 1) * 100) < D("1e-9")


def test_the_day_the_trial_starts_changes_nothing(tmp_path):
    assert _mix(_set(tmp_path, UK, US), end=MON).change_pct == 0


def test_prices_after_the_last_day_are_not_used(tmp_path):
    short = _mix(_set(tmp_path / "a", UK, US), end=TUE)
    cut = _mix(_set(tmp_path / "b", {MON: "100", TUE: "102"}, {MON: "500", TUE: "490"}), end=TUE)
    assert short == cut and short.change_pct is not None


def test_a_new_york_holiday_carries_its_last_close(tmp_path):
    """Thanksgiving, 26 Nov 2026: London trades, New York does not."""
    wed, thu = date(2026, 11, 25), date(2026, 11, 26)
    root = _set(tmp_path, {wed: "100", thu: "110"}, {wed: "500"})
    rates = {"GBPUSD": {wed: D("1.25"), thu: D("1.25")}}
    mix = index_mix(Data(rates=rates), root, SETUP.calendars, wed, {"LSE": thu, "US": wed})
    assert mix.change_pct == 7


@pytest.mark.parametrize(
    "uk, us, rates, says",
    [
        ({MON: "100", TUE: "102"}, US, RATES, "no VUKG price"),
        ({TUE: "102", WED: "101"}, US, RATES, "no VUKG price"),
        (UK, {MON: "500", TUE: "490"}, RATES, "no IVV.US price"),
        (UK, US, {"GBPUSD": {MON - timedelta(days=20): D("1.25")}}, "no GBPUSD rate"),
    ],
)
def test_a_missing_price_or_rate_is_not_available_never_a_guess(tmp_path, uk, us, rates, says):
    mix = _mix(_set(tmp_path, uk, us), rates)
    assert mix.change_pct is None and says in mix.reason


def test_no_index_prices_at_all_never_raises(tmp_path):
    assert _mix(tmp_path).change_pct is None  # no folder
    root = _set(tmp_path, UK, US)
    (root / BENCHMARKS_DIR / "manifest.json").write_text("{")
    mix = _mix(root)
    assert mix.change_pct is None and str(tmp_path) not in mix.reason


# the summary ----------------------------------------------------------------------------


def test_the_summary_never_holds_an_index_figure(tmp_path):
    with_index = replace(a_view(), index=_mix(_set(tmp_path, UK, US)))
    assert with_index.index.change_pct is not None
    raw = make_summary(with_index, made_on=WED)
    assert raw == make_summary(a_view(), made_on=WED) and b"index" not in raw


def test_a_version_2_summary_is_still_read():
    s = parse(json.dumps(version_2(good())).encode())
    assert s["open"][0]["note"] is None and s["open"][0]["shares"] == 1
    assert s["cancelled_at_fill"][0]["note"] is None
