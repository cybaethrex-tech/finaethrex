"""Estimated costs per leg (docs/design/outcome-ledger.md, section 3).

Until audit item 5 puts costs in the risk gate, the ledger shows every figure twice:
after estimated costs first, then before costs. The estimate is built here from:

* UK stamp duty on a London buy (``[costs] uk_stamp_duty_pct`` in config/ledger.toml);
* the spread per market (``[costs.spread_pct]``), half on each leg. Only a figure with a
  cited source, or a placeholder the owner has confirmed, may be set; a market with none
  has no spread in the estimate, and the notes say so in words;
* the risk config's ``fx_conversion_cost_pct`` on each leg of a trade in a currency other
  than the account's (passed in, read only).

Pure: it imports nothing from the store, the risk module or the dashboard. When the
gate's costs land, this table is deleted and the ledger reads the gate's settings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.ledger.config import COSTS_TABLE, LedgerConfigError, read_config
from finaethrex.ledger.models import Costs

STAMP_DUTY_MARKET = "LSE"
MARKETS = ("LSE", "US")  # as finaethrex.markets.MARKETS; not imported, to stay pure
MAX_PCT = Decimal(5)
TWO = Decimal(2)


@dataclass(frozen=True)
class CostSettings:
    uk_stamp_duty_pct: Decimal
    spread_pct: Mapping[str, Decimal] = field(default_factory=dict)  # full width, by market
    # Markets whose spread is a placeholder the owner confirmed, not a cited figure: every
    # note that uses one says so.
    placeholder_spreads: frozenset[str] = frozenset()


def _pct(value: Any, name: str) -> Decimal:
    if isinstance(value, int) and not isinstance(value, bool):
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite() or not 0 <= value <= MAX_PCT:
        raise LedgerConfigError(f"{name} must be a percentage from 0 to {MAX_PCT}, got {value!r}")
    return value


def costs_from_mapping(data: Any) -> CostSettings:
    if not isinstance(data, dict) or COSTS_TABLE not in data:
        raise LedgerConfigError("ledger config has no [costs] table")
    table = data[COSTS_TABLE]
    if not isinstance(table, dict):
        raise LedgerConfigError("[costs] must be a table")
    unknown = sorted(set(table) - {"uk_stamp_duty_pct", "spread_pct", "placeholder_spreads"})
    if unknown:
        raise LedgerConfigError(f"[costs] has unknown keys: {', '.join(unknown)}")
    if "uk_stamp_duty_pct" not in table:
        raise LedgerConfigError("[costs] is missing uk_stamp_duty_pct")
    stamp = _pct(table["uk_stamp_duty_pct"], "uk_stamp_duty_pct")
    spreads = table.get("spread_pct", {})
    if not isinstance(spreads, dict):
        raise LedgerConfigError("[costs.spread_pct] must be a table of market = percentage")
    for market in spreads:
        if market not in MARKETS:
            raise LedgerConfigError(f"[costs.spread_pct] {market}: unknown market")
    spread = {m: _pct(v, f"[costs.spread_pct] {m}") for m, v in sorted(spreads.items())}
    # Each figure as the engine will get it, so one it would refuse fails here, at load.
    for name, leg in [("uk_stamp_duty_pct", stamp)] + [
        (f"[costs.spread_pct] {m}", v / TWO) for m, v in spread.items()
    ]:
        try:
            Costs(buy_pct=leg, sell_pct=leg)
        except ValueError as exc:
            raise LedgerConfigError(f"{name}: {exc}") from None
    placeholders = table.get("placeholder_spreads", [])
    if not isinstance(placeholders, list) or not all(isinstance(m, str) for m in placeholders):
        raise LedgerConfigError("[costs] placeholder_spreads must be a list of markets")
    for market in placeholders:
        if market not in spread:
            raise LedgerConfigError(
                f"[costs] placeholder_spreads: {market} has no spread in [costs.spread_pct]"
            )
    return CostSettings(stamp, spread, frozenset(placeholders))


def load_costs(path: str | Path) -> CostSettings:
    """The ``[costs]`` table of config/ledger.toml."""
    return costs_from_mapping(read_config(path))


def trade_costs(
    settings: CostSettings,
    *,
    market: str,
    currency: str,
    base_currency: str,
    fx_conversion_cost_pct: Decimal,
) -> tuple[Costs, tuple[str, ...]]:
    """The estimated cost of each leg of a trade, and what the estimate holds, in words."""
    buy = sell = Decimal(0)
    notes = []
    if market == STAMP_DUTY_MARKET and settings.uk_stamp_duty_pct:
        buy += settings.uk_stamp_duty_pct
        notes.append(f"UK stamp duty of {settings.uk_stamp_duty_pct}% on the buy")
    spread = settings.spread_pct.get(market)
    if spread is None:
        notes.append(
            f"the spread is not included: there is no cited figure for {market} shares yet"
        )
    else:
        buy += spread / TWO
        sell += spread / TWO
        if market in settings.placeholder_spreads:
            notes.append(
                f"a placeholder spread of {spread}% (confirmed by the owner, not a cited "
                "figure), half on each leg"
            )
        else:
            notes.append(f"a spread of {spread}%, half on each leg")
    if currency != base_currency and fx_conversion_cost_pct:
        buy += fx_conversion_cost_pct
        sell += fx_conversion_cost_pct
        notes.append(
            f"currency conversion of {fx_conversion_cost_pct}% each way (the risk settings')"
        )
    return Costs(buy_pct=buy, sell_pct=sell), tuple(notes)
