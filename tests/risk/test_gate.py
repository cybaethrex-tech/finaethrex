"""Risk gate tests. Accounts and limits come from tests/fixtures/risk/; no network."""

import logging
from dataclasses import fields, replace
from decimal import Decimal

import pytest

from finaethrex.risk import (
    AccountState,
    Code,
    Decision,
    Position,
    limits_hash,
    order_hash,
)
from finaethrex.risk import gate as gate_module
from tests.risk.helpers import NOW, entry, exit_order, run_gate

D = Decimal


def one(order, account, limits):
    [verdict] = run_gate([order], account, limits)
    return verdict


def assert_pass(verdict):
    assert verdict.decision is Decision.PASS, verdict.reasons
    assert verdict.reasons == ()


def assert_block(verdict, code):
    assert verdict.decision is Decision.BLOCK
    assert code in verdict.codes, verdict.reasons


def small(symbol, **kw):
    """Risk 100, cost 1000, reward:risk 2."""
    return entry(symbol, qty=10, entry_price="100", stop="90", target="120", **kw)


# --- baseline ---------------------------------------------------------------------


def test_default_entry_passes(flat, limits):
    verdict = one(entry(), flat, limits)
    assert_pass(verdict)
    assert verdict.derived_intent == "entry"


def test_empty_order_list_returns_no_verdicts(flat, limits):
    assert run_gate([], flat, limits) == []


# --- stop ---------------------------------------------------------------------------


def test_entry_with_stop_below_entry_passes(flat, limits):
    assert_pass(one(entry(stop="80"), flat, limits))


def test_entry_without_stop_blocks(flat, limits):
    assert_block(one(entry(stop=None), flat, limits), Code.NO_STOP)


def test_long_stop_above_entry_blocks(flat, limits):
    assert_block(one(entry(stop="110"), flat, limits), Code.STOP_WRONG_SIDE)


def test_entry_equal_to_stop_blocks(flat, limits):
    assert_block(one(entry(stop="100"), flat, limits), Code.STOP_WRONG_SIDE)


def test_short_stop_below_entry_blocks(flat, limits):
    limits = replace(limits, allow_short=True)
    order = entry(side="sell", stop="90", target="60")
    assert_block(one(order, flat, limits), Code.STOP_WRONG_SIDE)


# --- loss per trade -----------------------------------------------------------------


def test_loss_at_limit_passes(flat, limits):
    # 50 x (100 - 80) = 1000 = 1% of 100,000
    assert_pass(one(entry(qty=50), flat, limits))


def test_loss_over_limit_blocks(flat, limits):
    assert_block(one(entry(qty=51), flat, limits), Code.LOSS_PER_TRADE)


# --- reward:risk --------------------------------------------------------------------


def test_reward_risk_at_minimum_passes(flat, limits):
    assert_pass(one(entry(target="130"), flat, limits))  # 30 / 20 = 1.5


def test_reward_risk_below_minimum_blocks(flat, limits):
    assert_block(one(entry(target="129"), flat, limits), Code.REWARD_RISK)


def test_missing_target_blocks(flat, limits):
    assert_block(one(entry(target=None), flat, limits), Code.REWARD_RISK)


def test_target_on_wrong_side_blocks(flat, limits):
    assert_block(one(entry(target="90"), flat, limits), Code.REWARD_RISK)


# --- position size ------------------------------------------------------------------


def test_position_at_cap_passes(flat, limits):
    assert_pass(one(entry(qty=100, stop="95", target="110"), flat, limits))  # 10,000


def test_position_over_cap_blocks(flat, limits):
    order = entry(qty=101, stop="95", target="110")
    assert_block(one(order, flat, limits), Code.POSITION_SIZE)


def test_adding_to_held_position_counts_existing_shares(invested, limits):
    # AAPL is already 50,000 of a 100,000 account.
    order = entry("AAPL", qty=1, entry_price="200", stop="190", target="220")
    assert_block(one(order, invested, limits), Code.POSITION_SIZE)


# --- open positions -----------------------------------------------------------------


def test_new_position_within_count_passes(invested, limits):
    limits = replace(limits, max_open_positions=3)
    assert_pass(one(small("XYZ"), invested, limits))


def test_new_position_over_count_blocks(invested, limits):
    limits = replace(limits, max_open_positions=2)
    assert_block(one(small("XYZ"), invested, limits), Code.OPEN_POSITIONS)


def test_adding_to_held_symbol_does_not_use_a_slot(invested, limits):
    limits = replace(limits, max_open_positions=2, max_position_pct=D(25))
    order = entry("MSFT", qty=10, entry_price="400", stop="390", target="420")
    assert_pass(one(order, invested, limits))


# --- cash buffer and margin ---------------------------------------------------------


def test_cash_buffer_exactly_kept_passes(invested, limits):
    limits = replace(limits, max_position_pct=D(25))
    order = entry(qty=100, stop="95", target="110")  # cost 10,000; cash 30,000 -> 20,000
    assert_pass(one(order, invested, limits))


def test_cash_buffer_breached_blocks(invested, limits):
    limits = replace(limits, max_position_pct=D(25))
    order = entry(qty=101, stop="95", target="110")  # cash after 19,900
    assert_block(one(order, invested, limits), Code.CASH_BUFFER)


def test_entry_within_cash_is_not_margin(flat, limits):
    verdict = one(entry(), flat, limits)
    assert_pass(verdict)
    assert Code.MARGIN_DISABLED not in verdict.codes


def test_entry_costing_more_than_cash_blocks_as_margin(invested, limits):
    account = replace(invested, cash=D(5000))
    order = entry(qty=100, stop="95", target="110")  # cost 10,000
    assert_block(one(order, account, limits), Code.MARGIN_DISABLED)


def test_margin_blocked_as_unsupported_even_when_enabled(invested, limits):
    account = replace(invested, cash=D(5000))
    limits = replace(limits, allow_margin=True)
    verdict = one(entry(qty=100, stop="95", target="110"), account, limits)
    assert Code.MARGIN_DISABLED not in verdict.codes
    assert_block(verdict, Code.MARGIN_UNSUPPORTED)


def test_enabling_margin_and_short_does_not_block_a_cash_long(flat, limits):
    limits = replace(limits, allow_margin=True, allow_short=True)
    assert_pass(one(entry(), flat, limits))


# --- weekly trade cap ---------------------------------------------------------------


def test_fifth_entry_of_week_passes(flat, limits):
    account = replace(flat, placed_this_week=tuple(small(s) for s in "ABCD"))
    assert_pass(one(entry(), account, limits))


def test_sixth_entry_of_week_blocks(flat, limits):
    account = replace(flat, placed_this_week=tuple(small(s) for s in "ABCDE"))
    assert_block(one(entry(), account, limits), Code.WEEKLY_TRADES)


def test_exits_placed_this_week_do_not_count(flat, limits):
    placed = tuple(small(s) for s in "ABCD") + (exit_order("A", 10),)
    account = replace(flat, placed_this_week=placed)
    assert_pass(one(entry(), account, limits))


# --- daily loss ---------------------------------------------------------------------


def test_daily_loss_up_to_limit_passes(flat, limits):
    account = replace(flat, pnl_today=D(-2000))  # 2,000 lost + 1,000 at risk = 3%
    assert_pass(one(entry(), account, limits))


def test_daily_loss_over_limit_blocks(flat, limits):
    account = replace(flat, pnl_today=D(-2001))
    assert_block(one(entry(), account, limits), Code.DAILY_LOSS)


def test_daily_loss_counts_risk_of_entries_placed_today(flat, limits):
    placed = (entry("ABC"),)  # 1,000 at risk
    ok = replace(flat, pnl_today=D(-1000), placed_today=placed, placed_this_week=placed)
    over = replace(ok, pnl_today=D(-1001))
    assert_pass(one(entry(), ok, limits))
    assert_block(one(entry(), over, limits), Code.DAILY_LOSS)


# --- duplicates ---------------------------------------------------------------------


def test_entry_for_a_different_symbol_passes(flat, limits):
    placed = (entry("ABC"),)
    account = replace(flat, placed_today=placed, placed_this_week=placed)
    assert_pass(one(entry("XYZ"), account, limits))


def test_entry_already_placed_today_blocks(flat, limits):
    placed = (entry("XYZ"),)
    account = replace(flat, placed_today=placed, placed_this_week=placed)
    assert_block(one(entry("XYZ"), account, limits), Code.DUPLICATE)


def test_duplicate_within_batch_blocks_the_second(flat, limits):
    first, second = run_gate([entry(), entry()], flat, limits)
    assert_pass(first)
    assert_block(second, Code.DUPLICATE)


def test_blocked_order_does_not_make_a_later_one_a_duplicate(flat, limits):
    first, second = run_gate([entry(qty=51), entry(qty=50)], flat, limits)
    assert_block(first, Code.LOSS_PER_TRADE)
    assert_pass(second)


# --- short, options -----------------------------------------------------------------


def short_entry():
    return entry(side="sell", stop="120", target="60")  # risk 1000, reward:risk 2


def test_short_blocked_while_disabled(flat, limits):
    assert_block(one(short_entry(), flat, limits), Code.SHORT_DISABLED)


def test_short_blocked_as_unsupported_even_when_enabled(flat, limits):
    verdict = one(short_entry(), flat, replace(limits, allow_short=True))
    assert Code.SHORT_DISABLED not in verdict.codes
    assert_block(verdict, Code.SHORT_UNSUPPORTED)


def test_sell_beyond_holding_is_unsupported_short_when_enabled(invested, limits):
    order = entry("AAPL", qty=251, side="sell", entry_price="200", stop="202", target="190")
    assert_block(one(order, invested, replace(limits, allow_short=True)), Code.SHORT_UNSUPPORTED)


def test_equity_instrument_passes(flat, limits):
    assert_pass(one(entry(instrument="equity"), flat, limits))


def test_option_blocked_while_disabled(flat, limits):
    assert_block(one(entry(instrument="option"), flat, limits), Code.OPTIONS_DISABLED)


def test_option_blocked_even_when_enabled_because_unmodelled(flat, limits):
    verdict = one(entry(instrument="option"), flat, replace(limits, allow_options=True))
    assert_block(verdict, Code.OPTIONS_UNSUPPORTED)


def test_every_reason_is_listed(flat, limits):
    order = entry(side="sell", instrument="option", stop=None, qty=500)
    verdict = one(order, flat, limits)
    assert {
        Code.SHORT_DISABLED,
        Code.OPTIONS_DISABLED,
        Code.NO_STOP,
        Code.POSITION_SIZE,
    } <= set(verdict.codes)


# --- malformed (fail closed) --------------------------------------------------------

MALFORMED_CHANGES = {
    "float entry": {"entry_price": 100.0},
    "float stop": {"stop": 80.0},
    "float target": {"target": 140.0},
    "zero entry": {"entry_price": D(0)},
    "negative entry": {"entry_price": D(-100)},
    "zero stop": {"stop": D(0)},
    "negative stop": {"stop": D(-5)},
    "zero target": {"target": D(0)},
    "nan entry": {"entry_price": D("NaN")},
    "infinite entry": {"entry_price": D("Infinity")},
    "text entry": {"entry_price": "abc"},
    "missing entry price": {"entry_price": None},
    "zero qty": {"qty": 0},
    "negative qty": {"qty": -5},
    "bool qty": {"qty": True},
    "float qty": {"qty": 50.0},
    "decimal qty": {"qty": D(50)},
    "string qty": {"qty": "50"},
    "lowercase symbol": {"symbol": "xyz"},
    "empty symbol": {"symbol": ""},
    "no symbol": {"symbol": None},
    "numeric symbol": {"symbol": 123},
    "unknown side": {"side": "hold"},
    "uppercase side": {"side": "BUY"},
    "no side": {"side": None},
    "unknown instrument": {"instrument": "future"},
    "no instrument": {"instrument": None},
    "unknown intent": {"intent": "open"},
    "no intent": {"intent": None},
    "lowercase currency": {"currency": "gbp"},
    "two-letter currency": {"currency": "GB"},
    "numeric currency": {"currency": 826},
    "no currency": {"currency": None},
}


@pytest.mark.parametrize("change", MALFORMED_CHANGES.values(), ids=MALFORMED_CHANGES.keys())
def test_malformed_order_blocks(flat, limits, change):
    verdict = one(replace(entry(), **change), flat, limits)
    assert verdict.decision is Decision.BLOCK
    assert verdict.codes == (Code.MALFORMED,)


def as_mapping(order):
    return {f.name: getattr(order, f.name) for f in fields(order)}


def test_well_formed_mapping_with_string_prices_passes(flat, limits):
    mapping = as_mapping(entry()) | {"entry_price": "100", "stop": "80", "target": "140"}
    assert_pass(one(mapping, flat, limits))


def test_mapping_with_unknown_field_blocks(flat, limits):
    mapping = as_mapping(entry()) | {"leverage": 10}
    assert_block(one(mapping, flat, limits), Code.MALFORMED)


def test_mapping_missing_required_field_blocks(flat, limits):
    mapping = as_mapping(entry())
    del mapping["instrument"]
    assert_block(one(mapping, flat, limits), Code.MALFORMED)


@pytest.mark.parametrize("raw", [None, "buy XYZ", 42, ["XYZ"]])
def test_non_order_blocks(flat, limits, raw):
    assert_block(one(raw, flat, limits), Code.MALFORMED)


# --- derived intent -----------------------------------------------------------------


def assert_intent_mismatch(verdict):
    assert verdict.codes == (Code.MALFORMED,)
    assert "declared intent" in verdict.reasons[0].detail


def test_sell_up_to_held_declared_exit_passes(invested, limits):
    for qty in (1, 100, 250):
        verdict = one(exit_order("AAPL", qty), invested, limits)
        assert_pass(verdict)
        assert verdict.derived_intent == "exit"


def test_sell_up_to_held_declared_entry_is_malformed(invested, limits):
    order = entry("AAPL", qty=10, side="sell", entry_price="200", stop="220", target="160")
    assert_intent_mismatch(one(order, invested, limits))


def test_sell_beyond_held_declared_exit_is_malformed(invested, limits):
    assert_intent_mismatch(one(exit_order("AAPL", 251), invested, limits))


def test_sell_without_holding_declared_exit_is_malformed(invested, limits):
    assert_intent_mismatch(one(exit_order("ZZZ", 1), invested, limits))


def test_buy_declared_exit_is_malformed(invested, limits):
    order = replace(exit_order("AAPL", 10), side="buy")
    assert_intent_mismatch(one(order, invested, limits))


def test_option_sell_of_held_equity_is_not_an_exit(invested, limits):
    order = replace(exit_order("AAPL", 10), instrument="option")
    assert_intent_mismatch(one(order, invested, limits))


def test_sell_beyond_held_declared_entry_is_a_short(invested, limits):
    order = entry("AAPL", qty=251, side="sell", entry_price="200", stop="202", target="190")
    verdict = one(order, invested, limits)
    assert verdict.derived_intent == "entry"
    assert_block(verdict, Code.SHORT_DISABLED)


# --- exits are never blocked by limits ----------------------------------------------


def test_entry_on_exhausted_account_hits_every_limit(exhausted, limits):
    verdict = one(small("XYZ"), exhausted, limits)
    assert {
        Code.OPEN_POSITIONS,
        Code.MARGIN_DISABLED,
        Code.CASH_BUFFER,
        Code.WEEKLY_TRADES,
        Code.DAILY_LOSS,
    } <= set(verdict.codes)


def test_exits_pass_on_exhausted_account(exhausted, limits):
    verdicts = run_gate(
        [exit_order("AAA", 100), exit_order("BBB", 1), exit_order("CCC", 99)], exhausted, limits
    )
    for verdict in verdicts:
        assert_pass(verdict)


# --- batches ------------------------------------------------------------------------


def test_batch_daily_loss_caught_together(flat, limits):
    account = replace(flat, pnl_today=D(-1000))
    orders = [entry("AAA"), entry("BBB"), entry("CCC")]  # 1,000 at risk each
    for order in orders:
        assert_pass(one(order, account, limits))
    first, second, third = run_gate(orders, account, limits)
    assert_pass(first)
    assert_pass(second)
    assert_block(third, Code.DAILY_LOSS)


def test_batch_weekly_cap_caught_together(flat, limits):
    verdicts = run_gate([small(s) for s in "ABCDEF"], flat, limits)
    assert [v.decision for v in verdicts] == [Decision.PASS] * 5 + [Decision.BLOCK]
    assert_block(verdicts[5], Code.WEEKLY_TRADES)


def test_batch_cash_buffer_caught_together(invested, limits):
    orders = [entry(s, qty=40, stop="95", target="110") for s in ("AAA", "BBB", "CCC")]
    for order in orders:
        assert_pass(one(order, invested, limits))
    first, second, third = run_gate(orders, invested, limits)
    assert_pass(first)
    assert_pass(second)
    assert_block(third, Code.CASH_BUFFER)  # 30,000 - 12,000 < 20,000


def test_batch_open_position_count_caught_together(invested, limits):
    limits = replace(limits, max_open_positions=3)
    first, second = run_gate([small("AAA"), small("BBB")], invested, limits)
    assert_pass(first)
    assert_block(second, Code.OPEN_POSITIONS)


# --- exit proceeds are not credited within a batch ----------------------------------


@pytest.fixture
def cash_at_buffer():
    """Cash 20,000 (exactly the buffer); AAPL 400 @ 200. Equity 100,000."""
    return AccountState(
        cash=D(20000),
        positions=(Position("AAPL", 400, D(200), "GBP"),),
        start_of_day_equity=D(100000),
        pnl_today=D(0),
    )


def test_entry_cannot_use_proceeds_of_exit_in_same_batch(cash_at_buffer, limits):
    exit_verdict, entry_verdict = run_gate(
        [exit_order("AAPL", 400), entry("XYZ")], cash_at_buffer, limits
    )
    assert_pass(exit_verdict)
    assert_block(entry_verdict, Code.CASH_BUFFER)


def test_same_entry_passes_once_exit_proceeds_have_arrived(cash_at_buffer, limits):
    filled = replace(cash_at_buffer, cash=D(100000), positions=())
    assert_pass(one(entry("XYZ"), filled, limits))


def test_exit_without_cash_still_cannot_fund_entry_on_margin(cash_at_buffer, limits):
    account = replace(cash_at_buffer, cash=D(0), positions=(Position("AAPL", 500, D(200), "GBP"),))
    _, entry_verdict = run_gate([exit_order("AAPL", 500), entry("XYZ")], account, limits)
    assert_block(entry_verdict, Code.MARGIN_DISABLED)


def test_exit_reduces_position_for_later_orders(cash_at_buffer, limits):
    a, b = run_gate([exit_order("AAPL", 200), exit_order("AAPL", 200)], cash_at_buffer, limits)
    assert_pass(a)
    assert_pass(b)
    a, b = run_gate([exit_order("AAPL", 400), exit_order("AAPL", 1)], cash_at_buffer, limits)
    assert_pass(a)
    assert_block(b, Code.ALREADY_EXITING)  # nothing left to exit


def test_a_second_exit_of_shares_already_being_sold_says_so(cash_at_buffer, limits):
    """Not MALFORMED ("declared exit ... is an entry"): the order is fine, but an exit
    ahead of it in the batch (an approved, unsent one) already sells those shares."""
    a, b = run_gate([exit_order("AAPL", 400), exit_order("AAPL", 400)], cash_at_buffer, limits)
    assert_pass(a)
    assert b.codes == (Code.ALREADY_EXITING,)
    detail = b.reasons[0].detail
    assert "already sell 400 of the 400 AAPL held" in detail
    assert "0 left" in detail and "is an entry" not in detail


def test_an_exit_larger_than_ever_held_is_still_malformed(cash_at_buffer, limits):
    assert_block(one(exit_order("AAPL", 401), cash_at_buffer, limits), Code.MALFORMED)
    assert_block(one(exit_order("NOPE", 1), cash_at_buffer, limits), Code.MALFORMED)


def test_exit_does_not_free_a_position_slot_in_same_batch(cash_at_buffer, limits):
    limits = replace(limits, max_open_positions=1, min_cash_buffer_pct=D(5))
    _, entry_verdict = run_gate([exit_order("AAPL", 400), small("XYZ")], cash_at_buffer, limits)
    assert entry_verdict.codes == (Code.OPEN_POSITIONS,)


# --- verdict hash -------------------------------------------------------------------


def test_verdict_permits_the_exact_order(flat, limits):
    order = entry()
    verdict = one(order, flat, limits)
    assert verdict.order_hash == order_hash(order)
    assert verdict.limits_hash == limits_hash(limits)
    assert verdict.permits(order, limits, flat, NOW)
    assert verdict.permits(replace(order), limits, flat, NOW)  # equal copy is the same order


ORDER_CHANGES = {
    "qty": {"qty": 49},
    "symbol": {"symbol": "XYZA"},
    "side": {"side": "sell"},
    "intent": {"intent": "exit"},
    "instrument": {"instrument": "option"},
    "entry": {"entry_price": D("99")},
    "entry precision": {"entry_price": D("100.0")},
    "stop": {"stop": D("81")},
    "target": {"target": D("141")},
    "target removed": {"target": None},
    "currency": {"currency": "USD"},
}


@pytest.mark.parametrize("change", ORDER_CHANGES.values(), ids=ORDER_CHANGES.keys())
def test_any_change_to_order_invalidates_verdict(flat, limits, change):
    order = entry()
    verdict = one(order, flat, limits)
    assert verdict.permits(order, limits, flat, NOW)
    assert not verdict.permits(replace(order, **change), limits, flat, NOW)
    assert not verdict.matches(replace(order, **change), limits, flat)


def test_change_to_limits_invalidates_verdict(flat, limits):
    order = entry()
    verdict = one(order, flat, limits)
    assert not verdict.permits(order, replace(limits, min_reward_risk=D("1.4")), flat, NOW)


def test_blocked_verdict_never_permits(flat, limits):
    order = entry(stop=None)
    verdict = one(order, flat, limits)
    assert verdict.matches(order, limits, flat)
    assert not verdict.permits(order, limits, flat, NOW)


def test_order_and_equivalent_mapping_hash_the_same():
    order = entry()
    assert order_hash(order) == order_hash(as_mapping(order))


# --- fail closed: unexpected errors, bad account, bad limits ------------------------


def test_exception_while_checking_blocks_that_order_only(flat, limits, monkeypatch):
    real = gate_module._check_entry

    def boom(order, run, lim, conv):
        if order.symbol == "BOOM":
            raise ZeroDivisionError("simulated")
        return real(order, run, lim, conv)

    monkeypatch.setattr(gate_module, "_check_entry", boom)
    before, failed, after = run_gate([entry("AAA"), entry("BOOM"), entry("CCC")], flat, limits)
    assert_pass(before)
    assert failed.decision is Decision.BLOCK
    assert failed.codes == (Code.INTERNAL_ERROR,)
    assert "ZeroDivisionError: simulated" in failed.reasons[0].detail
    assert_pass(after)


def test_exception_while_applying_blocks_rest_of_batch(flat, limits, monkeypatch):
    real = gate_module._check_entry

    def half_apply(order, run, lim, conv):
        reasons, apply = real(order, run, lim, conv)
        if order.symbol != "BOOM":
            return reasons, apply

        def broken():
            run.cash -= 1
            raise RuntimeError("apply failed")

        return reasons, broken

    monkeypatch.setattr(gate_module, "_check_entry", half_apply)
    verdicts = run_gate([entry("AAA"), entry("BOOM"), entry("CCC")], flat, limits)
    assert_pass(verdicts[0])
    for verdict in verdicts[1:]:
        assert verdict.decision is Decision.BLOCK
        assert verdict.codes == (Code.INTERNAL_ERROR,)


def test_exception_building_account_blocks_everything(flat, limits, monkeypatch):
    def boom(account, lim, now):
        raise KeyError("simulated")

    monkeypatch.setattr(gate_module, "_init_running", boom)
    for verdict in run_gate([entry(), exit_order("AAPL", 1)], flat, limits):
        assert verdict.codes == (Code.INTERNAL_ERROR,)


def test_order_that_cannot_be_hashed_still_blocks(flat, limits):
    class Hostile:
        def __repr__(self):
            raise RuntimeError("no repr")

    verdict = one(Hostile(), flat, limits)
    assert verdict.decision is Decision.BLOCK
    assert verdict.order_hash.startswith("unhashable:")


INVALID_ACCOUNTS = {
    "float cash": {"cash": 100000.0},
    "nan pnl": {"pnl_today": D("NaN")},
    "duplicate position": {
        "positions": (Position("AAPL", 1, D(1), "GBP"), Position("AAPL", 2, D(1), "GBP")),
    },
    "zero qty position": {"positions": (Position("AAPL", 0, D(1), "GBP"),)},
    "zero price position": {"positions": (Position("AAPL", 1, D(0), "GBP"),)},
    "malformed placed order": {"placed_this_week": (replace(entry(), side="hold"),)},
    "placed entry without stop": {
        "placed_today": (entry(stop=None),),
        "placed_this_week": (entry(stop=None),),
    },
}


@pytest.mark.parametrize("change", INVALID_ACCOUNTS.values(), ids=INVALID_ACCOUNTS.keys())
def test_invalid_account_blocks_every_order(flat, limits, change):
    account = replace(flat, **change)
    for verdict in run_gate([entry(), small("AAA")], account, limits):
        assert verdict.codes == (Code.INVALID_ACCOUNT,)


def test_non_account_blocks(limits):
    assert one(entry(), {"cash": "100000"}, limits).codes == (Code.INVALID_ACCOUNT,)


def test_tampered_limits_block_every_order(flat, limits):
    object.__setattr__(limits, "max_position_pct", D(-1))
    assert one(entry(), flat, limits).codes == (Code.INVALID_LIMITS,)


def test_missing_limits_block_every_order(flat):
    assert one(entry(), flat, None).codes == (Code.INVALID_LIMITS,)


# --- the gate does not change its inputs; it logs every verdict ---------------------


def test_gate_does_not_modify_orders_account_or_limits(invested, limits):
    orders = [entry(qty=500), exit_order("AAPL", 10), small("XYZ")]
    before = ([order_hash(o) for o in orders], order_hash(invested), limits_hash(limits))
    run_gate(orders, invested, limits)
    after = ([order_hash(o) for o in orders], order_hash(invested), limits_hash(limits))
    assert before == after


def test_every_verdict_is_logged(flat, limits, caplog):
    caplog.set_level(logging.INFO, logger="finaethrex.risk.gate")
    verdicts = run_gate([entry(), entry(stop=None)], flat, limits)
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    for verdict, message in zip(verdicts, messages, strict=True):
        assert verdict.order_hash in message
        assert verdict.decision.value in message
    assert "NO_STOP" in messages[1]


def test_passes_with_mixed_valid_batch(invested, limits):
    limits = replace(limits, max_open_positions=4)
    verdicts = run_gate([exit_order("AAPL", 50), small("XYZ"), small("QQQ")], invested, limits)
    assert [v.decision for v in verdicts] == [Decision.PASS] * 3
    assert [v.derived_intent for v in verdicts] == ["exit", "entry", "entry"]


def test_order_type_is_frozen():
    with pytest.raises(AttributeError):
        entry().qty = 1  # type: ignore[misc]


# --- stale held positions ----------------------------------------------------------------


def test_a_stale_position_counts_as_zero_in_equity(invested, limits):
    """Cash 30,000 + AAPL 50,000 + MSFT 20,000. Risk 1,000 is 1% of 100,000: it passes.
    With AAPL's price stale, equity is 50,000 and the same 1,000 is 2%: it blocks."""
    order = entry("XYZ", qty=50, entry_price="100", stop="80", target="140")
    assert_pass(one(order, invested, limits))
    stale = tuple(replace(p, stale=True) if p.symbol == "AAPL" else p for p in invested.positions)
    assert_block(one(order, replace(invested, positions=stale), limits), Code.LOSS_PER_TRADE)


def test_a_stale_position_still_uses_a_slot_and_can_be_exited(invested, limits):
    stale = tuple(replace(p, stale=True) for p in invested.positions)
    account = replace(invested, positions=stale)
    assert_pass(one(exit_order("AAPL", qty=250), account, limits))
    full = replace(limits, max_open_positions=2)
    assert_block(one(small("XYZ"), account, full), Code.OPEN_POSITIONS)


# --- money problems block entries only ----------------------------------------------------
# Negative cash (fees, a fill above the expected price) or equity at or below zero (every
# holding stale) must never stop a sale: selling is how the account is put right.


def _all_stale(account):
    return tuple(replace(p, stale=True) for p in account.positions)


MONEY_PROBLEMS = {
    "negative cash": lambda a: replace(a, cash=D(-500)),
    "zero equity": lambda a: replace(a, cash=D(0), positions=_all_stale(a)),
    "negative cash and equity": lambda a: replace(a, cash=D(-500), positions=_all_stale(a)),
    "zero start equity": lambda a: replace(a, start_of_day_equity=D(0)),
}


@pytest.mark.parametrize("change", MONEY_PROBLEMS.values(), ids=MONEY_PROBLEMS.keys())
def test_a_money_problem_lets_an_exit_through(invested, limits, change):
    assert_pass(one(exit_order("AAPL", qty=250), change(invested), limits))


@pytest.mark.parametrize("change", MONEY_PROBLEMS.values(), ids=MONEY_PROBLEMS.keys())
def test_a_money_problem_blocks_every_entry(invested, limits, change):
    for verdict in run_gate([small("XYZ"), small("ABC")], change(invested), limits):
        assert verdict.codes == (Code.INVALID_ACCOUNT,)
        assert "entries are blocked" in verdict.reasons[0].detail


def test_exits_still_pass_after_an_entry_is_blocked_for_money(invested, limits):
    account = replace(invested, cash=D(-500))
    verdicts = run_gate([small("XYZ"), exit_order("MSFT", qty=50)], account, limits)
    assert [v.decision for v in verdicts] == [Decision.BLOCK, Decision.PASS]


@pytest.mark.parametrize(
    "change",
    [
        {"positions": (Position("AAPL", 250, D(200), "GBP"), Position("AAPL", 1, D(1), "GBP"))},
        {"positions": (Position("AAPL", 250, D(0), "GBP"),)},
        {"placed_this_week": (replace(entry(), side="hold"),)},
    ],
    ids=["duplicate position", "malformed position", "malformed placed order"],
)
def test_a_structurally_invalid_account_still_blocks_an_exit(invested, limits, change):
    verdict = one(exit_order("AAPL", qty=250), replace(invested, **change), limits)
    assert verdict.codes == (Code.INVALID_ACCOUNT,)


def test_an_unfilled_exit_ahead_does_not_shrink_an_entry_position_size_check(flat, limits):
    """60 XYZ held at 100 (6,000) of 100,000 equity: buying 50 more makes 11,000, over the
    10% limit. An approved exit of the 60 ahead of it has not filled, and may never: the
    shares are still held, so the entry is sized against them all the same."""
    account = replace(flat, cash=D(94000), positions=(Position("XYZ", 60, D(100), "GBP"),))
    assert_block(one(entry("XYZ"), account, limits), Code.POSITION_SIZE)
    sold, bought = run_gate([exit_order("XYZ", 60), entry("XYZ")], account, limits)
    assert_pass(sold)
    assert Code.POSITION_SIZE in bought.codes
