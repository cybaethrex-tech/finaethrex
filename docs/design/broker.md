# Design: the broker module

Status: design only, for the owner's approval. Nothing here is built yet.
Written 2026-12-08. Autopilot (`docs/design/autopilot.md`) and crypto
(`docs/design/crypto.md`) depend on what this document specifies and refer to it as
"see broker design".

## 1. Summary

- The broker module turns an approved proposal into a real order at a broker, follows
  it until it is finished, records every step, and checks the broker's view of the
  account against ours.
- The first broker is the Trading 212 practice (demo) account, through Trading 212's
  public API. It is paper money. Live stays behind the existing two live keys.
- The approve flow does not change. The risk gate runs again just before sending, as
  the store already requires. The user still approves every order.
- Trading 212's order endpoints are **not idempotent** and take **no client order id**.
  We therefore write our own client order id to the store before sending, never resend
  on our own after an unclear result, and match broker orders to ours by reconciliation.
- Stops rest at Trading 212 as GTC stop orders. Trading 212 has no bracket or
  one-cancels-other order, so the platform does the "cancel the other one" itself.
- Keys come from the environment of a separate broker process. The dashboard never
  holds them. The API has no withdrawal endpoint.

## 2. What exists today

### 2.1 The broker package

`src/finaethrex/broker/__init__.py` is empty. Nothing in the platform sends an order.
The docstring of `src/finaethrex/api/decisions.py` says so: "Nothing here sends an
order: approving records a decision, and sending is the broker module's job."

### 2.2 The approve flow

`src/finaethrex/api/decisions.py`:

- `approve()` loads the proposal's trace, refuses if already decided, if there is no
  verdict, if its run is still running, failed, or superseded
  (`Store.latest_succeeded_run_id`), and refuses an entry whose latest verdict is a
  BLOCK. It then re-runs the gate (`_gate`) against the current account state, behind
  every approved-but-unsent order (`api/queries.py` `approved_unsent_orders`), stores
  the fresh verdict (`Store.add_risk_verdict`) and records the approval
  (`Store.add_approval`) only on a PASS.
- `reject()` records a rejection against the latest verdict.
- `propose_manual_exit()` creates a full exit of a held position, quantity and
  currency from the account state, and gates it. It still needs approval.
- Routes: `POST /proposals/{pid}/approve`, `POST /proposals/{pid}/reject`,
  `POST /attention/exit` in `src/finaethrex/api/app.py`.

### 2.3 The store already models orders

Migration `src/finaethrex/store/migrations/0001_initial.sql` already has:

- `orders`: one row per approval (`approval_id UNIQUE`), with `client_order_id UNIQUE`,
  `broker`, `mode` (`paper`/`live`), `payload_json`, `send_verdict_id` and `sent_at`.
  Its comment says: "Write the row before calling the broker: UNIQUE (approval_id) then
  stops a retry or a restart after a crash from sending the same approved proposal
  twice."
- Triggers on `orders`: `orders_need_approval`, `orders_approved_verdict_passed`,
  `orders_send_verdict_passed` (the send verdict must be a PASS for this proposal with
  a matching `order_hash`), `orders_not_before_send_verdict`,
  `orders_not_before_approval`, and append-only `orders_no_update`/`orders_no_delete`.
- `order_events`: `acknowledged`, `partially_filled`, `filled`, `cancelled`,
  `rejected`, with `order_events_after_send`.
- `fills`: `broker_fill_id`, integer `qty`, `price`, `fee`, `currency`, `side`, `leg`
  (`entry`, `stop`, `target`, `exit`), `UNIQUE (order_id, broker_fill_id)`, and the
  triggers `fills_no_overfill`, `fills_side_leg_fit_proposal`,
  `fills_close_within_entry`, `fills_after_send`.
- `Store.add_order` refuses `mode = live` unless `Store(allow_live=True)`; the
  dashboard builds the store with `allow_live=mode.live` and `api/app.py` refuses a
  mismatch.
- `Store.orders_sent_between` feeds the gate's `placed_today` and `placed_this_week`.

None of these is written by any code yet (`add_order`, `add_order_event`, `add_fill`
have no callers).

### 2.4 Account state

`src/finaethrex/account.py`: `AccountProvider` protocol; `SnapshotAccountProvider`
reads the latest `account_snapshots` row and takes `pnl_today` as 0. Its docstring:
"the broker module will supply a live provider later." The pipeline uses
`pipeline/account.py` `PipelineAccount` and writes a snapshot in its `snapshot` step
(`pipeline/weekly.py`).

### 2.5 Verdict freshness and the trading mode

- `risk/models.py` `Verdict.permits(order, limits, account, now)` is true only for a
  fresh PASS on the exact order, limits and account; fresh means within
  `verdict_max_age_seconds` (60 in `config/risk_limits.toml`, hard bounds 1 to 300).
- `src/finaethrex/trading_mode.py`: live only when `live_trading = true` in
  `config/trading.toml` **and** `LIVE_TRADING_ENABLED=true` in the environment.

### 2.6 Prices the proposer sets

`src/finaethrex/proposer/pricing.py`: an entry is a limit order (limit = reference ×
(1 + slippage), rounded up) with a stop and a target. All three are in the proposal and
covered by its `order_hash`, so the user approves the whole bracket at once.

## 3. Trading 212's public API, as read on 2026-12-08

Sources, all read 2026-12-08:

- [T212-DOCS] Trading 212 Public API reference: <https://docs.trading212.com/api>, and its
  OpenAPI file <https://docs.trading212.com/_bundle/api.yaml>.
- [T212-KEY] Help centre, "Trading 212 API key":
  <https://helpcentre.trading212.com/hc/en-us/articles/14584770928157-Trading-212-API-key>.
- [T212-FORUM] Community thread "Trading 212 API Update", page 8:
  <https://community.trading212.com/t/trading-212-api-update/87988?page=8>.
- Not read: the API terms, <https://www.trading212.com/legal-documentation/API-Terms_EN.pdf>
  (a PDF). The owner should read them before live use (decision 12).

### 3.1 Facts

| Topic | What the source says |
| --- | --- |
| Status | "This API is currently in **beta** and is under active development." [T212-DOCS] |
| Base URLs | "**Paper Trading (Demo):** `https://demo.trading212.com/api/v0`"; "**Live Trading (Real Money):** `https://live.trading212.com/api/v0`" [T212-DOCS] |
| Accounts | "enabled and usable only for **Invest and Stocks ISA** account types." [T212-DOCS]. "not currently available for SIPP accounts." [T212-KEY] |
| Currency | "Orders can be executed only in the **primary account currency**"; "Multi-currency accounts are not currently supported through the API." [T212-DOCS] |
| Auth | HTTP Basic: "provide your **API Key** as the username and your **API Secret** as the password". [T212-DOCS] |
| Key permissions | Each endpoint names a scope in its 403 response: `account`, `portfolio`, `metadata`, `orders:read`, `orders:execute`, `history:orders`, `history:transactions`, `history:dividends`, `pies:read`, `pies:write`. [T212-DOCS]. The help centre says to "review the available permissions (e.g., account data, history, orders, portfolio)". [T212-KEY] |
| IP allow-list | "you can optionally restrict your API keys to a specific set of IP addresses". [T212-DOCS]. Options are "Unrestricted (less secure)" or "Restrict access to trusted IPs (recommended)". [T212-KEY] |
| Secret shown once | The secret is shown once at creation. [T212-KEY] |
| Rate limits | "applied on a per-account basis, regardless of which API key is used or which IP address". Responses carry `x-ratelimit-limit`, `-period`, `-remaining`, `-reset`, `-used`. "a maximum of **50 pending orders** allowed per ticker, per account." [T212-DOCS] |
| Idempotency | For every place-order endpoint: "In this beta version, this endpoint is **not idempotent**. Sending the same request multiple times may result in duplicate orders." No request field carries a client reference. [T212-DOCS] |
| Selling | "To execute a sell order, you must provide a **negative** value for the `quantity` parameter". [T212-DOCS] |
| Time in force | `DAY`: "will automatically expire if not executed by midnight in the time zone of the instrument's exchange"; `GOOD_TILL_CANCEL`: "remains active indefinitely until it is either filled or explicitly cancelled". [T212-DOCS] |
| Stop trigger | "During regular trading hours, the `stopPrice` is triggered when the **ask** reaches or rises above `stopPrice` (buy stop), or when the **bid** reaches or falls below `stopPrice` (sell stop)." A Stop order "places a Market order once the `stopPrice` is reached." [T212-DOCS] |
| Extended hours | Market orders take `extendedHours`. Forum, staff reply 2026-02-03: "at the moment, only market orders are supported for Extended Hours Trading." [T212-FORUM] |
| Live order types | Forum, staff post 2026-01-29: "You can now place Limit, Stop, and Stop Limit orders via the API on real-money accounts." [T212-FORUM] |
| Order statuses | `LOCAL`, `UNCONFIRMED`, `CONFIRMED`, `NEW`, `CANCELLING`, `CANCELLED`, `PARTIALLY_FILLED`, `FILLED`, `REJECTED`, `REPLACING`, `REPLACED`. [T212-DOCS] |
| Order origin | `initiatedFrom`: `API`, `IOS`, `ANDROID`, `WEB`, `SYSTEM`, `AUTOINVEST`, `INSTRUMENT_AUTOINVEST`. [T212-DOCS] |
| Cancel | "Cancellation is not guaranteed if the order is already in the process of being filled. A successful response indicates the cancellation request was accepted." [T212-DOCS] |
| Fills | History items carry `order` and `fill` (`id`, `price`, `quantity`, `filledAt`, `walletImpact` with `fxRate`, `netValue`, `realisedProfitLoss`, `taxes` such as `STAMP_DUTY_RESERVE_TAX`, `CURRENCY_CONVERSION_FEE`). [T212-DOCS] |
| Instruments | `/equity/metadata/instruments` gives `ticker` (e.g. `AAPL_US_EQ`), `isin`, `currencyCode`, `maxOpenQuantity`, `workingScheduleId`; "Data is refreshed every 10 minutes." [T212-DOCS] |
| Pagination | Cursor based, `limit` default 20, maximum 50, follow `nextPagePath`. [T212-DOCS] |
| Pies | Pies endpoints are marked deprecated. [T212-DOCS] |
| Withdrawals | The OpenAPI file has no withdrawal, deposit or transfer endpoint (17 paths, 22 operations; those we use are in 3.2). [T212-DOCS] |

### 3.2 Endpoints we would use

All under `/api/v0`. Rate limits as stated per endpoint [T212-DOCS].

| Use | Method and path | Scope | Rate limit |
| --- | --- | --- | --- |
| Cash and totals | `GET /equity/account/summary` | `account` | 1 / 5 s |
| Positions | `GET /equity/positions` | `portfolio` | 1 / 1 s |
| Pending orders | `GET /equity/orders` | `orders:read` | 1 / 5 s |
| One pending order | `GET /equity/orders/{id}` | `orders:read` | 1 / 1 s |
| Order history and fills | `GET /equity/history/orders` | `history:orders` | 20 / 1 min |
| Instruments | `GET /equity/metadata/instruments` | `metadata` | 1 / 50 s |
| Exchange hours | `GET /equity/metadata/exchanges` | `metadata` | 1 / 30 s |
| Limit order | `POST /equity/orders/limit` (`ticker`, `quantity`, `limitPrice`, `timeValidity`) | `orders:execute` | 1 / 2 s |
| Market order | `POST /equity/orders/market` (`ticker`, `quantity`, `extendedHours`) | `orders:execute` | 50 / 1 min |
| Stop order | `POST /equity/orders/stop` (`ticker`, `quantity`, `stopPrice`, `timeValidity`) | `orders:execute` | 1 / 2 s |
| Stop-limit order | `POST /equity/orders/stop_limit` | `orders:execute` | 1 / 2 s |
| Cancel | `DELETE /equity/orders/{id}` | `orders:execute` | 50 / 1 min |

Not used: pies (deprecated, and they move money between pies), dividends, transactions
and exports. The client refuses any path not in this table (section 12).

### 3.3 Not confirmed

Each of these must be settled on the practice account, by hand, with the recordings kept
as fixtures (PR B1), before the code that depends on it is merged.

1. **LSE prices in pence.** Whether LSE instruments report `currencyCode` `GBX` and take
   `limitPrice`/`stopPrice` in pence. The docs do not say. Our risk config rejects GBX
   (`config/risk_limits.toml`: "GBX (pence) is rejected"), so the adapter would convert
   pounds to pence on the way out and back on the way in.
2. **LSE ticker format.** Only `AAPL_US_EQ` appears in the docs. How `VOD` on the LSE is
   named is not confirmed; we map by a reviewed file, not by a rule (section 6.4).
3. **Two pending sells on the same shares.** Whether Trading 212 accepts a GTC stop and a
   GTC limit sell that together exceed the holding, or reserves shares per order. Not
   documented. Section 7 depends on it.
4. **A sell for shares no longer held.** Whether a triggered stop with no shares left is
   rejected (Invest accounts cannot go short) or does something else. Not documented.
5. **What a DAY order looks like after expiry.** `EXPIRED` is not in the status list.
   Probably `CANCELLED` in history; not confirmed.
6. **Fractional shares.** The request examples use `quantity: 0.1`, and a user reported
   "invalid quantity precision 4" when selling 5.59032128 shares [T212-FORUM]. Precision
   and minimums are not documented. We send whole shares only (section 13).
7. **Whether demo and live keys are separate.** The help centre says only "API Key
   versions may differ between real and demo accounts" [T212-KEY].
8. **Whether the demo account can be an ISA.** Not stated.
9. **Whether demo fills are realistic.** How the demo account prices fills and partial
   fills is not documented. Paper results may look better than live.
10. **Clock reference.** The API does not document a server time endpoint. We would read
    the standard HTTP `Date` header and the order's `createdAt`; whether `Date` is sent
    is not confirmed.
11. **Key expiry and scopes at creation.** Whether a key can be created with only some
    scopes is implied by the scoped 403 messages but not shown step by step; expiry is
    not stated [T212-KEY].
12. **Rate limits not stated** for `POST`/`DELETE` beyond those in 3.2, and for
    `/equity/history/exports`.

## 4. Where the broker sits

A new process, the **broker worker** (`python -m finaethrex.broker run`), separate from
the dashboard and the pipeline.

```
dashboard (approve, reject, manual exit) ──writes──▶ store ◀──reads/writes── broker worker ──HTTPS──▶ Trading 212
pipeline (weekly run, proposals)        ──writes──▶ store
```

- The dashboard keeps no broker key. Approving still only records a decision.
- The worker holds the key, sends approved orders, polls their state, places protective
  orders, reconciles, and records everything.
- The worker must not import the web stack. `approved_unsent_orders` moves from
  `api/queries.py` to a neutral module (`finaethrex/orders.py`) used by both
  `api/decisions.py` and the worker, with an import-boundary test like those in
  `tests/test_import_boundaries.py`.
- One worker at a time: it takes an exclusive lock file next to the database at start
  and refuses to run if it cannot.

## 5. The Broker interface

`src/finaethrex/broker/interface.py`. Pure data in and out; no store access inside a
broker implementation. Quantities are `int` now (section 13 for fractional).

```python
class Broker(Protocol):
    name: str                      # "trading212"
    mode: OrderMode                # PAPER or LIVE, fixed at construction
    capabilities: Capabilities

    def account(self) -> BrokerAccount: ...             # currency, cash free, cash reserved, total
    def positions(self) -> tuple[BrokerPosition, ...]: ...
    def open_orders(self) -> tuple[BrokerOrder, ...]: ...
    def order(self, broker_order_id: str) -> BrokerOrder | None: ...   # None if not pending
    def history(self, since: datetime) -> tuple[BrokerOrder, ...]: ... # finished orders with fills
    def instruments(self) -> tuple[BrokerInstrument, ...]: ...
    def place(self, request: OrderRequest) -> PlaceResult: ...
    def cancel(self, broker_order_id: str) -> CancelResult: ...
    def server_time(self) -> datetime | None: ...       # from the last response, if known
```

- `OrderRequest`: `client_order_id`, `symbol` (ours), `side`, `qty`, `kind`
  (`market`, `limit`, `stop`, `stop_limit`), `limit_price`, `stop_price`,
  `time_in_force` (`day`, `gtc`), `currency`.
- `PlaceResult` is one of: `Accepted(broker_order_id, status, raw)`,
  `Refused(code, detail, raw)` (the broker said no: a 400, 401 or 403), or
  `Unknown(detail)` (timeout, 408, 5xx, connection lost after the request left: the
  order may or may not exist). `place()` never retries by itself.
- `BrokerOrder`: `broker_order_id`, `symbol`, `side`, `qty`, `filled_qty`, `kind`,
  prices, `status` (ours, section 8.2), `created_at`, `origin` (`api` or `other`),
  `fills: tuple[BrokerFill, ...]`, `raw`.
- `BrokerFill`: `broker_fill_id`, `qty`, `price`, `currency`, `fee` (sum of taxes in
  the fill currency, the rest kept in `raw`), `fx_rate`, `filled_at`.
- `Capabilities`: `resting_stop`, `resting_take_profit`, `one_cancels_other`,
  `fractional`, `extended_hours_limit`. For Trading 212: `True`, `True`, `False`,
  `False` (we do not use it yet), `False`.
- There is no method that moves money, and none will be added. A test asserts the
  protocol's method names are exactly the list above.

Implementations:

1. `FakeBroker` (`broker/fake.py`): in memory, scripted by tests; can be told to return
   `Unknown`, refuse, partly fill, lose an order, or run its clock wrong.
2. `Trading212Broker` (`broker/trading212.py`): the HTTP adapter over the endpoints in
   3.2, using `httpx` (moved from the dev extras to a runtime dependency, decision 10).

## 6. How an approved proposal becomes an order

### 6.1 Unchanged

The user approves in the dashboard as today. The gate runs at approval
(`decisions.approve`) and again at send. The database refuses an order without an
approved PASS (`orders_need_approval`, `orders_approved_verdict_passed`) and without a
PASS send verdict on the same `order_hash` (`orders_send_verdict_passed`). The LLM
never touches size, stop or limit: the broker sends the proposal's own quantity and
prices, never new ones.

### 6.2 The send step

The worker loops over approved-but-unsent proposals, oldest approval first. For each:

1. **Preconditions**, each a recorded skip with a reason if it fails: no active broker
   halt (section 9.4); the last reconciliation is clean and younger than
   `max_reconcile_age_seconds`; clock skew within limit (section 10.6); the market for
   the symbol is open or the order is a DAY limit that may queue (decision 6); the
   symbol maps to a broker ticker (6.4); no other unfinished leg for this symbol.
2. **Fresh account state** from the broker (`BrokerAccountProvider`, section 9.2).
3. **Send verdict.** In one store transaction: run `evaluate()` for this order behind the
   other approved-unsent orders, store it with `Store.add_risk_verdict`. If it is a
   BLOCK, commit and stop here: the order is not sent, and the card says "blocked at
   send" with the reasons.
4. **Order row before sending.** In the same transaction, if the verdict passed and
   `Verdict.permits(order, limits, account, now)` holds: generate a client order id
   (`f2x-` + 26-character ULID, sortable by time), insert the `orders` row
   (`Store.add_order`, `mode` from the trading mode) and its first `order_legs` row
   (section 8.1) with the exact request body, then **commit**.
5. **Send** with `Broker.place`. Then, in a new transaction, record the result as a
   `leg_events` row: `accepted` with the broker order id, `rejected` with the reason,
   or `unknown`.
6. **Follow up** by polling (section 8.3).

The gate run, the verdict and the order row are one transaction, so a crash leaves either
nothing or an order row with no result, never a sent order with no row.

### 6.3 What is sent

| Proposal | Broker order |
| --- | --- |
| Entry (buy, from an analysis) | `LIMIT`, `timeValidity = DAY`, `limitPrice` = proposal `entry_price`, `quantity` = proposal `qty` |
| Exit (sell; analysis, rule or manual) | First cancel this symbol's resting stop and target (7.3), then `MARKET`, `quantity` = −held qty, `extendedHours = false` |
| Stop after an entry fills | `STOP`, `GOOD_TILL_CANCEL`, `stopPrice` = proposal `stop`, `quantity` = −filled qty |
| Target after an entry fills | `LIMIT`, `GOOD_TILL_CANCEL`, `limitPrice` = proposal `target`, `quantity` = −filled qty (section 7) |

### 6.4 Symbols

`config/broker/trading212_symbols.csv`: `symbol,market,broker_ticker,isin,currency`,
for example `AAPL.US,US,AAPL_US_EQ,...`. Generated by a script from the recorded
instrument list and reviewed by a person before commit; the worker refuses to send a
symbol that is not in it, or whose instrument data (currency, ISIN) no longer agree
with the latest instrument list. No code derives a broker ticker from our symbol.

## 7. Stops and targets at the broker

Trading 212 offers resting GTC stop orders and resting GTC limit orders, but no bracket
or one-cancels-other order (3.1). So:

### 7.1 The stop always rests at the broker

When the entry leg reaches a final state with some quantity filled, the worker places a
GTC sell stop for the filled quantity at the proposal's stop, before anything else. The
stop then works when our system is down. Limits of this:

- It triggers only "during regular trading hours", on the bid, and then becomes a market
  order: a gap through the stop fills at the next price, possibly far below the stop.
  The gate's loss per trade is measured at the stop, so a gap can lose more than the
  limit. This is a property of stop orders, not something code can remove.
- **Window with no stop:** between the entry fill and the stop being accepted. The worker
  places the stop on its next poll after the fill (seconds). If the worker is down after
  the entry fills, there is no stop until it starts again; on start, placing missing
  stops is the first thing it does, before any new send (section 9.3).
- A partly filled entry: the worker waits for the DAY entry to finish (filled, cancelled
  or expired at midnight exchange time), then places one stop for the total filled.
  The window can therefore be up to the rest of that day (decision 5 offers the
  alternative: a stop for each fill, replaced by cancel-then-place as more fills arrive).

### 7.2 The target: two options

- **Option A (recommended if 3.3 item 3 and 4 check out on the demo):** the target also
  rests at the broker as a GTC sell limit. When one of stop or target fills, the worker
  cancels the other. If the worker is down when one fills, the other stays pending
  until the worker starts again. The risk then is an orphan sell; Invest accounts cannot
  short, so we expect a rejection (not confirmed, 3.3 item 4), and the platform refuses a
  new entry in a symbol that still has any open leg (6.2 step 1), so an orphan can never
  sell a new position's shares.
- **Option B (if the demo shows Trading 212 refuses two sells on the same shares):** only
  the stop rests at the broker. The worker watches the price and, when the target is
  reached, cancels the stop and sends a market sell. This only works while the worker
  runs, and a cancelled stop leaves a short unprotected moment.

Decision 4.

### 7.3 Exits cancel the resting legs first

An approved exit cancels the symbol's stop and target, waits until both are confirmed
cancelled (or one is filled, in which case the exit sells only what is still held, or
nothing), then sends the market sell. If a cancel is refused because the order is
already filling, the worker waits for the fill and re-reads the position before
sending. An exit is never refused for being an exit; it can only wait for the broker.

### 7.4 Brokers without resting orders

If a later broker's `Capabilities.resting_stop` is false, the worker refuses to send an
entry to it at all (a recorded refusal). Watching the price in our process is not good
enough for the only protection a position has. Autopilot and crypto rely on this rule.

## 8. Order and fill records

### 8.1 New tables (migration `0011_broker.sql`, guarded)

The existing `orders` row stays the approved order as a whole. Each request sent to the
broker for it is a **leg**: the entry, the stop, the target, an exit, or a replacement.

```sql
CREATE TABLE order_legs (
    id              INTEGER PRIMARY KEY,
    order_id        INTEGER NOT NULL REFERENCES orders (id),
    leg             TEXT NOT NULL CHECK (leg IN ('entry', 'stop', 'target', 'exit')),
    client_leg_id   TEXT NOT NULL UNIQUE,      -- the order's client_order_id + '-' + leg + '-' + n
    kind            TEXT NOT NULL CHECK (kind IN ('market', 'limit', 'stop', 'stop_limit')),
    qty             INTEGER NOT NULL CHECK (typeof(qty) = 'integer' AND qty > 0),
    request_json    TEXT NOT NULL CHECK (json_valid(request_json)),
    created_at      TEXT NOT NULL              -- written before the request is sent
);

CREATE TABLE leg_broker_ids (                  -- the broker's id, once known
    leg_id          INTEGER PRIMARY KEY REFERENCES order_legs (id),
    broker_order_id TEXT NOT NULL,
    found_by        TEXT NOT NULL CHECK (found_by IN ('response', 'reconciliation')),
    recorded_at     TEXT NOT NULL,
    UNIQUE (broker_order_id)                   -- one broker order is never two of our legs
);

CREATE TABLE leg_events (
    id          INTEGER PRIMARY KEY,
    leg_id      INTEGER NOT NULL REFERENCES order_legs (id),
    status      TEXT NOT NULL CHECK (status IN ('accepted', 'partially_filled', 'filled',
                    'cancel_requested', 'cancelled', 'expired', 'rejected', 'unknown', 'lost')),
    detail_json TEXT NOT NULL CHECK (json_valid(detail_json)),
    occurred_at TEXT NOT NULL
);

ALTER TABLE fills ADD COLUMN leg_id INTEGER REFERENCES order_legs (id);

CREATE TABLE reconciliations (...);   -- section 9
CREATE TABLE broker_halts (...);      -- section 9.4
CREATE TABLE broker_halt_clears (...);
```

Columns follow the conventions in `0001_initial.sql` (timestamp GLOBs, plain-text
decimals). Triggers, all `BEFORE INSERT`:

- `order_legs_fit_order`: the leg fits the proposal, as `fills_side_leg_fit_proposal`
  does: an entry proposal has an `entry` leg (buy) and `stop`/`target` legs (sell); an
  exit proposal has only `exit` legs. An `entry` or `exit` leg's quantity equals the
  proposal's; a `stop` or `target` leg's is no more than the entry quantity filled.
- `order_legs_one_entry`: at most one `entry` leg per order: the entry is never sent
  twice, whatever the code does.
- `order_legs_one_live_per_kind`: no new `stop` (or `target`) leg while another `stop`
  (or `target`) leg of the same order has no final event.
- `order_legs_after_order`: `created_at >= orders.sent_at`.
- `leg_events_after_leg`, and `leg_events_final`: nothing follows `filled`,
  `cancelled`, `expired`, `rejected` or `lost` (`unknown` can be followed by anything).
- `fills_leg_matches`: a fill with `leg_id` has the same `order_id` and `leg` as its
  leg. Existing fills have `leg_id` NULL; new code always sets it.
- Append-only `no_update`/`no_delete` triggers on every new table.

`order_events` keeps its meaning for the order as a whole and is written from the entry
or exit leg: `acknowledged` when that leg is accepted, `partially_filled`, `filled`,
`cancelled`, `rejected`.

The existing `orders.sent_at` is the time the row was written, just before the request.
`Store.orders_sent_between` therefore counts an order whose send failed; for the gate's
daily and weekly counts that errs on the safe side. The name stays.

### 8.2 Order states

Our states, as named in the shared rules: **pending** (leg written, no result yet),
**accepted**, **partially filled**, **filled**, **rejected**, **cancelled**; plus
**expired** (a DAY order not filled by midnight), **unknown** (send result unclear) and
**lost** (unknown, then not found at the broker after the grace period). Trading 212's
statuses map as:

| Trading 212 | Ours |
| --- | --- |
| `LOCAL`, `UNCONFIRMED` | pending (id known) |
| `CONFIRMED`, `NEW` | accepted |
| `PARTIALLY_FILLED` | partially filled |
| `FILLED` | filled |
| `CANCELLING` | cancel requested |
| `CANCELLED` | cancelled, or expired for a DAY order past its day with no cancel request from us |
| `REJECTED` | rejected |
| `REPLACING`, `REPLACED` | not expected (we never replace): recorded, and the worker halts |

### 8.3 Following an order

The worker polls `GET /equity/orders/{id}` (1 / 1 s) for its own open legs and reads
`GET /equity/history/orders` (20 / min) for finished ones and their fills. Each new
fill is recorded once (`UNIQUE (order_id, broker_fill_id)` already stops duplicates).
The fill price is in the instrument's currency (pence converted to pounds for LSE if
3.3 item 1 holds); taxes and the conversion fee go into `fee` and the raw item into the
leg event's detail.

## 9. Reconciliation

### 9.1 When

On worker start, before anything else; every `reconcile_interval_seconds` (proposed
300) while running; after any `unknown` result; and before each send if the last one is
older than `max_reconcile_age_seconds` (proposed 120).

### 9.2 What

One reconciliation reads `account`, `positions`, `open_orders` and `history` since the
last one, and compares:

1. **Positions:** the broker's quantity per ticker against ours. Ours is: starting
   positions (the snapshot taken when the broker was first connected, decision 8) plus
   every recorded fill. Any difference is a mismatch.
2. **Open orders:** every pending broker order must match one of our open legs (by
   broker order id). A pending order we do not know (`initiatedFrom` `WEB`, `IOS`,
   ...: placed by hand; or `API` from a key not ours) is a mismatch.
3. **Our open legs:** each must be pending at the broker or finished in its history.
   A leg the broker has finished gets its final event and fills now.
4. **Unknown legs:** see 10.1.
5. **Cash:** the broker's free cash is recorded; it is not compared to a figure of ours
   (we do not model fees and FX exactly), but a negative free cash is a mismatch.

The result is a `reconciliations` row (`started_at`, `finished_at`, `result` in
`clean`/`mismatch`/`failed`, `broker_json` the raw reads, `differences_json`), and on
`clean` an `account_snapshots` row (`run_id` NULL) from the broker's account and
positions, marked at the broker's current prices.

`BrokerAccountProvider` (in `account.py`, guarded because it feeds the gate) gives the
gate: cash and positions from the latest clean reconciliation's snapshot; equity from the
broker; `start_of_day_equity` from the first clean snapshot of the market day;
`pnl_today` = equity now − start-of-day equity (replacing the 0 that
`SnapshotAccountProvider` assumes); `placed_today`/`placed_this_week` as today. The
dashboard's approve flow uses it too once the broker is connected (decision 8), so the
gate at approval and at send see the same account.

### 9.3 Start-up order

1. Take the worker lock.
2. Reconcile.
3. Resolve `unknown` legs (10.1).
4. Place missing stops for filled entries; cancel orphan legs (a target or stop whose
   position is gone).
5. Only then send anything new.

### 9.4 Halts

A mismatch, a failed reconciliation three times running, an unexpected broker status,
or clock skew over the limit writes a `broker_halts` row. While any halt is not cleared,
the worker sends **no new entries**. It still follows open orders, places missing stops,
and sends approved exits (exits are never blocked; if the halt is a position mismatch on
that symbol, the exit's quantity is the broker's, not ours, and the exit still goes
through the gate). A person clears a halt in the dashboard with a written reason
(`broker_halt_clears`: `halt_id`, `reason`, `cleared_at`, the signed-in user); the
next reconciliation must be clean before sending resumes. Autopilot's circuit breakers
can reuse these tables (see autopilot design).

## 10. Failure handling

### 10.1 Server dies mid-order

| When it died | State in the store | What the worker does on start |
| --- | --- | --- |
| Before the send transaction committed | nothing | nothing: the approval is still unsent and goes through the gate again |
| After commit, before the request left | leg, no event | treated as `unknown` |
| After the request left, before the result was recorded | leg, no event | treated as `unknown` |
| After the result was recorded | leg with `accepted` | follows it as normal |

For an `unknown` leg (no broker id): search pending orders and history for an `API`
order with the same ticker, side, quantity, kind and price, created at or after the
leg's `created_at`, not already linked to another leg. Exactly one match: link it
(`found_by = reconciliation`). None, after a grace period (`unknown_grace_seconds`,
proposed 300) covering both pending and history: record `lost`. More than one: halt
for a person. Because the platform keeps at most one unfinished leg per symbol
(6.2 step 1, and the `order_legs_one_*` triggers), more than one match should only
happen if someone else places orders with our key.

### 10.2 Duplicate send

- The same approval cannot become two orders: `orders.approval_id UNIQUE` (existing).
- The same order cannot have two entry legs: `order_legs_one_entry` (new).
- The worker never resends after `unknown`. A `lost` entry is not retried: the trade is
  simply missed and the next weekly run may propose it again. A `lost` exit lets the
  user propose a new manual exit straight away (`pending_exit` in `api/queries.py`
  already ignores exits that have an order).
- If Trading 212 itself duplicates an order (one request, two orders), reconciliation
  sees a second pending order it cannot match, halts, and the person cancels it.
- One worker at a time (the lock in section 4).

### 10.3 Partial fill

The entry's fills are recorded as they come. The DAY limit order keeps working until it
fills or expires. Then one stop (and target) for the total filled (7.1). Exits sell what
the broker says is held. `fills_no_overfill` and `fills_close_within_entry` (existing)
stop the records claiming more than was ordered or bought.

### 10.4 Rejection

`Refused` or a `REJECTED` status is a final `rejected` event with the broker's reason,
shown on the proposal's card. Not retried. A rejected **stop** is a halt and an alert on
the dashboard: the position is unprotected and a person must act (place one by hand in
the dashboard, decision 9, or exit).

### 10.5 Broker down or rate limited

- Reads fail: no reconciliation, so no new sends (the reconciliation age check in
  6.2). Resting stops at the broker still work.
- `429`: wait until `x-ratelimit-reset`, never retry sooner. The client keeps its own
  per-endpoint budget from the published limits so it rarely sees a 429.
- `401`/`403`: a refused key or missing scope: halt, with the scope named.
- A place request that times out or gets 408 or 5xx: `unknown` (10.1).

### 10.6 Clock wrong

The gate never reads the clock; the worker passes `now`. Verdict freshness is 60 s, so
our clock matters. The worker compares its clock with the broker's `Date` header (3.3
item 10) and with `createdAt` of orders it just placed. A difference over
`max_clock_skew_seconds` (proposed 5) halts new sends. If the broker gives no time
reference, the worker refuses to start unless the host runs a time sync service
(checked by `timedatectl show -p NTPSynchronized`), decision 7. The store's own
triggers (`orders_not_before_send_verdict`, `fills_after_send`) also refuse records
whose times go backwards.

### 10.7 Other cases

- **Broker data disagrees with ours on currency or ticker:** refuse to send (6.4).
- **Instrument no longer tradable** (missing from the instrument list): refuse entries;
  exits are still sent, and a rejection is shown.
- **Quantity over `maxOpenQuantity`:** refuse to send, recorded.
- **Corporate actions:** a `STOCK_SPLIT` or similar fill type changes the broker's
  quantity: reconciliation shows a mismatch and halts; a person clears it after
  checking. Resting stops after a split are cancelled by the worker and re-placed only
  after the person confirms the new stop price (decision 9).

## 11. LIVE stays behind the live keys

- The broker's mode is fixed at construction from `load_trading_mode()`. Paper uses
  only `https://demo.trading212.com/api/v0` and only the demo key variables. Live uses
  only `https://live.trading212.com/api/v0` and only the live key variables. The two
  base URLs are constants in one place; a test checks a paper broker can never be built
  with the live URL or live key.
- A live broker is built only when `TradingMode.live` is true **and** the store was built
  with `allow_live=True` (as `api/app.py` already checks for the dashboard). `orders.mode`
  records which one was used, and `Store.add_order` already refuses `live` otherwise.
- At start the worker reads the account summary and compares its account `id` with the
  one configured for that mode (`config/broker.toml`: `demo_account_id`,
  `live_account_id`). A key for the wrong account stops the worker.
- This plan builds and tests paper only. Turning on live is a separate later PR
  (decision 2), and live autopilot has its own extra key (see autopilot design).

## 12. Keys

### 12.1 Storage

- Environment variables, read only by the worker: `T212_DEMO_API_KEY`,
  `T212_DEMO_API_SECRET` (and later `T212_LIVE_API_KEY`, `T212_LIVE_API_SECRET`).
- On a server: a root-owned `EnvironmentFile` (mode 600) for the worker's systemd unit
  only, like the existing `/etc/finaethrex` directory in `docs/deploy-demo.md`. The
  dashboard's unit does not get it.
- Never in the repo, config files, the store, logs, exceptions or fixtures. The
  `Authorization` header is built inside `httpx`'s auth object; the client's logging and
  error messages print the method, path and status only. A test scans recorded
  fixtures and captured logs for the key values used in the test.
- Key created with only the scopes we use: `account`, `portfolio`, `metadata`,
  `orders:read`, `orders:execute`, `history:orders`. Not `pies:*`,
  `history:transactions`, `history:dividends`. The worker checks at start that each
  needed endpoint answers, and reports a missing scope by name.
- IP restricted to the server's static IP ("Restrict access to trusted IPs
  (recommended)" [T212-KEY]).

### 12.2 What a stolen key could do

- **Demo key:** trade play money and read the demo account. No real loss.
- **Live key, with our scopes, used from an allowed IP:** read the account's cash,
  positions and order history; place and cancel orders: buy anything tradable up to
  the free cash, sell every holding, cancel our resting stops. The financial damage is
  bounded by the account's value plus losses from bad trades; it could, for example,
  buy a thinly traded share at a poor price. It cannot withdraw or transfer money: the
  API as published on 2026-12-08 has no such endpoint (3.1). This must be re-checked
  whenever Trading 212 changes the API (a checklist item in the worker's README, and
  the recorded OpenAPI file kept in fixtures with its date).
- **From another IP**, with the IP restriction on: refused (per [T212-KEY]; how strictly
  is not confirmed).
- Reconciliation would show any order we did not place as a mismatch and halt within
  `reconcile_interval_seconds`; it cannot undo it. The response is to delete the key in
  the Trading 212 app ("irreversible" [T212-KEY]) and create a new one.

## 13. Fractional quantities: later

Today every quantity is an integer: `proposals.qty`, `fills.qty`, `order_legs.qty`,
`risk.Position.qty`, `risk/sizing.py` (`_floor`). Trading 212 accepts decimal quantities
but their precision rules are not documented (3.3 item 6). Fractional support is a
later extension, needed by crypto (see crypto design): a new migration that adds
decimal-text quantity columns beside the integer ones, sizing that rounds down to the
broker's quantity step from the instrument data, and the triggers rewritten for
decimal text. It touches the risk gate, sizing and the store, so every PR of it stops
for the independent check. The `Broker` interface already carries `Capabilities.fractional`
so a fractional broker can say so.

## 14. Tests (all offline)

Recorded fixtures under `tests/fixtures/broker/trading212/`:

- Recorded from the demo account by a script run by a person
  (`scripts/record_trading212.py`, needs the demo key in the environment): account
  summary, positions, instruments (cut to our universe), exchanges, one limit buy
  placed, pending and then filled, one partly filled if the demo can produce one, a GTC
  stop and a GTC limit sell on the same shares (3.3 item 3), a cancel, a DAY order
  expired overnight, a 400 refusal, a 429 with its headers. The script drops the
  `Authorization` header, replaces the account id and money amounts it is told to, and
  writes the date recorded into each file.
- The OpenAPI file as read on 2026-12-08 (`api-2026-12-08.yaml`), so a later change of
  the API is a visible diff.

Tests:

- `tests/broker/test_trading212_client.py`: each endpoint against its fixture through
  `httpx.MockTransport`; sell quantities negative; pence conversion (if 3.3 item 1
  holds); path allow-list refuses anything else, including `pies`; 408, 5xx and a
  dropped connection give `Unknown`; 400/401/403 give `Refused`; 429 waits for
  `x-ratelimit-reset`; no key value in any log line or exception text.
- `tests/broker/test_interface.py`: the protocol has exactly the listed methods; no
  money-moving names.
- `tests/broker/test_mode.py`: paper never uses the live URL or live keys; live refused
  unless both live flags and `allow_live`; wrong account id stops the worker.
- `tests/store/test_broker_migration.py`: every new trigger, each with one passing and
  one refused insert; append-only on every new table; migration applies to a copy of
  a database at 0010.
- `tests/broker/test_send.py` (with `FakeBroker`): the order row is committed before
  `place` is called (the fake checks the store when called); a BLOCK at send sends
  nothing; a stale verdict is refused; halts stop entries but not exits; one unfinished
  leg per symbol.
- `tests/broker/test_failures.py`: crash at each point in 10.1 (the fake raises
  `SystemExit` at the chosen point; a new worker starts on the same database); unknown
  then found, unknown then lost, two matches then halt; duplicate at the broker then
  halt; partial fill then one stop for the total; rejected stop then halt; clock skew
  then halt.
- `tests/broker/test_protective.py`: stop placed after the entry fills; target placed
  (option A) and the other cancelled when one fills; exit cancels both first; orphan
  legs cancelled at start; no entry while a leg is open.
- `tests/broker/test_reconcile.py`: clean; position mismatch; unknown pending order from
  `WEB`; missed fill picked up from history; snapshot written only on clean.
- `tests/test_import_boundaries.py`: importing `finaethrex.broker` does not import the
  web stack.
- No test opens a socket: a `conftest.py` fixture in `tests/broker/` replaces
  `socket.socket.connect` with one that fails.

## 15. Decisions needed from the owner

1. **Approve this design** as the foundation for autopilot and crypto.
2. **Live:** confirm that this plan builds paper (Trading 212 demo) only, and that
   enabling live is a separate later PR you approve on its own.
3. **Account type** for the later live account: Invest or Stocks ISA. (The API supports
   both [T212-DOCS]; whether the demo can be an ISA is not confirmed.)
4. **Target order:** option A (both stop and target rest at Trading 212, the platform
   cancels the other) or option B (only the stop rests; the target is watched by the
   worker). A depends on the demo test of 3.3 items 3 and 4.
5. **Partly filled entry:** one stop once the DAY entry finishes (simpler, unprotected
   until then; recommended) or a stop per fill, replaced as fills arrive.
6. **Entry orders while the market is closed:** send DAY limits only during the
   symbol's regular session (recommended), or let them queue.
7. **Clock:** accept a 5-second skew limit, and refusing to start without time sync if
   the broker gives no time reference.
8. **Source of truth for the account:** once the broker is connected, the broker's
   reconciled state replaces the pipeline's carried-forward snapshot for the gate at
   approval and at send. Starting positions are the broker's positions at the moment
   of connection. Also: the practice account is used only by the platform (orders placed
   by hand in the app cause a halt).
9. **Manual protective stop:** add a dashboard action to re-place a rejected or
   cancelled stop at the proposal's stop price, after a halt (guarded, approve flow).
10. **Dependency:** move `httpx` from the dev extras to the runtime dependencies.
11. **Intervals:** reconcile every 300 s; refuse sends if the last clean reconciliation
    is older than 120 s; unknown-order grace period 300 s.
12. **API terms:** read Trading 212's API terms (PDF, not read for this design) before
    live use.
13. **Approvals that are never sent:** an approved entry not sent by the end of its
    market day lapses, recorded in a new `approval_lapses` table, so old approvals do
    not stack up ahead of new ones in the gate (`approved_unsent_orders`). Exits never
    lapse.
14. **Independent check for PR B1:** it handles the broker key but sends no orders;
    stop it for the independent check too (recommended), or merge on review.

## 16. Guarded files per PR

| PR | Guarded files touched |
| --- | --- |
| B1 | None of the listed guarded areas; it handles the broker key (decision 14). |
| B2 | `src/finaethrex/store/migrations/0011_broker.sql` (new), `src/finaethrex/store/store.py`, `src/finaethrex/store/models.py`, `src/finaethrex/store/__init__.py` |
| B3 | `src/finaethrex/account.py` (gate input), `src/finaethrex/store/store.py` (snapshot and halt writes) |
| B4 | `src/finaethrex/broker/send.py` (order sending), `src/finaethrex/api/decisions.py` and `src/finaethrex/api/queries.py` (moving `approved_unsent_orders`), `src/finaethrex/orders.py` (new), `src/finaethrex/store/migrations/0012_approval_lapses.sql` (if decision 13) |
| B5 | `src/finaethrex/broker/protective.py` (sends stops, targets and exits), `src/finaethrex/broker/send.py` |
| B6 | `src/finaethrex/api/app.py` and a new `src/finaethrex/api/halts.py` (halt clear and, if decision 9, manual stop: approve flow); `src/finaethrex/api/decisions.py` if the approve flow switches to `BrokerAccountProvider` |

## 17. PR plan

Each PR under about 600 lines, one at a time, each merged before the next.
"Stop" means: stop at green CI for the independent check, do not merge.

| PR | Content | Approx. lines | Stop? |
| --- | --- | --- | --- |
| B0 | Before code: a person creates a demo key and runs the recorder for the read-only fixtures, and the manual demo checks for 3.3 items 1 to 5. Results written into this document. | doc only | merge on review |
| B1 | `broker/interface.py`, `broker/models.py`, `broker/fake.py`, `broker/trading212.py` read-only (account, positions, orders, history, instruments, exchanges), path allow-list, rate limiting, key from env, `scripts/record_trading212.py`, fixtures, client tests, import-boundary test. `httpx` to runtime deps. No `place` or `cancel`. | ~550 | stop (decision 14) |
| B2 | Migration `0011_broker.sql` (order_legs, leg_broker_ids, leg_events, fills.leg_id, reconciliations, broker_halts, broker_halt_clears, triggers), Store methods and models, migration tests. | ~550 | **stop** |
| B3 | Reconciliation (read only), `BrokerAccountProvider`, `config/broker.toml`, symbol map and its generator, worker command `reconcile`, halts on mismatch. | ~500 | **stop** |
| B4 | The send path: `finaethrex/orders.py`, send verdict, order row before send, `place`/`cancel` in the Trading 212 adapter (demo only), unknown/lost handling, polling and fills, worker lock, worker `run`. Approval lapses if decision 13. | ~600 | **stop** |
| B5 | Protective legs: stop after fill, target per decision 4, cancel-the-other, exit cancels legs first, orphan clean-up on start, rejected-stop halt. | ~450 | **stop** |
| B6 | Dashboard: order and leg status on the proposal card and trace, reconciliation status and halts with a clear form, the account source line, manual stop if decision 9. | ~500 | **stop** |
| Later | Live (decision 2); fractional quantities (section 13, with crypto). | | **stop** |

After B6, the platform can trade the Trading 212 practice account end to end with every
order approved by a person. Autopilot builds on B4 to B6.
