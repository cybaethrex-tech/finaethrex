"""The proposer end to end: pricing, sizing, ordering, skips, the gate and the store."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.proposer import ProposerInputError, SkipReason
from finaethrex.risk import Code, Decision
from finaethrex.screener import TradingCalendar
from finaethrex.store import Store, StoreError, connect, migrate, trace
from tests.proposer.helpers import (
    AS_OF,
    CONFIG,
    LIMITS,
    NOW,
    US_CALENDAR,
    Scenario,
    account,
    bar,
    flat,
    hand_bars,
    outline,
    placed_entry,
    position,
    trading_days,
)

D = Decimal


def skips(summary):
    return [(s.symbol, s.reason) for s in summary.skipped]


# one entry, worked by hand ------------------------------------------------------------


def test_one_agreed_buy_becomes_a_priced_sized_passing_entry(scenario):
    scenario.buy("AAA")
    summary = scenario.propose()
    (p,) = summary.proposals
    # flat 10.00 with a 0.25 spread: ATR 0.5; limit 10.05; stop 10.05 - 1.00 = 9.05;
    # target 10.05 + 2 x 1.00 = 12.05.
    assert (p.prices.reference_price, p.prices.reference_date) == (D("10.00"), AS_OF)
    assert p.prices.atr == D("0.5")
    assert (p.order.entry_price, p.order.stop, p.order.target) == (
        D("10.05"),
        D("9.05"),
        D("12.05"),
    )
    # equity 100000: risk 1% = 1000 / 1.00 = 1000 shares; position 10% = 10000 / 10.05
    # = 995 shares; cash (100000 - 20000) / 10.05 = 7960. The smallest wins: 995.
    assert p.order.qty == 995
    assert (p.order.side, p.order.intent, p.order.currency) == ("buy", "entry", "GBP")
    assert p.passed and summary.passed == (p,)
    assert summary.skipped == () and summary.needs_attention == ()


def test_store_contents_through_trace(scenario):
    outcome = scenario.buy("AAA")
    summary = scenario.propose()
    (p,) = summary.proposals
    t = trace(scenario.store.conn, p.proposal_id)
    assert t.analysis == outcome and t.analysis.outcome == "agreed"
    assert t.candidate.symbol == "AAA" and t.candidate.run_id == scenario.run.id
    assert t.proposal.order == p.order
    assert t.proposal.reference_price == D("10.00")
    assert t.proposal.reference_date == AS_OF
    assert t.proposal.atr == D("0.5")
    assert t.proposal.proposer_config_hash == CONFIG.config_hash()
    assert t.proposal.created_at == NOW
    (verdict,) = t.risk_verdicts
    assert verdict.decision is Decision.PASS and verdict.order_hash == t.proposal.order_hash
    assert t.approval is None and t.order is None  # the user has not approved anything

    record = scenario.store.get_proposer_run(scenario.run.id)
    assert record.as_of == AS_OF
    assert record.config == CONFIG.canonical() and record.config_hash == CONFIG.config_hash()
    assert record.result["proposals"] == [
        {
            "proposal_id": p.proposal_id,
            "symbol": "AAA",
            "market": "LSE",
            "intent": "entry",
            "qty": 995,
            "decision": "PASS",
            "codes": [],
        }
    ]


def test_the_hand_computed_case_end_to_end(scenario):
    scenario.buy("AAA", bars=hand_bars("atr14"))
    (p,) = scenario.propose().proposals
    assert (p.order.entry_price, p.order.stop, p.order.target) == (
        D("11.06"),
        D("10.18"),
        D("12.82"),
    )
    # risk 1000 / 0.88 = 1136; position 10000 / 11.06 = 904; cash 80000 / 11.06 = 7233
    assert p.order.qty == 904


# ordering and tie-breaks --------------------------------------------------------------


def test_entries_are_ranked_by_confidence_then_combined_score_then_symbol(scenario):
    scenario.buy("EEE", "0.8", combined=None)  # no score: after every scored one
    scenario.buy("BBB", "0.8", combined=0.7)
    scenario.buy("DDD", "0.8", combined=0.9)
    scenario.buy("CCC", "0.8", combined=0.9)  # ties DDD: symbol decides
    scenario.buy("AAA", "0.9", combined=0.1)  # highest confidence wins outright
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAA", "CCC", "DDD", "BBB", "EEE"]


def test_the_order_of_outcomes_in_the_store_does_not_matter(store):
    def run(order):
        s = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
        for symbol in order:
            s.buy(symbol, "0.7", combined=0.5)
        return [p.symbol for p in s.propose(now=NOW + timedelta(days=len(order))).proposals]

    assert run(["CCC", "AAA", "BBB"]) == ["AAA", "BBB", "CCC"]


# exits ------------------------------------------------------------------------------


def test_exits_go_first_for_the_full_held_quantity(scenario):
    scenario.account = account(positions=(position("ZZZ", 300), position("YYY", 120)))
    scenario.buy("AAA")
    scenario.review("ZZZ")
    scenario.review("YYY")
    summary = scenario.propose()
    assert [(p.symbol, p.order.intent) for p in summary.proposals] == [
        ("YYY", "exit"),
        ("ZZZ", "exit"),
        ("AAA", "entry"),
    ]
    yyy = summary.proposals[0]
    assert (yyy.order.side, yyy.order.qty, yyy.order.currency) == ("sell", 120, "GBP")
    assert yyy.order.entry_price is yyy.order.stop is yyy.order.target is None
    assert yyy.prices is None and yyy.passed
    stored = scenario.store.get_proposals(scenario.run.id)[0]
    assert stored.proposer_config_hash == CONFIG.config_hash() and stored.atr is None


def test_a_sell_for_a_position_no_longer_held_is_skipped(scenario):
    scenario.review("GONE")
    summary = scenario.propose()
    assert summary.proposals == ()
    assert skips(summary) == [("GONE", SkipReason.NOT_HELD)]


def test_agreed_holds_avoids_and_disagreements_produce_nothing(scenario):
    scenario.account = account(positions=(position("HLD"),))
    scenario.review("HLD", "agreed", "hold")
    scenario.new_outcome("AVD", "agreed", "avoid")
    scenario.new_outcome("DIS", "disagreed")
    scenario.new_outcome("FAI", "failed")
    summary = scenario.propose()
    assert summary.proposals == () and summary.skipped == ()
    assert summary.needs_attention == ()  # only held positions go to a human


def test_held_positions_without_an_agreed_verdict_need_attention(scenario):
    scenario.account = account(positions=(position("XXX"), position("YYY")))
    first = scenario.review("XXX", "disagreed", None)
    second = scenario.review("YYY", "failed", None)
    summary = scenario.propose()
    assert summary.proposals == ()
    assert summary.needs_attention == (first, second)
    logged = scenario.store.get_proposer_run(scenario.run.id).result["needs_attention"]
    assert [(n["symbol"], n["outcome"]) for n in logged] == [
        ("XXX", "disagreed"),
        ("YYY", "failed"),
    ]


# skip reasons -------------------------------------------------------------------------


def test_low_confidence_is_skipped_and_the_threshold_is_inclusive(scenario):
    scenario.buy("LOW", "0.59")
    scenario.buy("EDGE", "0.6")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["EDGE"]
    assert skips(summary) == [("LOW", SkipReason.LOW_CONFIDENCE)]


def test_min_confidence_comes_from_the_config(scenario):
    scenario.buy("AAA", "0.7")
    summary = scenario.propose(config=replace(CONFIG, min_confidence=D("0.75")))
    assert skips(summary) == [("AAA", SkipReason.LOW_CONFIDENCE)]


def test_an_already_held_symbol_is_skipped(scenario):
    scenario.account = account(positions=(position("AAA"),))
    scenario.buy("AAA")
    summary = scenario.propose()
    assert skips(summary) == [("AAA", SkipReason.ALREADY_HELD)]


def test_an_entry_already_proposed_today_in_another_run_is_skipped(store):
    first = Scenario(store, store.start_run(NOW - timedelta(hours=5)))
    first.buy("AAA")
    first.propose(now=NOW - timedelta(hours=2))
    store.finish_run(first.run.id, "succeeded", NOW - timedelta(hours=1))

    second = Scenario(store, store.start_run(NOW - timedelta(minutes=30)))
    second.buy("AAA")
    summary = second.propose()
    assert skips(summary) == [("AAA", SkipReason.ALREADY_PROPOSED_TODAY)]


def test_today_is_the_market_day_in_london(store):
    """A proposal at 23:30 UTC on 30 June is 00:30 on 1 July in London (BST)."""
    june_30_late = NOW.replace(month=6, day=30, hour=23, minute=30)
    first = Scenario(store, store.start_run(june_30_late - timedelta(hours=1)))
    first.as_of = date(2026, 6, 30)
    first.buy("AAA", bars=flat(end=date(2026, 6, 30)))
    first.propose(now=june_30_late)
    store.finish_run(first.run.id, "succeeded", june_30_late + timedelta(minutes=5))

    july_1 = june_30_late + timedelta(hours=8)  # still 1 July in London
    second = Scenario(store, store.start_run(july_1 - timedelta(minutes=10)))
    second.as_of = date(2026, 7, 1)
    second.buy("AAA", bars=flat(end=date(2026, 7, 1)))
    assert skips(second.propose(now=july_1)) == [("AAA", SkipReason.ALREADY_PROPOSED_TODAY)]


def test_an_entry_yesterday_does_not_block_today(store):
    first = Scenario(store, store.start_run(NOW - timedelta(days=1, hours=2)))
    first.as_of = date(2026, 11, 26)
    first.buy("AAA", bars=flat(end=date(2026, 11, 26)))
    first.propose(now=NOW - timedelta(days=1))
    store.finish_run(first.run.id, "succeeded", NOW - timedelta(days=1) + timedelta(minutes=5))

    second = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
    second.buy("AAA")
    assert [p.symbol for p in second.propose().proposals] == ["AAA"]


def test_an_entry_placed_today_counts_as_proposed(scenario):
    scenario.account = account(placed_today=(placed_entry("AAA"),))
    scenario.buy("AAA")
    assert skips(scenario.propose()) == [("AAA", SkipReason.ALREADY_PROPOSED_TODAY)]


def test_no_slots_when_positions_are_full(scenario):
    held = tuple(position(f"H{i}", 10, "10.00") for i in range(9))  # 9 of 10 slots
    scenario.account = account(positions=held)
    scenario.buy("AAA", "0.9")
    scenario.buy("BBB", "0.8")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAA"]
    assert skips(summary) == [("BBB", SkipReason.NO_SLOTS)]
    assert "9 of 10 position slots used" in summary.skipped[0].detail


def test_no_slots_when_the_weekly_cap_binds(scenario):
    week = tuple(placed_entry(f"W{i}") for i in range(4))  # 4 of 5 this week
    scenario.account = account(placed_this_week=week)
    scenario.buy("AAA", "0.9")
    scenario.buy("BBB", "0.8")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAA"]
    assert skips(summary) == [("BBB", SkipReason.NO_SLOTS)]
    assert "4 of 5 entries placed this week" in summary.skipped[0].detail


def test_an_exit_does_not_free_a_slot(scenario):
    held = tuple(position(f"H{i}", 10, "10.00") for i in range(10))  # all 10 slots
    scenario.account = account(positions=held)
    scenario.review("H0")
    scenario.buy("AAA")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["H0"]
    assert skips(summary) == [("AAA", SkipReason.NO_SLOTS)]


def test_size_zero_is_skipped_and_hands_its_slot_on(scenario):
    held = tuple(position(f"H{i}", 10, "10.00") for i in range(9))  # one slot left
    scenario.account = account(positions=held)
    # At 20000 a share, one share is over the 10% position cap: size_position gives 0.
    scenario.buy("PRICY", "0.9", bars=flat("20000.00", spread="100"))
    scenario.buy("AAA", "0.8")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAA"]
    assert skips(summary) == [("PRICY", SkipReason.SIZE_ZERO)]
    assert "size_position gave 0 shares" in summary.skipped[0].detail


def test_later_entries_are_sized_against_the_cash_left(scenario):
    # equity 100000 = cash 30000 + a 70000 position; the 20% buffer is 20000, so only
    # 10000 of cash is free: the first entry takes 995 x 10.05 = 9999.75 of it.
    scenario.account = account(cash="30000", positions=(position("BIG", 7000, "10.00"),))
    scenario.buy("AAA", "0.9")
    scenario.buy("BBB", "0.8")
    summary = scenario.propose()
    assert [(p.symbol, p.order.qty) for p in summary.proposals] == [("AAA", 995)]
    assert skips(summary) == [("BBB", SkipReason.SIZE_ZERO)]
    assert "cash left 20000.25" in summary.skipped[0].detail
    assert summary.proposals[0].passed


@pytest.mark.parametrize(
    ("bars", "reason"),
    [
        (flat(count=14), SkipReason.INSUFFICIENT_BARS),
        ((), SkipReason.NO_BARS),
        (flat(count=20, end=date(2026, 11, 24)), SkipReason.STALE_PRICE),  # 3 days old
        (flat(count=20)[:-3] + (bar(date(2026, 11, 21), "10.00"),), SkipReason.BAD_BARS),
        ((flat(count=20)[1], flat(count=20)[0], *flat(count=20)[2:]), SkipReason.BAD_BARS),
        (flat(count=20, spread="0"), SkipReason.ZERO_ATR),
        (flat("0.50", count=20, spread="0.45"), SkipReason.STOP_NOT_POSITIVE),
    ],
)
def test_bars_that_cannot_price_an_entry_are_skipped(scenario, bars, reason):
    scenario.buy("AAA", bars=bars)
    summary = scenario.propose()
    assert summary.proposals == ()
    assert skips(summary) == [("AAA", reason)]


def test_a_symbol_missing_from_the_bars_is_skipped(scenario):
    scenario.buy("AAA")
    del scenario.bars["AAA"]
    assert skips(scenario.propose()) == [("AAA", SkipReason.NO_BARS)]


def test_a_skip_does_not_use_a_slot(scenario):
    held = tuple(position(f"H{i}", 10, "10.00") for i in range(9))
    scenario.account = account(positions=held)
    scenario.buy("SHORT", "0.9", bars=flat(count=5))
    scenario.buy("AAA", "0.8")
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["AAA"]


# staleness counts trading days ---------------------------------------------------------


def test_a_close_two_trading_days_old_is_fine_three_is_stale(scenario):
    days = trading_days(AS_OF, 40)
    two_old = tuple(bar(d, "10.00") for d in days[:-2])  # last close Wed 25 Nov
    three_old = tuple(bar(d, "10.00") for d in days[:-3])  # last close Tue 24 Nov
    scenario.buy("TWO", bars=two_old)
    scenario.buy("THREE", bars=three_old)
    summary = scenario.propose()
    assert [p.symbol for p in summary.proposals] == ["TWO"]
    assert skips(summary) == [("THREE", SkipReason.STALE_PRICE)]
    assert "3 trading days before as_of" in summary.skipped[0].detail


def test_christmas_closures_are_not_stale(scenario):
    """Last close Thu 24 Dec, as_of Tue 29 Dec: five calendar days but one trading day
    (Fri 25 and Mon 28 Dec are holidays)."""
    christmas = date(2026, 12, 29)
    scenario.as_of = christmas
    scenario.buy("AAA", bars=flat(end=date(2026, 12, 24)))
    summary = scenario.propose(now=NOW.replace(month=12, day=29))
    (p,) = summary.proposals
    assert p.prices.reference_date == date(2026, 12, 24)


# the gate ------------------------------------------------------------------------------


def test_the_gate_blocks_a_later_entry_and_nothing_is_changed(scenario):
    for symbol, confidence in (("AAA", "0.9"), ("BBB", "0.85"), ("CCC", "0.8"), ("DDD", "0.75")):
        scenario.buy(symbol, confidence)
    summary = scenario.propose()
    # Each entry risks 995 x 1.00 = 995; the daily budget is 3% of 100000 = 3000, so the
    # fourth (3980 in total) is blocked. Sizing does not see the daily budget.
    assert [(p.symbol, p.verdict.decision) for p in summary.proposals] == [
        ("AAA", Decision.PASS),
        ("BBB", Decision.PASS),
        ("CCC", Decision.PASS),
        ("DDD", Decision.BLOCK),
    ]
    blocked = summary.proposals[3]
    assert blocked.verdict.codes == (Code.DAILY_LOSS,)
    assert blocked.order.qty == 995  # sized by rule; not shrunk to fit
    stored = scenario.store.get_proposals(scenario.run.id)
    assert [p.order for p in stored] == [p.order for p in summary.proposals]
    t = trace(scenario.store.conn, blocked.proposal_id)
    assert [v.decision for v in t.risk_verdicts] == [Decision.BLOCK]
    assert t.risk_verdicts[0].reasons[0].code is Code.DAILY_LOSS


def test_a_blocked_entry_is_not_retried_smaller(scenario):
    scenario.account = account(pnl_today="-2500")  # 500 of the 3000 budget left
    scenario.buy("AAA")
    summary = scenario.propose()
    (p,) = summary.proposals
    assert p.verdict.decision is Decision.BLOCK and p.order.qty == 995
    assert len(scenario.store.get_proposals(scenario.run.id)) == 1


def test_a_target_rounded_below_the_minimum_reward_is_blocked_not_adjusted(scenario):
    # reward_multiple exactly at the 1.5 minimum, with a risk of 0.83 per share: the
    # target 10.05 + 1.245 = 11.295 rounds down to 11.29, a ratio of 1.4940 < 1.5.
    tight = replace(CONFIG, reward_multiple=D("1.5"))
    scenario.buy("AAA", bars=flat(count=20, spread="0.2075"))
    (p,) = scenario.propose(config=tight).proposals
    assert (p.order.entry_price, p.order.stop, p.order.target) == (
        D("10.05"),
        D("9.22"),
        D("11.29"),
    )
    assert p.verdict.codes == (Code.REWARD_RISK,)


# no look-ahead and determinism ----------------------------------------------------------


def _wild_future(bars):
    return tuple(bars) + tuple(
        bar(d, "500.00", high="900.00", low="1.00")
        for d in (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2))
    )


def _busy(scenario):
    scenario.account = account(positions=(position("ZZZ", 300),))
    scenario.review("ZZZ")
    scenario.buy("AAA", "0.9")
    scenario.buy("BBB", "0.8", bars=hand_bars("atr14"))
    scenario.buy("CCC", "0.55")
    scenario.buy("DDD", "0.7", bars=flat(count=10))


def test_bars_after_as_of_change_nothing(store):
    plain_run = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
    _busy(plain_run)
    expected = outline(plain_run.propose())
    store.finish_run(plain_run.run.id, "succeeded", NOW + timedelta(minutes=1))

    future_run = Scenario(store, store.start_run(NOW - timedelta(hours=3)))
    _busy(future_run)
    future_run.bars = {s: _wild_future(b) for s, b in future_run.bars.items()}
    later = NOW + timedelta(days=1)  # another day, so nothing counts as proposed today
    assert outline(future_run.propose(now=later)) == expected


def test_same_inputs_same_proposals_in_the_same_order():
    def fresh():
        conn = connect(":memory:")
        migrate(conn, NOW)
        s = Store(conn)
        scenario = Scenario(s, s.start_run(NOW - timedelta(hours=3)))
        _busy(scenario)
        return scenario

    one, two = fresh(), fresh()
    two.bars = dict(reversed(list(two.bars.items())))  # mapping order does not matter
    a, b = one.propose(), two.propose()
    assert outline(a) == outline(b)
    assert [p.order for p in one.store.get_proposals(one.run.id)] == [
        p.order for p in two.store.get_proposals(two.run.id)
    ]
    assert (
        one.store.get_proposer_run(one.run.id).result
        == two.store.get_proposer_run(two.run.id).result
    )


# one transaction --------------------------------------------------------------------------


def test_a_failure_part_way_writes_nothing(scenario, monkeypatch):
    for symbol in ("AAA", "BBB"):
        scenario.buy(symbol)
    real = scenario.store.add_risk_verdict
    calls = []

    def fail_second(proposal_id, verdict):
        calls.append(proposal_id)
        if len(calls) == 2:
            raise StoreError("disk full")
        return real(proposal_id, verdict)

    monkeypatch.setattr(scenario.store, "add_risk_verdict", fail_second)
    with pytest.raises(StoreError, match="disk full"):
        scenario.propose()
    assert scenario.store.get_proposals(scenario.run.id) == ()
    assert scenario.store.conn.execute("SELECT count(*) FROM risk_verdicts").fetchone() == (0,)
    with pytest.raises(StoreError, match="no proposer run"):
        scenario.store.get_proposer_run(scenario.run.id)


def test_the_proposer_runs_once_per_run(scenario):
    scenario.buy("AAA")
    scenario.propose()
    scenario.buy("BBB")
    with pytest.raises(StoreError, match="UNIQUE"):
        scenario.propose(now=NOW + timedelta(days=1))
    assert [p.order.symbol for p in scenario.store.get_proposals(scenario.run.id)] == ["AAA"]


# inputs it refuses -----------------------------------------------------------------------


def test_a_finished_run_is_refused(scenario):
    scenario.buy("AAA")
    scenario.store.finish_run(scenario.run.id, "succeeded", NOW)
    with pytest.raises(ProposerInputError, match="has finished"):
        scenario.propose()


def test_as_of_after_today_is_refused(scenario):
    with pytest.raises(ProposerInputError, match="after today"):
        scenario.propose(as_of=date(2026, 11, 30))


def test_a_naive_clock_is_refused(scenario):
    with pytest.raises(ProposerInputError, match="timezone-aware"):
        scenario.propose(now=NOW.replace(tzinfo=None))


def test_a_stale_holiday_list_is_refused(scenario):
    scenario.buy("AAA")
    with pytest.raises(ProposerInputError, match="no holidays are listed for 2026"):
        scenario.propose(
            calendars={"LSE": TradingCalendar([date(2025, 12, 25)]), "US": US_CALENDAR}
        )


def test_a_config_below_the_minimum_reward_is_refused(scenario):
    with pytest.raises(Exception, match="below the risk limits' min_reward_risk"):
        scenario.propose(config=replace(CONFIG, reward_multiple=D("1.4")))


def test_limits_must_be_risk_limits(scenario):
    with pytest.raises(ProposerInputError, match="RiskLimits"):
        scenario.propose(limits={"min_reward_risk": 1})


def test_the_inputs_are_not_mutated(scenario):
    scenario.buy("AAA")
    before = (scenario.account, dict(scenario.bars), LIMITS)
    scenario.propose()
    assert (scenario.account, scenario.bars, LIMITS) == before


def test_sizing_equity_leaves_out_stale_positions():
    """Sizing uses the gate's figure: a stale position counts as zero."""
    from decimal import Decimal

    from finaethrex.risk import AccountState, Position, equity_for_risk
    from tests.proposer.helpers import LIMITS, NOW

    fresh = Position("AAA", 100, Decimal("10"), "GBP")
    stale = Position("BBB", 100, Decimal("50"), "GBP", stale=True)
    account = AccountState(Decimal("1000"), (fresh, stale), Decimal("7000"), Decimal(0))
    assert equity_for_risk(account, LIMITS, NOW) == Decimal("2000")


@pytest.mark.parametrize(
    "cash, stale",
    [("-500", False), ("0", True), ("-500", True)],
    ids=["negative cash", "zero equity", "negative cash and equity"],
)
def test_a_money_problem_skips_entries_but_still_proposes_exits(scenario, cash, stale):
    """Selling is how such an account is put right, so the run must not fail on it."""
    from dataclasses import replace

    held = replace(position("ZZZ", 300), stale=stale)
    scenario.account = account(cash=cash, positions=(held,))
    scenario.buy("AAA")
    scenario.review("ZZZ")
    summary = scenario.propose()
    (p,) = summary.proposals
    assert (p.symbol, p.order.intent, p.passed) == ("ZZZ", "exit", True)
    assert skips(summary) == [("AAA", SkipReason.ACCOUNT_NOT_FUNDED)]
