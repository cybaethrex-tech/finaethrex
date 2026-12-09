"""The screener-only baseline (docs/design/outcome-ledger.md, decision K, PR L3b).

Every candidate the screener selected is followed through the same simulation as a
proposal, on a hypothetical entry priced by the proposer's own rule with the config
recorded for its run, whatever the AI said. Offline: the store is the dashboard tests'
seeded run (run 1, as_of Fri 27 Nov 2026: proposals #2 ACME, limit 10.05 / stop 9.05 /
target 12.05 from 10.00 with ATR 0.50, and #3 BOLT); every data directory is written here.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from finaethrex.api.data_source import DashboardDataSource
from finaethrex.ledger.baseline import (
    PRICING_FIELDS,
    PricingFields,
    baseline_entries,
    paired,
    pricing_fields,
)
from finaethrex.ledger.build import symbol_outcomes
from finaethrex.proposer.proposer import price_entry
from finaethrex.screener.config import canonical_hash
from finaethrex.store import StoreError
from tests.api.helpers import CALENDAR, seeded_store
from tests.data.helpers import HEADER, write_dir
from tests.ledger.test_build import TODAY, setup, write_benchmarks


def ranged_rows(start: date, n: int, close: str = "10.00", half: str = "0.25") -> list[str]:
    """``n`` weekday bars from ``start`` at ``close``, each with a range of 2 x ``half``
    (so ATR = 2 x half)."""
    c, h = Decimal(close), Decimal(half)
    rows, day = [], start
    while len(rows) < n:
        if day.weekday() < 5:
            rows.append(f"{day},{c},{c + h},{c - h},{c},{c},100000")
        day += timedelta(days=1)
    return rows


# ACME: 20 sessions to Fri 27 Nov at 10.00 with ATR 0.50, then fills on Monday 30 Nov at
# the open (10.00) and goes through the target (12.05) on Tuesday 1 Dec.
ACME_ROWS = ranged_rows(date(2026, 11, 2), 20) + [
    "2026-11-30,10.00,10.10,9.90,10.05,10.05,100000",
    "2026-12-01,10.50,12.10,10.40,11.90,11.90,100000",
]
# BOLT: flat, so ATR is 0 and the proposer's rule skips it.
BOLT_ROWS = [r.replace("8.25", "8.00").replace("7.75", "8.00") for r in ranged_rows(
    date(2026, 11, 2), 21, close="8.00")]  # fmt: skip
# CALM: too few bars for ATR(14).
CALM_ROWS = ranged_rows(date(2026, 11, 20), 6)


def data_dir(tmp_path, acme_rows=ACME_ROWS):
    manifest = {
        "symbols": {
            s: {"name": f"{s} Example", "currency": "GBP", "market": "LSE"}
            for s in ("ACME", "BOLT", "CALM")
        }
    }
    bars = {
        "ACME": HEADER + "\n".join(acme_rows) + "\n",
        "BOLT": HEADER + "\n".join(BOLT_ROWS) + "\n",
        "CALM": HEADER + "\n".join(CALM_ROWS) + "\n",
    }
    root = write_dir(tmp_path / "data", manifest=manifest, bars=bars, fundamentals={})
    write_benchmarks(root / "benchmarks")
    return DashboardDataSource(root)


class Store:
    """The seeded store, with the last close each candidate saw recorded as the screener
    records it (``scores.raw.last_close``; the seed predates it), and parts replaceable."""

    def __init__(self, inner, last_close=None, **override):
        self._inner = inner
        self._last_close = {"ACME": "10.00", "BOLT": "8.00", "CALM": "10.00"}
        self._last_close.update(last_close or {})
        self._override = override

    def __getattr__(self, name):
        if name in self._override:
            return self._override[name]
        return getattr(self._inner, name)

    def get_candidates(self, run_id):
        if "get_candidates" in self._override:
            return self._override["get_candidates"](run_id)
        out = []
        for c in self._inner.get_candidates(run_id):
            scores = dict(c.scores)
            if c.symbol in self._last_close:
                scores["raw"] = {"last_close": self._last_close[c.symbol]}
            out.append(replace(c, scores=scores))
        return tuple(out)


@pytest.fixture
def seeded():
    s = seeded_store()
    yield s
    s.conn.close()


def entries(store, data, run_id=1):
    return {e.symbol: e for e in baseline_entries(setup(data), store, data, run_id, TODAY)}


# --- the recorded pricing fields -----------------------------------------------------------


def test_the_recorded_config_gives_the_six_pricing_fields(seeded):
    fields = pricing_fields(seeded.get_proposer_run(1))
    assert fields == PricingFields(
        atr_period=14,
        max_reference_age_trading_days=2,
        price_precision=2,
        max_entry_slippage_pct=Decimal("0.5"),
        atr_multiple=Decimal("2"),
        reward_multiple=Decimal("2"),
    )


def test_a_config_that_does_not_hash_to_its_hash_is_refused(seeded):
    recorded = replace(seeded.get_proposer_run(1), config_hash="0" * 64)
    assert "does not hash" in pricing_fields(recorded)


def test_a_config_without_a_pricing_field_cannot_be_decoded(seeded):
    recorded = seeded.get_proposer_run(1)
    config = {"fields": dict(recorded.config["fields"])}
    del config["fields"]["atr_period"]
    broken = replace(recorded, config=config, config_hash=canonical_hash(config))
    assert pricing_fields(broken) == "the recorded proposer config could not be decoded"


def test_an_old_config_without_newer_fields_still_prices(seeded):
    """Only the pricing fields are decoded: no entry_markets, no risk-limit check."""
    recorded = seeded.get_proposer_run(1)
    config = {"fields": dict(recorded.config["fields"])}
    del config["fields"]["entry_markets"]
    del config["fields"]["min_confidence"]
    old = replace(recorded, config=config, config_hash=canonical_hash(config))
    assert isinstance(pricing_fields(old), PricingFields)


def test_price_entry_reads_only_the_pricing_fields(tmp_path):
    """Pins the duck typing: if the proposer starts reading another field, this fails."""
    data = data_dir(tmp_path)
    known = data.bars(["ACME"], date(2026, 11, 27))["ACME"]
    read: set[str] = set()

    class Watch:
        def __getattr__(self, name: str) -> Any:
            read.add(name)
            return getattr(FIELDS, name)

    price_entry(known, Watch(), CALENDAR, date(2026, 11, 27), "LSE")
    assert read == set(PRICING_FIELDS)


FIELDS = PricingFields(14, 2, 2, Decimal("0.5"), Decimal("2"), Decimal("2"))


# --- one entry per screener candidate ------------------------------------------------------


def test_every_screener_candidate_gets_an_entry_whatever_the_ai_said(seeded, tmp_path):
    data = data_dir(tmp_path)
    got = entries(Store(seeded), data)
    screener = {c.symbol for c in seeded.get_candidates(1) if c.origin == "screener"}
    assert set(got) == screener


def test_a_candidate_is_priced_by_the_proposer_s_rule_at_its_data_date(seeded, tmp_path):
    acme = entries(Store(seeded), data_dir(tmp_path))["ACME"]
    assert acme.reason is None
    t = acme.terms
    assert (t.reference_date, t.reference_price) == (date(2026, 11, 27), Decimal("10.00"))
    assert (t.limit, t.stop, t.target) == (Decimal("10.05"), Decimal("9.05"), Decimal("12.05"))
    assert t.earliest_fill == date(2026, 11, 30)  # the run finished on Friday evening
    assert acme.result.entry_date == date(2026, 11, 30)
    assert acme.result.exit_date == date(2026, 12, 1)  # through the target


def test_the_proposer_s_skip_reason_is_the_entry_s_reason(seeded, tmp_path):
    got = entries(Store(seeded), data_dir(tmp_path))
    assert got["BOLT"].result is None and "ATR is 0" in got["BOLT"].reason
    assert got["CALM"].result is None and "bars" in got["CALM"].reason


def test_a_candidate_with_no_bars_says_so(seeded, tmp_path):
    drft = entries(Store(seeded), data_dir(tmp_path))["DRFT"]
    assert drft.result is None and drft.reason


def test_revised_prices_drop_the_candidate(seeded, tmp_path):
    store = Store(seeded, last_close={"ACME": "20.00"})  # the screener saw 20, data says 10
    acme = entries(store, data_dir(tmp_path))["ACME"]
    assert acme.result is None
    assert acme.reason.startswith("prices were revised since its run")


def test_a_candidate_without_its_recorded_last_close_says_so(seeded, tmp_path):
    store = Store(seeded)
    store._last_close.pop("ACME")
    acme = entries(store, data_dir(tmp_path))["ACME"]
    assert acme.result is None and "last close" in acme.reason


def test_an_unfinished_run_simulates_nothing(seeded, tmp_path):
    run = replace(seeded.get_run(1), finished_at=None)
    got = entries(Store(seeded, get_run=lambda run_id: run), data_dir(tmp_path))
    assert all(e.reason == "the run has not finished" for e in got.values())


def test_a_run_without_a_proposer_record_simulates_nothing(seeded, tmp_path):
    def missing(run_id):
        raise StoreError(f"no proposer run for run {run_id}")

    got = entries(Store(seeded, get_proposer_run=missing), data_dir(tmp_path))
    assert all(e.reason == "no proposer record for the run" for e in got.values())


def test_a_mismatched_hash_simulates_nothing(seeded, tmp_path):
    bad = replace(seeded.get_proposer_run(1), config_hash="0" * 64)
    got = entries(Store(seeded, get_proposer_run=lambda run_id: bad), data_dir(tmp_path))
    assert all("does not hash" in e.reason for e in got.values())


# --- look-ahead -----------------------------------------------------------------------------


def test_bars_after_the_data_date_do_not_change_the_levels(seeded, tmp_path):
    base = entries(Store(seeded), data_dir(tmp_path / "a"))["ACME"].terms
    wild = ACME_ROWS + ["2026-12-02,30.00,40.00,1.00,30.00,30.00,100000"]
    changed = ACME_ROWS[:20] + ["2026-11-30,50.00,60.00,40.00,55.00,55.00,100000"]
    for rows, name in ((wild, "b"), (changed, "c")):
        terms = entries(Store(seeded), data_dir(tmp_path / name, rows))["ACME"].terms
        assert (terms.limit, terms.stop, terms.target) == (base.limit, base.stop, base.target)
        assert terms.reference_date == base.reference_date


# --- pairs go together ---------------------------------------------------------------------


def outcomes(store, data):
    return symbol_outcomes(setup(data), store, data, store.get_proposals(1), TODAY)


def test_a_proposal_and_its_simulated_twin_are_both_kept(seeded, tmp_path):
    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    result = paired(base, outcomes(store, data))
    acme = next(e for e in result.baseline if e.symbol == "ACME")
    assert acme.result is not None and acme.proposal_id == 2
    assert result.proposals[2].result is not None


def test_a_twin_that_was_not_simulated_takes_its_proposal_with_it(seeded, tmp_path):
    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    result = paired(base, outcomes(store, data))
    bolt = next(e for e in result.baseline if e.symbol == "BOLT")
    assert bolt.result is None
    assert result.proposals[3].result is None
    assert result.proposals[3].reason.startswith("its baseline twin was not simulated")
    assert "ATR is 0" in result.proposals[3].reason


def test_a_proposal_that_was_not_simulated_takes_its_twin_with_it(seeded, tmp_path):
    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    found = outcomes(store, data)
    found[2] = replace(found[2], reason="no stored entry price, stop or target", result=None)
    result = paired(base, found)
    acme = next(e for e in result.baseline if e.symbol == "ACME")
    assert acme.result is None
    why = "its proposal (#2) was not simulated: no stored entry price, stop or target"
    assert acme.reason == why


def test_a_different_reference_date_drops_both(seeded, tmp_path):
    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    found = outcomes(store, data)
    moved = replace(found[2].terms, reference_date=date(2026, 11, 26))
    found[2] = replace(found[2], terms=moved)
    result = paired(base, found)
    acme = next(e for e in result.baseline if e.symbol == "ACME")
    assert acme.result is None and result.proposals[2].result is None
    assert "reference date" in acme.reason and "reference date" in result.proposals[2].reason


# --- review fixes ---------------------------------------------------------------------------


def test_the_data_date_is_the_one_the_proposer_recorded_using(seeded):
    from finaethrex.ledger.baseline import _data_date

    recorded = seeded.get_proposer_run(1)
    us = replace(recorded, result={**recorded.result, "market_dates": {"US": "2026-11-25"}})
    assert _data_date("US", us, None) == date(2026, 11, 25)
    # Nothing recorded for the market: the proposer used the run's as_of, for any market.
    bare = replace(recorded, result={})
    assert _data_date("US", bare, None) == recorded.as_of
    assert _data_date("LSE", bare, None) == recorded.as_of


def test_a_data_error_becomes_the_entry_s_reason_not_a_lost_baseline(seeded, tmp_path):
    data = data_dir(tmp_path)

    class Broken:
        def __getattr__(self, name):
            return getattr(data, name)

        def universe(self, as_of):
            raise ValueError("the manifest could not be read")

    got = entries(Store(seeded), Broken())
    assert got["ACME"].result is None
    assert "the manifest could not be read" in got["ACME"].reason


def test_any_error_in_one_entry_becomes_its_reason(seeded, tmp_path, monkeypatch):
    import finaethrex.ledger.baseline as baseline

    real = baseline.simulate

    def flaky(terms, bars, *rest):
        if terms.reference_price == Decimal("10.00") and bars[0].close == Decimal("10.00"):
            raise RuntimeError("boom")
        return real(terms, bars, *rest)

    monkeypatch.setattr(baseline, "simulate", flaky)
    got = entries(Store(seeded), data_dir(tmp_path))
    assert got["ACME"].reason == "could not be simulated (RuntimeError: boom)"
    assert "ATR is 0" in got["BOLT"].reason  # the others are still there


def test_an_engine_stop_counts_as_not_simulated_for_the_pair(seeded, tmp_path):
    """simulate reports its own stops (revised prices, a missing bar) inside the result;
    the pair still goes together, in both directions."""
    from finaethrex.ledger import Ended, TradeResult

    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    found = outcomes(store, data)
    stopped = TradeResult(Ended.NOT_SIMULATED, reason="prices were revised (likely split)")
    found[2] = replace(found[2], result=stopped)
    result = paired(base, found)
    acme = next(e for e in result.baseline if e.symbol == "ACME")
    assert acme.result is None
    assert acme.reason == (
        "its proposal (#2) was not simulated: prices were revised (likely split)"
    )

    found = outcomes(store, data)
    base = tuple(
        replace(e, result=TradeResult(Ended.NOT_SIMULATED, reason="no bar on 2026-11-30"))
        if e.symbol == "ACME"
        else e
        for e in baseline_entries(setup(data), store, data, 1, TODAY)
    )
    result = paired(base, found)
    assert result.proposals[2].result is None
    assert result.proposals[2].reason == (
        "its baseline twin was not simulated: no bar on 2026-11-30"
    )


# --- review round 4 -------------------------------------------------------------------------


def test_the_last_close_as_the_screener_stores_it_is_read(seeded, tmp_path):
    """Real candidate rows store Decimals as {"$decimal": "..."} (screener/persist)."""
    store = Store(seeded)
    store._last_close = {s: {"$decimal": v} for s, v in store._last_close.items()}
    acme = entries(store, data_dir(tmp_path))["ACME"]
    assert acme.reason is None and acme.result is not None


def test_an_error_working_out_one_market_is_that_entry_s_reason(seeded, tmp_path):
    import sqlite3

    inner = Store(seeded)  # the last closes, without the override

    def no_market(run_id):
        return tuple(
            replace(c, market=None) if c.symbol == "CALM" else c
            for c in inner.get_candidates(run_id)
        )

    def broken():
        raise sqlite3.OperationalError("database is locked")

    store = Store(seeded, get_candidates=no_market, market_corrections=broken)
    got = entries(store, data_dir(tmp_path))
    assert got["CALM"].reason == "could not be simulated (OperationalError: database is locked)"
    assert got["ACME"].result is not None


def test_a_different_first_fill_day_drops_both(seeded, tmp_path):
    data = data_dir(tmp_path)
    store = Store(seeded)
    base = baseline_entries(setup(data), store, data, 1, TODAY)
    found = outcomes(store, data)
    moved = replace(found[2].terms, earliest_fill=date(2026, 12, 1))
    found[2] = replace(found[2], terms=moved)
    result = paired(base, found)
    acme = next(e for e in result.baseline if e.symbol == "ACME")
    assert acme.result is None and result.proposals[2].result is None
    assert "first day it could fill" in acme.reason
