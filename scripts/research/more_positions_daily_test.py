"""The more positions and daily decisions test (docs/design/more-positions-daily-test.md).

Research only: reads Yahoo prices into a folder you name, and touches no database, no
trial and no broker. Needs ``pip install -e ".[yfinance]"``.

    python scripts/research/more_positions_daily_test.py download --data <folder>
    python scripts/research/more_positions_daily_test.py check --data <folder>
    python scripts/research/more_positions_daily_test.py run --data <folder>

``check`` compares the simulation with the platform's own ledger and with cases whose
answer is known. It prints no result of any variant. ``run`` checks first.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[2] / "src"), str(Path(__file__).parent)]
import trend_momentum_test as tm  # noqa: E402

MARKETS = tm.MARKETS
SHARE = {"London": 0.7, "New York": 0.3}
WEIGHTS = {"momentum": 0.35, "trend": 0.25, "calm": 0.20}
LIMIT, ATR_DAYS, ATR_MULTIPLE, REWARD = 1.005, 14, 2, 2
MAX_LOSS, BUFFER, FOREIGN, BAD_DAY, DUST = 0.01, 0.20, 0.30, -0.03, 0.01


@dataclass(frozen=True)
class Plan:
    places: dict[str, int]
    size: float
    daily: bool
    life: int  # sessions an order lives
    longest: int  # sessions after the entry session
    weekly_cap: int | None


D = Plan({"London": 7, "New York": 3}, 0.08, False, 5, 63, 5)
FEW = Plan({"London": 3, "New York": 1}, 0.10, False, 5, 63, 5)
E = Plan({"London": 7, "New York": 3}, 0.08, True, 1, 5, None)
PLANS = {"D. More positions": D, "Few positions (comparison)": FEW, "E. Daily decisions": E}
VARIANTS = ("D. More positions", "E. Daily decisions")


def download(folder: Path) -> None:
    import yfinance as yf

    folder.mkdir(parents=True, exist_ok=True)
    names = tm.universe()
    tickers = [*names, "^FTSE", "^GSPC", "CUKX.L", "IVV", "GBPUSD=X"]
    d = yf.download(
        tickers, start=tm.START, end=tm.END, auto_adjust=False, threads=6, progress=False
    )
    d[["Adj Close", "Close", "Open", "High", "Low", "Volume"]].to_pickle(folder / "prices.pkl")
    pounds = {
        t: yf.Ticker(t).fast_info["currency"] in ("GBp", "GBX", "GBP")
        for t, (_, market) in names.items()
        if market == "LSE"
    }
    pd.Series(pounds).to_pickle(folder / "in_pounds.pkl")
    print(f"{len(tickers)} series, {len(d)} days, in {folder}")


@dataclass
class Side:
    """One market, on the days of both. Arrays are day by share."""

    name: str
    shares: list[str]
    session: np.ndarray  # the market was open
    o: np.ndarray
    h: np.ndarray
    low: np.ndarray
    c: np.ndarray  # NaN on a day without a price
    last: np.ndarray  # the last close, carried
    dividends: np.ndarray  # adjusted over plain close, carried
    atr: np.ndarray
    score: np.ndarray  # NaN when not eligible; carried over the market's closed days
    fx: np.ndarray  # pounds for one unit of the price's currency


def clean(o, h, low, c):
    """Impossible bars keep only their close (the design, "Bad bars")."""
    e = 1e-6
    least, most = np.minimum(o, c), np.maximum(o, c)
    bad = ~((o > 0) & (low > 0) & (least >= low * (1 - e)) & (most <= h * (1 + e)))
    bad |= (low < 0.6 * least) | (h > 1.67 * most)
    return tuple(x.where(~bad, c).where(c.notna()) for x in (o, h, low))


def load(folder: Path) -> tuple[pd.DatetimeIndex, dict[str, Side], dict[str, tm.Market]]:
    raw = pd.read_pickle(folder / "prices.pkl")
    markets = {name: tm.load(folder, name) for name in MARKETS}
    days = markets["London"].days.union(markets["New York"].days)
    rate = raw["Close"]["GBPUSD=X"].dropna().reindex(days, method="ffill")
    sides = {}
    for name, m in markets.items():
        ticker = {s: t for t, (s, k) in tm.universe().items() if k == MARKETS[name]}
        shares = list(m.price.columns)
        c, a, o, h, low = (
            raw[f][[ticker[s] for s in shares]].set_axis(shares, axis=1).loc[m.days]
            for f in ("Close", "Adj Close", "Open", "High", "Low")
        )
        c, a = c.where(c > 0), a.where(a > 0)
        o, h, low = clean(o, h, low, c)
        cf, af = c.ffill(), a.ffill()
        before = cf.shift()
        span = np.maximum(h - low, np.maximum((h - before).abs(), (low - before).abs()))
        atr = span.rolling(ATR_DAYS, min_periods=ATR_DAYS - 2).mean()
        ok = m.score.notna()
        short, long = cf.rolling(50).mean(), cf.rolling(200).mean()
        met = (cf > long).astype(int) + (short > long).astype(int)
        parts = {
            "momentum": af.shift(21) / af.shift(251) - 1,
            "trend": met * 1000 + ((cf / long - 1) + (short / long - 1)) / 2,
            "calm": -m.volatility,
        }
        score = sum(w * tm.percentile(parts[k].where(ok)) for k, w in WEIGHTS.items())
        on = lambda x, carry=False: x.reindex(days, method="ffill" if carry else None).to_numpy()  # noqa: E731
        sides[name] = Side(
            name, shares, days.isin(m.days), on(o), on(h), on(low), on(c), on(cf, True),
            on(af / cf, True), on(atr, True), on(score, True),
            (1 / rate).to_numpy() if name == "New York" else np.ones(len(days)),
        )  # fmt: skip
    return days, sides, markets


def simulate(days, sides, plan: Plan, first: str, last: str, book=None):
    """One account from 1.0 in cash. Returns its value each day and its figures."""
    span = np.flatnonzero((days >= first) & (days <= last))
    week = (days - pd.to_timedelta(days.dayofweek, unit="D")).to_numpy()
    cash, held, waiting = 1.0, {}, {}
    value, count, paid, entries = [], [], 0.0, 0

    def decide(d: int, equity: float, change: float) -> None:
        if change <= BAD_DAY:
            return
        picks = []
        for at, (name, s) in enumerate(sides.items()):
            if plan.daily and not s.session[d]:
                continue
            used = sum(k[0] == name for k in (*held, *waiting))
            row = s.score[d]
            order = [j for j in np.argsort(-np.nan_to_num(row, nan=-1), kind="stable")
                     if not np.isnan(row[j]) and (name, j) not in held
                     and (name, j) not in waiting]  # fmt: skip
            picks += [(r, at, name, j) for r, j in enumerate(order[: plan.places[name] - used])]
        placed = 0
        for _, _, name, j in sorted(picks):
            if plan.weekly_cap is not None and placed >= plan.weekly_cap:
                break
            s = sides[name]
            limit = s.last[d, j] * LIMIT
            stop = limit - ATR_MULTIPLE * s.atr[d, j]
            if not (np.isfinite(stop) and stop > 0):
                continue
            buy = tm.BUY[name]
            reserved = sum(w["most"] for w in waiting.values())
            room = [plan.size * equity, MAX_LOSS * equity / (1 - stop / limit),
                    (cash - reserved - BUFFER * equity) / (1 + buy)]  # fmt: skip
            if name == "New York":
                abroad = sum(p["units"] * s.last[d, k[1]] * s.fx[d]
                             for k, p in held.items() if k[0] == name)  # fmt: skip
                abroad += sum(w["most"] for k, w in waiting.items() if k[0] == name)
                room.append((FOREIGN * equity - abroad) / (1 + buy))
            pounds = min(room)
            if pounds < DUST * equity:
                continue
            waiting[name, j] = {
                "units": pounds / (limit * s.fx[d]), "limit": limit, "stop": stop,
                "target": limit + REWARD * (limit - stop), "left": plan.life,
                "most": pounds * (1 + buy), "decided": d,
            }  # fmt: skip
            placed += 1

    def leave(key, d: int, price: float, why: str) -> None:
        nonlocal cash, paid
        s, p = sides[key[0]], held.pop(key)
        j = key[1]
        gross = p["units"] * price * s.fx[d] * s.dividends[d, j] / p["dividends"]
        cost = gross * tm.SELL[key[0]]
        cash += gross - cost
        paid += cost / before
        if book is not None:
            book.append({**p, "key": key, "out": d, "exit": price, "why": why})

    def stop_or_target(p, s, d, j, gaps: bool, target: bool):
        o, h, low = s.o[d, j], s.h[d, j], s.low[d, j]
        if gaps and o <= p["stop"]:
            return o, "stop"
        if gaps and o > p["target"]:
            return o, "target"
        if low <= p["stop"]:
            return p["stop"], "stop"
        if target and h > p["target"]:
            return p["target"], "target"
        return None

    start = span[0] - 1
    decide(start, 1.0, 0.0)
    before = 1.0
    for d in span:
        for key in list(held):
            s, j = sides[key[0]], key[1]
            if not s.session[d]:
                continue
            p = held[key]
            p["age"] += 1
            if np.isnan(s.c[d, j]):
                continue
            hit = stop_or_target(p, s, d, j, True, True)
            if hit is None and p["age"] >= plan.longest:
                hit = (s.c[d, j], "time")
            if hit:
                leave(key, d, *hit)
        for key in list(waiting):
            s, j = sides[key[0]], key[1]
            if not s.session[d]:
                continue
            w = waiting[key]
            w["left"] -= 1
            o, low = s.o[d, j], s.low[d, j]
            if np.isnan(s.c[d, j]) or (o > w["stop"] and low >= w["limit"]):
                if w["left"] <= 0:
                    del waiting[key]
                continue
            del waiting[key]
            if o <= w["stop"]:
                continue
            price = min(o, w["limit"])
            gross = w["units"] * price * s.fx[d]
            cost = gross * tm.BUY[key[0]]
            cash -= gross + cost
            paid += cost / before
            entries += 1
            held[key] = {**w, "entry": price, "in": d, "age": 0, "dividends": s.dividends[d, j]}
            hit = stop_or_target(held[key], s, d, j, False, o < w["limit"])
            if hit:
                leave(key, d, *hit)
        equity = cash + sum(p["units"] * sides[k[0]].last[d, k[1]] * sides[k[0]].fx[d]
                            for k, p in held.items())  # fmt: skip
        assert cash > 0, "the account must never borrow"
        assert all(sum(k[0] == n for k in held) <= plan.places[n] for n in sides)
        value.append(equity)
        count.append(len(held))
        if d + 1 < len(days) and (plan.daily or week[d] != week[d - 1]):
            decide(d, equity, equity / before - 1)
        before = equity
    years = (days[span[-1]] - days[span[0]]).days / 365.25
    stats = {"trades": entries / years, "cost": paid / years, "held": np.mean(count),
             "eight": np.mean(np.array(count) >= 8)}  # fmt: skip
    return pd.Series(value, index=days[span]), stats


def in_pounds(days, sides, markets, name: str) -> pd.Series:
    """A market's index with dividends, in pounds."""
    s = markets[name].index.reindex(days, method="ffill")
    return s * sides[name].fx


def index_mix(days, sides, markets, first: str, last: str):
    alone = {}
    for name in MARKETS:
        s = in_pounds(days, sides, markets, name)[first:last]
        alone[name] = s / s.iloc[0] * (1 - tm.INDEX_BUY[name])
    return sum(SHARE[n] * alone[n] for n in MARKETS), alone


def whole_list(days, sides, markets, first: str, last: str) -> pd.Series:
    """Every eligible share, equal weight in each market, 70/30 reset monthly, after costs."""
    parts = {}
    for name, m in markets.items():
        fx = pd.Series(sides[name].fx, index=days)[m.days]
        mine = replace(m, price=m.price.mul(fx, axis=0))
        v, _ = tm.simulate(
            mine, first, last, lambda d, h, m=m: list(m.score.iloc[d].dropna().index)
        )
        parts[name] = v
    both = pd.DataFrame(parts).reindex(days[(days >= first) & (days <= last)]).ffill().fillna(1.0)
    pots, value, past = dict(SHARE), [], dict.fromkeys(SHARE, 1.0)
    month = both.index.month
    for i, (_, row) in enumerate(both.iterrows()):
        for n in pots:
            pots[n] *= row[n] / past[n]
        past = row
        if i and month[i] != month[i - 1]:
            total = sum(pots.values())
            moved = abs(pots["London"] - SHARE["London"] * total)
            more = "London" if pots["London"] < SHARE["London"] * total else "New York"
            less = "New York" if more == "London" else "London"
            total -= moved * (tm.BUY[more] + tm.SELL[less])
            pots = {n: w * total for n, w in SHARE.items()}
        value.append(sum(pots.values()))
    return pd.Series(value, index=both.index)


def without(sides, markets, top: dict[str, list[str]]):
    """Leave shares out. The percentiles keep the order, which is all that is used."""
    few, cut = {}, {}
    for n, s in sides.items():
        keep = [i for i, x in enumerate(s.shares) if x not in top[n]]
        names = [s.shares[i] for i in keep]
        arrays = {f: getattr(s, f)[:, keep]
                  for f in ("o", "h", "low", "c", "last", "dividends", "atr", "score")}  # fmt: skip
        few[n] = replace(s, shares=names, **arrays)
        m = markets[n]
        cut[n] = replace(m, price=m.price[names], score=m.score[names],
                         volatility=m.volatility[names])  # fmt: skip
    return few, cut


def check(days, sides, markets) -> None:
    from finaethrex.ledger import Rules, Terms
    from finaethrex.ledger import simulate as ledger
    from finaethrex.ledger.models import Costs
    from finaethrex.screener.config import load_config

    calendars = load_config(tm.ROOT / "config" / "screener.toml")
    dec = lambda x: Decimal(repr(round(float(x), 6)))  # noqa: E731
    for label, plan in PLANS.items():
        book: list[dict] = []
        v, s = simulate(days, sides, plan, "2025-01-02", "2026-12-17", book)
        same = skipped = 0
        for t in book:
            name, j = t["key"]
            side = sides[name]
            on = [i for i in range(t["decided"] + 1, len(days)) if side.session[i]][:80]
            if any(np.isnan(side.c[i, j]) for i in on[: on.index(t["out"]) + 1]):
                skipped += 1
                continue
            seen = t["decided"]  # the market's last session by then
            while np.isnan(side.c[seen, j]):
                seen -= 1
            bars = [SimpleNamespace(date=days[i].date(), open=dec(side.o[i, j]),
                                    high=dec(max(side.h[i, j], side.o[i, j], side.c[i, j])),
                                    low=dec(min(side.low[i, j], side.o[i, j], side.c[i, j])),
                                    close=dec(side.c[i, j]))
                    for i in [seen, *on] if not np.isnan(side.c[i, j])]  # fmt: skip
            asof = bars[0].date
            got = ledger(
                Terms(asof, bars[0].close, asof, bars[1].date,
                      dec(t["limit"]), dec(t["stop"]), dec(t["target"])),
                bars, calendars.calendar_for(MARKETS[name]), 
                Rules(plan.life, plan.longest, Decimal(1)),
                Costs(Decimal("0.6"), Decimal("0.1")), days[-1].date(),
            )  # fmt: skip
            if got.ended.value.startswith("not"):
                skipped += 1
                continue
            assert got.exit_date == days[t["out"]].date(), (label, side.shares[j], t, got)
            assert abs(float(got.entry_price) / t["entry"] - 1) < 1e-5, (side.shares[j], t, got)
            assert abs(float(got.exit_price) / t["exit"] - 1) < 1e-5, (side.shares[j], t, got)
            same += 1
        print(f"check | {label}: {same} trades the same as the platform's ledger, "
              f"{skipped} it could not judge")  # fmt: skip
        assert same > 20 and skipped < 0.2 * len(book)
        # Later prices must not change earlier values.
        cut = days.get_loc(days[days >= "2026-01-05"][0])
        later = {n: replace(x, **{f: np.where(np.arange(len(days))[:, None] > cut,
                                               getattr(x, f) * 3, getattr(x, f))
                                  for f in ("o", "h", "low", "c", "last", "atr", "score")})
                 for n, x in sides.items()}  # fmt: skip
        w, _ = simulate(days, later, plan, "2025-01-02", "2026-12-17")
        assert np.allclose(v[: days[cut]], w[: days[cut]], rtol=1e-12), "a look ahead"
    nothing = {n: replace(x, score=np.full_like(x.score, np.nan)) for n, x in sides.items()}
    v, s = simulate(days, nothing, D, *tm.HALVES["2016-26"])
    assert (v == 1).all() and s["cost"] == 0, "holding nothing must stay at 1.0"
    print("check | no look ahead; nothing held stays at 1.0")


def run(folder: Path) -> None:
    days, sides, markets = load(folder)
    check(days, sides, markets)
    top = {n: tm.without_winners(m)[1] for n, m in markets.items()}
    sets = {
        "full list": (sides, markets),
        "without each market's 10 biggest winners": without(sides, markets, top),
    }
    met, beats = {}, {}
    for label, (some, cut) in sets.items():
        print(f"\n## {label}")
        rows: dict[str, dict] = {}
        for half, (first, last) in tm.HALVES.items():
            mix, alone = index_mix(days, sides, markets, first, last)
            rows.setdefault("Index mix, held", {})[half] = (mix, None)
            for n, v in alone.items():
                rows.setdefault(f"  {n} index alone, in pounds", {})[half] = (v, None)
            rows.setdefault("Whole list", {})[half] = (
                whole_list(days, some, cut, first, last), None)  # fmt: skip
            for what, plan in PLANS.items():
                rows.setdefault(what, {})[half] = simulate(days, some, plan, first, last)
        print("held | half: a year, worst fall, £100 became; lead a year [95%], trades a year, "
              "trading cost a year, held on average, days with 8 or more")  # fmt: skip
        for what, by in rows.items():
            for half, (v, s) in by.items():
                text = f"{tm.yearly(v):+.1%}, {tm.worst_fall(v):.1%}, £{100 * v.iloc[-1]:.0f}"
                if s:
                    mix = rows["Index mix, held"][half][0]
                    low, high = tm.lead_range(v, mix)
                    text += (
                        f"; {tm.yearly(v) - tm.yearly(mix):+.1%} [{low:+.1%} to {high:+.1%}], "
                        f"{s['trades']:.0f}, {s['cost']:.1%}, {s['held']:.1f}, {s['eight']:.0%}"
                    )
                print(f"{what} | {half}: {text}")
        for v in VARIANTS:
            tests = {}
            for half in tm.HALVES:
                mine, mix = rows[v][half][0], rows["Index mix, held"][half][0]
                tests[f"{half} return"] = tm.yearly(mine) > tm.yearly(mix)
                tests[f"{half} fall"] = tm.worst_fall(mine) >= tm.worst_fall(mix)
            met[label, v] = all(tests.values())
            beats[label, v] = all(
                tm.yearly(rows[v][h][0]) > tm.yearly(rows["Whole list"][h][0]) for h in tm.HALVES
            )
            words = "; ".join(f"{k}: {'yes' if t else 'NO'}" for k, t in tests.items())
            print(f"mark | {v} | {'MET' if met[label, v] else 'not met'} | {words} | "
                  f"beats the whole list in both halves: {beats[label, v]}")  # fmt: skip
    print()
    full = "full list"
    for v in VARIANTS:
        passes = all(met[x, v] for x in sets) and beats[full, v]
        print(f"ANSWER | {v}:", "PASSES" if passes else "CANNOT TELL" if met[full, v] else "FAILS")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("what", choices=["download", "check", "run"])
    p.add_argument("--data", type=Path, required=True)
    a = p.parse_args()
    if a.what == "download":
        download(a.data)
    elif a.what == "check":
        check(*load(a.data))
    else:
        run(a.data)


if __name__ == "__main__":
    main()
