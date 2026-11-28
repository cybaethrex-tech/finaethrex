from decimal import Decimal

import pytest

from finaethrex.risk import Decision, size_position
from tests.risk.helpers import entry, run_gate

D = Decimal


def size(limits, entry="100", stop="80", equity="100000", cash="100000", **kw):
    return size_position(
        entry=D(entry), stop=D(stop), equity=D(equity), cash=D(cash), limits=limits, **kw
    )


def test_formula(limits):
    assert size(limits) == 50  # 1,000 / 20


def test_floors_fractional_shares(limits):
    assert size(limits, entry="10", stop="7") == 333  # 1,000 / 3 = 333.3


def test_short_uses_distance_to_stop(limits):
    assert size(limits, entry="100", stop="120") == 50


def test_reduced_to_position_cap(limits):
    assert size(limits, entry="100", stop="99") == 100  # risk allows 1,000; cap is 10,000


def test_reduced_to_cash_buffer(limits):
    assert size(limits, entry="100", stop="99", cash="25000") == 50  # 5,000 above buffer


def test_existing_holding_reduces_room(limits):
    assert size(limits, entry="100", stop="99", held_qty=60) == 40
    assert size(limits, entry="100", stop="99", held_qty=100) == 0
    assert size(limits, entry="100", stop="99", held_qty=150) == 0


def test_higher_last_price_is_used_for_position_cap(limits):
    assert size(limits, entry="100", stop="99", held_qty=10, last_price=D(125)) == 70


def test_no_cash_above_buffer_gives_zero(limits):
    assert size(limits, cash="15000") == 0


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"entry": D(100), "stop": D(100)}, ValueError),
        ({"entry": D(0), "stop": D(80)}, ValueError),
        ({"entry": D(-100), "stop": D(80)}, ValueError),
        ({"entry": D(100), "stop": D(0)}, ValueError),
        ({"entry": D("NaN"), "stop": D(80)}, ValueError),
        ({"entry": 100.0, "stop": D(80)}, TypeError),
        ({"entry": D(100), "stop": 80}, TypeError),
    ],
)
def test_invalid_prices_raise(limits, kwargs, error):
    with pytest.raises(error):
        size_position(equity=D(100000), cash=D(100000), limits=limits, **kwargs)


def test_negative_cash_raises(limits):
    with pytest.raises(ValueError):
        size(limits, cash="-1")


@pytest.mark.parametrize(("stop", "cash"), [("80", "100000"), ("99", "100000"), ("95", "28000")])
def test_sized_order_passes_gate_and_one_more_share_does_not(flat, limits, stop, cash):
    account = flat.__class__(
        cash=D(cash),
        positions=flat.positions,
        start_of_day_equity=D(cash),
        pnl_today=D(0),
    )
    shares = size(limits, stop=stop, equity=cash, cash=cash)
    assert shares > 0
    target = str(D(100) + 2 * (D(100) - D(stop)))
    [ok] = run_gate([entry(qty=shares, stop=stop, target=target)], account, limits)
    [over] = run_gate([entry(qty=shares + 1, stop=stop, target=target)], account, limits)
    assert ok.decision is Decision.PASS, ok.reasons
    assert over.decision is Decision.BLOCK
