"""Builds the synthetic screener universe saved in tests/fixtures/screener/universe.json.

Run ``python -m tests.screener.build_universe`` to rewrite the fixture. Prices come
from Decimal arithmetic only (no floats, no random numbers), so the output is the same
on every platform; ``test_fixture.py`` checks the saved file still matches.

Each instrument is built to exercise one filter or score:

  eligible   MOMO strong uptrend          DOWN downtrend
             CHOP high volatility         CALM low volatility, gentle uptrend
             NOFUN no fundamentals        NOROE ROE missing
             NEGEQ negative equity        FUTFUN fundamentals only published after as_of
             RESTATE old figures known, restated ones published after as_of
             TIEA / TIEB identical data (tie-break by symbol)
             EDGEHIST exactly 252 bars    EDGESTALE last bar 5 trading days old
             EDGEGAP a gap of exactly 5 trading days
  excluded   USDCO currency USD           PENCE currency GBX
             YOUNG 200 bars               STALE last bar 6 trading days old
             GAPPY a gap of 6 trading days PENNY last close below 0.10
             THIN low traded value        BADDATA a bar with high below low
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from finaethrex.screener import TradingCalendar, load_config

ROOT = Path(__file__).resolve().parent.parent / "fixtures" / "screener"
UNIVERSE = ROOT / "universe.json"
CONFIG = ROOT / "screener.toml"
AS_OF = date(2026, 11, 27)  # a Friday
CENT = Decimal("0.01")

GOOD = {"published_on": "2026-03-12", "roe": "0.15", "debt_to_equity": "0.60",
        "market_cap": "2500000000"}  # fmt: skip


def fundamentals(**changes: Any) -> list[dict[str, Any]]:
    return [dict(GOOD, **changes)]


# base price, drift per bar, wave amplitude, wave period (bars), wave phase,
# bars, trading days between the last bar and as_of, gap length, volume, currency,
# fundamentals, and a deliberate data fault.
DEFAULT = {
    "base": "10", "drift": "0.0005", "amp": "0.02", "period": 20, "phase": 0,
    "bars": 300, "stale": 0, "gap": 0, "volume": 200000, "currency": "GBP",
    "fundamentals": fundamentals(), "fault": None,
}  # fmt: skip

SPECS: dict[str, dict[str, Any]] = {
    "MOMO": {"drift": "0.0025", "fundamentals": fundamentals(roe="0.22", debt_to_equity="0.30")},
    "DOWN": {"drift": "-0.0015", "fundamentals": fundamentals(roe="0.04", debt_to_equity="1.80")},
    "CHOP": {
        "drift": "0.0002",
        "amp": "0.06",
        "period": 4,
        "fundamentals": fundamentals(roe="0.12", debt_to_equity="1.00"),
    },  # fmt: skip
    "CALM": {
        "drift": "0.0008",
        "amp": "0.004",
        "period": 30,
        "phase": 7,
        "fundamentals": fundamentals(roe="0.18", debt_to_equity="0.20"),
    },  # fmt: skip
    "NOFUN": {"drift": "0.0012", "phase": 3, "fundamentals": []},
    "NOROE": {"drift": "0.0010", "phase": 5, "fundamentals": fundamentals(roe=None)},
    "NEGEQ": {"drift": "0.0009", "phase": 9, "fundamentals": fundamentals(debt_to_equity="-2.5")},
    "FUTFUN": {
        "drift": "0.0007",
        "phase": 11,
        "fundamentals": fundamentals(published_on="2026-12-15", roe="0.40"),
    },  # fmt: skip
    "RESTATE": {
        "drift": "0.0006",
        "phase": 13,
        "fundamentals": fundamentals(roe="0.09", debt_to_equity="0.90")
        + fundamentals(published_on="2027-03-11", roe="0.35", debt_to_equity="0.05"),
    },
    "TIEA": {"drift": "0.0004", "phase": 2, "fundamentals": fundamentals(roe="0.13")},
    "TIEB": {"drift": "0.0004", "phase": 2, "fundamentals": fundamentals(roe="0.13")},
    "EDGEHIST": {
        "bars": 252,
        "drift": "0.0011",
        "phase": 6,
        "fundamentals": fundamentals(roe="0.16", debt_to_equity="0.50"),
    },  # fmt: skip
    "EDGESTALE": {
        "stale": 5,
        "drift": "0.0003",
        "phase": 8,
        "fundamentals": fundamentals(roe="0.11", debt_to_equity="0.40"),
    },  # fmt: skip
    "EDGEGAP": {"gap": 5, "drift": "0.0005", "phase": 10},
    "USDCO": {"currency": "USD", "drift": "0.003"},
    "PENCE": {"currency": "GBX", "base": "850", "drift": "0.003"},
    "YOUNG": {"bars": 200, "drift": "0.003"},
    "STALE": {"stale": 6, "drift": "0.003"},
    "GAPPY": {"gap": 6, "drift": "0.003"},
    "PENNY": {"base": "0.06", "drift": "0.0005", "volume": 50000000},
    "THIN": {"volume": 5000, "drift": "0.003"},
    "BADDATA": {"fault": "high_below_low", "drift": "0.003"},
}


def triangle(t: int, period: int, phase: int) -> Decimal:
    """A triangle wave in [-1, 1]."""
    x = Decimal((t + phase) % period) / period
    return 1 - 4 * abs(x - Decimal("0.5"))


def trading_days(calendar: TradingCalendar, end: date, count: int) -> list[date]:
    days: list[date] = []
    day = end
    while len(days) < count:
        if calendar.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def build_bars(spec: dict[str, Any], calendar: TradingCalendar) -> list[list[Any]]:
    gap = spec["gap"]
    all_days = trading_days(calendar, AS_OF, spec["bars"] + spec["stale"] + gap)
    days = all_days[: len(all_days) - spec["stale"]] if spec["stale"] else all_days
    base, drift, amp = Decimal(spec["base"]), Decimal(spec["drift"]), Decimal(spec["amp"])
    rows = []
    previous = None
    for t, day in enumerate(days):
        close = base * (1 + drift) ** t * (1 + amp * triangle(t, spec["period"], spec["phase"]))
        close = close.quantize(CENT, ROUND_HALF_EVEN)
        open_ = previous if previous is not None else close
        high = (max(open_, close) * Decimal("1.004")).quantize(CENT, ROUND_CEILING)
        low = (min(open_, close) * Decimal("0.996")).quantize(CENT, ROUND_FLOOR)
        volume = spec["volume"] + (t * 7919 % 1000) * spec["volume"] // 2000
        rows.append([day.isoformat(), str(open_), str(high), str(low), str(close), volume])
        previous = close
    if gap:
        # Remove `gap` consecutive bars about 100 trading days before the end.
        at = len(rows) - 100
        del rows[at : at + gap]
    if spec["fault"] == "high_below_low":
        bar = rows[-30]
        bar[2], bar[3] = bar[3], bar[2]
    return rows


def build() -> dict[str, Any]:
    calendar = TradingCalendar(load_config(CONFIG).lse_holidays)
    instruments = []
    for symbol, changes in SPECS.items():
        spec = dict(DEFAULT, **changes)
        instruments.append(
            {
                "symbol": symbol,
                "currency": spec["currency"],
                "fundamentals": spec["fundamentals"],
                "bars": build_bars(spec, calendar),
            }
        )
    return {"as_of": AS_OF.isoformat(), "instruments": instruments}


def dumps(data: dict[str, Any]) -> str:
    """JSON with one bar per line, so diffs of the fixture stay readable."""
    lines = ["{", f' "as_of": {json.dumps(data["as_of"])},', ' "instruments": [']
    for i, inst in enumerate(data["instruments"]):
        head = {k: inst[k] for k in ("symbol", "currency", "fundamentals")}
        lines.append("  " + json.dumps(head)[:-1] + ', "bars": [')
        bars = [json.dumps(b) for b in inst["bars"]]
        lines.extend("   " + b + ("," if j < len(bars) - 1 else "") for j, b in enumerate(bars))
        lines.append("  ]}" + ("," if i < len(data["instruments"]) - 1 else ""))
    lines += [" ]", "}", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    UNIVERSE.write_text(dumps(build()))
    print(f"wrote {UNIVERSE}")
