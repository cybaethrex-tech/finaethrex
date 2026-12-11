"""Estimated costs per leg (design section 3): stamp duty, spread, currency conversion."""

from decimal import Decimal
from pathlib import Path

import pytest

from finaethrex.ledger import Costs, LedgerConfigError, load_rules
from finaethrex.ledger.costs import CostSettings, load_costs, trade_costs

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = CostSettings(uk_stamp_duty_pct=Decimal("0.5"), spread_pct={"LSE": Decimal("0.2")})


def test_a_london_buy_pays_stamp_duty_and_half_the_spread_each_way():
    costs, notes = trade_costs(
        SETTINGS,
        market="LSE",
        currency="GBP",
        base_currency="GBP",
        fx_conversion_cost_pct=Decimal("0.25"),
    )
    assert costs == Costs(buy_pct=Decimal("0.6"), sell_pct=Decimal("0.1"))
    assert any("stamp duty" in n for n in notes)
    assert not any("conversion" in n for n in notes)


def test_a_us_trade_pays_the_conversion_both_ways_and_no_stamp_duty():
    costs, notes = trade_costs(
        SETTINGS,
        market="US",
        currency="USD",
        base_currency="GBP",
        fx_conversion_cost_pct=Decimal("0.25"),
    )
    assert costs == Costs(buy_pct=Decimal("0.25"), sell_pct=Decimal("0.25"))
    assert any("conversion" in n for n in notes)
    assert any("spread is not included" in n and "US" in n for n in notes)


def test_a_london_line_in_dollars_pays_stamp_duty_and_the_conversion():
    costs, _ = trade_costs(
        SETTINGS,
        market="LSE",
        currency="USD",
        base_currency="GBP",
        fx_conversion_cost_pct=Decimal("0.25"),
    )
    assert costs == Costs(buy_pct=Decimal("0.85"), sell_pct=Decimal("0.35"))


def test_the_committed_config_has_stamp_duty_and_the_confirmed_placeholder_spreads():
    path = ROOT / "config" / "ledger.toml"
    settings = load_costs(path)
    assert settings.uk_stamp_duty_pct == Decimal("0.5")
    # Placeholders the owner confirmed on 9 Dec 2026 for the paper trial (docs/trial.md)
    assert dict(settings.spread_pct) == {"LSE": Decimal("0.20"), "US": Decimal("0.05")}
    assert "Placeholder confirmed by the owner, 9 Dec 2026" in path.read_text()
    assert load_rules(path).entry_window_sessions == 5  # the rules still load beside it


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "costs"),
        ("[costs]\n", "uk_stamp_duty_pct"),
        ("[costs]\nuk_stamp_duty_pct = 0.5\nfee = 1\n", "unknown"),
        ("[costs]\nuk_stamp_duty_pct = 9\n", "uk_stamp_duty_pct"),
        ("[costs]\nuk_stamp_duty_pct = 0.5\n[costs.spread_pct]\nXX = 0.1\n", "XX"),
        ("[costs]\nuk_stamp_duty_pct = 0.5\n[costs.spread_pct]\nLSE = 7\n", "LSE"),
        # In range, but half of it has more digits than the engine's Costs accepts: it
        # must be refused when the config loads, not when a proposal page is opened.
        ("[costs]\nuk_stamp_duty_pct = 0.5\n[costs.spread_pct]\nLSE = 0.333333333333333\n", "LSE"),
        ("[costs]\nuk_stamp_duty_pct = 0.5\n[costs.spread_pct]\nLSE = 1e-13\n", "LSE"),
    ],
)
def test_the_costs_table_is_strict(tmp_path, text, message):
    path = tmp_path / "ledger.toml"
    rules = "entry_window_sessions = 5\nmax_holding_sessions = 63\nprice_revision_pct = 1\n"
    path.write_text(rules + text)
    with pytest.raises(LedgerConfigError, match=message):
        load_costs(path)
