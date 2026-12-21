# The paper trial

## Trials

| # | Starting cash | Database | Start date | Status |
|---|---|---|---|---|
| 1 | £1,000 | `~/finaethrex-trial/finaethrex-trial.db` | 10 Dec 2026 (run 1's `as_of`) | **Closed 11 Dec 2026**: whole shares too large for the account |
| 2 | £10,000 | `~/finaethrex-trial/finaethrex-trial-10000.db` | the `as_of` of its first run | Running |

**Trial 1 (£1,000), closed on 11 Dec 2026 by the owner.** Its one paid run (trial run 3,
prices for 10 Dec, $2.241232) analysed 40 candidates. 22 came back as buys: 18 were below
the 0.6 confidence minimum, and all 4 that passed (V.US, ADP.US, COST.US and MA.US, about
£244 to £821 a share) sized to zero whole shares, since the 10% position cap at £1,000 is
£100. Nothing was placed. The database and every record stay, marked closed beside the
database (`finaethrex-trial.db.trial-closed`, with the reason). The runner refuses any run
on a closed trial. At £10,000 the same four would have sized to 2 V, 4 ADP and 1 COST
(passing the gate); MA to none, as the foreign-exposure cap (30%) was then nearly used.

**Trial 2 (£10,000), decided by the owner on 11 Dec 2026.** The same rules, pass
criteria, measurement period, benchmark mix and placeholder spreads as below, with **a
new start date**: its first run's `as_of`. Every "£1,000" below reads as the trial's
starting cash. The budget carries over what trial 1 left: **3 paid runs and $9.758768**
($12.00 less run 1's $2.241232), at most $3.00 a run; after those, no paid run until the
owner approves more. Whole shares stay; fractional shares are a guarded sizing change
(High priority in `docs/followups.md`) before any real-money stage on a small account.

**Trial 3 (£10,000, 8 to 10 positions): not started, decided by the owner on 18 Dec 2026.**
Both designs it would have built on, holding 8 to 10 shares and deciding daily, failed on
past prices (`docs/reports/more-positions-daily-test.md`), so there is nothing new to prove
on paper yet. Nothing was built or installed and no budget was set. The plan is kept for
reference only (`docs/design/trial-3.md`). Trial 2 continues unchanged: paid runs on 22 and
29 December 2026 and 5 and 12 January 2027, with free daily updates in between.

**Confirmed by the owner on 9 Dec 2026, before any trial result existed.** The pass
criteria, the measurement period, the benchmark mix, the placeholder spreads and the
early-stop rules in section 2 **cannot be changed during this trial**. A change is
possible only for a new trial with a new start date.

**No figure is a verdict before the measurement period ends** (section 2). The first
days show the mechanics only: that runs happen, entries fill or not, stops and targets
trigger, and the limits hold.

## 1. What the trial is

A fully automatic paper account of **£1,000**, simulated on the owner's machine (owner,
9 Dec 2026). It answers one question: run as built, unattended, would the system's own
choices have made money against the index and against the screener's picks alone?

- **Simulated only.** No broker and no order. The trial has its own database, made
  as a copy of the real one and then marked as a trial database. The copy is the
  whole database, unchanged, made with SQLite's backup API as `store/backup.py` does
  (a plain file copy could miss rows still in the write-ahead log): the store forbids deleting snapshots, orders, approvals and
  fills, and forbids adding rows to a finished run. The trial's account never reads
  those rows. It comes only from the trial's own results, starting at **£1,000 cash
  with no holdings**, and the trial counts only runs made after it was created.
  - **The mark.** The copy is marked as a trial database without changing the
    store's schema (the store is guarded). `PRAGMA application_id` is set to a trial
    value, and a marker file beside it records the copy's hash and time at
    creation, for audit only (every trial run writes to the copy afterwards). The
    trial code refuses a database unless it has the trial `application_id` and the
    marker file exists.
  - **A run already done.** If the real database already holds a successful run for
    the trial's first `as_of`, the first trial run is started with `--rerun`. The real database, the real
  account and the rule that every real order needs the owner's approval are untouched.
  Inside the simulation, every proposal that passes the risk gate is **treated as
  placed without human approval**; the page counts these.
- **The same rules.** The research run, the analyst, the proposer, sizing and the risk
  gate are the real ones, with the limits in `config/risk_limits.toml` unchanged
  (10% position cap, 1% loss per trade, 10 positions, 5 new trades a week, 20% cash
  buffer, 3% daily loss, reward/risk at least 1.5, 30% foreign exposure). Nothing is
  loosened to make trades fit.
- **Whole shares, at least one.** An entry that sizes to zero shares is skipped with
  its reason (`size_zero`). The page shows how many and what share of the passing
  proposals were skipped like this. At £1,000 the 10% cap is £100 a position, so a
  share above £100 is never bought: on 9 Dec, 2 of the 7 real proposals (MAR.US,
  CTAS.US) would have sized to zero. A share under £100 can also size to zero when its
  stop is far away (more than £10 of loss on one share), and a US share's position stays
  a little under £100 because of the rate margin and conversion cost. With the 20% cash
  buffer, about 8 positions fit at once, not 10. If over about 30% are skipped, the
  trial mostly measures cheaper shares. Fractional shares would then be a separate,
  guarded change.
- **Fills from real daily prices.** These use the outcome ledger's rules
  (docs/design/outcome-ledger.md, section 2), with no look-ahead:
  - An entry fills only if a later session trades through its limit, within 5
    sessions. A session that opens at or below the stop cancels it instead.
  - Stops fill on a touch of the day's low, and targets only when the day trades
    through them. A gap past either fills at the open. When one day reaches both,
    the stop is taken, and the trade is marked as ambiguous.
  - A trade still open after 63 sessions closes at that day's close.
  - Costs are the ledger's estimates (`config/ledger.toml`):
    - 0.5% stamp duty on every London buy;
    - 0.25% currency conversion on each leg of a US trade;
    - half the spread on each leg, using the placeholder spreads the owner confirmed
      (London 0.20%, New York 0.05%; section 2), fixed for the whole trial.
- **The account the gate sees** (T3, `trial/book.py` and `trial/account.py`). Each
  time a trial run asks, the whole account is worked out again from the trial's own
  placed orders and the stored prices, as of the run's dates (London's `as_of`, New
  York's market date). Nothing is carried between runs:
  - **Cash**: £1,000, less each filled buy and plus each sale, in pounds at the
    stored rate of the leg's own day, after estimated costs. Less the most each order
    still waiting to fill could cost, as the gate itself debited it: a broker holds
    that cash back too. This makes equity, and so the next sizes, a little smaller
    while orders wait; it never makes them larger.
  - **Positions**: each filled trade not yet closed, at its close on the run's date.
    An order still waiting is not a position, so it takes no slot.
  - **Start-of-day equity**: that cash and those positions, measured as the gate
    measures equity (`equity_for_risk`). **Today's result**: 0, since a run starts at
    06:30, before either market opens.
  - **Placed today and this week**: the trial's own orders the gate passed, by the
    London day and week (Monday to Sunday) of the proposal's time. So the 5-a-week and
    10-position limits count the simulated trades.
  - **Rates**: those the run marks, as the pipeline's snapshot keeps them.
  - **Never the copied real account.** Only proposals with a PASS verdict in the
    trial's own successful runs (`run_id` above the copy's last run) are read. Copied
    snapshots, orders, approvals and fills, and every proposal of a copied run, are
    never read; a test watches every table the account reads after a trial run has
    placed orders.
  - **An exit** the gate passed sells the whole holding at the open of the first
    session after its run, unless the stop or target ended the trade first.
  - **A new entry** for a symbol whose earlier order is still waiting replaces it:
    the earlier order is cancelled at the new one's run, so a symbol is never bought
    twice.
  - **A fill that would break a limit is cancelled** (T3b, owner's decision of 11 Dec
    2026). A waiting order takes no slot and adds no foreign exposure at the gate, so
    several could fill into a book over a limit. The fills are taken in order (fill
    day, London before New York, then the order the gate checked them), each against
    the book just before it. A fill is cancelled if it would take the open positions
    past 10, the foreign holdings past 30% of equity, or cash below the 20% buffer.
    It is recorded as "cancelled: would break <limit>" and shown on the Trial page.
    On the safe side, a holding that ends on the fill day still counts, and its sale
    is not yet cash. Equity here is that cash plus each holding at its last close
    before the fill day; a holding bought that day counts at its cost. A US holding
    is valued at the stored rate of its last close's day: without one (more than 5
    weekdays old), the run stops at the packs step, at no cost, as for a missing bar.
    A fill is decided only once both markets' prices are complete for its day (a
    market closed that day counts as complete), so a New York fill found a run later
    can never come before a London fill already decided. Until then it is held,
    undecided: its slot and cost count, so the gate never passes a second entry for
    it, and it can only be cancelled later, never added back. The real account does
    not do this yet: see the High priority follow-up.
  - A trade that cannot be simulated (a missing bar, revised prices, a rate more than
    5 weekdays old) stops the run at the packs step, before the analyst, at no cost.
  - **Recorded for replay.** Every account state handed to the gate is stored whole in
    the trial database (`trial_gate_states`, rows never changed or deleted). Before
    each run and after it, every trial run's batch is replayed through the unchanged
    gate with its stored state, limits and time (criterion 5). A difference, a missing
    state, changed limits, an approval, order or fill in the trial, or a run over its
    cost cap writes the stop file.

### Schedule and budget

- **Four daily runs, then stop and ask.** One run for each of the next 4 trading days,
  on the morning after it: price update (free), research run (screen, analyst,
  proposer and gate), then simulated fills. After those 4 runs the trial **stops and asks** the
  owner before any further paid run. The plan afterwards is weekly.
- **Budget, approved 9 Dec 2026.** At most **$3.00 per run** and **$12.00 in total**
  for the 4 runs. The two real runs so far cost $2.05 and $2.33 (Claude Opus 5.5, high
  effort, 40 candidates).
  - **How $3 is held.** The analyst's token budget counts every token the same, so it
    cannot hold a dollar amount. T2 therefore adds an optional cost cap to the analyst
    itself (`analyst.py`, not guarded). Before a symbol starts, and before any retry,
    the analyst checks two figures against $3.00: the run's cost so far, priced from
    its own running usage, plus the worst case of the calls still to make (the request
    at the highest input price plus `max_tokens` at the output price). If they would
    pass $3.00, the call is not made: that symbol and the rest are left out as the
    token cap does today. They are also checked before transport retries, which have
    no check yet. The store allows only the existing stop reasons, and a new one
    would need a guarded migration. So the cost cap records the existing
    `max_tokens_per_run` reason, and its detail says "cost cap $3.00" with the
    estimate. The trial's results record which cap stopped a run.
  - **The total.** Before a run starts, the runner refuses it if the trial's runs so
    far plus $3.00 would pass $12.00. A run so far counts at its
    `analyst_runs.estimated_cost`. A run without one counts at **$3.00**, unless its
    recorded failure (`run_failures.step`) is `universe`, `screen` or `packs`, in which
    case it counts at $0. An abandoned run counts at $3.00.
  - **The measure.** Prices are the list prices in `config/analyst.toml`. A call that
    timed out reports no usage, so a billed timeout can be under-counted. The hard
    cap per run still bounds such a run, and the $3 counted for a run without a cost
    row bounds a crash.
  - **What counts as one of the 4.** A run refused before the paid step costs nothing
    and is not one of the 4. That covers `check_data` (a future date, not a trading
    day, too few prices), `check_can_start` (an open run, a backdated date, an `as_of`
    already run, as on the morning after a UK bank holiday) and a refused total. These
    happen before any run is written.
- **After the paid runs: free daily updates** (owner, 11 Dec 2026). The timer runs
  `python -m finaethrex.trial daily`: a paid run while the budget allows one, and
  otherwise a **free update**. That covers approved runs used up, a total another run
  could pass, or an early stop. A free update makes no analyst call and reads no key. It
  updates the prices, works out the simulated account again (fills, stops, targets,
  exits, the account value) and checks the early stop, so open positions are followed to
  their exits. No further paid run happens until the owner approves more.
- **Approved research budget, owner, 13 Dec 2026: one paid run a week for a month.** After
  the third £10,000 run: Tuesdays 22 and 29 Dec 2026 and 5 and 12 Jan 2027. At most
  $3.00 each and **$12.00 in total**, with free updates on the other mornings. The runner
  makes a paid run only on those dates (`paid_run_dates` in `config/trial.toml`), once on
  each. A date missed or failed is not made up on another day, and any run beyond these 4
  needs the owner.
  - This is a budget, **not a change to the trial's rules or pass criteria**. The
    measurement period and the 30-closed-trades rule are unchanged. The owner decides on
    further runs in mid-January.
  - The 29 Dec run works from the prices of 24 Dec, London's last session before it (25 and
    28 Dec are holidays there).
- **The report after each step**, in plain words: what was bought or sold since the
  last report, what is waiting, what is held, and the account value with its change
  since the start. It is printed to the timer's log and kept in
  `~/finaethrex-trial/reports/`.
- **When the timer runs.** It runs at **06:30 London time, Tuesday to Saturday**, for
  the sessions of Monday to Friday. By then:
  - London's session has closed (16:30 London time);
  - New York's has too (16:00 New York, which is 21:00 London, or 20:00 for about four
    weeks a year when the clocks change on different dates);
  - the free source has normally published both.

  The free source is unofficial and promises no schedule. So the run checks the prices
  for its `as_of` first (`check_as_of_prices`), and refuses before the paid step when
  too few are there.

  Prices that are there can still change: on 16 Dec 2026 at 06:30 the New York bars for
  15 Dec held after-hours trades. So the importer compares each share's last bar with the
  source's own regular-hours figures: the close must match, and the high and low must be
  within 1%, as the source's own high and low are often slightly off. An after-hours low
  up to 1% away, on a day whose close is right, is therefore still accepted, and could set
  off a stop (see "Known limits" in section 6). A quote dated more than one calendar day
  after the import's date (in UTC) cannot be right and is refused like a disagreement; one day
  ahead is allowed, for markets east of London. Shares that disagree are asked for again
  every 10 minutes, up to 3 times, and are then left out. With over 10% of the shares left
  out, nothing is written, and the run is refused before the paid step. One share is
  enough to stop the day when the trial has ever ordered it: the account cannot be worked
  out without its prices, so there is no paid run and no update until the next import.

  The run's `as_of` is London's last trading day before today. The US date is the last
  New York session on or before it, so a New York session on a UK bank holiday is never
  a data date.

  A run that misses its slot runs once when the machine next wakes. Several missed runs
  become one.
- **Server.** After each step, a summary of percentages, counts, dates and symbols is
  made for the demo server, where managers see it behind the login. Its only money is the
  trial's own: its starting and settled cash, the analyst's cost and, for each order, the
  shares with what was paid for them or the most they could cost
  at their limit, before costs (owner, 13 Dec 2026).
  `python -m finaethrex.trial summary` makes it, and refuses to write anything else, such
  as a share price (`trial/summary.py` fixes its exact form). The server checks it again
  for each page. Free text, such as why a trial stopped, is never in it.

## 2. Pass criteria (confirmed 9 Dec 2026)

**The measurement period** runs from the start date to the **end date**: the later of
the day the 30th trade closes and the start date plus 84 days (12 weeks). Nothing
below is judged before it ends. At most 5 new trades a week, with skips, unfilled
orders and trades running up to 13 weeks, means 30 closed trades alone usually take
about that long.

**Fixed in advance:**
- **The start date** is the first run's `as_of`.
- **The evaluation date** is the `as_of` of the first run whose `as_of` is on or after
  the end date.
  The trial code passes it explicitly to every measure, the baseline's included, so
  nothing is evaluated to a market's own last date.
- **The measures** are computed by the trial code (T3/T4) from the trial's own daily
  account series. The ledger does not compute account return, profit factor or
  drawdown.
  - **The calendar** is London's trading days. On a London day without a New York
    session, a US position and the US benchmark carry their last close forward, and
    the rate its last stored value. A carried value more than 5 weekdays old stops
    the measure with that reason, rather than guessing.
  - **The daily account value** is cash plus each open position at that day's close,
    converted to pounds at that day's rate.
  - **One fetch.** Adjusted benchmark levels compare only within one download. So on
    the evaluation date every series (shares, trackers, rates) is fetched once and
    every measure is recomputed from that one copy.
  - Every figure is **after estimated costs** (section 1, with the spreads below).
- **Open trades count.** A trade still open on the evaluation date counts at its
  mark: that day's close, after the costs of selling. So holding losers open cannot
  improve a result.

| # | Criterion | Proposed threshold | Why |
|---|---|---|---|
| 1 | Simulated account return, in pounds, start to evaluation date | At least the **benchmark's** return over the same dates. The benchmark is a fixed blend, 70% VUKG and 30% IVV.US. IVV.US is converted to pounds at the stored daily rates. The blend is rebalanced daily, with dividends reinvested as the trackers' series include them. The trial's own shares get no dividends, which slightly favours the benchmark. | Otherwise an index fund does better with no effort |
| 2 | Simulated trades against the screener-only baseline | Over the same runs and the same evaluation date, the trial's average after-costs **R** per trade (closed, or open at its mark) is at least the baseline's. The **baseline** is every screener candidate of those runs that the ledger could simulate, whether or not the AI agreed, so the AI's choice is what is tested. A candidate the AI also proposed is dropped only when one of the pair could not be simulated, or when their reference date or first fill day differ (`baseline.paired`). `paired` takes the ledger's proposal outcomes, so T3 passes the trial's own trade results in that form | Otherwise the AI adds cost and no value |
| 3 | Expectancy | Average after-costs R per trade above 0, and the **profit factor in R** (sum of gains over sum of losses) at least 1.2. With no losing trade it counts as met; with no winning trade, as failed | The system must make money per trade after costs |
| 4 | Worst drawdown | Measured on **daily closes**, the simulated account never falls more than 10% below its highest value | Losses must stay inside what the limits are meant to allow |
| 5 | Rules held | **Zero breaches.** A breach is: an entry treated as placed without a PASS verdict; or a re-run of the unchanged gate that does not pass an entry the trial placed. The store's verdict rows keep only hashes, the rate and the time. So T3 stores in its own results, for each run, the full account state it gave the gate (cash, positions with their price dates, start-of-day equity, today's result, the orders placed today and this week, and its `fx_rates`) and the run's whole batch in the order the gate checked it, exits included, since exits and earlier entries change the verdicts after them. The re-run replays that batch with the recorded clock and the state's own `fx_rates`, and first checks that the stored account and limits match the verdict's `account_hash` and `limits_hash`. Also zero orders, approvals or fills written to the real database, and every run within its $3 cap | A pass on broken rules is not a pass |

**The benchmark mix** of 70% UK (VUKG) and 30% US (IVV.US) is fixed now. It does not
change during the trial, whatever the account actually holds.

**Stopping early.** The trial stops early, whatever the count, if the account falls
15% below its highest value (on daily closes) or any rule in row 5 is broken. Either
stops it for a review, not for a fix-and-continue. After an early stop, **no further
paid run happens until the owner says so**. The runner writes a stop file beside the
trial database and refuses every paid run while it exists. Only the owner removes it,
by hand.

**The win rate** (closed trades with a gain) is shown but is **not** a criterion. With
targets at 1.5 to 2 times the risk, a profitable system can win less than half the time.

**Spreads (placeholders, confirmed 9 Dec 2026, fixed for the whole trial).**
Each is the full width, in percent of the price, and half is charged on each leg:
- London (LSE): **0.20%**.
- New York (US): **0.05%**.

They go into `config/ledger.toml` with the note "placeholder confirmed by the owner,
9 Dec 2026", so they apply to the ledger's own figures too. **Every after-costs figure
that uses them is marked "placeholder spreads"**, on the local page, the server page
and the summary.

The verdict is always computed with these placeholders. If a cited source arrives
during the trial, it is recorded here with its date. The pages may then show a second
line labelled **"with cited spreads (for information only)"**. That line never changes
the verdict; the cited spreads apply to the next trial.

## 3. What the Trial page shows

Every figure's heading says **"simulated"**. The page carries, word for word:
"Simulated with paper money. Too few trades to judge accuracy until 30 are closed."
It also says: "No figure is a verdict before the measurement period ends; the first
days show the mechanics only." It shows the period's end date as known so far.
After-costs figures carry "placeholder spreads".

- **The account:** starting cash, cash now, total value.
- **Open positions:** each with its entry, stop, target and unrealised result.
- **Closed trades:** each with its result, after and before estimated costs.
- **Proposals:** how many were **treated as placed without human approval**, and how
  many were skipped as too small for £1,000 (count and rate).
- **The index mix:** the account's change beside the change of section 2's benchmark mix
  over the same days: from the close of the start date to the close of the last London day
  the account is worked out for (`trial/index_mix.py`). It says it is not a verdict before
  the period ends. If a price or rate is missing it says "not available" and why, and the
  rest of the page still shows. **Local page only.** The account's positions are before the
  cost of selling here, unlike in criterion 1.
- **A mark on an order placed on prices later corrected** (section 6), from
  `config/trial_corrections.toml`. It changes no figure.

The local page reads the trackers from the trial's own data folder. Fetch them, after the
prices, with `python -m finaethrex.data.importer.benchmarks --data <the trial's data folder>`.
The screener-only baseline is not on either page yet.

**On the server**, the same headings with **percentages, counts, dates and symbols**:
no share price, no position's value now and no account value. The only money is the trial's
own starting cash, its settled cash, the analyst's cost and, since the owner approved it on
13 Dec 2026, each order's shares with the pounds paid for them (buying costs included), or
for a waiting order the most it could cost at its limit, before costs. The price paid can be worked out
from those; the owner accepted that. The local page has the full figures.

**The index mix is on the local page only** (owner, 18 Dec 2026). The server's page and the
summary carry no index figure until there is a source whose terms allow a public website,
and the server does not download the trackers. The summary is version 3 since the marks:
deploy the website before the trial's code (docs/trial-server.md).

## 4. Safety rules (each has a test)

- The trial code refuses to run against a database that was not created as a trial
  database.
- It never writes an order, an approval or a fill into the real database. It writes
  only to the trial database and its own results.
- It has no path to a broker: it imports nothing from `finaethrex.broker`.
- The simulator decides what the gate believes about the account, so it (PR T3) is
  checked like guarded code: it stops at green CI for the owner's independent check
  before the first run.
- The API key is read from a file only the owner can read (mode 600). It is never put
  on a command line, in the timer's unit text, in a log or in the repository.

## 5. PRs

| PR | Contents | Check |
|---|---|---|
| T1 | This document | merge rule |
| T2 | Making the trial database, the runner (order of steps, cost cap, key file), the timer files | merge rule |
| T3 | The simulator: fills, costs, the account state the gate sees | **independent check** before the first run |
| — | First run, after T1 to T3 and the owner's confirmation of section 2 | |
| T4 | Trial page (local dashboard) | merge rule |
| T5 | The percentages-only summary, its check and copy, and the server's Trial page | merge rule |
| T3b | A fill that would break a limit is cancelled | **independent check** |
| Trial 2 | Trial 1 closed, trial 2's config and database, the Trial page lists closed trials | merge rule |

## 6. Data errors

A data error is recorded here and its orders are marked "placed on prices later corrected"
on the Trial page. The orders, their fills and their results stay as they are and count.

### 16 Dec 2026: unsettled New York prices for 15 Dec

- **What was wrong.** When run 5 read the New York prices for 15 Dec, the source had not
  settled them: they still held after-hours trades. 21 of that run's 25 US candidates had a
  different close for 15 Dec later, by at most 0.53%.
- **The mis-stated report.** That day's report said V, ADP and ABNB were sold at their stops
  on 15 Dec, a loss of **£106.71**. With the settled prices no stop was reached on 15 Dec:
  all three were sold at the open of 16 Dec, below their stops, a loss of **£125.08**.
- **What it led to.** The account the gate saw held no US shares, so run 5 passed four US
  orders: COST, V, ADP and ABNB (proposals 12 to 15). At the fill, the check against the
  settled book cancelled COST, V and ADP for foreign exposure. The second Airbnb purchase,
  3 shares, went through on 16 Dec.
- **What was done.** The trade is kept and nothing was altered. The account is worked out
  again from the stored prices each time, so its figures since then use the settled ones.
  The four orders are marked.
- **The fix** is PR #108: a session's prices are not used before they are settled.

### Known limits

- **A small after-hours wick can still set off a stop** (owner, 21 Dec 2026). The last
  bar's close must match regular trading, but its high and low need only be within 1% of
  the source's regular-hours figures, since those are often slightly off. So a high or low
  that holds after-hours trades, up to 1% from the quote, on a day whose close is
  right, is accepted. A stop or target within that 1% could be reached on a price that
  regular trading never touched. This is known and accepted; it is not a data error unless
  it happens, and then it is recorded here like the one above.
