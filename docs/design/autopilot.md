# Design: autopilot

Status: design only. Nothing here is built until the owner approves it.
Written 2026-12-08 against `main` at `b93e657`.

Goal (owner's brief): an optional mode in which the platform enters and exits positions
on its own, with no per-trade approval, inside limits a person sets in advance.

This design depends on the broker design (`docs/design/broker.md`, written in parallel).
Where it says "see broker design" it means one of the things that design must provide:
the Broker interface and its practice implementation, idempotent submission with a
client order id stored before sending, the order states (pending, accepted, partially
filled, filled, rejected, cancelled), resting stop and take-profit orders at the broker,
and reconciliation on start-up and on a schedule. Anything autopilot needs beyond that
is listed in [What autopilot needs from the broker](#what-autopilot-needs-from-the-broker).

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
| Store | `src/finaethrex/store/migrations/0001`–`0010`, `store/store.py` | Append-only tables with triggers. `orders.approval_id` is `NOT NULL UNIQUE`; `orders_need_approval` requires an `approve` decision; `orders_send_verdict_passed` requires a PASS send verdict with a matching `order_hash`. `fills_close_within_entry` stops closing legs exceeding the entry. |
| Approval expiry | migrations `0006_pipeline.sql`, `0007_proposal_expiry.sql` | A proposal from an analysis is approvable only while its run is the latest that succeeded. Rule and manual exits are exempt. |
| Approve flow | `src/finaethrex/api/decisions.py` `approve()` | Re-runs the gate behind every approved-but-unsent order, stores the verdict, approves only on a fresh PASS. Exits are always re-checked. |
| Account | `src/finaethrex/account.py` `SnapshotAccountProvider` | Latest snapshot; `pnl_today` is taken as 0. The broker supplies a live provider later. |
| Trading mode | `src/finaethrex/trading_mode.py`, `config/trading.toml` | Live only if `live_trading = true` in the file AND `LIVE_TRADING_ENABLED=true` (exactly) in the environment. `Store(allow_live=...)` refuses live orders otherwise (`store.py` `add_order`). |
| Login | `src/finaethrex/api/security.py`, `api/login_account.py` | Session, CSRF, same-origin check; username, scrypt password and TOTP code. |
| Broker | `src/finaethrex/broker/__init__.py` | Empty. See broker design. |

Two facts shape the design:

* The `orders` table cannot hold an order without an approval row. Rather than rebuild
  that table (SQLite cannot drop a `NOT NULL`), autopilot writes its own kind of
  approval row, marked `actor = 'autopilot'`, which the database only accepts when it
  points at an autopilot decision record and, for an entry, a valid mandate. A human
  approval stays `actor = 'user'`. Section 2 gives the triggers.
* `SnapshotAccountProvider` cannot see today's P&L. Autopilot never runs on it: every
  stage past shadow needs the broker's live account provider (see broker design).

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
| `markets` | JSON array, subset of `["LSE","US"]` | Markets allowed (keys of `markets.MARKETS`). |
| `instruments` | JSON array, subset of `["equity"]` | Instruments allowed. Only `equity` is accepted: the gate has no option model. |
| `max_positions` | integer | Most autopilot positions open at once. |
| `max_loss_per_trade_pct` | decimal | Loss at the stop for one trade, % of `capital`. |
| `max_loss_day_pct` | decimal | Loss in one market day, % of sleeve equity at the start of the day. |
| `max_loss_week_pct` | decimal | Loss in one market week, % of sleeve equity at the start of the week. |
| `max_total_loss_pct` | decimal | The drawdown floor: floor = `capital × (1 − max_total_loss_pct / 100)`. |
| `max_trades_day` | integer | Most automatic entries sent in one market day. |
| `max_trades_week` | integer | Most automatic entries sent in one market week. |
| `min_confidence` | decimal 0–1 | Agreed confidence must be strictly above this. |
| `price_band_pct` | decimal | How far the quote at send time may be from the reference price. |
| `max_fill_slippage_pct` | decimal | Fill this far from the expected price trips a breaker (4.8). |
| `max_losing_streak` | integer | N losing trades in a row trips a breaker (4.4). |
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
(`MANDATE_BOUNDS`), in the same style as `risk/config.py` `HARD_BOUNDS`. The same
numbers are repeated as `CHECK` constraints on the `mandates` table, and a test checks
that a value one step past each bound is refused by both. A mandate outside the bounds
cannot be signed, and one already stored that falls outside them (because a bound was
tightened later) is treated as invalid.

| Field | Suggested first value | Hard bound in code | Also must be |
|---|---|---|---|
| `capital` | £2,000 (paper) | > 0 and ≤ 50% of account equity at signing; live: ≤ `MAX_LIVE_CAPITAL` (decision 4, suggest £1,000) | — |
| `max_positions` | 3 | 1–5 | ≤ `max_open_positions` |
| `max_loss_per_trade_pct` | 1.0 | > 0, ≤ 1.5 | loss in GBP ≤ the gate's per-trade loss in GBP |
| `max_loss_day_pct` | 2 | > 0, ≤ 3 | — |
| `max_loss_week_pct` | 4 | > 0, ≤ 6 | ≥ `max_loss_day_pct` |
| `max_total_loss_pct` | 8 | > 0, ≤ 15 | ≥ `max_loss_week_pct` |
| `max_trades_day` | 2 | 1–3 | ≤ `max_trades_week` |
| `max_trades_week` | 3 | 1–5 | ≤ `max_new_trades_per_week` |
| `min_confidence` | 0.75 | ≥ 0.70, ≤ 0.95 | ≥ proposer `min_confidence` + 0.10 |
| `price_band_pct` | 1.0 | > 0, ≤ 2.0 | ≤ proposer `max_entry_slippage_pct` × 4 |
| `max_fill_slippage_pct` | 0.5 | > 0, ≤ 2.0 | — |
| `max_losing_streak` | 3 | 1–5 | — |
| `trail_activation_r` | 1.0 | 0.5–3 | — |
| `trail_atr_multiple` | 2.5 | 1.5–4 | — |
| `time_stop_days` | 20 trading days | 5–60 | — |
| `time_stop_min_r` | 0.5 | 0–1 | — |
| `expires_at − signed_at` | 30 days | > 0, ≤ 90 days | — |

The "also must be" column is checked at signing and again at every use, against the
risk limits and proposer config in force at that moment. If the owner tightens
`config/risk_limits.toml` below a mandate's limit, the mandate becomes invalid until
re-signed; it is never silently applied at the looser value.

### 1.3 Signing

* Done on a dashboard page, `/autopilot/mandate` (decision 2 offers a CLI instead). The
  form shows each field with its bound and the previous version beside it.
* Signing needs a logged-in session (as now) plus, in the same form, the password and a
  fresh TOTP code (`login_account.Account.check`): a step-up, so a stolen session
  cookie cannot sign. A code used to sign cannot be reused (the existing one-use rule).
* The server computes `mandate_hash` and `signature` and writes the row in one
  transaction. `signed_by` comes from the session, never the form.
* Revoking needs only the session and a reason (making things safer must be easy).

### 1.4 Valid mandate

`risk.mandate.active_mandate(store, now, limits, proposer_config, environ)` returns the
mandate or the reasons there is none. A mandate is valid at `now` when all hold:

1. It is the highest `version` with `signed_at ≤ now`.
2. `signed_at ≤ now < expires_at`.
3. No row in `mandate_revocations` for it with `revoked_at ≤ now`.
4. Its `signature` verifies with `FINAETHREX_MANDATE_KEY`, and `mandate_hash` matches
   its fields. (SQLite has no SHA-256, so the database cannot check this; code does.)
5. Every field is inside `MANDATE_BOUNDS` and the "also must be" column today.
6. The drawdown floor has never been reached under it (4.3). A floor breach ends the
   mandate for good; a new version must be signed.

No valid mandate, or an expired one, means no automatic entry. Exits continue under the
last mandate that was valid (section 3).

What the signature does and does not protect: it stops a row written into the database
by any route other than the signing code (a bug, a restored backup, someone with the
file but not the environment). It does not stop someone who controls both the server's
environment and the database. That is the same trust boundary as the live keys.

## 2. Entries

### 2.1 When autopilot looks

A scheduled job, `python -m finaethrex.autopilot tick`, runs every minute (a systemd
timer, like the existing service in `docs/deploy-demo.md`). Overlapping ticks are
refused by an exclusive file lock. Entries are only considered inside an entry window
per market, in that market's zone: LSE 08:15–16:00 `Europe/London`, US 09:45–15:45
`America/New_York`, on trading days of the screener's calendar
(`screener/calendar.py`). The first and last minutes are left out to avoid the opening
and closing auctions.

### 2.2 The entry rule

An entry proposal P is sent automatically only if every one of these holds, checked in
this order, each result written to the decision record:

| # | Check | Exact rule |
|---|---|---|
| E1 | Stage | Effective stage (6.1) is `paper` or `live`. In `shadow` the decision is recorded with action `record_only` and nothing else happens. |
| E2 | No halt, no kill | No uncleared row in `autopilot_halts`, and the kill file (5.1) does not exist. |
| E3 | Valid mandate | 1.4 holds at `now`. |
| E4 | Current proposal | P is `source = 'analysis'`, `intent = 'entry'`, from the latest run that succeeded (`store.latest_succeeded_run_id()`), not yet decided, and its latest stored verdict is a PASS. |
| E5 | Both analyst calls agree | P's analysis row is `kind = 'outcome'`, `outcome = 'agreed'`, `verdict = 'buy'` (already required by trigger `proposals_need_an_agreed_verdict`, checked again). |
| E6 | Confidence | The outcome's `confidence` (the lower of the two calls) is strictly greater than the mandate's `min_confidence`. |
| E7 | Reference not stale | P's `reference_date` is no more than proposer `max_reference_age_trading_days` (2) trading days before today. |
| E8 | Price band | A broker quote for the symbol, at most 60 s old by the broker's own timestamp: `abs(quote − reference_price) / reference_price × 100 ≤ price_band_pct`, and `quote ≤ entry_price` (the limit). No quote, or an old one, fails. |
| E9 | Fits the mandate | `risk.mandate.check_entry(order, mandate, book, now)` returns no reasons (2.3). |
| E10 | Fresh gate PASS | The gate is re-run exactly as `api/decisions.py` `_gate()` does: behind every approved-but-unsent order, against the broker's live account state, at `now`. The verdict is stored. It must be a PASS. |
| E11 | Send-time PASS | Immediately before sending, the broker module re-runs the gate and uses `Verdict.permits()` as for any order (see broker design). |

If any check fails, the decision is recorded with action `skip` and every failed check's
reason, and P stays undecided: the user can still approve it by hand.

The gate is never bypassed or loosened. E10 and E11 are the same gate with the same
limits as a manual approval. The mandate only adds checks.

### 2.3 Fitting the mandate

The autopilot "book" is every position whose entry order has an `actor = 'autopilot'`
approval. Values are in GBP, valued as `risk/fx.py` values them (`value_min` for what
is held, `paid_max` for what an entry costs). `check_entry` returns a reason for each
of these that fails:

* Market of the symbol is in `markets`; instrument is in `instruments`.
* Symbol is not held at all (by autopilot or by hand). See decision 7.
* `open autopilot positions + 1 ≤ max_positions`.
* `cost of open autopilot positions at entry + paid_max(entry) × qty ≤ capital`.
* `risk = risk_per_share(entry, stop) × qty ≤ capital × max_loss_per_trade_pct / 100`.
* Automatic entries sent today + 1 ≤ `max_trades_day`; this week + 1 ≤ `max_trades_week`.
* Day budget: `loss today + open risk of today's automatic entries + risk ≤ SOD sleeve equity × max_loss_day_pct / 100`.
  "Loss today" is realised plus unrealised loss of the book since the start of the day
  (0 if it made money). The same form as the gate's `DAILY_LOSS`.
* Week budget: the same with the week's figures and `max_loss_week_pct`.
* Floor: `sleeve equity − open risk of every autopilot position at its current stop − risk ≥ floor`.
  So if every stop is hit at its price, the floor still holds; only a gap can take the
  book through it (8.5).

Sleeve equity = `capital + realised P&L of closed autopilot trades (after fees) + unrealised P&L of open autopilot positions at the broker's price`.

### 2.4 Sizing

The proposer sizes entries against the whole account. The mandate is stricter, so
`size_position()` gets one optional argument, `caps: MandateCaps | None`, holding the
mandate's per-trade loss and capital left in GBP. With caps, the result is
`min(result without caps, most shares whose risk fits the cap, most shares whose cost fits the capital left)`.
Caps can only make the number smaller; a property test checks that. The proposer passes
caps when a mandate is valid at its run's time, so every proposal is already sized to
fit; a manual approval of such a proposal is a smaller trade, never a larger one.
Sizing stays in the risk module; the LLM never sees or sets it.

### 2.5 The database guarantee

New migration (number set when written; after the broker's own migrations):

```sql
-- autopilot_decisions: every automatic decision, entry or exit, sent or not.
CREATE TABLE autopilot_decisions (
    id               INTEGER PRIMARY KEY,
    mandate_id       INTEGER NOT NULL REFERENCES mandates (id),
    proposal_id      INTEGER NOT NULL REFERENCES proposals (id),
    risk_verdict_id  INTEGER,                  -- E10's verdict; NULL when skipped before it
    stage            TEXT NOT NULL CHECK (stage IN ('shadow', 'paper', 'live')),
    kind             TEXT NOT NULL CHECK (kind IN ('entry', 'exit')),
    action           TEXT NOT NULL CHECK (action IN ('send', 'skip', 'record_only')),
    exit_rule        TEXT CHECK (exit_rule IS NULL OR exit_rule IN
                         ('review_sell', 'time_stop', 'forced', 'surplus', 'close_all')),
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
   not revoked by then, its `stage` is not `shadow`, and there is no uncleared halt.
4. `approvals_autopilot_exit_has_mandate`: for an exit, the mandate exists. Nothing
   else: an exit is never blocked by an expired or revoked mandate, or by a halt.
5. `orders_autopilot_entry_mandate_valid_at_send`: when the approval is an autopilot
   entry, rule 3 again at `NEW.sent_at`, so a halt or revocation between approval and
   send stops the order.
6. `orders_autopilot_live_needs_live_mandate`: an order with `mode = 'live'` whose
   approval is an autopilot one needs a mandate with `stage = 'live'` and a decision
   with `stage = 'live'`.
7. Append-only triggers on `mandates`, `mandate_revocations`, `autopilot_decisions`,
   `autopilot_halts`, `autopilot_halt_clears`.

Together with the existing `orders_need_approval`, `orders_send_verdict_passed` and
`approvals_approve_needs_pass`, the database then refuses any order that has neither a
user approval nor an autopilot approval backed by a decision record, a PASS verdict and
(for an entry) a valid, unhalted, non-shadow mandate.

What the database cannot tell: whether an `actor = 'user'` row was written by a person.
That stays a code rule: only `api/decisions.py` `approve()` (behind session and CSRF)
calls `Store.add_approval`, and autopilot calls only a new
`Store.add_autopilot_approval(decision_id, ...)`. An import-boundary test
(`tests/test_import_boundaries.py`) checks the autopilot package never imports
`finaethrex.api` and never calls `add_approval`.

## 3. Exits

Exits are never blocked: not by a halt, the kill switch, an expired or revoked mandate,
or a mandate limit. Every exit still passes the risk gate, which never blocks a valid
exit of a held position (it blocks exits only when the account itself is structurally
invalid, `gate.py` `_InvalidAccount`; then autopilot raises a critical alert and the
resting stop at the broker is still in place). Each exit made by autopilot is a
`source = 'rule'` proposal with the rule as its reason (allowed today by
`proposals.source`), or the analyst's own `source = 'analysis'` sell, plus an exit
decision record and an autopilot approval.

At most one exit per position is pending at a time (`api/queries.py` `pending_exit`).
When two rules fire together, the first in this order wins: forced (3.6), review sell
(3.5), time stop (3.4), trailing stop raise (3.3).

### 3.1 Notation

For a position: `F` = average entry fill price; `S0` = initial stop (the proposal's
stop); `R = F − S0` (risk per share at fill); `ATR` = 14-day ATR as
`proposer/bars.py` `average_true_range` computes it, on daily bars up to the day being
evaluated; `H` = highest daily close since the entry fill day, inclusive; `S` = the
stop resting at the broker now. All prices in the share's own currency, rounded to the
proposer's `price_precision`.

### 3.2 Resting stop and target

When an entry fills (wholly or partly), autopilot places at the broker, for the filled
quantity, a resting stop at `S0` and a resting take-profit at the proposal's target,
linked so that one filling cancels the other (see broker design for how, and what
happens where the broker cannot link them). They work when our system is down. Rules:

* Placed within 60 s of the fill event; retried every 15 s.
* If not confirmed at the broker within 5 minutes of the fill, autopilot exits the
  position at market (a forced exit, 3.6) and raises `BROKER_ERROR`. An unprotected
  position is not kept.
* As more of a partial fill arrives, the resting quantities are raised to match
  (8.3). They are never larger than the held quantity.
* Reconciliation (see broker design) checks every minute in market hours that each
  autopilot position has both orders for its full quantity; a missing one is replaced.

### 3.3 Trailing stop

Evaluated once per trading day, after the market's close, on that day's bar:

```
active   = H ≥ F + trail_activation_r × R
candidate = round_down(H − trail_atr_multiple × ATR)
raise if  active
      and candidate ≥ S + 0.1 × ATR                (no churn on tiny moves)
      and candidate ≤ last_close × (1 − 0.005)     (never at or above the market)
      and the day's bar is not suspect (8.7)
new S = candidate
```

The stop only ever rises. The raise is done by replacing the resting stop (see
"What autopilot needs from the broker"); the old stop stays until the new one is
confirmed. A raise is not an order that adds risk, so it does not go through the gate;
instead a pure function `risk.exits.check_stop_change(side, old, new, last_close)`
allows only a move that reduces risk (up for a long) and below the market, and every
raise is logged as a decision with its inputs. The take-profit is left where it is
(decision 9).

With the suggested values (activation 1R, 2.5 × ATR) and the proposer's stop of
2 × ATR, the trail starts roughly when the price has gained 2 ATR, at about half an ATR
below the entry, and rises from there.

### 3.4 Time stop

Evaluated after each close: if the position has been held for at least
`time_stop_days` trading days (counted on the market's calendar from the fill day,
which is day 0) and `last_close < F + time_stop_min_r × R`, it is exited at market at
the next session's open window. A trade that has gone nowhere in four weeks frees its
capital.

### 3.5 Weekly review returning sell

The weekly run already reviews every held position (`analyses.mode = 'review'`). An
agreed "sell" already becomes an exit proposal (`proposer.py` step 2). Autopilot
approves and sends it at the next entry window (exit rule `review_sell`), cancelling the
resting stop and target first (see broker design). A review that fails or disagrees
does not sell (the analyst's fail-closed rule stays): the position keeps its stops,
the dashboard flags it, and breaker 4.6 halts entries.

### 3.6 Forced exit of everything

All autopilot positions are exited at market, each through the gate, when:

* the drawdown floor is reached (4.3), or
* the owner confirms "close all" (5.2), or
* reconciliation finds an autopilot position without a resting stop for 5 minutes (3.2,
  that position only).

The daily and weekly loss limits halt entries but do not force exits (decision 8):
the positions keep their stops, and selling everything at a bad moment of one day
locks the loss in. If the owner prefers, those two can be added to the list above.

Expiry or revocation of the mandate stops entries only. Open positions keep running
under 3.2–3.5 until they exit (decision 10).

## 4. Circuit breakers

A breaker writes a row to `autopilot_halts` (`code`, `detail_json`, `raised_at`). While
any halt is uncleared, no entry is sent (checked in code at E2 and in the database by
triggers 3 and 5). Exits continue. Each halt sends an alert (7.2).

| # | Code | Trips when (checked every tick and after each fill) |
|---|---|---|
| 4.1 | `DAILY_LOSS` | `SOD sleeve equity − sleeve equity ≥ SOD sleeve equity × max_loss_day_pct / 100`. |
| 4.2 | `WEEKLY_LOSS` | The same against the start of the market week and `max_loss_week_pct`. |
| 4.3 | `DRAWDOWN_FLOOR` | `sleeve equity ≤ floor`. Also forces exit of everything (3.6) and ends the mandate (1.4 rule 6). |
| 4.4 | `LOSING_STREAK` | The last `max_losing_streak` closed autopilot trades each lost money after fees and costs. |
| 4.5 | `STALE_DATA` | Any of: the latest pipeline run failed (`run_failures` row) after the latest success; the latest succeeded run's as_of is more than 2 trading days old on a trading day; a held autopilot position is marked stale (`Position.stale`); an FX rate the book needs is stale or missing (`risk/fx.py`); a suspect bar (8.7); no fresh broker quote for any held position for 15 minutes in market hours. |
| 4.6 | `ANALYST` | Any of: the run failed at the analyst step; more than 20% of the run's subjects ended `failed`, `invalid_pack` or `budget_exhausted`; more than 40% of mode-`new` subjects ended `disagreed`; any held autopilot position's review was not agreed. |
| 4.7 | `BROKER_ERROR` | An autopilot order rejected or timed out; an order in an unknown state after reconciliation; a reconciliation mismatch of positions, quantity or cash; a resting order that could not be placed or replaced. |
| 4.8 | `FILL_SLIPPAGE` | An entry fill price differs from the E8 quote by more than `max_fill_slippage_pct`; or a stop fill is more than `max_fill_slippage_pct` below the stop (a gap, 8.5). |
| 4.9 | `CLOCK` | The clock check fails (8.6). |
| 4.10 | `ALERTS_DOWN` | An alert has been undelivered for 30 minutes (7.2). Trading without telling the owner is not allowed. |
| 4.11 | `KILL_SWITCH` | The kill switch (5.1). |
| 4.12 | `MANDATE_BREACH` | Reconciliation finds a mandate limit exceeded that the pre-trade checks should have stopped (more positions or capital than allowed). Excess is not sold automatically except the duplicate case in 8.2. |

The 20% and 40% in 4.6 are a first guess (decision 11).

### Clearing a halt

A halt needs a person to clear it, with a recorded reason. A clear is a row in
`autopilot_halt_clears` (`halt_id` unique, `cleared_by`, `reason` non-empty after
trimming, `cleared_at ≥ raised_at`). It is made from the dashboard (session, CSRF, the
reason field) or by the command `python -m finaethrex.autopilot clear-halt ID --reason ...`
(run by whoever has a shell on the server; `cleared_by` is then `cli:<unix user>`).
Before writing the row, code re-checks the condition: a halt whose condition still holds
(a loss limit still exceeded today, stale data still stale) is refused with the reason.
`DRAWDOWN_FLOOR` cannot be cleared under the same mandate: a new mandate must be signed.

## 5. Kill switch

### 5.1 Stop all entries

One button on the dashboard (`/autopilot`, "Stop autopilot") and one command
(`python -m finaethrex.autopilot kill --reason "..."`). Each does, in this order:

1. Writes the kill file, at the absolute path in `FINAETHREX_AUTOPILOT_KILL_FILE`
   (autopilot refuses to start without it). Writing a file needs no database, data,
   analyst or broker: it works when the pipeline is broken.
2. Inserts a `KILL_SWITCH` halt row (if the database is reachable; if not, the file is
   enough and the alert says so).
3. Cancels every unfilled autopilot entry order at the broker (see broker design).
   Resting stops and targets are left in place: they protect positions.
4. Sends an alert.

Every tick checks the kill file at E2 and again immediately before the broker call; the
database refuses an autopilot entry while the halt row exists. The button needs only a
session and CSRF, no TOTP: stopping must be quick. Clearing the kill is a halt clear
(section 4) that also removes the file: `clear-kill --reason`.

The kill command imports only `trading_mode`, `store`, `broker` and the standard
library. An import-boundary test checks it does not import `data`, `screener`,
`analyst`, `proposer` or `pipeline`, so a fault in any of those cannot stop it. If the
dashboard itself is down, the command works from a shell; if the server is down,
nothing is sending entries anyway, and the resting stops are at the broker. The last
resort is the broker's own app.

### 5.2 Close every position

A separate, confirmed action: the dashboard button "Close all autopilot positions"
needs the password, a fresh TOTP code and the typed words `CLOSE ALL`; the command
`close-all` asks for the typed words on the terminal. It first does 5.1 if not done.
Then, for each autopilot position, from the broker's position list (not the snapshot):
cancel its resting stop and target, wait for the broker to confirm the cancel (up to
10 s), then send a market sell of the held quantity through the gate as a rule exit
(exit rule `close_all`). A cancel that is not confirmed is retried; the position is not
sold while a resting order might also sell it. Results are alerted per position.
Positions bought by hand are not touched (decision 7).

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
| shadow | a valid mandate (any stage) | Runs every entry and exit check, records decisions with action `record_only`, sends nothing. Keeps a shadow ledger: a recorded entry is assumed filled at the next day's open if that is at or below the limit, and then follows 3.2–3.4 on daily bars. |
| paper | mandate stage ≥ paper; `TradingMode.live` is false; the broker is the practice account (see broker design); a shadow record of at least 4 succeeded weekly runs with no `BROKER_ERROR`/`CLOCK` halts (decision 5) | Sends to the practice account. Orders have `mode = 'paper'`. |
| live | all of 6.2 | Sends to the live account. Orders have `mode = 'live'`. |

If `TradingMode.live` is true and the effective stage is `paper`, autopilot refuses to
run: it never sends practice-intended orders into a live account.

### 6.2 Live autopilot needs all of

1. `live_trading = true` in `config/trading.toml` (existing key 1).
2. `LIVE_TRADING_ENABLED=true` in the environment (existing key 2).
3. `AUTOPILOT_LIVE_ENABLED=true` in the environment, exactly `true` like key 2 (new key 3).
4. `stage = "live"` in `config/autopilot.toml`.
5. A valid mandate with `stage = 'live'`, `capital ≤ MAX_LIVE_CAPITAL`, and every limit no
   looser than the mandate the paper record was earned under.
6. A paper record that passes 6.3, computed from the database at each live entry, and
   its result written into the decision record.

Any one missing means no live entry. The dashboard shows which.

### 6.3 The minimum paper record

Computed by `autopilot/record.py` from the stored orders, fills and snapshots of the
paper stage. Only trades made under the same configuration count: the proposer config
hash, the analyst config hash and model, the risk limits hash and the mandate's exit
fields must all match the ones live autopilot would use. A change to any of them starts
the record again.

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
| F5 | Operations | Any duplicate order, any unexplained reconciliation mismatch, any autopilot position without a resting stop for more than 5 minutes in market hours, or fewer than 99% of alerts delivered within 5 minutes. |
| F6 | Too many halts from faults | More than 3 `BROKER_ERROR` or `CLOCK` halts in the period. |

After F1–F6 fail, the fault is fixed, and the record restarts from zero.

Passing is not proof of an edge. Thirty trades are too few to tell skill from luck;
the bar is set to catch clear failure, not to confirm success. The live mandate's
`MAX_LIVE_CAPITAL` ceiling exists for that reason.

### 6.4 The comparison with an index fund

* `Ra` = autopilot return on capital over the period:
  `(sleeve equity at end − capital) / capital`, after:
  broker fees as filled; FX conversion cost `fx_conversion_cost_pct` (0.25 in
  `config/risk_limits.toml`) on each conversion; stamp duty reserve tax of 0.5% on each
  UK share purchase — gov.uk: "You usually pay a tax or duty of 0.5% on the transaction"
  (https://www.gov.uk/tax-buy-shares, read 2026-12-08) — added in the calculation
  because a practice account may not charge it (not confirmed); and an assumed extra
  0.10% adverse slippage on each paper fill, because practice fills may be kinder than
  real ones (not confirmed; decision 6).
* `Rb` = the return of putting all of `capital` into the mandate's `benchmark_symbol`
  at the close of the first day and selling at the close of the last day, with
  dividends reinvested (adjusted close, as the importer already stores `adj_close`),
  less the fund's ongoing charge pro rata. The charge is taken from the fund's factsheet
  when the mandate is signed and recorded with it (no figure given here: not confirmed).
* The comparison uses the full capital for the fund, though autopilot is often partly in
  cash. That is the honest question: would buying the index fund have done better?
* The benchmark's daily prices must be in the data directory; the record refuses to
  compute without them.

## 7. Oversight

### 7.1 Daily summary

After the US close each trading day (22:30 `Europe/London`), and on demand
(`python -m finaethrex.autopilot summary --date ...`), a plain-text summary built only
from the database:

* Stage, mandate version and expiry, kill switch state, open halts.
* Every decision of the day, entry and exit, sent or skipped, with each check's value
  and limit (from `inputs_json`) and the reasons.
* Orders, fills (price, fee, slippage against the quote), resting orders placed or
  raised.
* Limits used: positions, trades today and this week, loss today, this week and in
  total against each limit, capital used.
* Paper record progress (6.3) in paper stage.

The same summary is shown on the dashboard and sent through the alert channel.

### 7.2 Alerts

Sent for every: entry sent, entry filled or partly filled, exit sent and filled, stop
placed or raised, halt raised or cleared, kill, close all, broker error, reconciliation
mismatch, and a heartbeat each trading day at 07:30 London. Each alert is first written
to an append-only `alerts` table, then sent; attempts go to `alert_attempts`. Unsent
alerts are retried every minute. Thirty minutes undelivered trips `ALERTS_DOWN` (4.10).
Missing a heartbeat tells the owner the server itself is down.

Alerts carry symbol, side, quantity, price and the reason; never a key, token or
account number.

**Channel options** (no paid service assumed; no third-party figure here is confirmed):

| Option | For | Against |
|---|---|---|
| Email over SMTP from the owner's own mailbox (app password in env) | Free with an existing mailbox; a durable record; no new account | Slower; can land in spam; not a loud phone alert |
| ntfy, self-hosted on the same server behind Caddy (open source) | Push to phone; free; content stays on our server | Down when the server is down (the heartbeat covers that); one more service to run |
| ntfy public server with a long random topic | Push to phone; nothing to host | Anyone who learns the topic reads it; depends on a free public service; limits not confirmed |
| Telegram bot | Push to phone; free; easy | Message content passes through Telegram; a bot token to protect |
| Dashboard only | Nothing new | Not an alert: nobody is told |

**Proposal:** email for everything (the record), plus self-hosted ntfy push for halts,
errors, kill, close all and a missed heartbeat. Both credentials from environment
variables. The sender is an interface (`AlertSender`) with a fake for tests, so the
channel can change without touching trading code (decision 12).

### 7.3 Dashboard page

`/autopilot`, read-only except the controls named here:

* Stage, why it is that stage (which key or check is missing), mandate version, signer,
  signed and expiry times, days left.
* Each limit with its used amount and the bound: positions, trades today/week, loss
  today/week/total against the floor, capital used.
* Open halts with code, detail and time, each with a clear form (reason required).
* "Stop autopilot" (5.1) and "Close all autopilot positions" (5.2).
* The last 50 decisions with their reasons; links to the existing decision trace.
* Paper record progress against R1, R2 and F1–F6.
* `/autopilot/mandate`: the signing form (1.3) and revoke.

## 8. Failure cases

| # | Case | What happens |
|---|---|---|
| 8.1 | Server stops mid-order | The order row and its client order id are written before the broker call (existing `orders` rule, and see broker design). On start-up, reconciliation asks the broker for every order without a final state. Found: its state and fills are recorded. Not found after 2 minutes: recorded as never reached the broker. An entry is never resent (one order per approval); the proposal is left as it is and a later run may propose again. A missing exit is re-proposed as a rule exit and sent. A filled entry without resting orders gets them at once (3.2). Any order whose state cannot be settled raises `BROKER_ERROR`. |
| 8.2 | Order sent twice | Prevented by `orders.approval_id UNIQUE`, `orders.client_order_id UNIQUE` and the broker's duplicate check on the client order id (see broker design). If reconciliation still finds more shares than recorded for an autopilot symbol, it raises `BROKER_ERROR` and sells the surplus quantity as a rule exit (`surplus`): reducing to the recorded position only lowers risk. |
| 8.3 | Partial fill | Entry orders are limit orders good for the day. Resting stop and target cover the filled quantity and grow with each fill. At the end of the day the unfilled rest is cancelled. Limits counted pre-trade on the full quantity, so a partial fill uses less than allowed. It counts as one trade. A partial exit is followed by a new exit of the rest at the next tick. |
| 8.4 | Broker rejects an order | Recorded as `rejected` with the broker's reason; `BROKER_ERROR` halt. An entry is not retried. An exit is retried as a new rule exit through the gate, up to 3 times 30 s apart; then a critical alert and the owner acts (the resting stop is still there unless it was what was rejected, in which case 3.2's 5-minute rule exits at market). |
| 8.5 | Market gaps through a stop | The resting stop becomes a market order and fills below the stop. The loss is more than planned. `FILL_SLIPPAGE` trips if the fill is more than `max_fill_slippage_pct` below the stop; the loss feeds 4.1–4.3. Stop-limit orders are not used: they may not fill at all in a gap. The design accepts that the drawdown floor can only be crossed by a gap; F2 then refuses live. |
| 8.6 | Clock is wrong | All times come from the injected `Clock` (`api/clock.py`), as the gate requires. Each tick compares it with the broker's server time (see "needs") and the system's NTP status. Skew over 5 s, NTP not synchronised, or `now` earlier than the latest autopilot record: `CLOCK` halt, no entry. Existing triggers already refuse an order earlier than its verdict or approval. Exits continue on the broker's resting orders. |
| 8.7 | Data source returns bad prices | The importer's checks (`data/importer/checks.py`) drop bad bars. At send time, E8 compares a live broker quote with the reference: a bad reference or quote fails the band, so no entry. For exits, a daily bar is suspect when its close moved more than 4 × ATR from the previous close, or differs from the broker's closing quote by more than 2%: the trailing stop is not raised on it, the time stop waits a day, and `STALE_DATA` trips. A stop is never lowered, so a bad low price cannot loosen protection. |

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
holds: the mandate is set by a person, the size by `risk/sizing.py`, the trailing and
time stops by rule in the risk module (`risk/exits.py`), and the analyst's only input
is its verdict and confidence, as now.

## What autopilot needs from the broker

Beyond the shared list in the broker design:

1. A quote for one symbol with the broker's own timestamp (E8). If the broker has none,
   automatic entry is not possible: E8 fails closed.
2. A live account provider: cash, positions with average price, `pnl_today` and start-of-
   day equity. `SnapshotAccountProvider` takes `pnl_today` as 0 and is not enough.
3. Replacing a resting stop at a higher price without a moment unprotected: an amend, or
   place-new-then-cancel-old with the broker's guarantee that both cannot fill.
4. Cancel every open entry order for the kill switch, and cancel one position's resting
   orders with a confirmation (5.2).
5. Day time-in-force for entry limit orders, or a cancel at the close.
6. Per-fill price, quantity, fee and time, to measure slippage and costs.
7. The broker's server time (8.6).
8. A way to tell autopilot positions from manual ones if both share one account: either
   our order records alone (this design) or a tag on the order.
9. Polling (or events) at least once a minute in market hours within the broker's rate
   limits, for reconciliation and fills.

Where the chosen broker cannot do one of these, the design says what stays off.

## Decisions needed from the owner

1. Accept the CLAUDE.md change in section 9, or keep per-trade approval (then autopilot
   is not built).
2. Where the mandate is signed: dashboard form with password + TOTP step-up (proposed),
   or a TOML file signed by a command.
3. The suggested first values and hard bounds in 1.2, especially the 50% of equity cap
   on `capital` and `max_total_loss_pct` 8 (bound 15).
4. `MAX_LIVE_CAPITAL` for the first live mandate (suggested £1,000).
5. Minimum shadow record before paper (suggested 4 succeeded weekly runs).
6. The paper record: 3 months / 63 trading days / 30 closed trades; F1–F6 thresholds;
   the assumed 0.10% paper slippage per fill.
7. Manual and autopilot positions in the same account: autopilot never enters a held
   symbol, and the approve flow refuses a manual entry in a symbol autopilot holds
   (proposed); or a separate broker account for autopilot.
8. Daily and weekly loss limits: halt entries only (proposed), or also close everything.
9. Keep the take-profit when the trailing stop is active (proposed), or drop it to let
   winners run.
10. On mandate expiry or revocation: let open positions run to their exits (proposed), or
    close them.
11. Analyst breaker thresholds: 20% failed, 40% disagreed.
12. Alert channel: email plus self-hosted ntfy (proposed), or one of the other options.
13. The benchmark index fund for the paper record (one fund, or one per market).
14. Entry windows: LSE 08:15–16:00, US 09:45–15:45 local time.
15. Whether the third key `AUTOPILOT_LIVE_ENABLED` is an environment variable only
    (proposed) or also a file key, like the existing pair.

## Guarded files per PR

"Guarded" follows the owner's list: the risk gate, sizing, the store and its triggers,
the approve/reject/manual-exit flow, the proposer, login/sessions, PAPER/LIVE mode, the
broker's order sending. Every PR marked guarded stops at green CI for the independent
check and is not merged by the agent.

| PR | Files | Guarded? |
|---|---|---|
| A1 | `CLAUDE.md` | No code; owner decides (decision 1) |
| A2 | `store/migrations/00NN_mandates.sql`, `store/store.py`, `store/models.py`, `tests/store/test_mandates.py` | Yes: store |
| A3 | `store/migrations/00NN_autopilot_approvals.sql`, `store/store.py` (`add_autopilot_approval`), `tests/store/test_autopilot_approvals.py` | Yes: store, triggers, approve path |
| A4 | `risk/mandate.py`, `risk/sizing.py`, `risk/__init__.py`, `tests/risk/test_mandate.py`, `tests/risk/test_sizing_caps.py` | Yes: risk, sizing |
| A5 | `risk/exits.py`, `tests/risk/test_exits.py` | Yes: risk |
| A6 | `proposer/proposer.py` (pass caps), `tests/proposer/...` | Yes: proposer |
| A7 | `autopilot/config.py`, `autopilot/stage.py`, `autopilot/breakers.py`, `config/autopilot.toml`, tests | Yes: PAPER/LIVE mode (stage) |
| A8 | `autopilot/engine.py` (shadow), `autopilot/__main__.py` (`tick`, `status`), `autopilot/ledger.py`, tests | No (writes decisions only) |
| A9 | `autopilot/kill.py`, `__main__.py` (`kill`, `clear-kill`, `clear-halt`), `api/app.py` routes, `api/templates/autopilot.html`, `tests/test_import_boundaries.py`, tests | Yes: controls that stop orders; dashboard POST routes |
| A10 | `api/mandate.py` (sign/revoke with step-up), `api/login_account.py` (step-up helper), templates, tests | Yes: login/sessions |
| A11 | `autopilot/alerts.py`, `autopilot/summary.py`, migration for `alerts`, tests | Yes: store (new tables only) |
| A12 | `autopilot/engine.py` paper entries, `broker/` send call | Yes: broker order sending, approve path |
| A13 | `autopilot/exits.py` (resting orders, trailing, time stop, review sells, close all, surplus) | Yes: broker order sending |
| A14 | `autopilot/record.py`, `autopilot/stage.py` live checks, `trading_mode.py` (third key) | Yes: PAPER/LIVE mode |
| A15 | `api/decisions.py` (refuse manual entry in an autopilot-held symbol, decision 7) | Yes: approve flow |

## Tests

All offline, on fixtures in `tests/fixtures/` and in-memory databases, with a fake
broker and a fake alert sender. The clock is always injected.

Store and triggers (A2, A3, A11):
* Each mandate bound: the value at the bound is accepted, one step past is refused, in
  code and by the `CHECK`.
* An order with an `actor = 'autopilot'` approval and no decision, a `skip` or
  `record_only` decision, a decision for another proposal, a shadow-stage decision, an
  expired, superseded or revoked mandate, or an uncleared halt: refused, each with its
  own message. The same at `sent_at` after a halt raised between approval and send.
* An autopilot exit under an expired, revoked or halted mandate: accepted.
* A live order backed by a paper-stage mandate: refused.
* Every new table refuses UPDATE, DELETE and INSERT OR REPLACE.
* Existing approve, reject and manual-exit tests still pass unchanged.

Risk (A4, A5):
* `check_entry`: one test per reason in 2.3, plus the budget arithmetic at the edge.
* Sizing with caps is never larger than without (property test over random inputs) and
  passes the gate's checks for the same inputs.
* Signature: a changed field or wrong key fails verification.
* Trailing stop: not active below the activation; never lowered; never at or above the
  market; no raise under 0.1 × ATR; suspect bar skipped. Time stop at day N−1, N, N+1.

Autopilot (A7–A9, A12–A14):
* Each entry check E1–E11 failing alone gives `skip` with that reason, and nothing sent.
* Shadow sends nothing, ever, whatever else is set.
* Paper refuses to run when `TradingMode.live` is true.
* Live: each of the six requirements in 6.2 missing alone means no live entry.
* Each breaker trips at its threshold and not one step before; a cleared halt whose
  condition holds is refused; `DRAWDOWN_FLOOR` cannot be cleared.
* Kill file present: no entry even with the database locked; kill command works with
  `data`, `analyst`, `proposer` and `pipeline` made unimportable (import-boundary test).
* Close all: cancels before selling; does not sell while a cancel is unconfirmed;
  leaves manual positions alone.
* Failure cases 8.1–8.7 each have a scenario test with the fake broker: crash after the
  order row, duplicate fill report, partial fills, rejection, gap fill, clock skew and
  backwards step, bad bar.
* Paper record: R1/R2 "not yet"; each of F1–F6 on its own gives "do not go live"; a
  config hash change restarts the record.

Alerts and summary (A11): every event kind produces one alert; a failing sender retries
and trips `ALERTS_DOWN` at 30 minutes; the summary lists every decision of the day.

## PR plan

Each PR is under about 600 lines including tests. Broker PRs (see broker design) come
first; nothing here sends an order until they are merged. "Stop" means stop at green CI
for the independent check, no merge by the agent.

| # | PR | Depends on | Approx. lines | Stop for independent check |
|---|---|---|---|---|
| A1 | CLAUDE.md wording (only if decision 1 is yes) | owner | 10 | Owner merges |
| A2 | Mandate, revocation and halt tables, Store methods | broker store PRs | 450 | Stop |
| A3 | Autopilot decisions, approval actor, order triggers | A2 | 500 | Stop |
| A4 | `risk/mandate.py` bounds, validity, signature, `check_entry`; sizing caps | A2 | 550 | Stop |
| A5 | `risk/exits.py` trailing and time stop rules | — | 300 | Stop |
| A6 | Proposer passes mandate caps to sizing | A4 | 200 | Stop |
| A7 | Autopilot config, stage resolution, breakers (pure) | A3, A4 | 550 | Stop |
| A8 | Shadow engine, tick and status commands, shadow ledger | A7 | 550 | No |
| A9 | Kill switch, halt clearing, `/autopilot` page (read-only plus kill and clear) | A7 | 550 | Stop |
| A10 | Mandate signing and revoke page with step-up | A4, A9 | 450 | Stop |
| A11 | Alerts, daily summary, heartbeat | A8 | 500 | Stop (new tables) |
| A12 | Paper entries through the broker | A8–A11, broker PRs | 500 | Stop |
| A13 | Exits: resting orders, trailing, time stop, review sells, close all, surplus | A5, A12 | 600 | Stop |
| A14 | Paper record and live stage with the third key | A13 | 500 | Stop |
| A15 | Approve flow refuses manual entry in an autopilot-held symbol | A3 | 150 | Stop |

Shadow mode (A8) can run for its 4 weeks while A9–A13 are written. Live (A14) is built
last and stays off until the paper record passes.
