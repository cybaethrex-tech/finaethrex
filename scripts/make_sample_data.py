"""Generate the synthetic sample data set in ``sample_data/``. Deterministic: the same
code always writes the same bytes (a test checks the committed copy against it).

    python scripts/make_sample_data.py            # writes sample_data/
    python scripts/make_sample_data.py --out DIR

It writes into a new directory beside the target and swaps it into place. An existing
target is replaced only if it holds the generator's marker file (.finaethrex-sample-data);
the repository root, the home directory, a filesystem root and the current directory or
its ancestors are always refused.

Everything here is invented: the companies, their tickers, the prices, the figures and
the news. None of it describes a real company or a real market.

30 companies, two years of daily bars ending on 2026-11-27 (weekdays minus the
holidays in HOLIDAYS), half-yearly fundamentals and two or three evidence items each,
plus ``stub_verdicts.json`` for the stub analyst. A few are built to be excluded by the
screener, so the dashboard has something to show for each reason:

* QXDL.US is a US share quoted in USD (not the base currency), trading on US days;
  fx/GBPUSD.csv has a rate for every weekday, UK holidays included;
* ZOMB has thin volume (illiquid);
* VELK stopped trading ten days before the end (stale);
* NEWQ listed seven months ago (not enough history);
* FYRN has no fundamentals (quality is neutral, flagged as missing).

One stub verdict is left out (ORBX) to show the analyst failing closed. One evidence
item and one fundamentals snapshot are dated after the end, to show the as_of cut.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import shutil
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = 20261127
END = date(2026, 11, 27)
START = date(2024, 11, 27)
CENT = Decimal("0.01")

# (ticker, name, start price in GBP, annual drift, annual volatility)
COMPANIES = [
    ("QVRN", "Quarvenna Holdings", 12.40, 0.22, 0.24),
    ("BLMX", "Bellamix Foods", 3.85, 0.06, 0.20),
    ("TRYD", "Tryddon Engineering", 7.10, 0.15, 0.28),
    ("OSKV", "Oskiva Telecom", 1.92, -0.05, 0.22),
    ("PLNQ", "Plenquist Pharma", 24.60, 0.18, 0.33),
    ("HRVZ", "Harvezzo Retail", 2.35, -0.12, 0.30),
    ("MDNA", "Medanor Utilities", 9.80, 0.04, 0.14),
    ("CRWX", "Corwex Logistics", 5.55, 0.11, 0.25),
    ("GLTH", "Galtheon Mining", 18.20, 0.25, 0.40),
    ("SVRD", "Savrida Insurance", 6.75, 0.08, 0.18),
    ("KNTO", "Kentoro Software", 31.50, 0.30, 0.35),
    ("FLMB", "Flambury Leisure", 1.48, -0.08, 0.32),
    ("DRVQ", "Dravequin Chemicals", 11.30, 0.02, 0.21),
    ("ULNX", "Ulnexa Healthcare", 14.90, 0.14, 0.23),
    ("PXTR", "Paxtera Property", 4.20, -0.02, 0.19),
    ("WNDL", "Windle Aerospace", 22.70, 0.19, 0.27),
    ("JSPR", "Jasperine Bank", 3.10, 0.10, 0.22),
    ("NRVQ", "Norvique Energy", 8.65, 0.07, 0.31),
    ("TLMZ", "Talmuz Media", 2.90, -0.15, 0.36),
    ("ORBX", "Orbexa Robotics", 16.40, 0.24, 0.38),
    ("CYLD", "Cyldra Water", 10.25, 0.05, 0.13),
    ("HMBQ", "Hambrique Brewing", 6.05, 0.09, 0.20),
    ("SNTV", "Santevo Biotech", 13.75, 0.20, 0.42),
    ("BRKZ", "Brakza Housebuilders", 4.95, 0.03, 0.27),
    ("GRVN", "Gravenor Shipping", 7.80, 0.13, 0.29),
    # built to be excluded or flagged
    ("QXDL.US", "Quixdale Instruments", 21.00, 0.12, 0.25),  # US, in USD
    ("ZOMB", "Zombra Textiles", 2.10, 0.01, 0.30),  # illiquid
    ("VELK", "Velkora Metals", 5.40, 0.05, 0.28),  # stale
    ("NEWQ", "Newquell Labs", 9.00, 0.10, 0.30),  # short history
    ("FYRN", "Fyrnace Industries", 6.60, 0.16, 0.24),  # no fundamentals
]
US = {"QXDL.US"}
ILLIQUID = {"ZOMB"}
STALE_DAYS = {"VELK": 10}
LISTED_BARS = {"NEWQ": 150}
NO_FUNDAMENTALS = {"FYRN"}
NO_STUB_VERDICT = {"ORBX"}

NEWS_SOURCE = "Sample Newswire (synthetic)"
FILING_SOURCE = "Sample RNS (synthetic)"
NEWS = [
    "{name} said orders in its main division rose over the quarter, helped by new customers.",
    "{name} announced a new chief financial officer, effective from the start of next year.",
    "{name} warned that higher input costs would weigh on margins in the second half.",
    "{name} completed a small acquisition that it said would add to earnings next year.",
    "{name} won a multi-year supply contract with an unnamed regional customer.",
]
FILINGS = [
    "Trading update: {name} expects full-year results in line with its guidance.",
    "Trading update: {name} reported revenue slightly below its own expectations.",
    "{name} announced a share buyback of up to five per cent of its issued shares.",
]


# London Stock Exchange closures (England and Wales bank holidays) over START..END. The
# generator keeps its own list, not the screener config's, so the sample data does not
# change when the config does. The config's list must agree over these dates (a test
# checks that no sample bar falls on a holiday either list names).
HOLIDAYS = (
    date(2024, 12, 25), date(2024, 12, 26),
    date(2025, 1, 1), date(2025, 4, 18), date(2025, 4, 21), date(2025, 5, 5),
    date(2025, 5, 26), date(2025, 8, 25), date(2025, 12, 25), date(2025, 12, 26),
    date(2026, 1, 1), date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 4),
    date(2026, 5, 25), date(2026, 8, 31),
)  # fmt: skip


# NYSE and Nasdaq closures over START..END, for the US share.
US_HOLIDAYS = (
    date(2024, 11, 28), date(2024, 12, 25),
    date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17),
    date(2025, 4, 18), date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4),
    date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26),
)  # fmt: skip


def holidays() -> set[date]:
    return set(HOLIDAYS)


def us_dated(rows: list[list[str]]) -> list[list[str]]:
    """The rows moved onto US trading days, ending on the same day. The US share's
    prices are drawn on the London days like every other company's, so adding it did
    not change anyone else's random draws; only the dates move."""
    end = date.fromisoformat(rows[-1][0])
    days = [d for d in trading_days(set(US_HOLIDAYS)) if d <= end]
    n = min(len(rows), len(days))
    return [[d.isoformat(), *row[1:]] for d, row in zip(days[-n:], rows[-n:], strict=True)]


def trading_days(closed: set[date]) -> list[date]:
    days, day = [], START
    while day <= END:
        if day.weekday() < 5 and day not in closed:
            days.append(day)
        day += timedelta(days=1)
    return days


def money(value: float) -> Decimal:
    return Decimal(repr(round(value, 6))).quantize(CENT, rounding=ROUND_HALF_UP)


def bars_for(rng: random.Random, spec, days: list[date]) -> list[list[str]]:
    symbol, _, price, drift, vol = spec
    if symbol in LISTED_BARS:
        days = days[-LISTED_BARS[symbol] :]
    if symbol in STALE_DAYS:
        days = days[: -STALE_DAYS[symbol]]
    daily_vol = vol / math.sqrt(252)
    daily_drift = drift / 252 - daily_vol**2 / 2
    target_value = 30_000 if symbol in ILLIQUID else rng.uniform(1.5e6, 9e6)
    rows, close = [], price
    for day in days:
        open_ = close * math.exp(rng.gauss(0, daily_vol / 4))
        close = max(0.2, open_ * math.exp(daily_drift + rng.gauss(0, daily_vol)))
        high = max(open_, close) * (1 + abs(rng.gauss(0, daily_vol / 2)))
        low = min(open_, close) * (1 - abs(rng.gauss(0, daily_vol / 2)))
        o, h, lo, c = money(open_), money(high), money(low), money(close)
        h, lo = max(h, o, c), min(lo, o, c)
        volume = int(target_value / float(c) * math.exp(rng.gauss(0, 0.35)))
        # No dividends in invented data: the adjusted close is the traded close.
        rows.append(
            [day.isoformat(), str(o), str(h), str(lo), str(c), str(c), str(max(volume, 100))]
        )
    return rows


def rates_for(rng: random.Random) -> str:
    """GBPUSD on every weekday START..END, UK holidays included: currencies trade on
    them. A random walk from 1.27 with about 8% a year of volatility."""
    rows, rate, day = [], 1.27, START
    while day <= END:
        if day.weekday() < 5:
            rate *= math.exp(rng.gauss(0, 0.08 / math.sqrt(252)))
            rows.append(f"{day.isoformat()},{Decimal(repr(round(rate, 4))):.4f}")
        day += timedelta(days=1)
    return "date,rate\n" + "\n".join(rows) + "\n"


def fundamentals_for(rng: random.Random, symbol: str, last_close: Decimal) -> list[dict]:
    if symbol in NO_FUNDAMENTALS:
        return []
    shares = rng.randrange(80, 900) * 1_000_000
    roe, de = rng.uniform(0.02, 0.24), rng.uniform(0.1, 1.6)
    periods = [
        (date(2024, 6, 30), date(2024, 9, 12)),
        (date(2024, 12, 31), date(2025, 3, 13)),
        (date(2025, 6, 30), date(2025, 9, 11)),
        (date(2025, 12, 31), date(2026, 3, 12)),
        (date(2026, 6, 30), date(2026, 9, 10)),
    ]
    if symbol == "QVRN":  # published after the end: the provider drops it at as_of
        periods.append((date(2026, 12, 31), date(2027, 3, 11)))
    out = []
    for period_end, published in periods:
        roe = min(0.35, max(-0.05, roe + rng.gauss(0, 0.015)))
        de = min(2.5, max(0.05, de + rng.gauss(0, 0.08)))
        cap = (last_close * shares * Decimal(repr(round(rng.uniform(0.85, 1.15), 4)))).quantize(
            Decimal(1)
        )
        out.append(
            {
                "published_on": published.isoformat(),
                "period_end": period_end.isoformat(),
                "roe": f"{roe:.3f}",
                "debt_to_equity": f"{de:.2f}",
                "market_cap": str(cap),
            }
        )
    return out


def evidence_for(rng: random.Random, symbol: str, name: str) -> list[dict]:
    items = []
    count = rng.choice((2, 3))
    for i in range(count):
        kind = "news" if i != 1 else rng.choice(("filing", "earnings"))
        template = rng.choice(NEWS if kind == "news" else FILINGS)
        day = END - timedelta(days=rng.randrange(3, 60))
        published = datetime(day.year, day.month, day.day, 7 + i, tzinfo=UTC)
        items.append(
            {
                "id": f"{symbol}-{kind[0]}{i + 1}",
                "kind": kind,
                "source": NEWS_SOURCE if kind == "news" else FILING_SOURCE,
                "published_at": published.isoformat(),
                "text": template.format(name=name) + " (Synthetic sample text.)",
            }
        )
    if symbol == "QVRN":  # after the end: the provider drops it at as_of
        items.append(
            {
                "id": f"{symbol}-n9",
                "kind": "news",
                "source": NEWS_SOURCE,
                "published_at": "2026-12-02T08:00:00+00:00",
                "text": f"{name} announced a merger. (Synthetic; dated after the sample's end.)",
            }
        )
    return sorted(items, key=lambda e: (e["published_at"], e["id"]))


def stub_verdict(rng: random.Random, spec, evidence: list[dict]) -> dict:
    symbol, name, _, drift, _ = spec
    cite = [e["id"] for e in evidence if e["published_at"] < "2026-11-28"][:2]
    buy = drift >= 0.08
    new = {
        "verdict": "buy" if buy else "avoid",
        "confidence": round(rng.uniform(0.62, 0.86) if buy else rng.uniform(0.55, 0.8), 2),
        "thesis": (
            f"Stub verdict for {name}, read from a file. It is not an analysis of the evidence."
        ),
        "invalidation": "Stub text: a real analyst would say what would prove this wrong.",
        "key_risks": ["Stub text: not a real risk assessment."],
        "evidence_ids": cite,
    }
    review = dict(new, verdict="hold" if buy else "sell")
    return {"new": new, "review": review}


def render_csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["date", "open", "high", "low", "close", "adj_close", "volume"])
    writer.writerows(rows)
    return buf.getvalue()


def dump(value) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def build() -> dict[str, str]:
    """Every file, by path relative to the data directory."""
    rng = random.Random(SEED)
    days = trading_days(holidays())
    files: dict[str, str] = {}
    manifest, fundamentals, stub = {}, {}, {}
    for spec in COMPANIES:
        symbol, name = spec[0], spec[1]
        market = "US" if symbol in US else "LSE"
        currency = "USD" if symbol in US else "GBP"
        manifest[symbol] = {"name": name, "currency": currency, "market": market}
        rows = bars_for(rng, spec, days)
        if symbol in US:
            rows = us_dated(rows)
        files[f"bars/{symbol}.csv"] = render_csv(rows)
        funds = fundamentals_for(rng, symbol, Decimal(rows[-1][4]))
        if funds:
            fundamentals[symbol] = funds
        evidence = evidence_for(rng, symbol, name)
        files[f"evidence/{symbol}.json"] = dump(evidence)
        verdict = stub_verdict(rng, spec, evidence)
        if symbol not in NO_STUB_VERDICT:
            stub[symbol] = verdict
    # Its own generator, so adding the rates left every other file unchanged.
    files["fx/GBPUSD.csv"] = rates_for(random.Random(SEED + 1))
    files["manifest.json"] = dump({"symbols": manifest})
    files["fundamentals.json"] = dump(fundamentals)
    files["stub_verdicts.json"] = dump(stub)
    files["README.md"] = README
    files[MARKER] = MARKER_TEXT  # lets a later run replace this directory, and only this
    return files


README = """# Sample data (synthetic)

Everything in this directory is invented by `scripts/make_sample_data.py`: the
companies, tickers, prices, fundamentals, news and the stub verdicts. None of it
describes a real company or market. Regenerate it with:

    python scripts/make_sample_data.py

`stub_verdicts.json` is read only by the stub analyst (`--analyst stub`). Its verdicts
are fixed text, not analysis: a stub run is recorded as model "stub" and the dashboard
marks every page of it "STUB ANALYST: not real AI output".
"""


MARKER = ".finaethrex-sample-data"
MARKER_TEXT = "Written by scripts/make_sample_data.py. Replaced whole on regeneration.\n"


class Refused(Exception):
    """The target is not one the generator may replace. Nothing was changed."""


def check_target(out: Path) -> Path:
    """The resolved target, or Refused if writing there could destroy something."""
    target = out.expanduser().resolve()
    cwd = Path.cwd().resolve()
    if target == Path(target.anchor):
        raise Refused(f"{target} is a filesystem root")
    if target == ROOT:
        raise Refused(f"{target} is the repository root")
    if target == Path.home().resolve():
        raise Refused(f"{target} is the home directory")
    if cwd == target or target in cwd.parents:
        raise Refused(f"{target} is the current directory or one of its ancestors")
    if target.exists() or target.is_symlink():
        if not target.is_dir():
            raise Refused(f"{target} exists and is not a directory")
        if not (target / MARKER).is_file():
            raise Refused(
                f"{target} has no {MARKER} marker, so this generator did not write it. "
                "Remove it yourself or choose another --out"
            )
    return target


def write(out: Path) -> None:
    """Write into a new directory beside ``out``, then swap it into place. An existing
    ``out`` is replaced only if it holds the marker; rmtree only ever runs on a
    directory that holds it."""
    target = check_target(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=f".{target.name}.new-", dir=target.parent))
    (fresh / MARKER).write_text(MARKER_TEXT, encoding="utf-8", newline="\n")
    old = None
    try:
        for rel, text in build().items():
            path = fresh / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        if target.exists():
            old = Path(tempfile.mkdtemp(prefix=f".{target.name}.old-", dir=target.parent))
            old.rmdir()  # only its unique name is wanted
            target.rename(old)
        fresh.rename(target)
    except BaseException:
        if old is not None and old.exists() and not target.exists():
            old.rename(target)  # put the previous copy back
        if (fresh / MARKER).is_file():
            shutil.rmtree(fresh)
        raise
    if old is not None and (old / MARKER).is_file():
        shutil.rmtree(old)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, default=ROOT / "sample_data")
    try:
        write(p.parse_args().out)
    except Refused as exc:
        print(f"refused: {exc}. Nothing was changed.", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
