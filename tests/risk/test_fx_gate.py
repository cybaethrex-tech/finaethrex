"""The gate with exchange rates in the account (GBPUSD, margin 2%, cost 0.25%).

Entries in dollars are valued in pounds on the safe side: the loss at the stop with the
pound up by the margin, the cost and position value with it down. A rate is judged by
its age at the time of the check, not the time it was taken. Exits never need a rate."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from finaethrex.risk import (
    Code,
    Decision,
    ExchangeRate,
    Position,
    account_hash,
    equity_for_risk,
    foreign_exposure,
    size_position,
)
from finaethrex.risk.fx import conversions
from tests.risk.helpers import NOW, entry, exit_order, run_gate

D = Decimal
FRESH = ExchangeRate("GBPUSD", D("1.25"), NOW.date())  # Friday 27 Nov 2026
OLD = ExchangeRate("GBPUSD", D("1.25"), date(2026, 11, 20))  # 5 weekdays before NOW


def usd(**kwargs):
    defaults = dict(symbol="AMZN", entry_price="100", stop="80", target="140", currency="USD")
    return entry(**{**defaults, **kwargs})


def rated(account, *rates):
    return replace(account, fx_rates=tuple(rates))


def only_code(verdict, code):
    assert verdict.decision is Decision.BLOCK
    assert verdict.codes == (code,), verdict.reasons


# a rate is needed for an entry, and must be fresh at the check -------------------------


def test_a_usd_entry_with_a_fresh_rate_passes_and_records_the_rate(flat, limits):
    [v] = run_gate([usd(qty=56)], rated(flat, FRESH), limits)
    assert v.passed, v.reasons
    assert v.fx_rate == FRESH


def test_a_gbp_entry_records_no_rate(flat, limits):
    [v] = run_gate([entry()], rated(flat, FRESH), limits)
    assert v.passed and v.fx_rate is None


def test_a_rate_expired_at_the_check_blocks_the_entry(flat, limits):
    """Taken 20 Nov, checked 27 Nov: 5 weekdays old, the limit is 3."""
    [v] = run_gate([usd(qty=56)], rated(flat, OLD), limits)
    only_code(v, Code.FX_RATE_MISSING)
    detail = v.reasons[0].detail
    assert "GBPUSD rate of 2026-11-20 is 5 weekdays old" in detail
    assert "the rate has expired" in detail and "a fresh run or a data refresh" in detail


TOMORROW = ExchangeRate("GBPUSD", D("1.25"), NOW.date() + timedelta(days=1))


def test_a_rate_dated_after_the_check_blocks_the_entry(flat, limits):
    """A rate from the future cannot be right; its age would come out as 0 (fresh)."""
    [v] = run_gate([usd(qty=56)], rated(flat, TOMORROW), limits)
    only_code(v, Code.FX_RATE_MISSING)
    detail = v.reasons[0].detail
    assert "GBPUSD rate of 2026-11-28 is dated after 2026-11-27" in detail
    assert v.fx_rate is None


def test_a_rate_dated_after_the_check_still_passes_the_exit(flat, limits):
    account = replace(flat, positions=(Position("AMZN", 10, D(100), "USD"),), fx_rates=(TOMORROW,))
    [v] = run_gate([exit_order("AMZN", 10, currency="USD")], account, limits)
    assert v.passed, v.reasons


def test_a_holding_with_a_rate_dated_after_the_check_counts_as_zero(flat, limits):
    account = replace(flat, positions=(Position("SPY", 10, D(500), "USD"),), fx_rates=(TOMORROW,))
    assert equity_for_risk(account, limits, NOW) == flat.cash


def test_a_rate_dated_the_day_of_the_check_is_accepted(flat, limits):
    [v] = run_gate([usd(qty=56)], rated(flat, FRESH), limits)
    assert v.passed and v.fx_rate == FRESH
    assert FRESH.date == NOW.date()


def test_a_rate_fresh_at_the_run_expires_by_a_later_approval(flat, limits):
    """The same stored rate: fine at the run, expired when Approve is clicked later."""
    account = rated(flat, FRESH)
    [at_run] = run_gate([usd(qty=56)], account, limits, now=NOW)
    three_weekdays = NOW + timedelta(days=5)  # Wed 2 Dec: 3 weekdays after Fri
    [still] = run_gate([usd(qty=56)], account, limits, now=three_weekdays)
    [later] = run_gate([usd(qty=56)], account, limits, now=NOW + timedelta(days=6))
    assert at_run.passed and still.passed
    only_code(later, Code.FX_RATE_MISSING)
    assert "expired" in later.reasons[0].detail


@pytest.mark.parametrize(
    "rates",
    [
        (),
        (OLD,),
        (ExchangeRate("GBPUSD", D(0), NOW.date()),),
        (ExchangeRate("GBPUSD", D("NaN"), NOW.date()),),
        (ExchangeRate("EURUSD", D("1.1"), NOW.date()),),
        (FRESH, FRESH),
        ("GBPUSD 1.25",),
    ],
    ids=["none", "expired", "zero", "nan", "wrong-base", "duplicate", "not-a-rate"],
)
def test_an_exit_never_needs_a_rate(flat, limits, rates):
    account = replace(flat, positions=(Position("AMZN", 10, D(100), "USD"),), fx_rates=rates)
    exit_v, entry_v = run_gate(
        [exit_order("AMZN", 10, currency="USD"), usd(qty=5)], account, limits
    )
    assert exit_v.passed, exit_v.reasons
    only_code(entry_v, Code.FX_RATE_MISSING)


def test_an_exit_passes_with_an_expired_rate_at_a_later_approval(flat, limits):
    account = replace(flat, positions=(Position("AMZN", 10, D(100), "USD"),), fx_rates=(FRESH,))
    [v] = run_gate(
        [exit_order("AMZN", 10, currency="USD")], account, limits, now=NOW + timedelta(days=30)
    )
    assert v.passed, v.reasons


# limits in pounds -----------------------------------------------------------------------


def test_the_loss_at_the_stop_is_counted_in_pounds(flat, limits):
    """$100 entry, $80 stop: (100.25 - 80 x 0.9975 / 1.02) / 1.25 = 17.611765 pounds a
    share. 56 shares lose 986.26, under the 1,000 limit; 57 lose 1,003.87."""
    account = rated(flat, FRESH)
    [ok] = run_gate([usd(qty=56)], account, limits)
    [over] = run_gate([usd(qty=57)], account, limits)
    assert ok.passed, ok.reasons
    only_code(over, Code.LOSS_PER_TRADE)


def test_the_position_cap_uses_the_most_the_holding_could_be_worth(flat, limits):
    """$100 a share is at most 100 / (1.25 x 0.98) = 81.632653 pounds; the cap is 10,000:
    122 shares (9,959.18) fit, 123 (10,040.82) do not."""
    account = rated(flat, FRESH)
    [ok] = run_gate([usd(qty=122, stop="99", target="102")], account, limits)
    [over] = run_gate([usd(qty=123, stop="99", target="102")], account, limits)
    assert ok.passed, ok.reasons
    only_code(over, Code.POSITION_SIZE)


def test_the_cash_buffer_uses_the_most_the_purchase_could_cost(invested, limits):
    """Cash 25,000, equity 95,000, buffer 19,000: 6,000 to spend. At most
    100.25 / 1.225 = 81.836735 pounds a share: 73 shares (5,974.08) fit, 74 (6,055.92) do
    not, though 74 at the plain rate with the cost (74 x 80.20 = 5,934.80) would."""
    account = rated(replace(invested, cash=D(25000)), FRESH)
    [ok] = run_gate([usd(qty=73, stop="99", target="102")], account, limits)
    [over] = run_gate([usd(qty=74, stop="99", target="102")], account, limits)
    assert ok.passed, ok.reasons
    only_code(over, Code.CASH_BUFFER)


def test_foreign_exposure_is_capped(flat, limits):
    """Held: SPY 80 @ $500. Equity 100,000 + 40,000 x 0.9975 / 1.275 = 131,294.12; 30% of
    it is 39,388.24. Held exposure 40,000 / 1.225 = 32,653.06, leaving 6,735.18: 82 new
    shares at 81.632653 (6,693.88) fit, 83 (6,775.51) do not."""
    held = (Position("SPY", 80, D(500), "USD"),)
    account = rated(replace(flat, positions=held), FRESH)
    [ok] = run_gate([usd(qty=82, stop="99", target="102")], account, limits)
    [over] = run_gate([usd(qty=83, stop="99", target="102")], account, limits)
    assert ok.passed, ok.reasons
    only_code(over, Code.FOREIGN_EXPOSURE)
    [gbp] = run_gate([entry()], account, limits)  # pounds are not foreign exposure
    assert gbp.passed, gbp.reasons


def test_entries_in_one_batch_add_up_against_the_exposure_cap(flat, limits):
    held = (Position("SPY", 80, D(500), "USD"),)
    account = rated(replace(flat, positions=held), FRESH)
    first, second = run_gate(
        [usd(qty=50, stop="99", target="102"), usd(symbol="MSFT", qty=40, stop="99", target="102")],
        account,
        limits,
    )
    assert first.passed, first.reasons
    only_code(second, Code.FOREIGN_EXPOSURE)


def test_a_usd_entry_is_blocked_while_another_foreign_holding_has_no_rate(flat, limits):
    """A euro holding without a rate: foreign exposure cannot be measured."""
    held = (Position("SAP", 10, D(100), "EUR"),)
    account = rated(replace(flat, positions=held), FRESH)
    usd_v, gbp_v = run_gate([usd(qty=56), entry()], account, limits)
    only_code(usd_v, Code.FX_RATE_MISSING)
    assert "SAP in EUR" in usd_v.reasons[0].detail
    assert gbp_v.passed, gbp_v.reasons


def test_a_usd_order_placed_today_counts_in_pounds_against_the_daily_budget(flat, limits):
    """Budget 3,000. Placed today: 100 x 17.611765 = 1,761.18 pounds at risk. A new
    entry risking 986.26 fits (2,747.43); a second does not."""
    placed = usd(symbol="NVDA", qty=100)
    account = rated(replace(flat, placed_today=(placed,), placed_this_week=(placed,)), FRESH)
    first, second = run_gate(
        [usd(qty=56), usd(symbol="MSFT", qty=56)], account, replace(limits, max_position_pct=D(25))
    )
    assert first.passed, first.reasons
    only_code(second, Code.DAILY_LOSS)


# equity --------------------------------------------------------------------------------


def test_equity_counts_a_usd_holding_at_the_least_it_would_fetch(flat, limits):
    """SPY 10 @ $500: 5,000 x 0.9975 / (1.25 x 1.02) = 3,911.764706 pounds."""
    account = rated(replace(flat, positions=(Position("SPY", 10, D(500), "USD"),)), FRESH)
    equity = equity_for_risk(account, limits, NOW)
    assert equity.quantize(D("0.000001")) == D("103911.764706")


@pytest.mark.parametrize("rates", [(), (OLD,)], ids=["no-rate", "expired"])
def test_equity_counts_a_usd_holding_without_a_fresh_rate_as_zero(flat, limits, rates):
    account = rated(replace(flat, positions=(Position("SPY", 10, D(500), "USD"),)), *rates)
    assert equity_for_risk(account, limits, NOW) == D(100000)


def test_a_stale_usd_holding_counts_as_zero_in_equity(flat, limits):
    stale = Position("SPY", 10, D(500), "USD", stale=True)
    assert equity_for_risk(rated(replace(flat, positions=(stale,)), FRESH), limits, NOW) == D(
        100000
    )


# the verdict is bound to the rate -------------------------------------------------------


def test_the_account_hash_covers_the_rate(flat):
    other = ExchangeRate("GBPUSD", D("1.2501"), NOW.date())
    assert account_hash(rated(flat, FRESH)) != account_hash(rated(flat, other))


def test_a_verdict_does_not_permit_the_order_once_the_rate_changes(flat, limits):
    account = rated(flat, FRESH)
    order = usd(qty=56)
    [v] = run_gate([order], account, limits)
    moved = rated(flat, ExchangeRate("GBPUSD", D("1.30"), NOW.date()))
    assert v.permits(order, limits, account, NOW)
    assert not v.permits(order, limits, moved, NOW)


# sizing agrees with the gate -------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry_price", "stop", "cash", "held"),
    [
        ("100", "80", "100000", ()),  # loss binds
        ("100", "99", "100000", ()),  # position cap binds
        ("100", "99", "25000", "invested"),  # cash buffer binds
        ("100", "99", "100000", (Position("SPY", 80, D(500), "USD"),)),  # exposure binds
        ("37.15", "33.4", "100000", ()),
    ],
)
def test_a_sized_usd_order_passes_and_one_more_share_does_not(
    flat, invested, limits, entry_price, stop, cash, held
):
    base = invested if held == "invested" else replace(flat, positions=held)
    account = rated(replace(base, cash=D(cash)), FRESH)
    conv, _ = conversions(account.fx_rates, limits, NOW)
    qty = size_position(
        entry=D(entry_price),
        stop=D(stop),
        equity=equity_for_risk(account, limits, NOW),
        cash=account.cash,
        limits=limits,
        conversion=conv["USD"],
        foreign_exposure=foreign_exposure(account, limits, NOW),
    )
    target = str(D(entry_price) + 2 * (D(entry_price) - D(stop)))
    [ok] = run_gate(
        [usd(qty=qty, entry_price=entry_price, stop=stop, target=target)], account, limits
    )
    [over] = run_gate(
        [usd(qty=qty + 1, entry_price=entry_price, stop=stop, target=target)], account, limits
    )
    assert qty > 0 and ok.passed, (qty, ok.reasons)
    assert not over.passed
