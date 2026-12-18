"""The trend and momentum test on past prices (docs/design/trend-momentum-test.md).

Research only: reads Yahoo prices into a folder you name, and touches no database, no
trial and no broker. Needs ``pip install -e ".[yfinance]"``.

    python scripts/research/trend_momentum_test.py download --data <folder>
    python scripts/research/trend_momentum_test.py run --data <folder>

``run`` first checks the simulation against cases whose answer is known.
"""

from __future__ import annotations

import argparse
import csv
import tomllib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
START, END = "2003-01-01", "2026-12-18"  # END is not included
HALVES = {"2005-15": ("2005-01-01", "2015-12-31"), "2016-26": ("2016-01-01", "2026-12-17")}
MARKETS = {"London": "LSE", "New York": "US"}
BUY = {"London": 0.0060, "New York": 0.00275}
SELL = {"London": 0.0010, "New York": 0.00275}
INDEX_BUY = {"London": 0.0010, "New York": 0.00275}
PRICE_INDEX = {"London": "^FTSE", "New York": "^GSPC"}
DIVIDENDS_BEFORE_CUKX = 0.036
LEFT_OUT = {"PCT"}  # three impossible tenfold jumps in its history
HOLD, KEEP, WINNERS = 10, 20, 10
VARIANTS = {
    "A. Trend and momentum": {"switch": False, "calm": False},
    "B. A + market switch": {"switch": True, "calm": False},
    "C. B without the most volatile": {"switch": True, "calm": True},
}


def universe() -> dict[str, tuple[str, str]]:
    out = {}
    for name in ("ftse100", "us"):
        with open(ROOT / "config" / "universes" / f"{name}.csv") as f:
            for r in csv.DictReader(line for line in f if not line.startswith("#")):
                out[r["yfinance"]] = (r["symbol"], r["market"])
    return out


def download(folder: Path) -> None:
    import yfinance as yf

    folder.mkdir(parents=True, exist_ok=True)
    tickers = [*universe(), "^FTSE", "^GSPC", "CUKX.L", "IVV"]
    d = yf.download(tickers, start=START, end=END, auto_adjust=False, threads=6, progress=False)
    d[["Adj Close", "Close", "Volume"]].to_pickle(folder / "prices.pkl")
    in_pounds = {}
    for t, (_, market) in universe().items():
        if market == "LSE":  # the screener takes no London line priced in another currency
            in_pounds[t] = yf.Ticker(t).fast_info["currency"] in ("GBp", "GBX", "GBP")
    pd.Series(in_pounds).to_pickle(folder / "in_pounds.pkl")
    print(f"{len(tickers)} series, {len(d)} days, in {folder}")


@dataclass
class Market:
    name: str
    days: pd.DatetimeIndex
    price: pd.DataFrame  # adjusted, carried over days without one
    score: pd.DataFrame  # NaN when not eligible
    volatility: pd.DataFrame
    index: pd.Series  # with dividends
    above: pd.Series  # the price index above its 200-session average


def percentile(x: pd.DataFrame) -> pd.DataFrame:
    return (x.rank(axis=1) - 1).div(x.notna().sum(axis=1) - 1, axis=0)


def load(folder: Path, name: str) -> Market:
    d = pd.read_pickle(folder / "prices.pkl")
    in_pounds = pd.read_pickle(folder / "in_pounds.pkl")
    code = MARKETS[name]
    names = {
        t: s
        for t, (s, m) in universe().items()
        if m == code and s not in LEFT_OUT and in_pounds.get(t, True)
    }
    adjusted, close, volume = (
        d[c][list(names)].rename(columns=names)["2004-01-01":]
        for c in ("Adj Close", "Close", "Volume")
    )
    seen = close.notna()
    open_days = seen.sum(axis=1) > 0.5 * seen.rolling(20, min_periods=1).max().sum(axis=1)
    adjusted, close, volume = (x[open_days] for x in (adjusted, close, volume))
    adjusted, close = adjusted.where(adjusted > 0), close.where(close > 0)
    with open(ROOT / "config" / "screener.toml", "rb") as f:
        limits = next(iter(tomllib.load(f)["markets"][code].values()))
    unit = 100 if code == "LSE" else 1  # Yahoo quotes London in pence
    traded = (close * volume / unit).rolling(60, min_periods=55).median()
    eligible = (
        close.notna()
        & (close.notna().rolling(252).sum() >= 247)
        & (close / unit >= limits["min_price"])
        & (traded >= limits["min_median_traded_value"])
    )
    a, c = adjusted.ffill(), close.ffill()
    momentum = a.shift(21) / a.shift(251) - 1
    short, long = c.rolling(50).mean(), c.rolling(200).mean()
    met = (c > long).astype(int) + (short > long).astype(int)
    trend = met * 1000 + ((c / long - 1) + (short / long - 1)) / 2  # conditions met first
    volatility = np.log(adjusted / adjusted.shift()).rolling(60, min_periods=55).std()
    eligible &= momentum.notna() & trend.notna() & volatility.notna()
    score = (percentile(momentum.where(eligible)) + percentile(trend.where(eligible))) / 2

    price_index = d["Close"][PRICE_INDEX[name]].dropna()
    if name == "London":
        fund = d["Adj Close"]["CUKX.L"].dropna()
        early = price_index[: fund.index[0]]
        years = (early.index - early.index[-1]).days / 365.25
        early = early * (1 + DIVIDENDS_BEFORE_CUKX) ** years
        index = pd.concat([early[:-1] / early.iloc[-1], fund / fund.iloc[0]])
    else:
        index = d["Adj Close"]["IVV"].dropna()
    above = price_index > price_index.rolling(200).mean()
    days = close.index
    return Market(
        name,
        days,
        a,
        score,
        volatility.where(eligible),
        index.reindex(days, method="ffill"),
        above.reindex(days, method="ffill").astype(bool),
    )


def choose(m: Market, day: int, held: list[str], switch: bool, calm: bool) -> list[str]:
    if switch and not m.above.iloc[day]:
        return []
    score = m.score.iloc[day].dropna()
    if calm:
        v = m.volatility.iloc[day][score.index]
        score = score[v <= v.quantile(0.75)]
    order = list(score.sort_values(ascending=False, kind="stable").index)
    kept = [s for s in held if s in order[:KEEP]]
    return kept + [s for s in order if s not in kept][: HOLD - len(kept)]


def simulate(m: Market, first: str, last: str, pick) -> tuple[pd.Series, dict]:
    """The account's value each day from 1.0 in cash. ``pick(day, held)`` names the shares
    to hold at equal weight, decided at a month's last close and traded at the next one."""
    price, names = m.price.to_numpy(), list(m.price.columns)
    at = {s: i for i, s in enumerate(names)}
    days = np.flatnonzero((m.days >= first) & (m.days <= last))
    cash, units, held, pending = 1.0, np.zeros(len(names)), [], None
    month = m.days.year * 12 + m.days.month
    if days[0] > 0:
        pending = pick(days[0] - 1, held)
    value, paid, traded, invested = [], 0.0, 0.0, 0
    buy, sell = BUY[m.name], SELL[m.name]
    for d in days:
        p = np.nan_to_num(price[d])
        if pending is not None:
            worth = units * p
            total = cash + worth.sum()
            target = np.zeros(len(names))
            idx = [at[s] for s in pending if p[at[s]] > 0]
            # The costs come out of the account: adjust the target until all is invested.
            spend = total
            for _ in range(50):
                target[:] = 0
                if idx:
                    target[idx] = spend / HOLD if len(idx) < HOLD else spend / len(idx)
                change = target - worth
                cost = buy * change.clip(min=0).sum() + sell * (-change).clip(min=0).sum()
                left = total - target.sum() - cost
                if abs(left) < 1e-13:
                    break
                spend += left
            units = np.divide(target, p, out=np.zeros_like(p), where=p > 0)
            cash, held = left, list(pending)
            paid += cost / total
            traded += np.abs(change).sum() / 2 / total
            pending = None
        value.append(cash + (units * p).sum())
        invested += bool(held)
        if d + 1 < len(m.days) and month[d + 1] != month[d]:
            pending = pick(d, held)
    years = (m.days[days[-1]] - m.days[days[0]]).days / 365.25
    stats = {"cost": paid / years, "turnover": traded / years, "invested": invested / len(days)}
    return pd.Series(value, index=m.days[days]), stats


def index_held(m: Market, first: str, last: str) -> pd.Series:
    s = m.index[first:last]
    return s / s.iloc[0] * (1 - INDEX_BUY[m.name])


def yearly(v: pd.Series) -> float:
    """From 1.0 before costs, so the first day's costs count."""
    return v.iloc[-1] ** (365.25 / (v.index[-1] - v.index[0]).days) - 1


def worst_fall(v: pd.Series) -> float:
    return float((v / v.cummax().clip(lower=1.0) - 1).min())


def lead_range(v: pd.Series, index: pd.Series, n: int = 4000) -> tuple[float, float]:
    """95% range of the yearly lead, from resampled 12-month blocks of monthly returns."""
    a, b = (np.log(x.resample("ME").last()).diff().dropna().to_numpy() for x in (v, index))
    rng, k = np.random.default_rng(1), len(a)
    starts = rng.integers(0, k, size=(n, -(-k // 12)))
    pick = ((starts[:, :, None] + np.arange(12)) % k).reshape(n, -1)[:, :k]
    lead = np.exp(12 * a[pick].mean(axis=1)) - np.exp(12 * b[pick].mean(axis=1))
    return tuple(np.percentile(lead, [2.5, 97.5]))


def without_winners(m: Market) -> tuple[Market, list[str]]:
    p = m.price
    growth = p.iloc[-1] / p.bfill().iloc[0]
    top = list(growth.sort_values(ascending=False).index[:WINNERS])
    rest = [s for s in p if s not in top]
    score = m.score[rest]  # the order is what matters, and leaving shares out keeps it
    return Market(m.name, m.days, p[rest], score, m.volatility[rest], m.index, m.above), top


def self_check(m: Market) -> None:
    """Cases whose answer is known."""
    first, last = HALVES["2016-26"]
    one = Market(m.name, m.days, m.index.to_frame("X"), None, None, m.index, m.above)
    global HOLD
    keep, HOLD = HOLD, 1
    v, s = simulate(one, first, last, lambda d, held: ["X"])
    HOLD = keep
    want = m.index[first:last] / m.index[first:last].iloc[0] / (1 + BUY[m.name])
    assert np.allclose(v, want, rtol=1e-9), "holding only the index must equal the index"
    v, s = simulate(m, first, last, lambda d, held: [])
    assert (v == 1).all() and s["cost"] == 0, "holding nothing must stay at 1.0"
    late = m.days[-400]
    cut = Market(m.name, m.days, m.price.copy(), m.score, m.volatility, m.index, m.above)
    cut.price.loc[m.days > late] *= 3
    a, b = (
        simulate(x, first, last, lambda d, h: choose(m, d, h, False, False))[0] for x in (m, cut)
    )
    assert np.allclose(a[:late], b[:late]), "later prices must not change earlier values"
    half = m.days.get_loc(m.days[m.days >= first][0])
    worst = pd.Series([1.2, 0.6, 0.9], index=m.days[half : half + 3])
    assert abs(worst_fall(worst) + 0.5) < 1e-12


def run(folder: Path) -> None:
    met: dict[tuple, bool] = {}
    beats_list: dict[tuple, bool] = {}
    for name in MARKETS:
        full = load(folder, name)
        self_check(full)
        cut, top = without_winners(full)
        for label, m in (("full list", full), ("without the 10 biggest winners", cut)):
            print(f"\n## {name}, {label}" + (f" ({', '.join(top)})" if m is cut else ""))
            rows: dict[str, dict] = {}
            for half, (first, last) in HALVES.items():
                ix = index_held(m, first, last)
                at = m.days.get_loc(m.days[m.days >= first][0]) - 1
                print(f"{half}: {m.score.iloc[at].notna().sum()} eligible at the start, "
                      f"{m.score.iloc[-1].notna().sum()} at the end of the data")  # fmt: skip
                rows.setdefault("Index, held", {})[half] = (ix, {}, None)
                every = simulate(m, first, last, lambda d, h, m=m: list(m.score.iloc[d].dropna().index))  # fmt: skip  # noqa: E501
                rows.setdefault("Whole list, equal weight", {})[half] = (*every, lead_range(every[0], ix))  # fmt: skip  # noqa: E501
                for v, kw in VARIANTS.items():
                    got = simulate(m, first, last, lambda d, h, kw=kw, m=m: choose(m, d, h, **kw))
                    rows.setdefault(v, {})[half] = (*got, lead_range(got[0], ix))
            print("held | " + " | ".join(
                f"{h}: a year, worst fall, £100 became, lead a year [range], cost, turnover, in shares"  # noqa: E501
                for h in HALVES))  # fmt: skip
            for what, by in rows.items():
                cells = []
                for half, (v, s, rng) in by.items():
                    ix = rows["Index, held"][half][0]
                    text = f"{yearly(v):+.1%}, {worst_fall(v):.1%}, £{100 * v.iloc[-1]:.0f}"
                    if s:
                        text += (
                            f", {yearly(v) - yearly(ix):+.1%} [{rng[0]:+.1%} to {rng[1]:+.1%}], "
                            f"{s['cost']:.1%}, {s['turnover']:.1f}x, {s['invested']:.0%}"
                        )
                    cells.append(text)
                print(f"{what} | " + " | ".join(cells))
            for v in VARIANTS:
                tests = []
                for half in HALVES:
                    mine, ix = rows[v][half][0], rows["Index, held"][half][0]
                    tests += [yearly(mine) > yearly(ix), worst_fall(mine) >= worst_fall(ix)]
                met[name, label, v] = all(tests)
                beats_list[name, label, v] = all(
                    yearly(rows[v][h][0]) > yearly(rows["Whole list, equal weight"][h][0])
                    for h in HALVES
                )
                words = [f"{h} {w}: {'yes' if t else 'NO'}" for (h, w), t in zip(
                    [(h, w) for h in HALVES for w in ("return", "fall")], tests, strict=True)]  # fmt: skip  # noqa: E501
                print(f"mark | {v} | {'MET' if all(tests) else 'not met'} | {'; '.join(words)} | "
                      f"beats the whole list in both halves: {beats_list[name, label, v]}")  # fmt: skip  # noqa: E501
    labels = ("full list", "without the 10 biggest winners")
    passes = [
        v
        for v in VARIANTS
        if all(met[n, x, v] for n in MARKETS for x in labels)
        and all(beats_list[n, "full list", v] for n in MARKETS)
    ]
    some = any(met[n, "full list", v] for n in MARKETS for v in VARIANTS)
    print("\nANSWER:", "PASSES " + str(passes) if passes else "CANNOT TELL" if some else "FAILS")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("what", choices=["download", "run"])
    p.add_argument("--data", type=Path, required=True)
    a = p.parse_args()
    (download if a.what == "download" else run)(a.data)


if __name__ == "__main__":
    main()
