"""The weekly run, step by step, through the existing modules and the Store API.

Steps, in order (``STEPS``):

1. **start**: in one transaction, refuse if any run is still open, if as_of is after
   today in the proposer's market zone, if as_of is earlier
   than the as_of of the latest run that succeeded or recorded a snapshot (even with
   ``rerun``), or if a run
   for the same as_of has already succeeded (unless ``rerun``); otherwise start the run
   and record how it was started (as_of, live or stub analyst, data directory, rerun).
2. **universe**: load every instrument from the data provider, cut at as_of. Read the
   market corrections, the previous snapshot's markets and the markets held shares were
   bought in, once for the run, and screen each held share in its own market.
3. **screen**: screen it and record the result and the selected candidates.
4. **packs**: stamp each held position with its market (its latest correction, else
   the one the previous snapshot stored, else the one it was bought in, else the data
   source's; a disagreement, a market that does not fit or a data-source failure is
   noted and listed on Home, never fails the run) and mark it at its last close on or
   before its market's date, flagging it stale when that close is older than the
   screener's staleness limit on its market's calendar. A holding the data source
   prices in another currency than it is held in is left unpriced (counted as zero, not
   reviewed), noted and listed on Home; it never fails the run. Mark the exchange rate
   for each currency other than the base that the universe or a holding uses, flagging
   it stale when it is older than ``max_rate_age_weekdays`` (a risk limit: the gate ages
   the same rate again at each later check). Build an evidence pack, cut at its market's
   date, for each held position that is not stale and has a market, then each selected
   candidate, the markets interleaved.
5. **analyst**: run the analyst over them (two agreeing calls per symbol).
6. **snapshot**: record the account for this run: cash, and the positions as marked and
   stamped in the packs step. Its equity is the equity used for risk: a stale or
   unpriced holding keeps its last known price, for display, but counts as zero, and a
   holding in another currency is recorded but left out (it cannot be valued without
   FX). Taken before the proposer so it sizes against current prices, and so nothing
   that can fail runs after proposals are written except finish.
7. **proposer**: size, price, gate and log the proposals.
8. **finish**: mark the run succeeded.

If a step raises, the run is finished as failed with the step and the error recorded
(``Store.fail_run``), and nothing after it runs. Every step before the proposer writes
no proposals, and the proposer writes its proposals in one transaction, so a run that
fails at any step up to and including the proposer has none. Only a failure to finish
can leave proposals in a failed run, and the database refuses to approve a proposal
from an analysis unless its run succeeded (migration 0006).

Nothing here reads the system clock: ``clock`` is passed in.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from finaethrex.account import AccountProvider
from finaethrex.analyst import AnalystConfig, LLMClient, RunSummary, Subject, run_analyst
from finaethrex.analyst import load_config as load_analyst_config
from finaethrex.analyst.stub import STUB_MODEL, StubClient, stub_config
from finaethrex.data import (
    DataProvider,
    apply_holding_markets,
    build_subjects,
    held_currencies,
    held_currency_mismatches,
    holding_markets,
    mark_to_market,
    marking_notes,
    own_markets,
)
from finaethrex.data.fx import FxRate, MissingRate, mark_rates
from finaethrex.data.provider import DataError, UnknownSymbol
from finaethrex.markets import BASE_MARKET, MARKETS, market_date
from finaethrex.pipeline.config import PipelineConfig, load_pipeline_config
from finaethrex.proposer import ProposerConfig, ProposerSummary, propose
from finaethrex.proposer import load_config as load_proposer_config
from finaethrex.risk import ExchangeRate, Position, RiskLimits, equity_for_risk, load_limits
from finaethrex.risk.fx import conversions
from finaethrex.screener import (
    Instrument,
    ScreenerConfig,
    ScreenResult,
    TradingCalendar,
    record_screen,
    screen,
    thin_market_notes,
)
from finaethrex.screener import load_config as load_screener_config
from finaethrex.store import AccountSnapshot, Run, RunStatus, Store

STEPS = ("universe", "screen", "packs", "analyst", "snapshot", "proposer", "finish")
ANALYSTS = ("live", "stub")
MAX_ERROR_CHARS = 2000

logger = logging.getLogger(__name__)


class PipelineRefused(Exception):
    """The pipeline would not start. Nothing was written."""


class StepFailed(Exception):
    """A step raised. The run has been finished as failed with the step and error."""

    def __init__(self, run: Run, step: str, error: str) -> None:
        super().__init__(f"run {run.id} failed at step {step}: {error}")
        self.run = run
        self.step = step
        self.error = error


class FailureNotRecorded(Exception):
    """A step raised, and recording that failure raised too (a lock timeout, say). The
    run is still open; both errors are kept here and logged."""

    def __init__(self, run_id: int, step: str, error: str, record_error: str) -> None:
        super().__init__(
            f"run {run_id} failed at step {step}: {error}. Recording the failure also "
            f"failed: {record_error}. The run is still open: close it with "
            f"`python -m finaethrex.pipeline abandon --run {run_id} --db ...`"
        )
        self.run_id = run_id
        self.step = step
        self.error = error
        self.record_error = record_error


@dataclass(frozen=True)
class Configs:
    screener: ScreenerConfig
    analyst: AnalystConfig
    proposer: ProposerConfig
    limits: RiskLimits
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)

    @classmethod
    def load(cls, config_dir: str | Path) -> Configs:
        folder = Path(config_dir)
        limits = load_limits(folder / "risk_limits.toml")
        return cls(
            screener=load_screener_config(folder / "screener.toml"),
            analyst=load_analyst_config(folder / "analyst.toml"),
            proposer=load_proposer_config(folder / "proposer.toml", limits),
            limits=limits,
            pipeline=load_pipeline_config(folder / "pipeline.toml"),
        )

    @property
    def calendar(self) -> TradingCalendar:
        return TradingCalendar(self.screener.lse_holidays)


@dataclass
class WeeklyResult:
    run: Run
    universe: tuple[Instrument, ...] = ()
    screen: ScreenResult | None = None
    subjects: tuple[Subject, ...] = ()
    held: tuple[Position, ...] = ()  # held positions marked at as_of, stale ones flagged
    markets: dict[str, str | None] = field(default_factory=dict)  # each holding's market
    # Read once, in the universe step, and used by every later step of the run: the
    # market corrections, the previous snapshot's markets, and the markets held shares
    # were bought in. A correction recorded during the run applies from the next one.
    corrections: dict[str, str] = field(default_factory=dict)
    stored_markets: dict[str, str | None] = field(default_factory=dict)
    bought_markets: dict[str, str] = field(default_factory=dict)
    rates: dict[str, FxRate | MissingRate] = field(default_factory=dict)  # by currency
    analyst: RunSummary | None = None
    snapshot: AccountSnapshot | None = None
    proposer: ProposerSummary | None = None
    as_of: date | None = None  # the run's date: London's
    market_dates: dict[str, date] = field(default_factory=dict)  # other markets than London
    notes: tuple[str, ...] = ()  # anything about how the run read its data, for the report


def default_as_of(today: date, calendar: TradingCalendar) -> date:
    """The last trading day strictly before ``today`` on the screener's calendar: on a
    trading day, today's bars are not in the data until after the close."""
    return calendar.window_start(today - timedelta(days=1), 1)


def day_text(day: date) -> str:
    return f"{day.day} {day:%b %Y}"  # 27 Nov 2026


def check_trading_day(as_of: date, calendar: TradingCalendar) -> None:
    """Raise PipelineRefused if ``as_of`` is a weekend or a listed holiday."""
    if calendar.is_trading_day(as_of):
        return
    why = f"it is a {as_of:%A}" if as_of.weekday() >= 5 else "it is a listed market holiday"
    raise PipelineRefused(f"{day_text(as_of)} is not a trading day: {why}")


def check_as_of_prices(
    universe: tuple[Instrument, ...] | list[Instrument],
    as_of: date,
    calendar: TradingCalendar,
    min_pct: Decimal,
    *,
    market: str = BASE_MARKET,
) -> None:
    """Raise PipelineRefused unless ``as_of`` is a trading day and at least ``min_pct``
    percent of ``universe`` has a bar dated exactly ``as_of``."""
    check_trading_day(as_of, calendar)
    total = len(universe)
    priced = sum(1 for i in universe if i.bars and i.bars[-1].date == as_of)
    if total == 0 or Decimal(priced) * 100 < min_pct * total:
        which = "prices" if market == BASE_MARKET else f"{market} prices"
        raise PipelineRefused(
            f"{which} for {day_text(as_of)} are not in the data yet: {priced} of {total} "
            f"symbols have a bar for that date (at least {min_pct}% needed)"
        )


def check_prices_by_market(
    universe: tuple[Instrument, ...] | list[Instrument],
    dates: Mapping[str, date],
    calendars: Mapping[str, TradingCalendar],
    min_pct: Decimal,
) -> None:
    """:func:`check_as_of_prices` for each market on its own date: one market's shares
    never make up for another's missing prices. London is always checked; another
    market only when the universe has shares in it."""
    by_market: dict[str, list[Instrument]] = {BASE_MARKET: []}
    for instrument in universe:
        by_market.setdefault(instrument.market, []).append(instrument)
    for market, instruments in sorted(by_market.items(), key=lambda kv: kv[0] != BASE_MARKET):
        if market not in dates:
            continue  # an unknown market: its shares are bad data in the screen step
        check_as_of_prices(instruments, dates[market], calendars[market], min_pct, market=market)


def market_dates(
    as_of: date, configs: Configs, now: datetime, kept: Mapping[str, date] | None
) -> dict[str, date]:
    """The date each market other than London is read as of in a run for ``as_of``:
    ``kept`` (an earlier run's, for a rerun) when there is one, else worked out now. An
    earlier run recorded before markets had their own dates kept none: its rerun reads
    London's date only, as it did, and never picks up a date it did not have."""
    if kept is not None:
        return dict(kept)
    return {
        m: market_date(m, as_of, configs.screener.calendar_for(m), now)
        for m in MARKETS
        if m != BASE_MARKET
    }


def describe_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    return text if len(text) <= MAX_ERROR_CHARS else text[: MAX_ERROR_CHARS - 1] + "…"


def check_can_start(store: Store, as_of: date, *, rerun: bool, today: date) -> None:
    """Raise PipelineRefused if a run is still open, if as_of is after ``today`` (the
    market day in the proposer's zone: the proposer would refuse it, but only after the
    snapshot step, and that snapshot would then block every run until the date came),
    if as_of is earlier than the as_of
    of the latest run that succeeded or recorded a snapshot (``rerun`` does not override
    this: a backdated run would write a snapshot and proposals priced from old data that
    look current), or (without ``rerun``) a run for this as_of has already succeeded."""
    open_runs = store.open_runs()
    if open_runs:
        ids = ", ".join(str(r.id) for r in open_runs)
        raise PipelineRefused(
            f"run {ids} is still open. If it is not running any more, close it with "
            f"`python -m finaethrex.pipeline abandon --run {open_runs[0].id} --db ...`"
        )
    if as_of > today:
        raise PipelineRefused(f"as_of {as_of} is after today, {today}: there is no data for it yet")
    latest = store.latest_priced_as_of()
    if latest is not None and as_of < latest[0]:
        raise PipelineRefused(
            f"as_of {as_of} is earlier than {latest[0]}, the as_of of run {latest[1]}, "
            "which priced the account (it succeeded or recorded a snapshot). A backdated "
            "run would price the account snapshot and its proposals from old data, so it "
            "is refused even with --rerun"
        )
    done = store.succeeded_runs_for(as_of)
    if done and not rerun:
        raise PipelineRefused(
            f"run {done[-1].id} already succeeded for as_of {as_of}; pass --rerun to run again"
        )


class WeeklyRun:
    """One weekly run. Each step is a method named after it, called in ``STEPS`` order."""

    def __init__(
        self,
        store: Store,
        provider: DataProvider,
        llm: LLMClient,
        configs: Configs,
        account: AccountProvider,
        *,
        as_of: date,
        analyst: str,
        clock: Callable[[], datetime],
        max_cost: Decimal | None = None,
        own_runs_after: int | None = None,
    ) -> None:
        self.store = store
        self.max_cost = max_cost  # the analyst's optional cost cap (analyst.run_analyst)
        # A trial database (finaethrex.trial) is a copy of the real one: runs up to this
        # id are the real account's, so their snapshots, fills and market corrections are
        # never read as this account's holdings.
        self.own_runs_after = own_runs_after
        self.provider = provider
        self.llm = llm
        self.configs = configs
        self.account = account
        self.as_of = as_of
        self.analyst_kind = analyst
        self.analyst_config = stub_config(configs.analyst) if analyst == "stub" else configs.analyst
        self.clock = clock
        self.result: WeeklyResult | None = None
        self.preloaded: tuple[Instrument, ...] | None = None
        self.market_dates: dict[str, date] = {}  # set when the run starts
        self.notes: tuple[str, ...] = ()

    @property
    def run_id(self) -> int:
        return self.result.run.id

    def universe(self) -> None:
        if self.preloaded is not None:  # loaded and checked before the run started
            universe = self.preloaded
        else:
            universe = self.provider.universe(self.as_of, market_dates=self.market_dates)
        # Each held share is screened in its own market (a correction, else the stored
        # market, else the one it was bought in): if the screener picks it, it is then
        # reviewed and sold in the holding's market. Read once for the whole run.
        previous = self.store.latest_snapshot()
        if self.own_runs_after is None:
            self.result.corrections = self.store.market_corrections()
            self.result.bought_markets = self.store.bought_markets()
        else:  # a trial: no real fills or corrections, and only its own snapshots
            if previous is not None and (
                previous.run_id is None or previous.run_id <= self.own_runs_after
            ):
                previous = None
            self.result.corrections = {}
            self.result.bought_markets = {}
        self.result.stored_markets = {} if previous is None else dict(previous.markets)
        own = own_markets(
            set(self.result.stored_markets) | set(self.result.bought_markets),
            self.result.stored_markets,
            self.result.corrections,
            self.result.bought_markets,
        )
        self.result.universe, notes = apply_holding_markets(universe, own)
        self.result.notes += notes

    def screen(self) -> None:
        result = screen(
            self.result.universe,
            self.as_of,
            self.configs.screener,
            market_dates=self.market_dates,
        )
        record_screen(self.store, self.run_id, result, self.clock())
        self.result.screen = result
        self.result.notes += thin_market_notes(result)

    def packs(self) -> None:
        state = self.account.account_state(self.clock())
        # A holding the data source prices in another currency than it is held in is
        # left unpriced by mark_to_market (counted as zero, not reviewed), noted, and
        # listed on Home; it never fails the run (owner, 2026-12-08: as PR #13).
        # Each holding's currency is looked up once, so every use below agrees.
        currencies = held_currencies(state.positions, self.provider)
        mismatched = held_currency_mismatches(state.positions, currencies)
        unfit: dict[str, str] = {}
        # Each holding keeps its own market (correction, stored, bought: as read in the
        # universe step); only one without is stamped from the data source. Nothing
        # here fails the run: a disputed or unfit market is noted and listed on Home.
        # Stamped first: each holding is marked at its market's date and calendar.
        self.result.markets, notes, issues = holding_markets(
            state.positions,
            self.provider,
            self.result.stored_markets,
            corrections=self.result.corrections,
            bought=self.result.bought_markets,
            mismatched=mismatched,
            on_unfit=unfit.__setitem__,
        )
        held_in = {p.symbol: p.currency for p in state.positions}
        for symbol, market in unfit.items():
            mismatched[symbol] += (
                f". Its market ({market}) cannot be recorded while it is held in "
                f"{held_in[symbol]}, so it is stored without one; a manual exit is not "
                "blocked by that"
            )
        calendars = {m: self.configs.screener.calendar_for(m) for m in MARKETS}
        held = mark_to_market(
            state.positions,
            self.provider,
            self.as_of,
            calendars,
            markets=self.result.markets,
            market_dates=self.market_dates,
            max_stale=self.configs.screener.eligibility.max_stale_trading_days,
            currencies=currencies,
        )
        # A holding the data source failed on is unpriced (one bad holding never fails
        # the run, PR #13): keep the error itself in a note.
        for p in held:
            exc = currencies[p.symbol]
            if p.price_date is None and isinstance(exc, DataError):
                if not isinstance(exc, UnknownSymbol):
                    notes += (
                        f"{p.symbol}: the data source failed on it ({exc}), so it is "
                        "unpriced and counted as zero",
                    )
        # Every holding left without a market, stale ones too, as Home lists them.
        # A currency mismatch is noted on its own (its market may be unrecordable).
        unmarked = sorted(
            {
                p.symbol
                for p in held
                if self.result.markets[p.symbol] is None and p.symbol not in mismatched
            }
        )
        notes += tuple(detail for _, detail in sorted(mismatched.items()))
        notes += marking_notes(self.result.markets, calendars)
        self.result.notes += notes + tuple(
            f"{symbol} has no recorded market, so it is not reviewed; it can still be "
            "exited by hand"
            for symbol in unmarked
        )
        self.result.held = held
        self.result.rates = mark_rates(
            self.provider,
            self.configs.limits.base_currency,
            [i.currency for i in self.result.universe] + [p.currency for p in held],
            self.as_of,
            max_age=self.configs.limits.max_rate_age_weekdays,
        )
        # A stale holding is not sent to the analyst: its view would rest on old
        # prices. It is listed under Needs attention from the snapshot instead.
        skipped: list[str] = []

        def skip(symbol: str, why: str) -> None:
            issues[symbol] = why
            skipped.append(why)

        self.result.subjects = build_subjects(
            self.store,
            self.run_id,
            self.provider,
            self.as_of,
            [p for p in held if not p.stale],
            markets=self.result.markets,
            market_dates=self.market_dates,
            clock=self.clock,
            on_skip=skip,
            on_drop=lambda symbol, why: skipped.append(why),  # a note; never fails the run
            unreviewed=[p.symbol for p in held if p.stale],  # not analysed as new either
        )
        self.result.notes += tuple(skipped)
        now = self.clock()
        for symbol, detail in sorted(issues.items()):
            self.store.add_holding_market_issue(self.run_id, symbol, detail, now)
        for symbol, detail in sorted(mismatched.items()):
            self.store.add_holding_market_issue(self.run_id, symbol, detail, now, kind="currency")

    def analyst(self) -> None:
        self.result.analyst = run_analyst(
            self.store,
            self.run_id,
            self.result.subjects,
            self.llm,
            self.analyst_config,
            clock=self.clock,
            max_cost=self.max_cost,
        )

    def snapshot(self) -> None:
        now = self.clock()
        state = self.account.account_state(now)
        currency = self.configs.limits.base_currency
        positions = self.result.held  # marked once, in the packs step
        if sorted(p.symbol for p in positions) != sorted(p.symbol for p in state.positions):
            raise ValueError("the held positions changed between the packs and snapshot steps")
        # The rates the equity is counted with go with the snapshot: those the gate
        # takes as fresh now. A later approval re-checks against the same rate, aged to
        # the time of that check. A holding whose rate is not here counted as zero.
        marked_rates = tuple(
            ExchangeRate(r.pair, r.rate, r.date)
            for r in self.result.rates.values()
            if isinstance(r, FxRate)
        )
        convs, _ = conversions(marked_rates, self.configs.limits, now)
        rates = tuple(r for r in marked_rates if r.pair[3:] in convs)
        # The equity used for risk, as the gate measures it (risk.fx): a stale holding,
        # or one in a currency without a fresh rate, counts as zero; one with a fresh
        # rate counts at the least it would fetch. All are recorded and can be exited.
        marked = replace(state, positions=positions, fx_rates=rates)
        equity = equity_for_risk(marked, self.configs.limits, now)
        self.result.snapshot = self.store.add_snapshot(
            taken_at=now,
            currency=currency,
            cash=state.cash,
            equity=equity,
            positions=positions,
            markets=self.result.markets,
            run_id=self.run_id,
            fx_rates=rates,
        )

    def proposer(self) -> None:
        now = self.clock()
        state = self.account.account_state(now)
        symbols = [s.pack.symbol for s in self.result.subjects]
        self.result.proposer = propose(
            self.store,
            self.run_id,
            self.provider.bars(symbols, self.as_of),
            state,
            self.configs.limits,
            self.configs.proposer,
            {m: self.configs.screener.calendar_for(m) for m in MARKETS},
            self.as_of,
            market_dates=self.market_dates,
            now=now,
        )
        # Run-level warnings (a market's stale holiday list): printed with the run's notes.
        self.result.notes += self.result.proposer.warnings

    def finish(self) -> None:
        self.result.run = self.store.finish_run(self.run_id, RunStatus.SUCCEEDED, self.clock())

    def check_data(self, today: date) -> None:
        """Before anything is written: refuse a future as_of, a day that is not a
        trading day, and a day whose prices are not in the data yet. A data source
        that cannot be read is left to fail the universe step, where it is recorded."""
        if self.as_of > today:
            raise PipelineRefused(
                f"as_of {self.as_of} is after today, {today}: there is no data for it yet"
            )
        check_trading_day(self.as_of, self.configs.calendar)
        try:
            universe = tuple(self.provider.universe(self.as_of, market_dates=self.market_dates))
        except Exception as exc:
            logger.info("data not loaded before start (%s): the universe step will fail", exc)
            return
        check_prices_by_market(
            universe,
            {BASE_MARKET: self.as_of, **self.market_dates},
            {m: self.configs.screener.calendar_for(m) for m in MARKETS},
            self.configs.pipeline.min_as_of_coverage_pct,
        )
        self.preloaded = universe

    def start(self, *, data_dir: str, rerun: bool) -> Run:
        now = self.clock()
        today = now.astimezone(self.configs.proposer.zone).date()
        kept = self.store.market_dates_for(self.as_of) if rerun else None
        self.market_dates = market_dates(self.as_of, self.configs, now, kept)
        self.notes = (
            (
                "rerun of a run recorded before markets had their own dates: London's "
                f"date only ({self.as_of:%d %b %Y}), as the original read",
            )
            if kept == {}
            else ()
        )
        self.check_data(today)
        with self.store.transaction():
            check_can_start(self.store, self.as_of, rerun=rerun, today=today)
            run = self.store.start_run(now)
            self.store.add_pipeline_run(
                run.id,
                as_of=self.as_of,
                analyst=self.analyst_kind,
                data_dir=data_dir,
                rerun=rerun,
                created_at=self.clock(),
                market_dates=self.market_dates,
            )
        self.result = WeeklyResult(
            run=run, as_of=self.as_of, market_dates=self.market_dates, notes=self.notes
        )
        return run

    def execute(self) -> WeeklyResult:
        for step in STEPS:
            try:
                getattr(self, step)()
            except Exception as exc:
                error = describe_error(exc)
                logger.error("run %s failed at step %s: %s", self.run_id, step, error)
                try:
                    run = self.store.fail_run(self.run_id, step=step, error=error, at=self.clock())
                except Exception as record_exc:
                    record_error = describe_error(record_exc)
                    logger.error(
                        "run %s: recording the failure failed: %s", self.run_id, record_error
                    )
                    raise FailureNotRecorded(self.run_id, step, error, record_error) from exc
                self.result.run = run
                raise StepFailed(run, step, error) from exc
        return self.result


def run_weekly(
    store: Store,
    provider: DataProvider,
    llm: LLMClient,
    configs: Configs,
    account: AccountProvider,
    *,
    as_of: date,
    analyst: str,
    data_dir: str,
    rerun: bool = False,
    clock: Callable[[], datetime],
    max_cost: Decimal | None = None,
    own_runs_after: int | None = None,
) -> WeeklyResult:
    """Run one weekly cycle. Raises PipelineRefused (nothing written) or StepFailed (the
    run is recorded as failed). Returns the result of a run that succeeded."""
    if analyst not in ANALYSTS:
        raise PipelineRefused(f"analyst must be one of {', '.join(ANALYSTS)}, got {analyst!r}")
    is_stub = isinstance(llm, StubClient)
    if (analyst == "stub") != is_stub:
        raise PipelineRefused(
            f"analyst {analyst!r} does not match the client ({type(llm).__name__}): "
            f"the stub must always be recorded as {STUB_MODEL!r}"
        )
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise PipelineRefused("as_of must be a date")
    weekly = WeeklyRun(
        store,
        provider,
        llm,
        configs,
        account,
        as_of=as_of,
        analyst=analyst,
        clock=clock,
        max_cost=max_cost,
        own_runs_after=own_runs_after,
    )
    weekly.start(data_dir=data_dir, rerun=rerun)
    return weekly.execute()


def abandon(store: Store, run_id: int, *, reason: str, clock: Callable[[], datetime]) -> Run:
    """Close a run left open (e.g. by a crash) as failed, with step "abandoned".

    Refuses (StoreError) a run that is not open: a run that has succeeded or failed is
    never changed. The database enforces this too."""
    return store.fail_run(run_id, step="abandoned", error=reason, at=clock())
