"""US shares turned on (PR 4.6), end to end with the stub analyst, offline.

The committed sample data has one US share, QXDL.US, so the US is a thin market there
(1 eligible, fewer than the 20 needed to rank a market): QXDL.US is now screened and
eligible, but gets no place. To see US shares become candidates and proposals, these
tests copy the sample data into a temporary folder and add 19 more invented US shares,
drawn by the sample data generator's own functions. The committed sample data is not
changed.
"""

from __future__ import annotations

import json
import random
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.risk import Decision
from finaethrex.store import RunStatus
from tests.pipeline.helpers import AS_OF, new_store, run
from tests.pipeline.helpers import SAMPLE as SAMPLE_DIR
from tests.pipeline.test_sample_data import generator

EXTRA_US = 19  # with QXDL.US, 20: exactly the production min_eligible_per_market


def with_us_shares(out: Path) -> Path:
    """The sample data plus EXTRA_US invented US shares, priced in dollars on US days."""
    g = generator()
    shutil.copytree(SAMPLE_DIR, out)
    rng = random.Random(46)
    days = g.trading_days(g.holidays())
    manifest = json.loads((out / "manifest.json").read_text())
    fundamentals = json.loads((out / "fundamentals.json").read_text())
    stub = json.loads((out / "stub_verdicts.json").read_text())
    for i in range(EXTRA_US):
        symbol, name = f"QU{chr(65 + i)}.US", f"Sample US Company {chr(65 + i)}"
        spec = (symbol, name, rng.uniform(12, 180), rng.uniform(-0.05, 0.25), 0.25)
        rows = g.us_dated(g.bars_for(rng, spec, days))
        manifest["symbols"][symbol] = {"name": name, "currency": "USD", "market": "US"}
        (out / "bars" / f"{symbol}.csv").write_text(g.render_csv(rows))
        fundamentals[symbol] = g.fundamentals_for(rng, symbol, Decimal(rows[-1][4]))
        evidence = g.evidence_for(rng, symbol, name)
        (out / "evidence" / f"{symbol}.json").write_text(g.dump(evidence))
        stub[symbol] = g.stub_verdict(rng, spec, evidence)
    (out / "manifest.json").write_text(g.dump(manifest))
    (out / "fundamentals.json").write_text(g.dump(fundamentals))
    (out / "stub_verdicts.json").write_text(g.dump(stub))
    return out


@pytest.fixture
def store():
    store = new_store()
    yield store
    store.conn.close()


def test_on_the_sample_data_the_us_share_is_screened_and_its_thin_market_noted(store):
    weekly = run(store)
    result = store.get_screen_run(weekly.run.id).result
    assert "QXDL.US" not in {e["symbol"] for e in result["excluded"]}
    (row,) = [r for r in result["scored"] if r["symbol"] == "QXDL.US"]
    assert row["market"] == "US" and row["not_ranked_reason"] == "thin_market"
    assert result["markets"]["US"]["eligible"] == 1 and result["markets"]["US"]["thin"]
    assert weekly.notes == (
        "US: 1 of 1 shares eligible, fewer than the 20 needed to rank the market, so "
        "no new US candidates this run; held US positions are still reviewed",
    )


def test_with_twenty_us_shares_they_are_ranked_selected_analysed_and_proposed(store, tmp_path):
    data = with_us_shares(tmp_path / "data")
    weekly = run(store, data=data)
    r = weekly.run
    assert store.get_run(r.id).status is RunStatus.SUCCEEDED
    assert weekly.notes == ()  # neither market is thin

    # screen: every US share in dollars is screened on the US thresholds and ranked
    # within the US; the London lines are unchanged
    result = store.get_screen_run(r.id).result
    us_rows = [s for s in result["scored"] if s["market"] == "US"]
    us_out = {e["symbol"]: e["code"] for e in result["excluded"] if e["market"] == "US"}
    assert len(us_rows) + len(us_out) == 20
    assert set(us_out.values()) <= {"price", "illiquid"}  # never "currency"
    assert result["markets"]["US"]["eligible"] == len(us_rows)
    assert len(us_rows) >= 20  # every invented US share clears the US thresholds
    assert not result["markets"]["US"]["thin"]
    assert sorted(s["market_rank"] for s in us_rows) == list(range(1, len(us_rows) + 1))
    assert result["markets"]["LSE"]["eligible"] == 26
    lse_out = {e["symbol"]: e["code"] for e in result["excluded"] if e["market"] == "LSE"}
    assert lse_out == {"NEWQ": "insufficient_history", "VELK": "stale", "ZOMB": "illiquid"}

    # candidates: at least the minimum from the US, each with its market and currency
    candidates = store.get_candidates(r.id)
    us_candidates = [c for c in candidates if c.market == "US"]
    assert len(us_candidates) >= 10
    assert {(c.currency, c.symbol.endswith(".US")) for c in us_candidates} == {("USD", True)}
    assert len(candidates) == 40

    # analysed: each US candidate got a stub verdict
    analysed = {a.symbol for a in store.get_analyses(r.id) if a.kind == "outcome" and a.verdict}
    assert {c.symbol for c in us_candidates} <= analysed

    # proposals: a US entry the stub agreed with, in dollars, passed by the real gate at
    # the sample data's GBPUSD rate (read from fx/GBPUSD.csv, no network)
    us_proposals = [p for p in store.get_proposals(r.id) if p.market == "US"]
    assert us_proposals
    for p in us_proposals:
        assert p.order.currency == "USD" and p.order.intent == "entry"
        for price in (p.order.entry_price, p.order.stop, p.order.target):  # in cents
            assert price == price.quantize(Decimal("0.01"))
        verdict = store.trace(p.id).risk_verdicts[-1]
        assert verdict.decision is Decision.PASS
        assert verdict.fx_rate is not None and verdict.fx_rate.pair == "GBPUSD"
        assert verdict.fx_rate.date == AS_OF
