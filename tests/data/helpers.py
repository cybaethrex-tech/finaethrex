"""Write small data directories for the provider tests. Offline; nothing real."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

HEADER = "date,open,high,low,close,adj_close,volume\n"


def bar_rows(start: date, n: int, close: str = "10.00") -> list[str]:
    """``n`` weekday bars from ``start``, flat at ``close``."""
    rows, day = [], start
    while len(rows) < n:
        if day.weekday() < 5:
            rows.append(f"{day.isoformat()},{close},{close},{close},{close},{close},100000")
        day += timedelta(days=1)
    return rows


def write_dir(
    root: Path,
    *,
    manifest: dict[str, Any] | None = None,
    bars: dict[str, str] | None = None,
    fundamentals: Any = None,
    evidence: dict[str, Any] | None = None,
    raw_fundamentals: str | None = None,
    rates: dict[str, str] | None = None,
) -> Path:
    """A valid two-symbol directory unless something is overridden."""
    manifest = manifest or {
        "symbols": {
            "AAA": {"name": "Alpha Example", "currency": "GBP", "market": "LSE"},
            "BBB": {"name": "Beta Example", "currency": "GBP", "market": "LSE"},
        }
    }
    default_bars = HEADER + "\n".join(bar_rows(date(2026, 11, 2), 20)) + "\n"
    bars = bars or {s: default_bars for s in manifest["symbols"]}
    if fundamentals is None:
        fundamentals = {
            "AAA": [
                {
                    "published_on": "2026-03-12",
                    "period_end": "2025-12-31",
                    "roe": "0.15",
                    "debt_to_equity": "0.40",
                    "market_cap": "1000000000",
                },
                {
                    "published_on": "2026-12-10",  # after the as_of used in the tests
                    "period_end": "2026-09-30",
                    "roe": "0.17",
                    "debt_to_equity": "0.35",
                    "market_cap": "1100000000",
                },
            ]
        }
    evidence = evidence or {
        s: [
            {
                "id": f"{s}-n1",
                "kind": "news",
                "source": "Test Wire",
                "published_at": "2026-11-20T08:00:00+00:00",
                "text": f"{s} news.",
            },
            {
                "id": f"{s}-n2",
                "kind": "news",
                "source": "Test Wire",
                "published_at": "2026-11-28T00:00:00+00:00",  # just after 2026-11-27 UTC
                "text": f"{s} later news.",
            },
        ]
        for s in manifest["symbols"]
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest))
    (root / "bars").mkdir(exist_ok=True)
    for symbol, text in bars.items():
        (root / "bars" / f"{symbol}.csv").write_text(text)
    (root / "fundamentals.json").write_text(
        raw_fundamentals if raw_fundamentals is not None else json.dumps(fundamentals)
    )
    (root / "evidence").mkdir(exist_ok=True)
    for symbol, items in evidence.items():
        text = items if isinstance(items, str) else json.dumps(items)
        (root / "evidence" / f"{symbol}.json").write_text(text)
    if rates is not None:  # pair -> the CSV text of fx/<pair>.csv
        (root / "fx").mkdir(exist_ok=True)
        for pair, text in rates.items():
            (root / "fx" / f"{pair}.csv").write_text(text)
    return root


RATES_HEADER = "date,rate\n"


def rate_rows(start: date, n: int, rate: str = "1.2700") -> list[str]:
    """``n`` weekday rates from ``start``, flat at ``rate``."""
    rows, day = [], start
    while len(rows) < n:
        if day.weekday() < 5:
            rows.append(f"{day.isoformat()},{rate}")
        day += timedelta(days=1)
    return rows
