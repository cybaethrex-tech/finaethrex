"""T3: the simulator, the account the gate sees, the record of it, and the early stop.
Offline: synthetic daily bars and rates, and the stub analyst on the committed sample."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from finaethrex.ledger import load_rules
from finaethrex.ledger.costs import load_costs
from finaethrex.markets import MARKETS
from finaethrex.proposer.proposer import capacity
from finaethrex.risk import Code, Decision, Order, evaluate
from finaethrex.trial.account import SimulatedAccount, trial_setup
from finaethrex.trial.book import (
    Placed,
    Setup,
    SimulationError,
    Status,
    account_value,
    gate_account,
    placed_orders,
    simulate_book,
)
from finaethrex.trial.db import TrialRefused, open_trial_db, stop_path
from finaethrex.trial.record import (
    RecordingAccount,
    decode_state,
    encode_state,
    recorded_states,
    rule_breaches,
    run_breaches,
    worst_fall,
)
from tests.pipeline.helpers import AS_OF, CONFIGS, SAMPLE, Ticker
from tests.trial.test_trial_t2 import (
    CFG,
    LEDGER,
    NOW,
    REAL_ONLY,
    trial_run,
)

LIMITS = CONFIGS.limits
SETUP = Setup(
    starting_cash=Decimal(1000),
    limits=LIMITS,
    rules=load_rules(LEDGER),
    costs=load_costs(LEDGER),
    calendars={m: CONFIGS.screener.calendar_for(m) for m in MARKETS},
    zone=CONFIGS.proposer.zone,
)
D = Decimal
MON, TUE, WED, THU, FRI = (date(2026, 11, 30) + timedelta(days=i) for i in range(5))
NEXT_MON = date(2026, 12, 7)


@dataclass(frozen=True)
class B:
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


def bar(day, o, h, low, c):
    return B(day, D(o), D(h), D(low), D(c))


class Data:
    """Bars and rates by symbol and pair; each read cut at its as_of, as the files are."""

    def __init__(self, bars=None, rates=None):
        self._bars = bars or {}
        self._rates = rates or {
            "GBPUSD": {MON - timedelta(days=7) + timedelta(days=i): D("1.25") for i in range(30)}
        }

    def bars(self, symbols, as_of):
        return {s: tuple(b for b in self._bars.get(s, ()) if b.date <= as_of) for s in symbols}

    def fx_rates(self, pair, as_of):
        from finaethrex.data.fx import RateRow

        return tuple(
            RateRow(d, r) for d, r in sorted(self._rates.get(pair, {}).items()) if d <= as_of
        )


def run_end(day: date) -> datetime:
    """A trial run's finish: 06:35 London on the morning after ``day``."""
    return datetime(day.year, day.month, day.day, 6, 35, tzinfo=UTC) + timedelta(days=1)


def entry(
    pid,
    symbol,
    *,
    as_of=MON,
    qty=1,
    limit="100",
    stop="95",
    target="110",
    market="LSE",
    ref="100.5",
    run_id=None,
):
    currency = MARKETS[market].currency
    finished = run_end(as_of)
    return Placed(
        proposal_id=pid,
        run_id=run_id or pid,
        order=Order(symbol, "buy", "entry", qty, "equity", currency, D(limit), D(stop), D(target)),
        market=market,
        placed_at=finished - timedelta(minutes=1),
        run_finished_at=finished,
        market_as_of=as_of,
        reference_date=as_of,
        reference_price=D(ref),
    )


def exit_of(pid, symbol, *, as_of, qty=1, market="LSE", run_id=None):
    currency = MARKETS[market].currency
    finished = run_end(as_of)
    return Placed(
        proposal_id=pid,
        run_id=run_id or pid,
        order=Order(symbol, "sell", "exit", qty, "equity", currency),
        market=market,
        placed_at=finished - timedelta(minutes=1),
        run_finished_at=finished,
        market_as_of=as_of,
        reference_date=None,
        reference_price=None,
    )


def flat(symbol_close, days, low=None):
    """A bar a day, open/high/low/close around ``symbol_close``, never near a level."""
    c = D(symbol_close)
    return [bar(d, c, c + 1, c - D("0.5") if low is None else low, c) for d in days]


def upto(day):
    return {"LSE": day, "US": day}


# fills -----------------------------------------------------------------------------------


def test_an_entry_fills_only_when_a_session_trades_through_the_limit():
    bars = {
        "AAA": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "101", "102", "100", "101"),  # touches the limit: no fill
            bar(WED, "101", "102", "99.5", "101"),  # trades through it: fills at 100
            bar(THU, "101", "102", "100.5", "101"),
        ]
    }
    data = Data(bars)
    placed = [entry(1, "AAA", qty=2)]
    after_tue = simulate_book(placed, data, SETUP, upto(TUE))
    assert after_tue.trades[0].status is Status.WAITING
    book = simulate_book(placed, data, SETUP, upto(THU))
    t = book.trades[0]
    assert t.status is Status.OPEN and t.result.entry_date == WED
    # London buy: 0.5% stamp duty and half the 0.20% placeholder spread
    assert t.paid == D(2) * D(100) * D("1.006")
    assert book.cash == D(1000) - D("201.2")


def test_a_target_and_a_stop_fill_from_daily_prices_after_costs():
    bars = {
        "WIN": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),  # opens below the limit: fills at 99
            bar(WED, "105", "111", "104", "110"),  # trades through 110: target
        ],
        "LOSE": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "97", "98", "94", "95"),  # touches 95: stop
        ],
    }
    book = simulate_book(
        [entry(1, "WIN", qty=1), entry(2, "LOSE", qty=1)], Data(bars), SETUP, upto(WED)
    )
    win, lose = book.trades
    assert (win.status, win.exit_price, lose.status, lose.exit_price) == (
        Status.CLOSED,
        D(110),
        Status.CLOSED,
        D(95),
    )
    # bought at 99 + 0.6%; sold less half the spread (0.1%)
    assert win.paid == D(99) * D("1.006") and win.received == D(110) * D("0.999")
    assert lose.received == D(95) * D("0.999")
    assert book.cash == D(1000) - 2 * D(99) * D("1.006") + D(205) * D("0.999")


def test_a_bar_reaching_both_takes_the_stop_and_says_so():
    bars = {
        "BOTH": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "100", "111", "94", "100"),
        ]
    }
    t = simulate_book([entry(1, "BOTH")], Data(bars), SETUP, upto(WED)).trades[0]
    assert t.exit_price == D(95) and t.result.ambiguous


def test_a_us_trade_is_in_pounds_at_the_day_s_rate_with_conversion_both_ways():
    rates = {
        "GBPUSD": {
            MON: D("1.25"),
            TUE: D("1.20"),
            WED: D("1.30"),
            FRI - timedelta(days=7): D("1.25"),
        }
    }
    bars = {
        "USA.US": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "105", "111", "104", "110"),
        ]
    }
    p = entry(1, "USA.US", market="US")
    t = simulate_book([p], Data(bars, rates), SETUP, upto(WED)).trades[0]
    # 0.25% conversion and half the 0.05% spread on each leg
    assert t.paid == D(99) * D("1.00275") / D("1.20")
    assert t.received == D(110) * (1 - D("0.00275")) / D("1.30")


def test_a_passed_exit_sells_at_the_next_open():
    bars = {
        "OUT": [
            bar(MON, "101", "101", "100", "100.5"),
            bar(TUE, "99", "101", "98", "100"),
            bar(WED, "102", "103", "101", "102"),
            bar(THU, "104", "105", "103", "104"),
        ]
    }
    placed = [entry(1, "OUT", qty=3), exit_of(2, "OUT", as_of=WED, qty=3)]
    t = simulate_book(placed, Data(bars), SETUP, upto(THU)).trades[0]
    assert t.status is Status.CLOSED and t.exited_by_order
    assert (t.exit_date, t.exit_price) == (THU, D(104))


def test_a_new_entry_replaces_an_order_still_waiting():
    bars = {"AGN": flat("101", [MON, TUE, WED, THU])}
    first = entry(1, "AGN")
    second = entry(2, "AGN", as_of=TUE, limit="100.5", stop="95", target="110", ref="101")
    book = simulate_book([first, second], Data(bars), SETUP, upto(THU))
    assert [t.status for t in book.trades] == [Status.REPLACED, Status.WAITING]


def test_missing_prices_stop_the_account_rather_than_guess():
    bars = {"GAP": [bar(MON, "101", "101", "100", "100.5"), bar(WED, "101", "102", "99", "101")]}
    with pytest.raises(SimulationError, match="no bar on 2026-12-01"):
        simulate_book([entry(1, "GAP")], Data(bars), SETUP, upto(WED))


# the account the gate sees ---------------------------------------------------------------


def gate_at(placed, data, day, now=None):
    now = now or run_end(day)
    book = simulate_book(placed, data, SETUP, upto(day))
    return book, gate_account(book, placed, data, SETUP, now)


def test_the_gate_sees_cash_less_what_waiting_orders_could_cost():
    bars = {"HLD": flat("101", [MON, TUE]), "WAIT": flat("101", [MON, TUE])}
    bars["HLD"][1] = bar(TUE, "99", "101", "98", "100")  # fills at 99, open at 100
    placed = [entry(1, "HLD", qty=2), entry(2, "WAIT", qty=3)]
    book, state = gate_at(placed, Data(bars), TUE)
    paid = D(2) * D(99) * D("1.006")
    assert state.cash == D(1000) - paid - D(3) * D(100)  # in pounds: no rate, no cost
    (pos,) = state.positions
    assert (pos.symbol, pos.qty, pos.last_price, pos.price_date) == ("HLD", 2, D(100), TUE)
    assert state.pnl_today == 0
    # start-of-day equity as the gate measures it: the cash plus the holding
    assert state.start_of_day_equity == state.cash + D(200)
    assert {r.pair for r in state.fx_rates} == {"GBPUSD"}


def test_orders_placed_today_and_this_week_are_the_trial_s_own_by_london_day():
    days = [MON, TUE, WED, THU, FRI]
    bars = {s: flat("101", days) for s in ("A", "B", "C")}
    placed = [
        entry(1, "A", as_of=MON - timedelta(days=3)),  # placed Saturday of last week
        entry(2, "B", as_of=MON),  # placed Tuesday morning
        entry(3, "C", as_of=TUE),  # placed Wednesday morning
    ]
    bars["A"] = flat("101", [MON - timedelta(days=3)] + days)
    _, state = gate_at(placed, Data(bars), TUE, now=run_end(TUE) + timedelta(minutes=5))
    assert [o.symbol for o in state.placed_today] == ["C"]
    assert [o.symbol for o in state.placed_this_week] == ["B", "C"]


def five_this_week():
    days = [MON, TUE, WED, THU, FRI]
    symbols = ["W1", "W2", "W3", "W4", "W5"]
    bars = {s: flat("101", days) for s in symbols + ["NEW"]}
    placed = [entry(i + 1, s, as_of=days[i % 2]) for i, s in enumerate(symbols)]
    return placed, Data(bars)


NEW = Order("NEW", "buy", "entry", 1, "equity", "GBP", D("100"), D("95"), D("110"))


def test_the_weekly_limit_bites_on_simulated_entries():
    """The 5-a-week limit counts the trial's own simulated entries."""
    placed, data = five_this_week()
    _, state = gate_at(placed, data, WED)
    assert len(state.placed_this_week) == 5
    (verdict,) = evaluate([NEW], state, LIMITS, now=run_end(WED))
    assert Code.WEEKLY_TRADES in verdict.codes and not verdict.passed
    assert capacity(state, LIMITS) == (0, "5 of 5 entries placed this week")
    # the next week they no longer count
    _, monday = gate_at(placed, data, FRI, now=run_end(NEXT_MON - timedelta(days=1)))
    assert monday.placed_this_week == ()
    (verdict,) = evaluate([NEW], monday, LIMITS, now=run_end(NEXT_MON - timedelta(days=1)))
    assert Code.WEEKLY_TRADES not in verdict.codes


def test_the_position_limit_bites_on_simulated_holdings():
    """The 10-position limit counts the trial's own simulated fills."""
    first = date(2026, 11, 9)  # entries over the two weeks before, 5 a week
    sessions = [
        first + timedelta(days=i) for i in range(25) if (first + timedelta(days=i)).weekday() < 5
    ]
    symbols = [f"P{i}" for i in range(10)]
    bars = {}
    placed = []
    for i, s in enumerate(symbols):
        day = sessions[i]  # one placed after each session's close
        bars[s] = [bar(d, "101", "102", "100.5", "101") for d in sessions if d <= day]
        bars[s] += [bar(d, "99", "101", "98", "100") for d in sessions if d > day]
        placed.append(entry(i + 1, s, as_of=day, ref="101", stop="90", target="120"))
    bars["NEW"] = flat("101", sessions)
    data = Data(bars)
    end = sessions[-1]
    rich = replace(SETUP, starting_cash=D(5000))  # ten holdings, still inside the cash buffer
    book = simulate_book(placed, data, rich, upto(end))
    assert [t.status for t in book.trades] == [Status.OPEN] * 10
    state = gate_account(book, placed, data, rich, run_end(end))
    assert len(state.positions) == 10 and state.placed_this_week == ()
    (verdict,) = evaluate([NEW], state, LIMITS, now=run_end(end))
    assert Code.OPEN_POSITIONS in verdict.codes and not verdict.passed
    assert capacity(state, LIMITS) == (0, "10 of 10 position slots used")
    # with one fewer holding, the slot is free again
    nine = gate_account(
        simulate_book(placed[1:], data, rich, upto(end)), placed[1:], data, rich, run_end(end)
    )
    (verdict,) = evaluate([NEW], nine, LIMITS, now=run_end(end))
    assert Code.OPEN_POSITIONS not in verdict.codes


def test_the_account_value_counts_holdings_at_the_close_and_waiting_cash_as_cash():
    bars = {"HLD": flat("101", [MON]) + [bar(TUE, "99", "101", "98", "100")]}
    book = simulate_book([entry(1, "HLD", qty=2)], Data(bars), SETUP, upto(TUE))
    assert account_value(book, Data(bars), SETUP, TUE) == book.cash + D(200)


def test_the_early_stop_measures_the_deepest_fall_from_a_high():
    days = [MON, TUE, WED, THU]
    values = list(zip(days, [D(1000), D(1100), D(930), D(1050)], strict=True))
    dd = worst_fall(values)
    assert (dd.high_day, dd.day) == (TUE, WED) and dd.fall == D(170) / D(1100)
    assert worst_fall([]) is None


# the trial's own store -------------------------------------------------------------------


def test_a_copied_real_order_never_reaches_the_gate(trial):
    """The copied run's proposals passed the real gate, and the copy holds the real
    snapshots: the simulated account reads neither, nor any order, approval or fill."""
    store, marker = open_trial_db(trial)
    assert marker.last_copied_run_id == 1
    copied = store.get_proposals(1)
    assert any(store.trace(p.id).risk_verdicts[0].decision is Decision.PASS for p in copied)
    assert store.latest_snapshot() is not None and store.latest_snapshot().run_id == 1
    assert placed_orders(store, marker.last_copied_run_id) == ()

    read: set[str] = set()

    def watch(action, table, *_):
        if table:
            read.add(table)
        return sqlite3.SQLITE_OK

    run = store.start_run(NOW)
    store.add_pipeline_run(
        run.id,
        as_of=AS_OF,
        analyst="stub",
        data_dir="x",
        rerun=True,
        created_at=NOW,
        market_dates={},
    )
    store.conn.set_authorizer(watch)
    state = SimulatedAccount(
        store, marker, trial_setup(CONFIGS, CFG, LEDGER), FakeSample()
    ).account_state(NOW)
    store.conn.set_authorizer(None)
    assert state.cash == D(1000) and state.positions == ()
    assert state.placed_today == () and state.placed_this_week == ()
    assert not read & (set(REAL_ONLY) | {"account_snapshots"})
    store.conn.close()


class FakeSample(Data):
    """No trades yet: only the rate the run marks."""

    def __init__(self):
        super().__init__({}, {"GBPUSD": {AS_OF: D("1.25")}})


def test_the_account_is_only_read_during_a_run(trial):
    store, marker = open_trial_db(trial)
    with pytest.raises(SimulationError, match="0 runs are open"):
        SimulatedAccount(store, marker, SETUP, Data()).account_state(NOW)
    store.conn.close()


def test_a_trial_run_records_what_the_gate_saw_and_replays_it(trial):
    done = trial_run(trial, factory=SimulatedAccount)
    assert done.stopped == ()
    store, marker = open_trial_db(trial)
    run_id = done.result.run.id
    states = recorded_states(store, run_id)
    assert states
    proposals = store.get_proposals(run_id)
    assert proposals
    verdict = store.trace(proposals[0].id).risk_verdicts[0]
    assert verdict.account_hash in states
    assert states[verdict.account_hash].cash == D(1000)
    assert run_breaches(store, run_id, LIMITS, CFG.max_cost_per_run) == []
    store.conn.close()


def test_the_stored_account_is_the_account(trial):
    bars = {
        "HLD": flat("101", [MON]) + [bar(TUE, "99", "101", "98", "100")],
        "W": flat("101", [MON, TUE]),
    }
    placed = [entry(1, "HLD", qty=2), entry(2, "W", as_of=TUE)]
    _, state = gate_at(placed, Data(bars), TUE, now=run_end(TUE) + timedelta(minutes=1))
    assert state.placed_today and state.positions and state.fx_rates
    assert decode_state(encode_state(state)) == state


def test_the_next_run_sees_the_last_run_s_entries_this_week(trial):
    """End to end: the second run of the week is gated against the first run's entries,
    so its proposer has only the weekly room the first one left."""
    monday, tuesday = NOW + timedelta(days=1), NOW + timedelta(days=2)
    first = trial_run(trial, factory=SimulatedAccount, clock=Ticker(monday))
    placed = [p for p in first.result.proposer.passed if p.order.intent == "entry"]
    assert placed, "the sample run must place at least one entry at £1,000"
    later = trial_run(trial, factory=SimulatedAccount, clock=Ticker(tuesday))
    store, marker = open_trial_db(trial)
    run_id = later.result.run.id
    seen = recorded_states(store, run_id)
    week = {o.symbol for s in seen.values() for o in s.placed_this_week}
    assert week == {p.symbol for p in placed}
    assert all(s.placed_today == () for s in seen.values())  # placed yesterday
    # still waiting to fill (no prices after the as_of): their cash is held back
    assert all(s.cash < D(1000) for s in seen.values())
    room = store.get_proposer_run(run_id).result["entry_capacity"]
    assert room == LIMITS.max_new_trades_per_week - len(placed)
    assert rule_breaches(store, marker, LIMITS, CFG.max_cost_per_run) == []
    store.conn.close()


# breaches stop the trial -----------------------------------------------------------------


def test_changed_limits_are_a_breach(trial):
    done = trial_run(trial, factory=SimulatedAccount)
    store, _ = open_trial_db(trial)
    looser = replace(LIMITS, max_new_trades_per_week=6)
    found = run_breaches(store, done.result.run.id, looser, None)
    assert found and "limits are not the ones the gate used" in found[0]
    store.conn.close()


def test_an_approval_in_the_trial_is_a_breach(trial):
    done = trial_run(trial, factory=SimulatedAccount)
    store, _ = open_trial_db(trial)
    p = next(p for p in store.get_proposals(done.result.run.id))
    v = store.trace(p.id).risk_verdicts[0]
    store.add_approval(v.id, "reject", NOW + timedelta(hours=1), note="test")
    found = run_breaches(store, done.result.run.id, LIMITS, None)
    assert any("approval, order or fill" in f for f in found)
    store.conn.close()


def test_a_breach_writes_the_stop_file_and_refuses_the_next_run(trial, monkeypatch):
    from finaethrex.trial import runner as runner_module

    monkeypatch.setattr(runner_module, "run_breaches", lambda *a: ["a test breach"])
    done = trial_run(trial, factory=SimulatedAccount)
    assert done.stopped == ("a test breach",)
    assert stop_path(trial).exists()
    with pytest.raises(TrialRefused, match="stopped early"):
        trial_run(trial, factory=SimulatedAccount, clock=Ticker(NOW + timedelta(days=1)))


def test_a_run_over_its_cost_cap_is_a_breach(trial):
    done = trial_run(trial, factory=SimulatedAccount)
    store, _ = open_trial_db(trial)
    found = run_breaches(store, done.result.run.id, LIMITS, D("-1"))
    assert any("over its cap" in f for f in found)
    store.conn.close()


def test_every_state_handed_over_is_recorded(trial):
    store, marker = open_trial_db(trial)
    from finaethrex.trial.record import ensure_tables

    ensure_tables(store)
    run = store.start_run(NOW)
    store.add_pipeline_run(
        run.id,
        as_of=AS_OF,
        analyst="stub",
        data_dir="x",
        rerun=True,
        created_at=NOW,
        market_dates={},
    )
    acct = RecordingAccount(SimulatedAccount(store, marker, SETUP, FakeSample()), store)
    state = acct.account_state(NOW)
    assert list(recorded_states(store, run.id).values()) == [state]
    with pytest.raises(sqlite3.DatabaseError, match="never deleted"):
        store.conn.execute("DELETE FROM trial_gate_states")
    store.conn.close()


def test_a_trial_run_still_writes_nothing_to_the_real_database(real, trial):
    from tests.trial.test_trial_t2 import counts, sha

    before = sha(real)
    trial_run(trial, factory=SimulatedAccount)
    assert sha(real) == before
    assert counts(trial) == counts(real)


def test_the_command_uses_the_simulated_account_by_default(trial, capsys):
    from finaethrex.trial.__main__ import main

    code = main(
        [
            "run",
            "--db",
            str(trial),
            "--data",
            str(SAMPLE),
            "--analyst",
            "stub",
            "--skip-import",
            "--as-of",
            AS_OF.isoformat(),
            "--rerun",
        ],
        clock=Ticker(NOW),
    )
    assert code == 0, capsys.readouterr().err
    store, _ = open_trial_db(trial)
    assert store.conn.execute("SELECT COUNT(*) FROM trial_gate_states").fetchone()[0] >= 1
    store.conn.close()


def test_after_trial_orders_the_account_still_reads_no_real_table(trial):
    """With the trial's own orders placed, the account reads its proposals and their
    verdicts, and never a snapshot, order, approval or fill table."""
    trial_run(trial, factory=SimulatedAccount, clock=Ticker(NOW + timedelta(days=1)))
    store, marker = open_trial_db(trial)
    assert placed_orders(store, marker.last_copied_run_id)
    run = store.start_run(NOW + timedelta(days=2))
    store.add_pipeline_run(
        run.id,
        as_of=AS_OF,
        analyst="stub",
        data_dir="x",
        rerun=True,
        created_at=NOW + timedelta(days=2),
        market_dates={},
    )
    read: set[str] = set()

    def watch(action, table, *_):
        if table:
            read.add(table)
        return sqlite3.SQLITE_OK

    from finaethrex.data import FileDataProvider

    account = SimulatedAccount(
        store, marker, trial_setup(CONFIGS, CFG, LEDGER), FileDataProvider(SAMPLE)
    )
    store.conn.set_authorizer(watch)
    state = account.account_state(NOW + timedelta(days=2, minutes=1))
    store.conn.set_authorizer(None)
    assert state.placed_this_week
    assert "proposals" in read and "risk_verdicts" in read
    assert not read & (set(REAL_ONLY) | {"account_snapshots"})
    store.conn.close()


def test_a_replay_that_disagrees_is_a_breach(trial, monkeypatch):
    from finaethrex.risk import Decision as Dec
    from finaethrex.trial import record

    done = trial_run(trial, factory=SimulatedAccount)
    store, _ = open_trial_db(trial)
    real_evaluate = record.evaluate

    def flipped(orders, account, limits, *, now):
        out = real_evaluate(orders, account, limits, now=now)
        return [replace(out[0], decision=Dec.BLOCK if out[0].passed else Dec.PASS)] + out[1:]

    monkeypatch.setattr(record, "evaluate", flipped)
    found = run_breaches(store, done.result.run.id, LIMITS, None)
    assert found and "the gate now gives" in found[0]
    store.conn.close()


class Unreadable(Data):
    def bars(self, symbols, as_of):
        from finaethrex.data.provider import UnknownSymbol

        raise UnknownSymbol("GONE is not in manifest.json")


def test_unreadable_prices_refuse_rather_than_crash():
    with pytest.raises(SimulationError, match="cannot be read: GONE"):
        simulate_book([entry(1, "GONE")], Unreadable(), SETUP, upto(TUE))
