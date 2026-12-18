"""The trial's config (config/trial.toml): starting cash and the approved budget."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

KEYS = {
    "starting_cash",
    "max_cost_per_run",
    "approved_paid_runs",
    "approved_total_cost",
    "cost_currency",
    "paid_run_dates",
}


class TrialConfigError(ValueError):
    pass


@dataclass(frozen=True)
class TrialConfig:
    starting_cash: Decimal
    max_cost_per_run: Decimal
    approved_paid_runs: int
    approved_total_cost: Decimal
    cost_currency: str
    paid_run_dates: tuple[date, ...]  # London dates, in order: a paid run on no other day


def _money(data: dict, key: str) -> Decimal:
    value = data[key]
    if type(value) not in (str, int):
        raise TrialConfigError(f"{key} must be a whole number or a quoted decimal, got {value!r}")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise TrialConfigError(f"{key} is not a number: {value!r}") from None
    if not amount.is_finite() or amount <= 0:
        raise TrialConfigError(f"{key} must be above 0, got {value!r}")
    return amount


def load_trial_config(path: Path) -> TrialConfig:
    with Path(path).open("rb") as f:
        data = tomllib.load(f)
    unknown, missing = set(data) - KEYS, KEYS - set(data)
    if unknown or missing:
        raise TrialConfigError(
            f"{path}: unknown keys {sorted(unknown)}, missing keys {sorted(missing)}"
        )
    runs = data["approved_paid_runs"]
    if type(runs) is not int or runs < 0:
        raise TrialConfigError(f"approved_paid_runs must be a whole number, got {runs!r}")
    currency = data["cost_currency"]
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isupper():
        raise TrialConfigError(f"cost_currency must be a 3-letter code, got {currency!r}")
    dates = data["paid_run_dates"]
    if not isinstance(dates, list) or any(type(d) is not date for d in dates):
        raise TrialConfigError("paid_run_dates must be a list of dates, such as [2026-12-22]")
    if dates != sorted(set(dates)):
        raise TrialConfigError("paid_run_dates must be in order, each date once")
    return TrialConfig(
        starting_cash=_money(data, "starting_cash"),
        max_cost_per_run=_money(data, "max_cost_per_run"),
        approved_paid_runs=runs,
        approved_total_cost=_money(data, "approved_total_cost"),
        cost_currency=currency,
        paid_run_dates=tuple(dates),
    )
