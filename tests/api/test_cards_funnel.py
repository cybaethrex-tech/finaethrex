"""PR 4.5b: an entry in dollars shows its pounds figures on its card, and Home's latest
run shows the funnel per market (docs/design/screening-per-market.md, 10.2 and 10.3).

The card's pounds figures come only from the stored verdict: its rate and date, and the
gate's own arithmetic (risk.fx) with the limits the verdict was bound to. Without a rate,
or with other limits, no pounds figure is invented. The funnel comes only from the stored
screen result, candidates.market and proposals.market.
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.api import FixedClock, queries, workspace
from finaethrex.risk import ExchangeRate, Order, evaluate
from finaethrex.risk.fx import Conversion, risk_per_share
from finaethrex.store import RunStatus
from tests.api.helpers import LIMITS, NOW, add_entry, login, make_client
from tests.api.test_home import empty_store
from tests.api.test_mixed_currency import run_at

RATE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date())
STALE = ExchangeRate("GBPUSD", Decimal("1.25"), NOW.date() - timedelta(days=14))
ENTRY, STOP, QTY = Decimal("10.05"), Decimal("9.05"), 995


def page(store, pid):
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        return client.get(f"/proposals/{pid}").text


def dollar_entry(store, monkeypatch, rates=(RATE,)):
    pid = add_entry(
        store, "AMZN.US", NOW - timedelta(minutes=10), currency="USD", market="US", fx_rates=rates
    )
    run_at(store, monkeypatch, pid)
    return pid


# the proposal card ---------------------------------------------------------------------------


def test_a_dollar_entry_shows_the_gates_pounds_figure_first_then_the_plain_one(store, monkeypatch):
    pid = dollar_entry(store, monkeypatch)
    view = queries.proposal_view(store, pid, LIMITS)
    verdict = view.latest
    assert verdict.fx_rate == RATE  # the stored verdict's rate is the one shown

    conv = Conversion.at(verdict.fx_rate, LIMITS)
    gate_loss = risk_per_share(conv, ENTRY, STOP) * QTY
    gate_cost = conv.paid_max(ENTRY) * QTY
    f = view.pounds
    assert f.loss_gate == gate_loss and f.cost_gate == gate_cost
    assert f.loss_gate_pct == gate_loss / Decimal(100000) * 100
    assert f.loss_plain == (ENTRY - STOP) * QTY / Decimal("1.25") == Decimal("796")
    assert f.cost_plain == ENTRY * QTY / Decimal("1.25")
    assert (f.pair, f.rate, f.date) == ("GBPUSD", Decimal("1.25"), NOW.date())
    assert view.no_rate is None

    text = page(store, pid)
    used, plain = text.index("Used for risk"), text.index("At the run's rate")
    assert used < plain
    rate_text = f"GBPUSD 1.2500 on {NOW.day} {NOW:%b %Y}"
    assert text.count(rate_text) == 2  # both lines name the verdict's rate and date
    assert "2% rate margin and the 0.25% conversion cost" in text
    gate_shown = f"£{gate_loss.quantize(Decimal('0.01')):,}"
    assert gate_shown in text[used:plain]
    assert "£796.00" in text[plain:]
    # the dollar prices stay in dollars; the old no-rate note is gone
    assert "$10.05" in text and "$995.00" in text
    assert "not compared with pounds" not in text


def test_a_pound_entry_card_is_unchanged(store, monkeypatch):
    pid = add_entry(store, "ZETA", NOW - timedelta(minutes=10))
    run_at(store, monkeypatch, pid)
    view = queries.proposal_view(store, pid, LIMITS)
    assert view.pounds is None and view.no_rate is None
    assert view.loss_pct == Decimal("0.995")
    text = page(store, pid)
    assert "Used for risk" not in text and "At the run's rate" not in text
    assert "GBPUSD" not in text


@pytest.mark.parametrize(
    ("rates", "why"),
    [((), "no GBPUSD rate in the account"), ((STALE,), "the rate has expired")],
)
def test_a_dollar_entry_without_a_usable_rate_says_so_and_shows_no_pounds(
    store, monkeypatch, rates, why
):
    pid = dollar_entry(store, monkeypatch, rates)
    view = queries.proposal_view(store, pid, LIMITS)
    assert view.latest.fx_rate is None
    assert view.pounds is None
    assert why in view.no_rate
    text = page(store, pid)
    assert "Used for risk" not in text and "At the run's rate" not in text
    assert "No figure in pounds" in text and why in text
    assert "not compared with pounds" in text  # the old note stays for a verdict without a rate
    assert "£796.00" not in text


def test_with_other_limits_the_gates_figure_is_withheld_not_recomputed(store, monkeypatch):
    pid = dollar_entry(store, monkeypatch)
    other = replace(LIMITS, fx_rate_margin_pct=Decimal(3))
    view = queries.proposal_view(store, pid, other)
    f = view.pounds
    assert f.limits_changed
    assert f.loss_gate is None and f.cost_gate is None and f.loss_gate_pct is None
    assert f.loss_plain == Decimal("796")  # needs only the verdict's rate


def test_without_limits_no_pounds_figure_is_worked_out(store, monkeypatch):
    pid = dollar_entry(store, monkeypatch)
    assert queries.proposal_view(store, pid).pounds is None


# the run funnel per market on Home ------------------------------------------------------------


def screen_result(markets):
    scored = [{"symbol": f"S{i}", "selected": i < 3} for i in range(5)]
    result = {"universe_size": 9, "excluded_count": 4, "scored": scored}
    if markets:
        result["markets"] = {
            "LSE": {
                "as_of": "2026-12-04",
                "universe": 5,
                "eligible": 3,
                "selected": 2,
                "by_minimum": 0,
                "displaced": 1,
            },
            "US": {
                "as_of": "2026-12-03",
                "universe": 4,
                "eligible": 2,
                "selected": 1,
                "by_minimum": 1,
                "displaced": 0,
            },
        }
    return result


def entry(symbol, currency):
    return Order(
        symbol=symbol,
        side="buy",
        intent="entry",
        qty=10,
        instrument="equity",
        currency=currency,
        entry_price=Decimal("10.00"),
        stop=Decimal("9.00"),
        target=Decimal("13.00"),
    )


def mixed_run(*, markets=True):
    """A run with LSE AAA (buy, proposed, PASS) and BBB (avoid), and US CCC.US (buy,
    proposed, BLOCK: no rate) and DDD.US (cut by the budget)."""
    from finaethrex.risk import AccountState

    store = empty_store()
    at = NOW - timedelta(hours=1)
    run = store.start_run(at)
    store.add_screen_run(
        run.id,
        as_of=NOW.date(),
        config_hash="ab" * 32,
        result=screen_result(markets),
        created_at=at,
    )
    subjects = [
        ("AAA", "GBP", "LSE", "agreed", "buy"),
        ("BBB", "GBP", "LSE", "agreed", "avoid"),
        ("CCC.US", "USD", "US", "agreed", "buy"),
        ("DDD.US", "USD", "US", "budget_exhausted", None),
    ]
    flat = AccountState(Decimal(100000), (), Decimal(100000), Decimal(0))
    for symbol, currency, market, outcome, verdict in subjects:
        c = store.add_candidate(run.id, symbol, currency, {"combined": 0.5}, at, market=market)
        a = store.add_analysis(
            c.id,
            model="stub",
            prompt="{}",
            response="{}",
            verdict=verdict,
            confidence=Decimal("0.7") if verdict else None,
            thesis="t" if verdict else None,
            invalidation="i" if verdict else None,
            created_at=at,
            mode="new",
            kind="outcome",
            prompt_hash="ab" * 32 if verdict else None,
            outcome=outcome,
            failure_reason=None if verdict else "max_symbols_per_run",
            key_risks=["r"] if verdict else None,
            evidence_ids=["n1"] if verdict else None,
        )
        if verdict == "buy":
            order = entry(symbol, currency)
            p = store.add_proposal(
                a.id,
                order,
                at,
                reference_price=Decimal("10.00"),
                reference_date=NOW.date(),
                atr=Decimal("0.50"),
                proposer_config_hash="cd" * 32,
            )
            (v,) = evaluate([order], flat, LIMITS, now=at)
            store.add_risk_verdict(p.id, v)
    store.add_proposer_run(
        run.id,
        as_of=NOW.date(),
        config_hash="cd" * 32,
        config={},
        result={"skipped": [], "needs_attention": []},
        created_at=at,
    )
    store.finish_run(run.id, RunStatus.SUCCEEDED, at + timedelta(minutes=5))
    return store, store.get_run(run.id)


def test_the_funnel_counts_each_market_from_the_store():
    store, run = mixed_run()
    panel = workspace.run_panel(store, run)
    rows = {r.market: r for r in panel.funnel}
    assert list(rows) == ["LSE", "US"]
    lse, us = rows["LSE"], rows["US"]
    assert (lse.as_of.isoformat(), lse.universe, lse.eligible, lse.selected, lse.by_minimum) == (
        "2026-12-04",
        5,
        3,
        2,
        0,
    )
    assert (us.as_of.isoformat(), us.universe, us.eligible, us.selected, us.by_minimum) == (
        "2026-12-03",
        4,
        2,
        1,
        1,
    )
    # DDD.US was cut by the budget: not analysed
    assert (lse.analysed, lse.agreed_buy, lse.proposed, lse.passed) == (2, 1, 1, 1)
    assert (us.analysed, us.agreed_buy, us.proposed, us.passed) == (1, 1, 1, 0)

    steps = {s.name: s.summary for s in panel.steps}
    assert steps["Screen"].startswith("9 screened (LSE 5, US 4), 3 selected (LSE 2, US 1)")
    assert steps["Proposer"].startswith("2 proposed (LSE 1, US 1)")

    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        text = client.get("/").text
    table = text[text.index('class="data holdings-table market-funnel"') :]
    table = table[: table.index("</table>")]
    assert "1 by minimum" in table
    assert 'data-label="Eligible"' in table  # stacked rows on a phone
    assert table.index(">LSE<") < table.index(">US<")


def test_an_old_run_without_per_market_figures_keeps_the_single_funnel():
    store, run = mixed_run(markets=False)
    panel = workspace.run_panel(store, run)
    assert panel.funnel is None
    steps = {s.name: s.summary for s in panel.steps}
    assert steps["Screen"] == "9 screened, 3 selected, 4 excluded"
    assert steps["Proposer"] == "2 proposed, 0 skipped"
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        text = client.get("/").text
    assert "holdings-table market-funnel" not in text


def test_a_thin_market_shows_its_counts_and_no_selection():
    """US had too few eligible to be ranked (PR 4.4, thin market): its rows have no rank,
    and the funnel shows its universe and eligible with 0 selected, too few eligible."""
    store = empty_store()
    at = NOW - timedelta(hours=1)
    run = store.start_run(at)
    result = screen_result(True)
    result["min_eligible_per_market"] = 5
    result["markets"]["US"].update(selected=0, by_minimum=0, thin=True)
    result["markets"]["LSE"]["thin"] = False
    result["scored"] += [
        {"symbol": "T.US", "rank": None, "market_rank": None, "selected": False,
         "not_ranked_reason": "thin_market", "market": "US"},
    ]  # fmt: skip
    store.add_screen_run(
        run.id, as_of=NOW.date(), config_hash="ab" * 32, result=result, created_at=at
    )
    store.finish_run(run.id, RunStatus.SUCCEEDED, at + timedelta(minutes=5))
    panel = workspace.run_panel(store, store.get_run(run.id))
    us = {r.market: r for r in panel.funnel}["US"]
    assert (us.universe, us.eligible, us.selected, us.thin) == (4, 2, 0, True)
    assert us.min_eligible == 5
    with make_client(store, FixedClock(NOW)) as client:
        login(client)
        text = client.get("/").text
    table = text[text.index('class="data holdings-table market-funnel"') :]
    table = table[: table.index("</table>")]
    assert '0<span class="cell-sub">too few eligible: fewer than 5</span>' in table
