# Outcome ledger, benchmarks and the outcomes view

Status: **approved** by the owner on 8 December 2026 (decisions A to L, section 11), with
changes to B, F and G and two additions, K and L, all folded in below. Revised after two
review rounds:
- round 1: start day, touch rules, split check, benchmark window, cash rates, the
  baseline's config, guarding;
- round 2: no fill on a session that opened before the run, avoid calls judged before
  costs, twins dropped together, costs moved to L3, config decoding;
- round 4: pairs dropped when either half fails, every baseline candidate checked for
  revised prices, unfinished runs, the cache key, duck typing for `price_entry`.
Source: audit of 8 December 2026, Top 10 items 1 to 3, and its sections on track record
and benchmarks.

The platform cannot yet say whether its ideas are any good: nothing fills, and there is
no benchmark. This design adds three read-only measurements:

1. **Outcome ledger**: what each proposal would have done had it been placed, and the
   same for every candidate the screener selected (the screener-only baseline, K).
2. **Benchmarks**: a FTSE 100 tracker, an S&P 500 tracker and cash rates, never screened.
3. **Outcomes view**: what happened after every analyst call, against the universe and
   the index, with a check of the analyst's confidence.

None of it places, sizes, approves or blocks anything. The ledger engine is also
autopilot's future shadow mode, so it is pure and deterministic: the same inputs always
give the same result, with no clock, no I/O and no randomness.

## 1. Which proposals

Every entry proposal from an analysis (`source = 'analysis'`, `intent = 'entry'`),
whatever happened to it: **approved**, **rejected**, **expired** (a newer run succeeded
first, as `api/queries.py` already works out) and **undecided**. Exits (rule, manual or
analysis) are not simulated: they close something, they don't open a trade.

Each proposal already carries all the terms, set by the proposer's rules, never the LLM:
limit (`entry_price`), stop, target, quantity, currency, market, the reference price and
date (`reference_price`, `reference_date`: the last close the levels were set from) and
its run. A proposal written before migration 0011 has no market: the data source's
`market()` is used, and "unknown" stops the simulation with that reason. The market is
never worked out from the symbol.

**The screener-only baseline (K).** Every candidate the screener selected
(`candidates.origin = 'screener'`) is followed through the same simulation, whatever the
AI said: agreed buy, agreed avoid, disagreement or failure. So the outcomes view can
answer "do the AI's buys do better than the screener's picks as a whole, and better than
the ones it said to avoid?".

Most candidates have no proposal, so they need a **hypothetical entry**. It is defined
the same way for all four groups, including agreed buys that were proposed:

- the proposer's own pricing rule, `proposer.price_entry`, is applied to the candidate's
  bars cut at its market's data date for that run (the run's as_of for London, the
  run's recorded market date otherwise). That gives the reference price and date, the
  limit (last close + 0.5%), the stop (limit − 2 × ATR) and the target (2R);
- the proposer config is **the one recorded for that candidate's run**
  (`proposer_runs.config_json`), never the current config:
  - the recorded JSON must hash back to the recorded `config_hash`;
  - only the pricing fields are decoded (ATR period and multiple, reward multiple,
    slippage, price precision, maximum reference age), into a small ledger-side
    value that `price_entry` reads. It is **not** rebuilt as a `ProposerConfig` and
    is **not** checked against today's risk limits, so a config that is old but valid
    for its time, for example one without `entry_markets`, still prices;
  - each failure is its own "not simulated" reason: no proposer record for the run,
    a hash mismatch, or "the recorded proposer config could not be decoded";
- a candidate the rule can't price is "not simulated" with the proposer's own skip
  reason: too few bars, a stale price, ATR 0, bad bars, or the calendar not covering
  the window (`_CalendarNotCovered`, its own reason).

A proposed buy is therefore in the ledger twice:

- **as the proposal**, with its stored terms (item 1);
- **in the baseline**, with the recomputed terms.

The two should agree, because both use that run's config. The baseline never mixes
stored and recomputed terms. Only the baseline has no quantity: it reports returns and
R, not money.

**The comparison holds the same candidates on both sides.** These rules keep the
AI-vs-screener comparison from holding different candidates:

- **Pairs go together.** A proposal and its baseline twin (same run, same candidate)
  are dropped together whenever **either** half is "not simulated", for any reason
  and in either direction. Each half then shows the other's reason. The same happens
  when the twin's recomputed reference date differs from the proposal's stored one.
  That can happen when bars before A were backfilled after the run; a test covers it.
- **Revised prices drop every candidate, not only twins.** Each candidate row records
  the last close the screener saw (`scores_json.raw.last_close`). The baseline
  compares it with the stored close of the last bar on or before the candidate's data
  date. A difference beyond `price_revision_pct` means that symbol's prices were
  revised after the run, by a split or by a backfill that changed the last bar. That
  candidate is then "not simulated: prices were revised since its run", whatever the
  AI said. Its levels would otherwise come from the current data and pass silently.
- **Unfinished runs are not used.** A run whose `finished_at` is empty gives "not
  simulated: the run has not finished" for every row of it, since there is no time to
  start from.

## 2. Simulation rules (one proposal or baseline entry)

**Prices.** All prices are the data source's **traded** daily OHLC in the trade's
currency. The importer stores them adjusted for splits only (yfinance with
`auto_adjust=False`), so they are the prices the limit, stop and target were set in. The
dividend-adjusted `adj_close` is **never read** by the ledger (L). Days are the market's
**own trading calendar** (the screener's `lse_holidays` or `us_holidays`).

**Start.** D is the reference date. A is the run's as_of in that market: the run's as_of
for London, the run's recorded market date otherwise. The first day that can fill is
**the first trading day after both D and A whose session opens strictly after the run
finished** (`runs.finished_at`; a run that has not finished is not simulated). The opening times are 08:00 Europe/London for LSE and
09:30 America/New_York for US, each in the market's own zone. The build layer works
this day out and passes it to the engine as `earliest_fill`.

- D can be up to `max_reference_age_trading_days` before A when a price was stale.
  Bars for the days between D and A may be backfilled later, but those days were
  already over when the proposal was made, so they are never fill days.
- A US run made in the London evening reads A as the last *finished* New York
  session. For a run on Tuesday evening, A is Monday, but Tuesday's session opened
  before the run, so Tuesday is not a fill day either. The first fill day is
  Wednesday.
- The run's finish time is later than every row it wrote, so every proposal, baseline
  entry and call of a run starts on the same day.

This holds for approved, rejected and expired alike, so they are compared on the same
terms (decision A).

**Prices revised since (likely split).** The bar dated D must be in the data, and its
close must equal the terms' reference price within `price_revision_pct` (1%). Otherwise
the trade is "not simulated: prices were revised (likely split)". The importer
re-adjusts the whole history for a split, so after a split every stored price, D's
included, is in the new units, and the proposal's stored levels no longer fit. The terms
are **never scaled**: a guessed factor would be an invented figure. A baseline entry's
reference price comes from the same data, so it passes unless the data changed between
pricing and simulation.

**Entry window.** The limit order lives for `entry_window_sessions` trading days
(5, about one weekly cycle; decision B). The result records **which day of the window
it filled on** (1 to 5). The broker design sends day orders, so the outcomes view can
show "filled on day 1 only" beside "filled within 5 days". On each day in the window,
in order:

| Day's bar | Result |
| --- | --- |
| open ≤ stop | **Cancelled: gapped through the stop.** Never filled; the thesis broke before entry. |
| stop < open < limit | Filled **at the open** (a gap down fills better than the limit). |
| open ≥ limit and low < limit | Filled **at the limit**. An open exactly at the limit is a touch, like a low exactly at the limit: no fill unless the day trades through it (decision C). |
| low ≥ limit | Not filled that day; try the next. |

No fill by the end of the window: **not filled**. That is a real outcome and is shown,
because the limit is part of the idea.

**After entry**, each later day, in order:

1. open ≤ stop: exit **at the open**. A gap through the stop fills at or below it.
2. open > target: exit **at the open** (a gap through the target fills better). An open
   exactly at the target is a touch and goes on to steps 3 to 5.
3. low ≤ stop and high > target on the same bar: **ambiguous**. Daily bars can't say
   which came first, so the **stop** is taken, and the trade is flagged ambiguous and
   counted on the page. Pessimistic by design.
4. low ≤ stop: exit **at the stop**. A touch triggers a stop (a stop is a trigger, not a
   resting limit).
5. high > target: exit **at the target**. Trade-through, as for the entry.

**The fill day itself.** A fill at the open is followed by steps 3 to 5 on that bar. A
fill at the limit happened at some point during the day, so on that bar only the stop
is checked (step 4, then the stop is assumed to come after the fill). The target is
not checked on that bar. Pessimistic again.

**Time limit.** Still open at the close of the `max_holding_sessions`-th trading day
after entry: exit **at that close** (63 trading days, 13 weeks; decision D).

**Not yet resolved.** If the data ends first, the trade is **open**, marked at the last
close, and it is recomputed when new bars arrive. It is never counted as a win or a loss.

**Data problems stop the simulation, they never guess.** Each of these stops it with a
stated reason:

- an evaluation date or a bar date that is not a plain date, or a price that is not a
  positive Decimal of a sane size (no crash, whatever the input);
- no bar on D;
- prices revised since the proposal (above);
- a missing bar on a trading day of the calendar, including one on or before the
  evaluation date after the symbol's bars stop (the data runs to that date, so a
  symbol that stops short is missing data, not a trade still waiting);
- a bar on a day that is not a trading day, out of order or repeated;
- a bar that fails the data checks;
- a calendar with no trading day within 31 days. That is a broken calendar, not a
  holiday.

The result is "not simulated: <reason>".

**Results per trade**, all in the trade's currency:

- entry and exit dates and prices, and how it ended: target, stop, gap through the
  stop or target, time limit, open, pending, cancelled, not filled or not simulated;
- the fill day (1 to 5) in the entry window;
- the return and the **R multiple** ((exit − entry) / (limit − stop), on the planned
  risk), each **after estimated costs and before costs**. After costs comes first
  everywhere (decision F, section 3);
- the profit or loss: before costs, quantity × (exit − entry); after estimated costs,
  quantity × (exit × (1 − sell%) − entry × (1 + buy%)). The quantity is the one the
  risk module set; the ledger never sizes;
- the trade's dividends are **not** included (traded prices). The benchmark over the
  same days is total return. This understates the trade, never flatters it (decision E).
  Every page that compares the two says so in words: "The benchmarks include reinvested
  dividends and the trades don't yet, so the comparison is tilted against the platform
  until dividends are added." (G)

**Benchmark over the same days.** For each filled trade, the change in the market's
index tracker (FTSE 100 for LSE, S&P 500 for US) and in the cash rate's total-return
level:

- **from** the close of the trading session before the entry day;
- **to** the close of the exit day. For an exit at the open (a gap through the stop or
  target) it ends at the close of the session before the exit day. For an open trade it
  ends at the close of the mark date.

Both points must exist on exactly those dates, or the benchmark is "—" with the reason,
never an estimate from a nearby day. Excess return = trade − benchmark.

**Like with like on currency (G).** A trade is compared in its own currency:

- a London trade in pounds, against the FTSE 100 tracker and **SONIA**;
- a US trade in dollars, against the S&P 500 tracker in dollars and **SOFR**, a dollar
  cash rate.

The engine takes each benchmark as a plain, already-cut series of (date, total-return
level) points, so L2's reader plugs in without the engine knowing where it came from.

**Pounds.** Portfolio-level results (totals across trades) are in pounds, against the
trackers converted to pounds and SONIA. A US trade's pound figure converts the entry
amount at the stored GBPUSD rate on or before the entry date, and the exit amount at
the rate on or before the exit date, so the currency's move is in the result.

The S&P 500 tracker's window is converted the same way, from the same GBPUSD series,
at **its own window's dates**: its start level at the rate on or before its start
date, its end level at the rate on or before its end date. The same rate-age check
applies, and a stale rate gives "—".

Rates come from the data source's own series (`fx/GBPUSD.csv`), the one the gate and
holdings card read. The rate and its date are shown beside each converted figure, as
the holdings card does.

There is no rate margin: that is a risk buffer, not a cost. The conversion charge is a
cost (section 3). A rate older than the gate's `max_rate_age_weekdays` on either date
gives "—" with that reason, never a guessed figure.

## 3. Costs

Audit item 5: stamp duty, commission and spread belong **in the risk gate** (loss at
stop, reward), and that is a separate, **guarded** PR. The ledger does not wait for it,
and it does not invent a cost model the gate disagrees with. Meanwhile:

- every return, R and profit figure, on every page (sections 5 and 9), is shown **twice,
  side by side: after estimated costs first, then before costs**. A before-costs
  figure alone flatters every result (decision F);
- the estimate is a percentage per leg, worked out by the build layer and passed to
  the engine as plain numbers:
  - buy leg: UK stamp duty of 0.5% on London buys, half the spread, and for a trade in
    another currency the risk config's `fx_conversion_cost_pct` (read only);
  - sell leg: half the spread, plus the same conversion charge.

  The spread per market comes from a `[costs]` block in `config/ledger.toml` that cites
  a source for each number. The after-costs figures are labelled "after estimated
  costs";
- the after-costs return is (exit × (1 − sell%) − entry × (1 + buy%)) /
  (entry × (1 + buy%)), and the after-costs R is the same gain over (limit − stop);
- when item 5 lands, the ledger reads the gate's cost settings and the `[costs]` block
  is deleted, so the two can never disagree for long. Decision F.

## 4. Benchmarks: the reference set

A separate universe file, `config/universes/benchmarks.csv`, with the same columns as
the others plus `role` (`index` or `cash`). The importer writes it to its own
directory, `market_data/benchmarks/` (manifest, bars). It is read by a new, small reader
that reuses `data/files.py`'s strict checks.

The screener's `DataProvider.universe()` never sees it, so it can't be screened, analysed
or proposed. The `DataProvider` protocol and `Instrument` are not changed (hard limit).
Fetching uses the existing `Source` and `SOURCES` pattern: yfinance today, and the paid
provider (around 19 December) adds a class, not a new path.

| Role | Choice | Why | Notes |
| --- | --- | --- | --- |
| FTSE 100 tracker | Vanguard FTSE 100 UCITS ETF, **accumulating** (LSE, GBP) | Accumulating, so its price is already total return; doesn't depend on Yahoo's dividend adjustment | Tickers are checked at import against the fund's own page; pence handled as the importer already does |
| S&P 500 tracker | iShares Core S&P 500 ETF (IVV, US, USD), adjusted close | Same currency and calendar as the US trades it's compared with | Adjusted close assumes gross dividends: it flatters the benchmark slightly (a UK holder pays 15% withholding), the safe way round |
| Cash, GBP | SONIA, daily, from the Bank of England's database (series IUDSOIA) | The real overnight sterling rate | A source class of its own (not yfinance). The BoE's terms are confirmed before L2 merges |
| Cash, USD | SOFR, daily, from the New York Fed | The real overnight dollar rate | A source class of its own. The New York Fed's Terms of Use (newyorkfed.org/privacy/termsofuse, read 8 December 2026) allow use, copying and distribution for personal or business purposes, but every presentation of the data must carry their notice and disclaimer: "SOFR is subject to the Terms of Use posted at newyorkfed.org", the DTCC Solutions licence note, and no claim of endorsement. The page shows that notice wherever SOFR is used |

Each cash rate becomes a daily total-return level. It starts at 1, and each published
rate accrues over the calendar days until the next one (ACT/365 for SONIA, ACT/360
for SOFR). The level is defined on **every trading session of the market it is
compared in**:

- SONIA on every LSE session;
- SOFR on every NYSE session.

On a session with no fixing of its own (a day SOFR is not published but NYSE
trades), the level carries the last fixing's accrual forward, by calendar days at that
rate. So the benchmark window's exact-date points always exist when the rate series
does. Engine and pages then treat cash like any other benchmark series.

Decision G covers these choices. **Terms:** yfinance is an unofficial wrapper for Yahoo's
personal-use data, already the platform's source; nothing new is agreed to. The paid
provider's licence (broker decision 16) should cover total-return series and cash
rates, and its contract is the place to check that.

Fixtures: small hand-written CSVs under `tests/fixtures/benchmarks/` and synthetic bars
in tests. No network in tests.

## 5. Outcomes view (analyst calls)

Every analyst call row with a parsed verdict (`kind = 'call'`), and every outcome row,
grouped as: **buy**, **avoid** (both calls agreed), **disagreed**, and for held
positions **hold** and **sell**. Failed calls are counted, not measured.

**Base price:** the **open of the first fill day of section 2**: the first trading day
after the call's data date and the run's as_of in that market whose session opens
strictly after the run finished. A call is made after the close, so the close itself could not
have been traded.

**Horizons:** 1, 4, 13 and 26 weeks, which are 5, 20, 63 and 126 trading days in the
market's calendar, to that day's close, on traded prices like the ledger (L). A horizon
not yet reached is "pending", never a partial figure. The section 2 split check applies
too: the call's data-date close must still match, or the call is "not measured: prices
were revised".

**Both bases (F):** every return and excess is shown after estimated costs first (one
round trip, buy and sell legs as in section 3), then before costs. The one exception
is judging an avoid call against the index (below).

**Compared with:**

- **The universe**: the equal-weighted mean return over the same days of every share
  screened in that run in the same market. Today's members only, so survivorship bias
  is stated on the page.
- **The index**: the market's tracker over the same days, in the trade's currency.

**The baseline question (K):** the ledger's screener-only baseline, grouped by what
the AI said (agreed buy, agreed avoid, disagreed, failed, and all candidates together).
Each group shows return, R and hit rate, after costs first and then before costs, for
"filled on day 1 only" and for "filled within 5 days" (B).

**Grouped by** verdict; confidence band (0.50–0.59, 0.60–0.69, 0.70–0.79, 0.80 and up);
and, for proposals, approved vs rejected vs expired. Your overrides are measured too.

**Calibration:** for agreed buys, per band, the mean confidence against the share of
calls that beat the index at 13 weeks, with the count. The hit rate after costs comes
first and the one before costs beside it. A band with fewer than 20 resolved calls says
"too few to judge" instead of a rate. The audit notes all real proposals so far sit in
0.55–0.62, so this will say "too few" for months, and that is the honest answer.

A "buy" is good if it beats the index after costs. An "avoid" is good if the share
trails the index, and it is judged **before costs only**. Charging the share costs
the index doesn't pay would make every avoid look better than it was. The page says
so beside the figure, and shows it as the share's excess return with the sign
explained in words.

## 6. Look-ahead

- **Fills.** A proposal's levels are its stored ones, set from bars on or before D. The
  ledger fills only on **traded** prices of sessions after D and A that opened
  strictly after the run finished (L), and never reads the dividend-adjusted close.
  - Test: a US run in the London evening cannot fill at the session that opened before
    it.
  - Test: bars before D, and the bars between D and A, change nothing, even when they
    would have filled.
  - Test: a stale reference date with backfilled bars.
- **Baseline prices.** A baseline entry's levels are computed from bars cut at its data
  date. Test: adding or changing bars after that date doesn't change its levels.
- **Prefix test.** The engine takes an evaluation date E and reads only bars on or
  before E. The result at E equals the result from a full history truncated at E, for
  every E, so a shadow-mode decision made at E could not have used anything later.
- **Stability test (L).** Once a trade is resolved on day X, appending future bars after
  X changes nothing.
- Nothing reads the wall clock. E is passed in: the data source's last date per market.
- The AI is never replayed into the past (audit, section 1, point 4). The ledger
  measures only calls that were really made, forward.

## 7. Where results are stored

**First (decision H): nowhere new.** The ledger and the outcomes view are computed from
two places: the store (read only, through its existing methods) and the data directory.
The cache is in memory, keyed by the data directory's fingerprint, the store's latest
run (its id, status and `finished_at`) and latest approval, and the ledger config's
hash, so a page doesn't recompute per
request. **No migration, no store change: not guarded.** Being deterministic, the same
inputs give the same figures anywhere.

**Later, for autopilot's shadow mode: its own tables.** These are `ledger_runs` (as of,
config hash, engine version, data fingerprint) and `ledger_outcomes` (one row per
proposal per ledger run), append-only with the store's usual triggers. That needs
**migration 0014**, which touches the store, so **that PR is guarded**. It stops at
green CI for the independent check. It does not alter any existing table or trigger.

Why persist at all: Yahoo revises history. A recorded result with its data fingerprint
shows what the ledger said at the time. Decision H.

## 8. Engine shape

The engine lives in `src/finaethrex/ledger/`:

- `models.py`: frozen dataclasses (`Terms` with the reference date and price, the
  market's as_of, the earliest fill day and the three levels; `Rules`, `Costs`, `TradeResult`,
  `BenchmarkPoint`, `BenchmarkWindow`);
- `sim.py`:
  - `simulate(terms, bars, calendar, rules, costs, evaluate_to) -> TradeResult`;
  - `benchmark_window(series, calendar, result)` over a plain series of
    `BenchmarkPoint`. It returns `Unavailable(reason)` unless the exact points of
    section 2 exist. Its change is worked out once, in the engine's own Decimal
    context;
  - only the bars a result uses are checked, so rows appended after the evaluation
    date, or dated before the reference date, never change a result. A row without a
    plain date is left out; inside the window it shows as a missing day;
- `forward.py` (L5): `call_returns(...)`;
- `config.py`: loads `config/ledger.toml` (unknown keys refused, hashed with Decimals
  normalised).

It imports nothing from `risk`, `proposer`, `broker`, `api`, `store`, `screener` or
`data`; a boundary test enforces that. Bars and calendars come in through small
protocols. Decimal throughout, no floats, in the engine's own Decimal context.

A separate `ledger/build.py` (L3) reads the store and the data source, prices the
baseline with `proposer.price_entry`, and calls the engine. The API calls only `build`.
`price_entry` takes a `ProposerConfig`, but it only reads six attributes, so `build`
passes its small decoded value by duck typing, without changing `proposer.py`. An L3
test pins that attribute set: it fails if `price_entry` starts reading another one.
If that is not acceptable, a `Protocol` for the six fields moves into the guarded P1.

## 9. Where it's shown

Every figure comes from the store or the data source, or is "—" with a reason. Every
return, R, profit and excess is shown after estimated costs first, then before costs
(F).

- **Proposal page:** an "If it had been placed" card. It shows:
  - the outcome;
  - the entry and exit with their dates, and the fill day;
  - return and R, after costs and before costs;
  - the tracker and cash over the same days;
  - the pound figure with its rate.

  Display only: the approve and reject forms and their handlers are not touched.
- **Symbol page:** a list of this symbol's past proposals and calls, with outcomes on
  both bases.
- **Performance:**
  - the ledger table: approved, rejected, expired and undecided. It shows counts, the
    share that hit the target, mean R, profit factor and mean excess over the tracker
    (each on both bases), and the ambiguous and not-simulated counts;
  - the outcomes view;
  - the equity chart's "No benchmark" note is replaced by the trackers rebased to 100.

## 10. PR plan

Each PR is under about 600 lines of source; tests come on top. L3 does **not** change
`proposer.py` or `store.py`.

| PR | Content | Guarded |
| --- | --- | --- |
| L1 | Pure engine (`ledger/models.py`, `sim.py`, `config.py`, `config/ledger.toml`) and its rule tests: every row of section 2, start day, price-revision check, fill day, both cost figures, benchmark window, prefix and future-bars tests, boundary test | No |
| L2 | Benchmarks: `benchmarks.csv`, importer support, the `market_data/benchmarks/` reader, SONIA and SOFR source classes with the cash-to-level rule, fixtures | No |
| P1 | Only if L3 needs it: public skip types from `proposer.price_entry` (today it raises the private `_Skipped` and `_CalendarNotCovered`), and any new read-only store query for the cache key. Small, nothing else in it | **Yes** (proposer, store): stops at green CI |
| L3 | `ledger/build.py`: reads the store (existing methods only) and the data source, keeps an in-memory cache, works out `earliest_fill`, and prices the baseline via `price_entry` with each run's recorded pricing fields. Also the **`[costs]` block** in `config/ledger.toml` (spreads with a cited source, or placeholders the owner has confirmed and that the page flags as such), with `ledger/config.py` extended to accept and check that table (L1's loader refuses unknown keys today), the proposal-page card and the symbol-page list | No (display only; the approve flow is not touched) |
| L4 | Performance: ledger table on both bases, trackers on the equity chart | No |
| L5 | Outcomes view: `ledger/forward.py`, the baseline by AI group, universe and index comparison, groups, calibration | No |
| L6 | Optional: migration 0014 with `ledger_runs` and `ledger_outcomes`, and a `ledger record` command | **Yes** (store) |
| — | Audit item 5: costs in the gate; the ledger then reads them | **Yes** (separate, not part of this plan) |

L1 and L2 are independent and can run in parallel. L3 needs L1 and L2 (its card shows
the tracker and cash), and P1 if it is needed. L4 and L5 need L1 to L3. No PR deploys
anything.

## 11. Decisions (approved 8 December 2026)

| | Decision | Approved |
| --- | --- | --- |
| A | When does a simulated order start: after the data date (all proposals alike), or after your approval (approved ones only)? | **After the data date, for all**: the first trading day after the reference date and the run's as_of in that market whose session opens strictly after the run finished. Approved, rejected and expired are then compared on equal terms. Approval timing is measured later, from real fills. |
| B | Entry window for the limit order | **5 trading days**, and the fill day is recorded, so results can be shown for "filled on day 1 only" (the broker's day orders) as well as "within 5 days". |
| C | Does a touch of the limit or target fill? | **No, trade-through only**, including an open exactly at the limit or target. A stop triggers on a touch. |
| D | Time limit for an open trade | **63 trading days (13 weeks)**, a config value. |
| E | Dividends in the trade's return | **Leave them out for now**, and say so: it understates the trade. Add them with the paid provider's dividend events. |
| F | Costs before item 5 | **Both figures side by side, after estimated costs first, then before costs**, everywhere, from a cited `[costs]` block (in L3). The one exception: avoid calls are judged against the index before costs only, and the page says so. The block is deleted when the gate's costs land. |
| G | Benchmark choices | **Vanguard FTSE 100 Acc, IVV adjusted, SONIA from the BoE and SOFR from the New York Fed** (with its required notice). Tickers and the BoE's terms are confirmed before L2 merges. Compare like with like on currency: a trade against its tracker and cash rate in its own currency, and portfolio totals in pounds with the benchmark converted at the same rate series. The pages say the benchmarks include reinvested dividends and the trades don't yet. |
| H | Store ledger results now or later? | **Compute on demand first (L1–L5, unguarded); add the guarded L6 tables before autopilot's shadow mode.** |
| I | Same-bar stop-and-target | **Stop first, flagged ambiguous and counted on the page.** |
| J | Calibration threshold | **20 resolved calls per band** before a hit rate is shown. |
| K | Screener-only baseline | **Every screener candidate is simulated, whatever the AI said**, on a hypothetical entry from the proposer's pricing rule at its data date, with the pricing fields recorded for its run (section 1). A proposal dropped for revised prices takes its baseline twin with it. |
| L | No look-ahead | **Only traded prices, from the start day on**, never dividend-adjusted prices; a split shows as revised prices and stops the simulation; a test appends future bars to show a resolved outcome doesn't change. |
