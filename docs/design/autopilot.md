# Design: autopilot

Status: design only. Nothing here is built until the owner approves it.
Written 2026-12-08 against `main` at `b93e657`, aligned with the broker design
(`docs/design/broker.md`, PR #39) and the owner's decisions on it.

Goal (owner's brief): an optional mode in which the platform enters and exits positions
on its own, with no per-trade approval, inside limits a person sets in advance.

## How this fits the broker design

The broker design is cited as "broker §n". Autopilot takes these from it as given:

* Only the **broker worker** (broker §4) holds the Trading 212 key and talks to the
  broker. Autopilot never calls the broker. It writes decisions and approvals to the
  store; the worker sends them through its normal send step (broker §6.2): fresh
  reconciliation, send-time price check, send verdict, order row and `order_legs` row
  committed before the request, then `place`.
* Trading 212's place-order endpoints are "not idempotent" and take no client reference
  (broker §3.1). Our client leg id stays in our store only. An unclear result is
  `unknown`, never resent, and either matched by reconciliation or recorded `lost`
  (broker §10.1).
* At most one unfinished entry or exit leg per symbol (broker §6.2 step 1).
* A price check before every entry (broker §6.5, `risk/price_check.py`
  `check_entry_price`): a current quote from a named source (Yahoo through `yfinance`,
  for the practice account only; about 20 minutes delayed for London), refused if it
  is stale, more than `max_entry_price_move_pct` (proposed 2) from the reference price
  in either direction, or at or below the stop. Each check is a `price_checks` row.
* No bracket or one-cancels-other orders. A GTC stop is placed for each entry fill as it
  arrives, as an additional stop for the newly filled quantity; a stop is never
  cancelled and replaced to grow it. The target is placed once the entry order is
  finished, resting at the broker if the demo check shows a stop and a limit sell can
  both be pending on the same shares (broker decision 4, option A), otherwise watched by
  the worker (option B). The worker keeps the total of pending stops never below the
  shares held (broker §7.4). An exit cancels the resting legs first (broker §7.5).
* One placing queue for stops, exits, targets and entries, in that priority, under
  Trading 212's 1 request per 2 s limit on stop and limit orders; and only one entry
  unfinished at a time, across all symbols (broker §6.2 step 1, §7.3).
* Reconciliation every 300 s; sends refused if the last clean one is older than 120 s
  (broker §9.1, decision 11). `BrokerAccountProvider` gives the gate real cash,
  positions, start-of-day equity and `pnl_today` (broker §9.2).
* One practice account, used only by the platform; an order placed by hand in the
  Trading 212 app is a reconciliation mismatch and halts (broker decision 8, accepted).
* `broker_halts` / `broker_halt_clears` (broker §9.4) are the one halt model. Autopilot
  adds its own halts to the same tables (section 4).
* Clock skew over 5 s halts sends (broker §10.6, decision 7).
* Paper only, on the Trading 212 demo. Live is a later PR, blocked until the owner
  confirms the API terms allow automated trading (broker decisions 2 and 12).
* Orders execute only in the account's primary currency, and whether a GBP account can
  buy US shares through the API is not confirmed (broker §3.1, §3.3 item 13). Until it is,
  **autopilot covers London only**: the mandate's `markets` accepts only `LSE`.

What autopilot needs that the broker design does not yet give is listed in
[What autopilot needs from the broker](#what-autopilot-needs-from-the-broker). Each item
is a change to the broker design.

## Contents

0. [What exists today](#0-what-exists-today)
1. [The mandate](#1-the-mandate)
2. [Entries](#2-entries)
3. [Exits](#3-exits)
4. [Circuit breakers](#4-circuit-breakers)
5. [Kill switch](#5-kill-switch)
6. [Staged rollout](#6-staged-rollout)
7. [Oversight](#7-oversight)
8. [Failure cases](#8-failure-cases)
9. [The CLAUDE.md conflict](#9-the-claudemd-conflict)
10. [What autopilot needs from the broker](#what-autopilot-needs-from-the-broker)
11. [Decisions needed from the owner](#decisions-needed-from-the-owner)
12. [Guarded files per PR](#guarded-files-per-pr)
13. [Tests](#tests)
14. [PR plan](#pr-plan)

## 0. What exists today

The design keeps every one of these and adds to them. Nothing below is loosened.

| Piece | Where | What it does now |
|---|---|---|
| Risk gate | `src/finaethrex/risk/gate.py` `evaluate()` | PASS or BLOCK per order, fail closed, bound to order, limits and account by hash (`risk/hashing.py`), time supplied by the caller. Exits that only reduce a position skip every limit check. |
| Verdict freshness | `src/finaethrex/risk/models.py` `Verdict.permits()` | A PASS may be used to send only within `verdict_max_age_seconds` (60 in `config/risk_limits.toml`, hard bound 1–300). |
| Limits | `config/risk_limits.toml`, `src/finaethrex/risk/config.py` `HARD_BOUNDS` | e.g. `max_loss_per_trade_pct` 1.0 (ceiling 2), `max_daily_loss_pct` 3 (ceiling 5), `max_open_positions` 10, `max_new_trades_per_week` 5. |
| Sizing | `src/finaethrex/risk/sizing.py` `size_position()` | The only place a quantity is set. Whole shares. |
| Proposer | `src/finaethrex/proposer/proposer.py`, `pricing.py` | Agreed "buy" with confidence ≥ `min_confidence` (0.6, `config/proposer.toml`) becomes a limit entry: limit = reference × 1.005 rounded up, stop = limit − 2 × ATR(14) rounded down, target = limit + 2 × (limit − stop) rounded down. Agreed "sell" on a held position becomes a full exit. Whole batch gated once. |
| Analyst | `src/finaethrex/analyst/analyst.py` | Two independent calls per symbol. A verdict counts only if both are valid and agree; confidence is the lower of the two. Mode `new` gives buy/avoid, mode `review` hold/sell. A failed review flags the position for a human and is never auto-sold. |
| Store | `src/finaethrex/store/migrations/0001`–`0010`, `store/store.py` | Append-only tables with triggers. `orders.approval_id` is `NOT NULL UNIQUE`; `orders_need_approval` requires an `approve` decision; `orders_send_verdict_passed` requires a PASS send verdict with a matching `order_hash`. |
| Approval expiry | migrations `0006_pipeline.sql`, `0007_proposal_expiry.sql` | A proposal from an analysis is approvable only while its run is the latest that succeeded. Rule and manual exits are exempt. |
| Approve flow | `src/finaethrex/api/decisions.py` `approve()` | Re-runs the gate behind every approved-but-unsent order, stores the verdict, approves only on a fresh PASS. Exits are always re-checked. |
| Account | `src/finaethrex/account.py` `SnapshotAccountProvider` | Latest snapshot; `pnl_today` taken as 0. Replaced by `BrokerAccountProvider` once the broker is connected (broker §9.2). |
| Trading mode | `src/finaethrex/trading_mode.py`, `config/trading.toml` | Live only if `live_trading = true` in the file AND `LIVE_TRADING_ENABLED=true` (exactly) in the environment. `Store(allow_live=...)` refuses live orders otherwise (`store.py` `add_order`). |
| Login | `src/finaethrex/api/security.py`, `api/login_account.py` | Session, CSRF, same-origin check; username, scrypt password and TOTP code. |
| Broker | `src/finaethrex/broker/__init__.py` | Empty today. Broker PRs B0–B10 (broker §18) add the worker, migration `0011_broker.sql` (`order_legs`, `leg_broker_ids`, `leg_events`, `fills.leg_id`, `fill_costs`; PR B2) and `0012_broker_control.sql` (`reconciliations`, `broker_halts`, `broker_halt_clears`, `price_checks`, `approval_lapses`; PR B3). |

Two facts shape the design:

* The `orders` table cannot hold an order without an approval row. Rather than rebuild
  that table (SQLite cannot drop a `NOT NULL`), autopilot writes its own kind of
  approval row, marked `actor = 'autopilot'`, which the database accepts only when it
  points at an autopilot decision record and, for an entry, a valid mandate. A human
  approval stays `actor = 'user'`. The worker then sends it like any approval. Section
  2.5 gives the triggers.
* An autopilot approval that the worker does not send by the end of its market day
  lapses, like any other (`approval_lapses`, broker decision 13).

## 1. The mandate

### 1.1 What it is

A mandate is one row in a new append-only table `mandates`. It replaces per-trade
approval for entries. It is versioned: a new mandate is a new row with a higher
`version`; the older one is superseded the moment the new one is signed. A mandate can
also be revoked (a row in `mandate_revocations`). Nothing is ever updated or deleted.

| Field | Type | Meaning |
|---|---|---|
| `version` | integer, unique, increasing by 1 | Version number. |
| `stage` | `shadow`, `paper`, `live` | The highest stage this mandate allows (section 6). |
| `signed_by` | text | The dashboard username that signed it (`FINAETHREX_DASHBOARD_USER`). |
| `signed_at` | UTC timestamp | When it was signed. |
| `expires_at` | UTC timestamp | After this, no automatic entry. |
| `capital` | decimal, base currency (GBP) | Capital allocated to autopilot (the "sleeve"). |
| `markets` | JSON array | Markets allowed. Only `["LSE"]` until US trading through a GBP account is confirmed. |
| `instruments` | JSON array, subset of `["equity"]` | Only `equity`: the gate has no option model. |
| `max_positions` | integer | Most autopilot positions open at once. |
| `max_loss_per_trade_pct` | decimal | Loss at the stop for one trade, % of `capital`. |
| `max_loss_day_pct` | decimal | Loss in one market day, % of sleeve equity at the start of the day. |
| `max_loss_week_pct` | decimal | Loss in one market week, % of sleeve equity at the start of the week. |
| `max_total_loss_pct` | decimal | The drawdown floor: floor = `capital × (1 − max_total_loss_pct / 100)`. |
| `max_trades_day` | integer | Most automatic entries sent in one market day. |
| `max_trades_week` | integer | Most automatic entries sent in one market week. |
| `min_confidence` | decimal 0–1 | Agreed confidence must be strictly above this. |
| `price_band_pct` | decimal | Tolerance for the broker's send-time price check on autopilot entries (2.2 E8). |
| `max_fill_slippage_pct` | decimal | A fill this far from its expected price trips a breaker (4, `FILL_SLIPPAGE`). |
| `max_losing_streak` | integer | N losing trades in a row trips a breaker. |
| `trail_activation_r`, `trail_atr_multiple` | decimal | Trailing stop (3.3). |
| `time_stop_days`, `time_stop_min_r` | integer, decimal | Time stop (3.4). |
| `benchmark_symbol` | text | The index fund the paper record is measured against (6.4). |
| `limits_hash` | 64 hex | `risk.hashing.limits_hash` of the risk limits in force when signed. |
| `mandate_hash` | 64 hex | SHA-256 of the canonical JSON of every field above. |
| `signature` | 64 hex | HMAC-SHA256 of `mandate_hash`, keyed with `FINAETHREX_MANDATE_KEY` (environment only). |

"Day" and "week" are the market day and week in `Europe/London`, exactly as
`account.day_window` and `account.week_window` define them, so the mandate counts the
same way the gate's `placed_today` and `placed_this_week` do.

### 1.2 Hard ceilings in code

Every limit has a hard bound in a new `src/finaethrex/risk/mandate.py`
(`MANDATE_BOUNDS`), in the style of `risk/config.py` `HARD_BOUNDS`. The same numbers are
repeated as `CHECK` constraints on `mandates`, and a test checks that a value one step
past each bound is refused by both. A mandate outside the bounds cannot be signed, and
one already stored that falls outside them (because a bound was tightened later) is
invalid.

| Field | Suggested first value | Hard bound in code | Also must be |
|---|---|---|---|
| `capital` | £2,000 (paper) | > 0 and ≤ 50% of account equity at signing; live: ≤ `MAX_LIVE_CAPITAL` (decision 4) | — |
| `max_positions` | 3 | 1–5 | ≤ `max_open_positions` |
| `max_loss_per_trade_pct` | 1.0 | > 0, ≤ 1.5 | loss in GBP ≤ the gate's per-trade loss in GBP |
| `max_loss_day_pct` | 2 | > 0, ≤ 3 | — |
| `max_loss_week_pct` | 4 | > 0, ≤ 6 | ≥ `max_loss_day_pct` |
| `max_total_loss_pct` | 8 | > 0, ≤ 15 | ≥ `max_loss_week_pct` |
| `max_trades_day` | 2 | 1–3 | ≤ `max_trades_week` |
| `max_trades_week` | 3 | 1–5 | ≤ `max_new_trades_per_week` |
| `min_confidence` | 0.75 | ≥ 0.70, ≤ 0.95 | ≥ proposer `min_confidence` + 0.10 |
| `price_band_pct` | 1.0 | > 0, ≤ 2.0 | ≤ `max_entry_price_move_pct` (broker §6.5) |
| `max_fill_slippage_pct` | 0.5 | > 0, ≤ 2.0 | — |
| `max_losing_streak` | 3 | 1–5 | — |
| `trail_activation_r` | 1.0 | 0.5–3 | — |
| `trail_atr_multiple` | 2.5 | 1.5–4 | — |
| `time_stop_days` | 20 trading days | 5–60 | — |
| `time_stop_min_r` | 0.5 | 0–1 | — |
| `expires_at − signed_at` | 30 days | > 0, ≤ 90 days | — |

The "also must be" column is checked at signing and again at every use, against the
limits and configs in force at that moment. If the owner tightens
`config/risk_limits.toml` below a mandate's limit, the mandate becomes invalid until
re-signed; it is never applied at the looser value.

### 1.3 Signing

* Done on a dashboard page, `/autopilot/mandate` (decision 2 offers a CLI instead). The
  form shows each field with its bound and the previous version beside it.
* Signing needs a logged-in session plus, in the same form, the password and a fresh
  TOTP code (`login_account.Account.check`): a step-up, so a stolen session cookie
  cannot sign. A code cannot be reused (the existing one-use rule).
* The server computes `mandate_hash` and `signature` and writes the row in one
  transaction. `signed_by` comes from the session, never the form.
* Revoking needs only the session and a reason: making things safer must be easy.

### 1.4 Valid mandate

`risk.mandate.active_mandate(store, now, limits, proposer_config, environ)` returns the
mandate or the reasons there is none. A mandate is valid at `now` when all hold:

1. It is the highest `version` with `signed_at ≤ now`.
2. `signed_at ≤ now < expires_at`.
3. No row in `mandate_revocations` for it with `revoked_at ≤ now`.
4. Its `signature` verifies with `FINAETHREX_MANDATE_KEY`, and `mandate_hash` matches
   its fields. (SQLite has no SHA-256, so the database cannot check this; code does.)
5. Every field is inside `MANDATE_BOUNDS` and the "also must be" column today.
6. The drawdown floor has never been reached under it (section 4). A floor breach ends
   the mandate for good; a new version must be signed.

No valid mandate, or an expired one, means no automatic entry. Exits continue under the
last mandate that was valid (section 3).

What the signature protects: a row written into the database by any route other than
the signing code (a bug, a restored backup, someone with the file but not the
environment). It does not stop someone who controls both the server's environment and
the database. That is the same trust boundary as the live keys.

## 2. Entries

### 2.1 When autopilot looks

A scheduled job, `python -m finaethrex.autopilot tick`, runs every minute (a systemd
timer, like the service in `docs/deploy-demo.md`). It holds no broker key and reads
broker state only from the store (the reconciliation snapshots, legs and fills the
worker writes). Overlapping ticks are refused by an exclusive file lock. Entries are
considered only inside an entry window, on trading days of the screener's calendar
(`screener/calendar.py`): LSE 08:30–16:00 `Europe/London`, leaving out the opening and
closing auctions. (With a London quote about 20 minutes delayed, the broker's price
check refuses any entry in roughly the first 20 minutes anyway, broker §6.5.) (US 09:45–15:45 `America/New_York` once US trading is confirmed.)
The worker's own rule that entries are sent only in the symbol's regular session (broker
decision 6) also applies.

### 2.2 The entry rule

An entry proposal P is sent automatically only if every one of these holds, each result
written to the decision record. E1–E7 and E9–E10 are checked by the tick before it
writes an approval; E8 and E11 by the worker at send.

| # | Check | Exact rule |
|---|---|---|
| E1 | Stage | Effective stage (6.1) is `paper` or `live`. In `shadow` the decision is recorded with action `record_only` and nothing else happens. |
| E2 | No halt | No uncleared row in `broker_halts`, whatever its source (section 4). |
| E3 | Valid mandate | 1.4 holds at `now`. |
| E4 | Current proposal | P is `source = 'analysis'`, `intent = 'entry'`, from the latest run that succeeded (`store.latest_succeeded_run_id()`), not yet decided, its latest stored verdict is a PASS, and its symbol has no unfinished leg. |
| E5 | Both analyst calls agree | P's analysis row is `kind = 'outcome'`, `outcome = 'agreed'`, `verdict = 'buy'` (already required by trigger `proposals_need_an_agreed_verdict`, checked again). |
| E6 | Confidence | The outcome's `confidence` (the lower of the two calls) is strictly greater than the mandate's `min_confidence`. |
| E7 | Reference not stale | P's `reference_date` is no more than proposer `max_reference_age_trading_days` (2) trading days before today. |
| E8 | Price band, at send | The broker's price check (broker §6.5, `check_entry_price`): a quote from the current session, no older than `max_quote_age_seconds`, refused if it differs from P's `reference_price` by more than the tolerance in either direction, or is at or below the stop. For an autopilot entry the tolerance is the mandate's `price_band_pct`, which is never wider than `max_entry_price_move_pct`. One mechanism, not a second check of our own; its `price_checks` row is linked from the decision. |
| E9 | Fits the mandate | `risk.mandate.check_entry(order, mandate, book, now)` returns no reasons (2.3). |
| E10 | Fresh gate PASS | The gate re-run exactly as `api/decisions.py` `_gate()` does, behind every approved-but-unsent order, against `BrokerAccountProvider` at `now`. The verdict is stored and must be a PASS. |
| E11 | Send verdict | The worker's own gate run and `Verdict.permits()` at send (broker §6.2 steps 4–5), as for every order. |

If E1–E7 or E9–E10 fail, the decision is recorded with action `skip` and every reason,
and P stays undecided: the user can still approve it by hand. If E8 or E11 fails at
the worker, the worker records the refusal as for any order and the approval lapses at
the end of the day (`approval_lapses`); the decision record links to it.

The gate is never bypassed or loosened. E10 and E11 are the same gate with the same
limits as a manual approval. The mandate only adds checks.

### 2.3 Fitting the mandate

The autopilot "book" is every position whose entry order has an `actor = 'autopilot'`
approval. Values are in GBP, valued as `risk/fx.py` values them. `check_entry` returns a
reason for each of these that fails:

* Market of the symbol is in `markets`; instrument is in `instruments`.
* Symbol is not held at all, by autopilot or through a user approval (decision 7).
* `open autopilot positions + 1 ≤ max_positions`.
* `cost of open autopilot positions at entry + paid_max(entry) × qty ≤ capital`.
* `risk = risk_per_share(entry, stop) × qty ≤ capital × max_loss_per_trade_pct / 100`.
* Automatic entries sent today + 1 ≤ `max_trades_day`; this week + 1 ≤ `max_trades_week`.
* Day budget: `loss today + open risk of today's automatic entries + risk ≤ SOD sleeve equity × max_loss_day_pct / 100`,
  where "loss today" is realised plus unrealised loss of the book since the start of the
  day (0 if it made money). The same form as the gate's `DAILY_LOSS`.
* Week budget: the same with the week's figures and `max_loss_week_pct`.
* Floor: `sleeve equity − open risk of every autopilot position at its current stops − risk ≥ floor`.
  If every stop is hit at its price the floor still holds; only a gap can cross it (8.5).

Sleeve equity = `capital + realised P&L of closed autopilot trades (after recorded fees and taxes) + unrealised P&L of open autopilot positions`,
marked at the prices in the latest clean reconciliation snapshot (at most 300 s old,
broker §9.1).

### 2.4 Sizing

The proposer sizes entries against the whole account. The mandate is stricter, so
`size_position()` gets one optional argument, `caps: MandateCaps | None`, holding the
mandate's per-trade loss and capital left in GBP. With caps, the result is
`min(result without caps, most shares whose risk fits the cap, most shares whose cost fits the capital left)`.
Caps can only make the number smaller; a property test checks that. The proposer passes
caps when a mandate is valid at its run's time, so a manual approval of such a proposal
is a smaller trade, never a larger one. The LLM never sees or sets size.

### 2.5 The database guarantee

New migration, numbered after the broker's `0012_broker_control.sql` (so `0013` or later):

```sql
-- autopilot_decisions: every automatic decision, entry, exit or stop move, sent or not.
CREATE TABLE autopilot_decisions (
    id               INTEGER PRIMARY KEY,
    mandate_id       INTEGER NOT NULL REFERENCES mandates (id),
    proposal_id      INTEGER NOT NULL REFERENCES proposals (id),
    risk_verdict_id  INTEGER,                  -- E10's verdict; NULL when skipped before it
    stage            TEXT NOT NULL CHECK (stage IN ('shadow', 'paper', 'live')),
    kind             TEXT NOT NULL CHECK (kind IN ('entry', 'exit', 'stop_move')),
    action           TEXT NOT NULL CHECK (action IN ('send', 'skip', 'record_only')),
    exit_rule        TEXT CHECK (exit_rule IS NULL OR exit_rule IN
                         ('review_sell', 'time_stop', 'forced', 'close_all', 'unprotected')),
    inputs_json      TEXT NOT NULL CHECK (json_valid(inputs_json)),   -- every check, value and limit
    reasons_json     TEXT NOT NULL CHECK (json_valid(reasons_json) AND json_type(reasons_json) = 'array'),
    created_at       TEXT NOT NULL,            -- same GLOB as every timestamp
    CHECK ((action = 'send') = (json_array_length(reasons_json) = 0)),
    CHECK (stage <> 'shadow' OR action <> 'send'),
    CHECK ((kind = 'exit') = (exit_rule IS NOT NULL)),
    FOREIGN KEY (risk_verdict_id, proposal_id) REFERENCES risk_verdicts (id, proposal_id)
);

ALTER TABLE approvals ADD COLUMN actor TEXT NOT NULL DEFAULT 'user'
    CHECK (actor IN ('user', 'autopilot'));
ALTER TABLE approvals ADD COLUMN autopilot_decision_id INTEGER
    REFERENCES autopilot_decisions (id);
CREATE UNIQUE INDEX approvals_one_per_decision ON approvals (autopilot_decision_id);
```

Triggers (each with its own message, in the style of `0001_initial.sql`):

1. `approvals_actor_shape`: `actor = 'autopilot'` exactly when
   `autopilot_decision_id IS NOT NULL`, and an autopilot row is always `approve`.
2. `approvals_autopilot_decision_fits`: the decision is for this `proposal_id`, has
   `action = 'send'`, `stage IN ('paper','live')`, `risk_verdict_id = NEW.risk_verdict_id`,
   `kind` equal to the proposal's `intent`, and `created_at ≤ NEW.created_at`.
3. `approvals_autopilot_entry_mandate_valid`: for an entry, at `NEW.created_at` the
   decision's mandate is the highest version signed by then, `signed_at ≤ t < expires_at`,
   not revoked by then, its `stage` is not `shadow`, and no `broker_halts` row (any
   source) is without a `broker_halt_clears` row.
4. `approvals_autopilot_exit_has_mandate`: for an exit, the mandate exists. Nothing
   else: an exit is never blocked by an expired or revoked mandate, or by a halt.
5. `orders_autopilot_entry_mandate_valid_at_send`: when the approval is an autopilot
   entry, rule 3 again at `NEW.sent_at`. The worker writes the order row in the same
   transaction as the send verdict, just before the request (broker §6.2 step 5), so a
   halt, kill or revocation between approval and send stops the order here.
6. `orders_autopilot_live_needs_live_mandate`: an order with `mode = 'live'` whose
   approval is an autopilot one needs a mandate with `stage = 'live'` and a decision
   with `stage = 'live'`.
7. Append-only triggers on `mandates`, `mandate_revocations`, `autopilot_decisions`.

With the existing `orders_need_approval`, `orders_send_verdict_passed` and
`approvals_approve_needs_pass`, the database then refuses any order that has neither a
user approval nor an autopilot approval backed by a decision record, a PASS verdict and
(for an entry) a valid, unhalted, non-shadow mandate.

What the database cannot tell: whether an `actor = 'user'` row was written by a person.
That stays a code rule: only `api/decisions.py` `approve()` (behind session and CSRF)
calls `Store.add_approval`; autopilot calls only a new
`Store.add_autopilot_approval(decision_id, ...)`. An import-boundary test
(`tests/test_import_boundaries.py`) checks the autopilot package never imports
`finaethrex.api` or the broker client, and never calls `add_approval`.

## 3. Exits

Exits are never blocked: not by a halt, the kill switch, an expired or revoked mandate,
or a mandate limit. Every exit still passes the gate, which never blocks a valid exit of
a held position (it blocks exits only when the account itself is structurally invalid,
`gate.py` `_InvalidAccount`; then autopilot raises a critical alert, and the resting
stops are still at the broker). The worker sends approved exits even while a halt is
open, cancelling the symbol's resting legs first (broker §7.5, §9.4). Exits are never
price-checked (broker §6.5).

Each autopilot exit is a `source = 'rule'` proposal with the rule as its reason (already
allowed by `proposals.source`), or the analyst's own `source = 'analysis'` sell, plus an
exit decision record and an autopilot approval. At most one exit per position is pending
(`api/queries.py` `pending_exit`, and broker §6.2's one unfinished leg per symbol). When
two rules fire together the first of these wins: forced (3.6), review sell (3.5), time
stop (3.4), stop move (3.3).

### 3.1 Notation

For a position: `F` = average entry fill price; `S0` = the proposal's stop; `R = F − S0`;
`ATR` = 14-day ATR as `proposer/bars.py` `average_true_range` computes it, on daily bars
up to the day evaluated; `H` = highest daily close since the entry fill day, inclusive;
`S` = the stop resting at the broker now. Prices in the share's own currency, rounded to
the proposer's `price_precision`.

### 3.2 Resting stop and target

The worker places them, not autopilot (broker §7.1, §7.2, owner's decisions): a GTC stop
at `S0` for each entry fill as it arrives, and the target once the entry order is
finished (option A resting at the broker, or option B watched by the worker), kept
consistent by the worker as stops and target fill (broker §7.4). While the worker and
Trading 212 are up, a newly filled share waits about 4 seconds for its stop (broker
§7.3). A position can have several stop legs, one per fill, until autopilot
consolidates them (3.3). If an entry fills at or below its stop, the worker's own rule
applies (broker §6.5 and decision 17: the stop sells at once, or a market sell if
Trading 212 refuses a stop above the bid; `filled_through_stop`; broker halt; alert).
Autopilot adds nothing to that and does not re-enter the symbol.

**Unprotected rule** (a backstop to broker §7.3's 4-second bound, for when something
goes wrong). For autopilot positions, measured from each entry fill's
`filled_at` to the `accepted` event of the stop leg covering it (`leg_events`): if more
than 5 minutes pass within the market's regular hours, autopilot approves a market exit
of the uncovered quantity (exit rule `unprotected`). A rejected stop already raises a
broker halt (broker §10.4); for an autopilot position autopilot also exits it at once
rather than wait for a person. Both need the worker running. If the worker is down
nothing can be sent or placed; on start it places missing stops before anything else
(broker §9.3), and the 5 minutes count from then.

### 3.3 Consolidating and moving the stop

Stops trigger only "during regular trading hours" (broker §3.1). So every change to an
autopilot position's stops is made **outside regular hours**, when no stop could have
triggered anyway, and only through cancel-then-place (`REPLACING`/`REPLACED` are not
used, broker §8.2).

* **Consolidate.** After the entry order is finished, at the next stop-change slot,
  the per-fill stops are replaced by one stop for the whole position at the same price
  `S0` (decision 9: the alternative is to keep and move each per-fill stop).
* **Trail.** Evaluated after each close on that day's bar:

  ```
  active    = H ≥ F + trail_activation_r × R
  candidate = round_down(H − trail_atr_multiple × ATR)
  move if     active
          and candidate ≥ S + 0.1 × ATR              (minimum step: no churn)
          and candidate ≤ last_close × (1 − 0.005)   (never at or above the market)
          and the day's bar is not suspect (8.7)
  new S = candidate
  ```

  The stop only rises. At most one move per position per day. With the suggested values
  and the proposer's 2 × ATR stop, the trail starts when the price has gained about 2
  ATR, at about half an ATR below the entry.

* **Stop-change slot.** LSE: 17:00–07:30 `Europe/London` on the evening after the close
  (and before the next open). Procedure, per position: request cancel of each existing
  stop leg (cancel: 50 / min); wait until the worker records each as `cancelled` (polls
  the order at 1 / s), or `filled`, in which case stop and re-read the position; then
  place one stop for the held quantity at the new price (stop placement: 1 request per
  2 s, broker §3.2). With at most 5 positions that is at most 5 placements, 10 s apart
  as a margin: under a minute in all. The window without a stop is the seconds between
  the cancel and the new stop's acceptance, and it falls outside regular hours, when
  the old stop could not have fired. Stop-change requests go into the worker's queue
  at stop priority (broker §7.3); entries are sent only in the session, so nothing
  competes with them in the slot. This briefly breaks broker §7.4's rule that pending
  stops never total less than the shares held; the broker change (gap 2) allows that
  only inside the slot and only for a recorded stop change. Consolidation also keeps
  a position well under the broker's `max_stops_per_position` (10, broker §7.3) and
  the 50 pending orders per ticker. A target resting under option A is not touched.
  Whether Trading 212 accepts cancels and GTC stop
  placements outside regular hours is **not confirmed**: it must be added to the B0
  demo checks. If it does not, the change is made in the first minutes after the open,
  and the window (one poll cycle, normally under 5 s) is in market hours: say so on the
  dashboard and count it in F5 (6.3).
* **Checks.** A pure function `risk.exits.check_stop_change(side, old, new, last_close)`
  allows only a move that keeps or reduces risk (same price or up, for a long) and stays
  below the market. The new stop leg's price may then differ from the proposal's stop;
  this needs a broker design change (gap 2). Every move or consolidation is a decision
  record of kind `stop_move` with its inputs.
* **Failure.** If the new stop is not accepted 15 minutes before the open, a critical
  alert; if still none at the open, the unprotected rule (3.2) exits the position.

The target stays where it is (decision 10). The stop and target are never changed for a
position bought through a user approval.

### 3.4 Time stop

After each close: if the position has been held at least `time_stop_days` trading days
(on the market's calendar, fill day = day 0) and `last_close < F + time_stop_min_r × R`,
it is exited at market in the next entry window (exit rule `time_stop`).

### 3.5 Weekly review returning sell

The weekly run already reviews every held position (`analyses.mode = 'review'`), and an
agreed "sell" already becomes an exit proposal (`proposer.py` step 2). Autopilot
approves it in the next entry window (exit rule `review_sell`). A review that fails or
disagrees does not sell (the analyst's fail-closed rule stays): the position keeps its
stops, the dashboard flags it, and the `ANALYST` breaker halts entries.

### 3.6 Forced exit of everything

All autopilot positions are exited at market, each through the gate, when the drawdown
floor is reached (section 4) or the owner confirms "close all" (5.2). The daily and
weekly loss limits halt entries but do not force exits (decision 8): the positions keep
their stops, and selling everything at a bad moment of one day locks the loss in.

Expiry or revocation of the mandate stops entries only. Open positions keep running
under 3.2–3.5 until they exit (decision 11).

## 4. Circuit breakers

There is one halt model: `broker_halts` and `broker_halt_clears` from broker §9.4, with
two columns added (gap 1): `source` (`broker` or `autopilot`) and `code`.

* A **broker** halt stops every new entry, manual or automatic, as broker §9.4 says.
* An **autopilot** halt stops automatic entries only. A user can still approve an entry
  by hand, and the worker sends it.
* Neither stops exits, stop placement or following open orders.
* Both are cleared the same way, with the same form and table (below).

The broker side owns everything about the broker connection; autopilot does not repeat
those checks, it reacts to them (E2, trigger 3, trigger 5).

| Owner | Code | Trips when |
|---|---|---|
| broker | reconciliation mismatch | broker §9.2: positions, unknown pending order (including any order placed by hand in the app, broker decision 8), negative cash, a broker-side duplicate (broker §10.2), a split. |
| broker | reconciliation failed | three times running (broker §9.4). |
| broker | unexpected status | e.g. `REPLACING` (broker §8.2). |
| broker | rejected stop | broker §10.4. Autopilot also exits the position (3.2). |
| broker | clock skew | over 5 s (broker §10.6). Replaces the clock breaker in the first draft. |
| broker | key refused | 401/403 (broker §10.5). |
| broker | ambiguous unknown | two matches for an `unknown` leg (broker §10.1). |
| broker | filled through stop | an entry filled at or below its stop (broker §6.5, decision 17). |
| broker | too many stops | a position reaches `max_stops_per_position` (broker §7.3). |
| autopilot | `DAILY_LOSS` | `SOD sleeve equity − sleeve equity ≥ SOD sleeve equity × max_loss_day_pct / 100`. |
| autopilot | `WEEKLY_LOSS` | The same against the start of the market week and `max_loss_week_pct`. |
| autopilot | `DRAWDOWN_FLOOR` | `sleeve equity ≤ floor`. Also forces exit of everything (3.6) and ends the mandate. |
| autopilot | `LOSING_STREAK` | The last `max_losing_streak` closed autopilot trades each lost money after recorded costs. |
| autopilot | `STALE_DATA` | The latest pipeline run failed (`run_failures`) after the latest success; the latest succeeded run's as_of is more than 2 trading days old on a trading day; a held autopilot position is marked stale (`Position.stale`); an FX rate the book needs is stale or missing (`risk/fx.py`); a suspect bar (8.7). |
| autopilot | `ANALYST` | The run failed at the analyst step; more than 20% of subjects ended `failed`, `invalid_pack` or `budget_exhausted`; more than 40% of mode-`new` subjects ended `disagreed`; any held autopilot position's review was not agreed (decision 12). |
| autopilot | `ORDER_FAILED` | An autopilot entry or exit leg ended `rejected` or `lost`. (The broker halts on rejected stops, not on rejected entries.) |
| autopilot | `FILL_SLIPPAGE` | An entry fill differs from the send-time check's price by more than `max_fill_slippage_pct`, or a stop fill is that far below its stop (a gap, 8.5). |
| autopilot | `ALERTS_DOWN` | An alert undelivered for 30 minutes (7.2). |
| autopilot | `KILL_SWITCH` | The kill switch (5.1). |
| autopilot | `MANDATE_BREACH` | The book exceeds a mandate limit the pre-trade checks should have stopped (more positions or capital than allowed). |

Loss breakers are evaluated on each new clean reconciliation snapshot (at most every
300 s, and before each send) and after each recorded fill. The tick checks the others
every minute. Each halt sends an alert (7.2).

### Clearing a halt

A halt needs a person to clear it, with a recorded reason: a `broker_halt_clears` row
(`halt_id`, `reason` non-empty after trimming, `cleared_at`, the signed-in user). From
the dashboard (session, CSRF, reason field), or by the command
`python -m finaethrex.autopilot clear-halt ID --reason ...` (then the user is
`cli:<unix user>`). Before writing the row, code re-checks the condition: an autopilot
halt whose condition still holds (a loss limit still exceeded today, data still stale)
is refused with the reason; a broker halt still needs a clean reconciliation before
sends resume (broker §9.4). `DRAWDOWN_FLOOR` cannot be cleared under the same mandate:
a new mandate must be signed.

## 5. Kill switch

### 5.1 Stop all entries

One button on the dashboard (`/autopilot`, "Stop autopilot") and one command
(`python -m finaethrex.autopilot kill --reason "..."`). Each:

1. Writes a `KILL_SWITCH` halt (source `autopilot`) in `broker_halts`. From then the
   tick writes no entry approvals and the database refuses an autopilot entry order
   (trigger 5), at the worker's send transaction, whatever state the tick or the
   pipeline is in.
2. Records a cancel request for every unfilled autopilot entry leg (gap 3); the worker
   cancels them. Resting stops and targets stay: they protect positions.
3. Sends an alert.

Why a database row is enough: the worker writes the order row before every request
(broker §6.2), so if the database cannot be written, nothing can be sent at all. The
first draft's separate kill file is dropped.

The button needs only a session and CSRF, no TOTP: stopping must be quick. The kill
command imports only `store` and the standard library; an import-boundary test checks it
does not import `data`, `screener`, `analyst`, `proposer`, `pipeline` or `broker`, so a
fault in any of them cannot stop it. If the dashboard is down, the command works from a
shell. If the worker is down, nothing is being sent and the resting stops are at the
broker. The last resort is the Trading 212 app (which halts the platform, broker
decision 8; that is the intended effect).

Clearing the kill is a halt clear (section 4).

### 5.2 Close every position

A separate, confirmed action: the dashboard button "Close all autopilot positions"
needs the password, a fresh TOTP code and the typed words `CLOSE ALL`; the command
`close-all` asks for the typed words on the terminal. It does 5.1 first if not done.
Then, for each autopilot position in the latest clean reconciliation, it writes a rule
exit (exit rule `close_all`) with a decision and an autopilot approval. The worker sends
each one as any exit: cancel the stops and target, wait for confirmation, then a market
sell of what is still held (broker §7.5). Positions bought through a user approval are
not touched. Results are alerted per position. Needs the worker running; if it is not,
the alert says so.

## 6. Staged rollout

### 6.1 Stages in code

`config/autopilot.toml` holds `stage = "off" | "shadow" | "paper" | "live"` and nothing
else that can widen risk (loaded like `trading_mode.py`: exact keys, refused on typo).
The effective stage is the lowest of: the config stage, the mandate's `stage`, and what
the checks below allow. It is computed at every tick, never cached, and written into
every decision record.

| Stage | Needs | Does |
|---|---|---|
| off | — | Nothing. The default. |
| shadow | a valid mandate (any stage) | Runs every check it can without the worker (not E8, E11), records decisions with action `record_only`, sends nothing. Keeps a shadow ledger: an entry is assumed filled at the next day's open if that is at or below the limit and above the stop, then follows 3.3–3.4 on daily bars. |
| paper | mandate stage ≥ paper; `TradingMode.live` false; the worker running against the Trading 212 demo (broker §11); a shadow record of at least 4 succeeded weekly runs with no broker halts (decision 5) | Approves entries and exits; the worker sends them to the demo account with `mode = 'paper'`. |
| live | all of 6.2 | The same against the live account, `mode = 'live'`. |

If `TradingMode.live` is true and the effective stage is `paper`, autopilot refuses to
run: it never sends practice-intended orders into a live account.

### 6.2 Live autopilot needs all of

1. The broker's live PR merged (broker decision 2): the owner's written confirmation
   that Trading 212's API terms allow automated trading (`api_terms_confirmed`, broker
   decision 12), a quote source licensed for trading (broker decision 16), and the
   account-holder question settled (broker decision 21: Trading 212 accounts are
   personal only).
2. `live_trading = true` in `config/trading.toml` (existing key 1).
3. `LIVE_TRADING_ENABLED=true` in the environment (existing key 2).
4. `AUTOPILOT_LIVE_ENABLED=true` in the environment, exactly `true` like key 2 (new key 3).
5. `stage = "live"` in `config/autopilot.toml`.
6. A valid mandate with `stage = 'live'`, `capital ≤ MAX_LIVE_CAPITAL`, and every limit
   no looser than the mandate the paper record was earned under.
7. A paper record that passes 6.3, computed from the database at each live entry, with
   its result written into the decision record.

Any one missing means no live entry. The dashboard shows which.

### 6.3 The minimum paper record

Computed by `autopilot/record.py` from the stored orders, legs, fills and snapshots of
the paper stage. Only trades made under the same configuration count: proposer config
hash, analyst config hash and model, risk limits hash, and the mandate's exit fields
must all match what live autopilot would use. A change to any of them starts the record
again.

**Not yet** (keep paper running) unless both:

* R1. At least 3 calendar months and 63 London trading days from the first paper
  autopilot entry to the check.
* R2. At least 30 closed autopilot trades (entry filled and fully exited).

**Do not go live** if any of these is true:

| # | Result | Rule |
|---|---|---|
| F1 | Underperforms an index fund after costs | `Ra < Rb` (6.4). |
| F2 | Too deep a drawdown | Peak-to-trough fall of daily sleeve equity > 6% of `capital`, or the drawdown floor was reached at any time. |
| F3 | Losing per trade | Mean R multiple of closed trades after costs ≤ 0, or profit factor (gross profit / gross loss, after costs) < 1.2. |
| F4 | One lucky trade | One trade made more than 40% of gross profit. |
| F5 | Operations | Any duplicate or `lost` order not explained, any reconciliation mismatch not explained, any autopilot position with a fill not covered by an accepted stop for more than 5 minutes in market hours, or fewer than 99% of alerts delivered within 5 minutes. |
| F6 | Too many halts from faults | More than 3 broker halts or `ORDER_FAILED` halts in the period. |

After F1–F6 fail, the fault is fixed and the record restarts from zero.

Passing is not proof of an edge. Thirty trades are too few to tell skill from luck; the
bar catches clear failure, it does not confirm success. That is why the first live
mandate has the `MAX_LIVE_CAPITAL` ceiling.

### 6.4 The comparison with an index fund

* `Ra` = `(sleeve equity at end − capital) / capital` over the period, after costs:
  * Recorded costs from each fill wherever the broker gives them: the fill's taxes
    (e.g. `STAMP_DUTY_RESERVE_TAX`) and `CURRENCY_CONVERSION_FEE`, summed into
    `fills.fee` with the items kept in `fill_costs` (broker §3.1, §8.4). Which of these
    the demo records is not confirmed (broker §3.3 item 16).
  * Where a demo fill records no stamp duty, 0.5% is added on each UK share purchase —
    gov.uk: "You usually pay a tax or duty of 0.5% on the transaction"
    (https://www.gov.uk/tax-buy-shares, read 2026-12-08). Whether the demo account
    charges it is not confirmed.
  * Where a conversion fee is not recorded, `fx_conversion_cost_pct` from
    `config/risk_limits.toml`, which a person sets from the broker's measured
    conversion cost report (`python -m finaethrex.broker costs`).
  * An assumed extra 0.10% adverse slippage on each paper fill, because demo fills may be
    kinder than real ones (broker §3.3 item 9; decision 6).
* `Rb` = the return of putting all of `capital` into `benchmark_symbol` at the close of
  the first day and selling at the close of the last, with dividends reinvested (the
  importer's `adj_close`), less the fund's ongoing charge pro rata and the same purchase
  costs. The charge is taken from the fund's factsheet when the mandate is signed and
  recorded with it (no figure here: not confirmed).
* The fund gets the full capital though autopilot is often partly in cash. That is the
  honest question: would simply buying the index fund have done better?
* The benchmark's daily prices must be in the data directory; the record refuses to
  compute without them.

## 7. Oversight

### 7.1 Daily summary

After the London close each trading day (17:30 `Europe/London`), and on demand
(`python -m finaethrex.autopilot summary --date ...`), a plain-text summary built only
from the database:

* Stage, mandate version and expiry, open halts by source and code.
* Every decision of the day (entry, exit, stop move; sent, skipped or refused at the
  worker) with each check's value and limit (from `inputs_json`) and the reasons.
* Orders, legs, fills (price, recorded costs, slippage), stops placed, consolidated or
  moved.
* Limits used: positions, trades today and this week, loss today, this week and in
  total against each limit, capital used.
* Paper record progress (6.3) in the paper stage.

The same summary is shown on the dashboard and sent through the alert channel.

### 7.2 Alerts

Sent for every: entry approved, entry filled or partly filled, exit approved and filled,
stop placed, consolidated or moved, halt raised or cleared (both sources), kill, close
all, rejected or lost leg, and a heartbeat each trading day at 07:30 London. Each alert
is first written to an append-only `alerts` table, then sent; attempts go to
`alert_attempts`. Unsent alerts are retried every minute. Thirty minutes undelivered
trips `ALERTS_DOWN`. A missed heartbeat tells the owner the server itself is down.

Alerts carry symbol, side, quantity, price and the reason; never a key, token or account
number.

**Channel options** (no paid service assumed; no third-party figure here is confirmed):

| Option | For | Against |
|---|---|---|
| Email over SMTP from the owner's own mailbox (app password in env) | Free with an existing mailbox; a durable record; no new account | Slower; can land in spam; not a loud phone alert |
| ntfy, self-hosted on the same server behind Caddy (open source) | Push to phone; free; content stays on our server | Down when the server is down (the heartbeat covers that); one more service to run |
| ntfy public server with a long random topic | Push to phone; nothing to host | Anyone who learns the topic reads it; depends on a free public service; limits not confirmed |
| Telegram bot | Push to phone; free; easy | Content passes through Telegram; a bot token to protect |
| Dashboard only | Nothing new | Not an alert: nobody is told |

**Proposal:** email for everything (the record), plus self-hosted ntfy push for halts,
errors, kill, close all and a missed heartbeat. Credentials from environment variables.
The sender is an interface (`AlertSender`) with a fake for tests (decision 13).

### 7.3 Dashboard page

`/autopilot`, read-only except the controls named here:

* Stage, and why (which key or check is missing), mandate version, signer, signed and
  expiry times, days left.
* Each limit with its used amount and bound.
* Open halts from both sources, each with the clear form (reason required). The broker
  design's halt view (PR B9) and this page share the same form.
* "Stop autopilot" (5.1) and "Close all autopilot positions" (5.2).
* Each autopilot position's stop legs, their prices and quantities, and whether every
  filled share is covered.
* The last 50 decisions with their reasons; links to the existing decision trace.
* Paper record progress against R1, R2 and F1–F6.
* `/autopilot/mandate`: the signing form (1.3) and revoke.

## 8. Failure cases

| # | Case | What happens |
|---|---|---|
| 8.1 | Server stops mid-order | Handled by the worker as broker §10.1: the order and leg rows are committed before the request; on start the worker reconciles, follows legs with a result, and treats legs without one as `unknown`: matched to exactly one broker order by ticker, side, quantity, kind and price, or `lost` after 300 s, or a broker halt on two matches. Nothing is resent. A `lost` autopilot entry raises `ORDER_FAILED` and is not retried (the next weekly run may propose it again). A `lost` autopilot exit raises `ORDER_FAILED` and autopilot approves a new rule exit at once, since exits are never left undone. If the tick stops after writing a decision but before its approval, the decision stays `send` with no approval and the proposal stays undecided; the next tick re-checks from the start. Missing stops are placed first on start (broker §9.3). |
| 8.2 | Order sent twice | Our side cannot: `orders.approval_id UNIQUE`, one approval per autopilot decision (`approvals_one_per_decision`), `order_legs_one_entry`, one unfinished leg per symbol, the worker lock, and no resend after `unknown` (broker §10.2). Trading 212 has no client order id and is "not idempotent", so a duplicate made on its side is found by reconciliation as an unknown pending order or a position mismatch, and the broker halts; a person cancels or sells the extra. Autopilot does not sell it automatically: the halt stops autopilot entries, and alerts. |
| 8.3 | Partial fill | The worker places a stop for each newly filled quantity as it arrives, never growing an existing one, and the target once the entry order finishes (broker §7.1, §7.2, owner's decision). If the demo shows `filledQuantity` only at the end, stops follow then (broker §3.3 item 15). The entry is a DAY limit (broker §6.3); the unfilled rest expires at the end of the day or is cancelled by the kill switch. Limits were counted on the full quantity, so a partial fill uses less. It counts as one trade. After the entry finishes, the per-fill stops are consolidated at the next stop-change slot (3.3). After a partial exit the worker re-places a stop for the shares still held (broker §7.5), and autopilot approves a new exit of the rest. |
| 8.4 | Broker rejects an order | A final `rejected` leg event with the broker's reason, not retried (broker §10.4). An autopilot entry: `ORDER_FAILED`. An autopilot exit: `ORDER_FAILED`, and a new rule exit through the gate, up to 3 times 30 s apart; then a critical alert and the owner acts. A rejected stop: broker halt, and autopilot exits the position (3.2). |
| 8.5 | Market gaps through a stop | The stop triggers on the bid and becomes a market order (broker §3.1, §7.1): it fills below the stop and the loss is more than planned. `FILL_SLIPPAGE` trips if the fill is more than `max_fill_slippage_pct` below the stop; the loss feeds the loss breakers. Stop-limit orders are not used: they may not fill at all in a gap. The drawdown floor can only be crossed by a gap; F2 then refuses live. |
| 8.6 | Clock is wrong | Every time comes from an injected clock, as the gate requires. The worker halts sends on skew over 5 s against the broker's time, or refuses to start without time sync (broker §10.6). Existing triggers refuse an order earlier than its verdict or approval, and `approvals_autopilot_decision_fits` refuses an approval earlier than its decision. Mandate expiry is judged by the same clock, so a skew over 5 s cannot extend a mandate by more than 5 s before sends stop. |
| 8.7 | Data source returns bad prices | The importer's checks (`data/importer/checks.py`) drop bad bars. At send, the broker's price check (E8) refuses an entry whose current price is too far from the reference either way, or at or below the stop: a bad reference or a bad current price means no entry. For exits, a daily bar is suspect when its close moved more than 4 × ATR from the previous close, or differs by more than 2% from the broker's price in the next clean reconciliation snapshot: the stop is not moved on it, the time stop waits a day, and `STALE_DATA` trips. A stop is never lowered, so a bad low cannot loosen protection. |

## 9. The CLAUDE.md conflict

Autopilot conflicts with this rule in `CLAUDE.md`, plainly:

> Every order must pass the risk gate and be approved by the user before it is sent.

Under autopilot, orders are sent without a per-order user approval. This design does not
assume the change is accepted. Proposed wording for the owner to decide:

> - Every order must pass the risk gate before it is sent. It must also be approved by
>   the user, except an order sent by autopilot under a valid mandate the user signed in
>   advance. The database refuses any order that has neither a user approval nor an
>   autopilot decision record under a valid mandate.
> - Paper trading only. Live trading requires a config flag that defaults to false.
>   Live autopilot also requires the AUTOPILOT_LIVE_ENABLED key and a passing paper record.

The other rules stand as written. "The LLM never sets position size, stops or limits"
holds: the mandate is set by a person, the size by `risk/sizing.py`, stop moves and the
time stop by rule in the risk module (`risk/exits.py`), and the analyst's only input is
its verdict and confidence, as now.

## What autopilot needs from the broker

Everything else autopilot needs (the worker, the send step, legs and states, unknown and
lost handling, reconciliation, `BrokerAccountProvider`, per-fill costs, clock checks,
the send-time price check, halts) is in the broker design. These are the gaps. Each is a
**change to the broker design**, and the PRs that carry it are marked in the PR plan.

1. **Halt source and code.** `broker_halts` gets `source` (`broker` | `autopilot`) and
   `code`. The worker refuses new entries on any open broker-source halt (as now) and
   refuses **autopilot** entries on any open halt of either source (trigger 5 enforces
   this in the database too). Best added to `0012_broker_control.sql` before B3 is
   written; otherwise an `ALTER TABLE ... ADD COLUMN source ... DEFAULT 'broker'` in autopilot's
   migration.
2. **Stop changes.** A request record (`stop_changes`: `order_id`, new price,
   `autopilot_decision_id`, created_at) that the worker carries out as cancel-then-place
   in the stop-change slot (3.3), spacing placements by the 1 per 2 s limit. A stop leg
   may then carry a price other than the proposal's stop, but only from such a request,
   never lower than the price it replaces (a trigger), and its quantity is the held
   quantity, replacing all per-fill stop legs of that order. Inside the slot only, the
   worker may let pending stops fall below the shares held between the cancels and the
   new stop's acceptance (an exception to broker §7.4).
3. **Cancel request for an unfilled entry leg**, written by the kill switch and carried
   out by the worker (cancel: 50 / min).
4. **A per-order tolerance on the send-time price check**, so an autopilot entry uses the
   mandate's `price_band_pct` when it is tighter than the broker's own.
5. **Demo checks for B0**: whether cancels and GTC stop placements are accepted outside
   regular hours (3.3).

These go in one autopilot-owned PR, **B-AP**, in the broker module (it does not
collide with the broker's own B0–B10).

## Decisions needed from the owner

1. Accept the CLAUDE.md change in section 9, or keep per-trade approval (then autopilot
   is not built).
2. Where the mandate is signed: dashboard form with password + TOTP step-up (proposed),
   or a TOML file signed by a command.
3. The suggested first values and hard bounds in 1.2, especially the 50%-of-equity cap
   on `capital` and `max_total_loss_pct` 8 (bound 15).
4. `MAX_LIVE_CAPITAL` for the first live mandate (suggested £1,000).
5. Minimum shadow record before paper (suggested 4 succeeded weekly runs).
6. The paper record: 3 months / 63 trading days / 30 closed trades; F1–F6 thresholds;
   the assumed 0.10% paper slippage per fill.
7. Positions in the one practice account (consistent with broker decision 8, accepted:
   the account is used only by the platform, and a manual order in the app halts it).
   Within the platform, entries come either from autopilot or through the dashboard
   approve flow. Proposed: autopilot never enters a symbol already held, and the approve
   flow refuses a user's entry in a symbol autopilot holds, so every position belongs to
   exactly one of the two.
8. Daily and weekly loss limits: halt automatic entries only (proposed), or also close
   everything.
9. Several stops per position. Plainly: merging the per-fill stops into one, and moving a
   stop, are both **cancel-and-replace**, which the owner's broker decision 5 forbids
   for growing a stop ("Never cancel and replace a stop to grow it"). This is a
   different case (consolidating and raising, done outside regular hours when no stop
   can trigger, 3.3), but it is still cancel-and-replace and needs the owner's explicit
   acceptance. Options: (a) consolidate once the entry is finished, then move the one
   stop (proposed); (b) keep each per-fill stop and move each separately (more
   requests, the same cancel-and-replace per stop); (c) no trailing stop: keep the
   per-fill stops at `S0` and rely on the target, time stop and review sell. All assume
   the demo accepts several pending stops on one instrument (broker §3.3 item 14); if it
   does not, broker decision 18 stops all entries at Trading 212, autopilot's included,
   until the owner chooses again.
10. Keep the target where it is when the stop trails (proposed), or drop it to let
    winners run.
11. On mandate expiry or revocation: let open positions run to their exits (proposed), or
    close them.
12. Analyst breaker thresholds: 20% failed, 40% disagreed.
13. Alert channel: email plus self-hosted ntfy (proposed), or one of the other options.
14. The benchmark index fund for the paper record (a London fund while autopilot is
    London only).
15. Whether `AUTOPILOT_LIVE_ENABLED` is an environment variable only (proposed) or also a
    file key, like the existing pair.
16. The broker design changes listed in "What autopilot needs from the broker", items
    1–5.

## Guarded files per PR

"Guarded" follows the owner's list: the risk gate, sizing, the store and its triggers,
the approve/reject/manual-exit flow, the proposer, login/sessions, PAPER/LIVE mode, the
broker's order sending. Every PR marked guarded stops at green CI for the independent
check and is not merged by the agent.

| PR | Files | Guarded? |
|---|---|---|
| A1 | `CLAUDE.md` | No code; owner decides (decision 1) |
| A2 | `store/migrations/00NN_mandates.sql` (`mandates`, `mandate_revocations`), `store/store.py`, `store/models.py`, tests | Yes: store |
| A3 | `store/migrations/00NN_autopilot.sql` (`autopilot_decisions`, `approvals.actor`, triggers 1–6, and the `broker_halts` columns if not in 0011), `store/store.py` (`add_autopilot_approval`), tests | Yes: store, triggers, approve path |
| A4 | `risk/mandate.py`, `risk/sizing.py`, `risk/__init__.py`, tests | Yes: risk, sizing |
| A5 | `risk/exits.py`, tests | Yes: risk |
| A6 | `proposer/proposer.py` (pass caps), tests | Yes: proposer |
| A7 | `autopilot/config.py`, `autopilot/stage.py`, `autopilot/breakers.py`, `config/autopilot.toml`, tests | Yes: PAPER/LIVE mode (stage) |
| A8 | `autopilot/engine.py` (shadow), `autopilot/__main__.py` (`tick`, `status`), `autopilot/ledger.py`, tests | No (writes decisions only) |
| A9 | `autopilot/kill.py`, `__main__.py` (`kill`, `clear-halt`), `api/app.py` routes, `api/templates/autopilot.html`, `tests/test_import_boundaries.py`, tests | Yes: controls that stop orders; dashboard POST routes |
| A10 | `api/mandate.py` (sign, revoke, step-up), `api/login_account.py` (step-up helper), templates, tests | Yes: login/sessions |
| A11 | `autopilot/alerts.py`, `autopilot/summary.py`, migration for `alerts`, tests | Yes: store (new tables only) |
| B-AP | Broker hooks for autopilot (gaps 1–4): `broker/send.py`, `broker/protective.py`, `broker/queue.py`, `risk/price_check.py` (per-order tolerance), a store migration for `stop_changes`, entry cancel requests and the halt columns if not in 0012, tests | Yes: broker order sending, risk, store |
| A12 | `autopilot/engine.py` paper entries (approvals for the worker) | Yes: approve path |
| A13 | `autopilot/exits.py` (unprotected rule, consolidation, trailing, time stop, review sells, close all) | Yes: exits and stop requests reach broker sending |
| A14 | `autopilot/record.py`, `autopilot/stage.py` live checks, `trading_mode.py` (third key) | Yes: PAPER/LIVE mode |
| A15 | `api/decisions.py` (refuse a user's entry in an autopilot-held symbol, decision 7) | Yes: approve flow |

## Tests

All offline, on fixtures in `tests/fixtures/` and in-memory databases, with the broker
design's `FakeBroker` (broker §5) and a fake alert sender. The clock is always injected.

Store and triggers (A2, A3, A11):
* Each mandate bound: at the bound accepted, one step past refused, in code and by the
  `CHECK`.
* An order with an `actor = 'autopilot'` approval and no decision, a `skip` or
  `record_only` decision, a decision for another proposal, a shadow-stage decision, an
  expired, superseded or revoked mandate, or an open halt of either source: refused,
  each with its own message. The same at `sent_at` after a halt is raised between
  approval and send.
* An autopilot exit under an expired, revoked or halted mandate: accepted.
* A live order backed by a paper-stage mandate: refused.
* Every new table refuses UPDATE, DELETE and INSERT OR REPLACE.
* Existing approve, reject and manual-exit tests still pass unchanged.

Risk (A4, A5):
* `check_entry`: one test per reason in 2.3, plus the budget arithmetic at the edge.
* Sizing with caps is never larger than without (property test) and passes the gate's
  checks for the same inputs.
* Signature: a changed field or wrong key fails verification.
* Stop move: not active below the activation; never lowered; never at or above the
  market; no move under 0.1 × ATR; suspect bar skipped. Time stop at day N−1, N, N+1.

Autopilot (A7–A9, A12–A14), with the broker worker and `FakeBroker`:
* Each of E1–E7, E9, E10 failing alone gives `skip` with that reason and no approval;
  E8 refused at the worker gives a refusal linked to the decision and a lapse at day end.
* Shadow writes no approval, ever, whatever else is set.
* Paper refuses to run when `TradingMode.live` is true.
* Live: each of the seven requirements in 6.2 missing alone means no live entry.
* Each autopilot breaker trips at its threshold and not one step before; an autopilot
  halt blocks autopilot entries but not a user's; a broker halt blocks both; a cleared
  halt whose condition holds is refused; `DRAWDOWN_FLOOR` cannot be cleared.
* Kill: the order is refused at the worker's send transaction after the kill; the kill
  command works with `data`, `analyst`, `proposer`, `pipeline` and `broker` made
  unimportable.
* Close all: an exit per autopilot position; user-approved positions untouched.
* Stops: three partial fills give three stops, consolidated into one outside hours at the
  same price; a trailing move cancels then places, never lowers, waits 2 s between
  placements; a fill on a stop during consolidation stops the procedure; the unprotected
  rule exits after 5 minutes and not before.
* Failure cases 8.1–8.7 each have a scenario test: crash between decision and approval;
  `unknown` then found, then `lost` (entry not retried, exit re-proposed); broker-side
  duplicate halts; partial fills; rejection of entry, exit and stop; gap fill; clock
  skew; bad bar.
* Paper record: R1/R2 "not yet"; each of F1–F6 alone gives "do not go live"; recorded
  stamp duty and conversion fees are used when present and the fallbacks only when not;
  a config hash change restarts the record.

Alerts and summary (A11): every event kind produces one alert; a failing sender retries
and trips `ALERTS_DOWN` at 30 minutes; the summary lists every decision of the day.

## PR plan

Each PR under about 600 lines including tests, one at a time. "Stop" means stop at green
CI for the independent check, no merge by the agent. Nothing here approves a paper order
until broker PRs B0–B9 (broker §18) are merged.

| # | PR | Depends on | Approx. lines | Stop |
|---|---|---|---|---|
| A1 | CLAUDE.md wording (only if decision 1 is yes) | owner | 10 | Owner merges |
| A2 | Mandate and revocation tables, Store methods | B2 (`0011`), B3 (`0012`) | 400 | Stop |
| A3 | Autopilot decisions, approval actor, order triggers, halt columns if needed | A2 | 500 | Stop |
| A4 | `risk/mandate.py` bounds, validity, signature, `check_entry`; sizing caps | A2 | 550 | Stop |
| A5 | `risk/exits.py` stop-move and time-stop rules | — | 300 | Stop |
| A6 | Proposer passes mandate caps to sizing | A4 | 200 | Stop |
| A7 | Autopilot config, stage resolution, breakers (pure) | A3, A4, B4 | 550 | Stop |
| A8 | Shadow engine, tick and status commands, shadow ledger | A7 | 550 | No |
| A9 | Kill switch, halt clearing, `/autopilot` page | A7, B9 | 500 | Stop |
| A10 | Mandate signing and revoke page with step-up | A4, A9 | 450 | Stop |
| A11 | Alerts, daily summary, heartbeat | A8 | 500 | Stop (new tables) |
| B-AP | Broker hooks for autopilot (gaps 1–4), in the broker module | B5, B8, A3 | 500 | Stop |
| A12 | Paper entries: approvals the worker sends | A8–A11, B6–B9, B-AP | 450 | Stop |
| A13 | Exits: unprotected rule, consolidation, trailing, time stop, review sells, close all | A5, A12, B-AP | 600 | Stop |
| A14 | Paper record and live stage with the third key | A13, broker live PR | 500 | Stop |
| A15 | Approve flow refuses a user's entry in an autopilot-held symbol | A3 | 150 | Stop |

Shadow mode (A8) can run for its 4 weeks while A9–A13 are written. Live (A14) is built
last and stays off until the paper record passes and the API terms are confirmed.
