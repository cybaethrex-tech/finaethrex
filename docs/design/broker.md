# Design: the broker module

Status: design only. Nothing here is built yet. Written 2026-12-08; the owner answered
the decisions the same day and asked for four additions (A to D) before anything is
built. Section 15 records the decisions taken; the text below already follows them.
The owner answered the remaining decisions in a second round the same day (15.1): no
live trading through Trading 212, and the live broker is undecided. No decision is
open (section 16).
Autopilot (`docs/design/autopilot.md`) and crypto (`docs/design/crypto.md`) depend on
what this document specifies and refer to it as "see broker design".

## 1. Summary

- The broker module turns an approved proposal into a real order at a broker, follows
  it until it is finished, records every step, and checks the broker's view of the
  account against ours.
- The first broker is the Trading 212 practice (demo) account, through Trading 212's
  public API. It is paper money, and Trading 212 is for the paper phase only: there
  will be no live trading through it (decisions 3 and 21). **The live broker is
  undecided**; it will be one that offers company accounts with an API, in a second
  broker design. The `Broker` interface and the store therefore carry nothing specific
  to Trading 212 (section 5.1).
- The approve flow does not change. The risk gate runs again just before sending, as
  the store already requires. The user still approves every order.
- Trading 212's order endpoints are **not idempotent** and take **no client order id**.
  We therefore write our own client order id to the store before sending, never resend
  on our own after an unclear result, and match broker orders to ours by reconciliation.
- Before an entry is sent, the worker checks a current price from a named source and
  refuses the entry if the price has moved too far from the reference price or is at
  or below the stop (section 6.5). Trading 212's API has no quote endpoint.
- Stops rest at Trading 212 as GTC stop orders, one for each newly filled quantity as
  it is seen. A filled share waits for its stop at most one poll plus one placing slot
  (about 4 seconds while the worker and Trading 212 are up; section 7.3 states the
  limits of that bound). A stop is never cancelled and replaced to grow it. Trading
  212 has no bracket or one-cancels-other order, so the platform does the "cancel the other one" itself.
- Keys come from the environment of a separate broker process. The dashboard never
  holds them. The API has no withdrawal endpoint.
- Trading 212 opens accounts for individuals only, not companies (section 3.1), which
  is why it is not the live broker. Whether a GBP account can buy US shares through
  its API is settled by the demo check (3.3 item 13); if not, the paper phase trades
  LSE shares only and US shares stay in research (decision 15).
- Live trading stays behind the existing two live keys, and in addition
  `Trading212Broker` cannot be built in live mode at all (section 11).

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
- [T212-FORUM7] The same thread, page 7:
  <https://community.trading212.com/t/trading-212-api-update/87988?page=7>.
- [T212-LIMITS] API reference, "API limitations":
  <https://docs.trading212.com/api/section/general-information/api-limitations>.
- [T212-BIZ] Help centre, "Can I open a business account?":
  <https://helpcentre.trading212.com/hc/en-us/articles/360007542138-Can-I-open-a-business-account>
  (the page shows no date).
- [YAHOO-DELAY] Yahoo Help, "Exchanges and data providers on Yahoo Finance":
  <https://help.yahoo.com/kb/SLN2310.html>.
- Could not be read (HTTP 403 to an automated reader): Trading 212's multi-currency
  pages <https://www.trading212.com/multi-currency> and
  <https://www.trading212.com/learn/investing-101/multi-currency-accounts>. Nothing in
  this document relies on them.
- Not read: the API terms, <https://www.trading212.com/legal-documentation/API-Terms_EN.pdf>
  (a PDF). The owner will read them; live is blocked until they confirm the terms allow
  automated trading (decision 12, taken; section 11).

### 3.1 Facts

| Topic | What the source says |
| --- | --- |
| Status | "This API is currently in **beta** and is under active development." [T212-DOCS] |
| Base URLs | "**Paper Trading (Demo):** `https://demo.trading212.com/api/v0`"; "**Live Trading (Real Money):** `https://live.trading212.com/api/v0`" [T212-DOCS] |
| Accounts | "enabled and usable only for **Invest and Stocks ISA** account types." [T212-DOCS]. "not currently available for SIPP accounts." [T212-KEY] |
| Currency | "Orders can be executed only in the **primary account currency**"; "Multi-currency accounts are not currently supported through the API. Meaning your account, position and result values in the responses will be in the primary account currency." [T212-LIMITS]. The schemas also describe positions held in another currency: `averagePricePaid` is "in instrument currency", and `fxImpact` "Only applies to positions with instrument currency that differs from the accounts"; fills carry an `fxRate`. [T212-DOCS]. What this means for a GBP account buying US shares is not confirmed (3.3 item 13). |
| Who can hold an account | "Currently, a business account cannot be opened with Trading 212. Trading accounts can only be set up for personal use." [T212-BIZ]. So Trading 212 offers accounts to individuals only. An ISA can in any case only be held by an individual (the owner's note; the ISA rules were not re-read for this design). |
| Quotes | The API has no quote or market-data endpoint. The only current price it gives is `currentPrice` on an open position ("Current price, in instrument currency, of a single share") [T212-DOCS], so only for shares already held. |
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
7. **Whether demo and live keys are separate.** No longer matters: there is no live
   Trading 212 account (decisions 3 and 21). The help centre says only "API Key
   The help centre says only "API Key versions may differ between real and demo
   accounts" [T212-KEY].
8. **Whether the demo account can be an ISA.** Not stated. No longer matters
   (decision 3 no longer applies).
9. **Whether demo fills are realistic.** How the demo account prices fills and partial
   fills is not documented. Paper results may look better than live.
10. **Clock reference.** The API does not document a server time endpoint. We would read
    the standard HTTP `Date` header and the order's `createdAt`; whether `Date` is sent
    is not confirmed.
11. **Key expiry and scopes at creation.** Whether a key can be created with only some
    scopes is implied by the scoped 403 messages but not shown step by step; expiry is
    not stated [T212-KEY].
12. **Rate limits not stated** for `POST`/`DELETE` beyond those in 3.2, and for
    `/equity/history/exports`. Also not stated: whether the limit order and stop order
    endpoints (1 / 2 s each) share one budget. The design assumes they do (section 7.3).
13. **Whether a GBP account can buy US shares through the API.** The API says "Orders can
    be executed only in the **primary account currency**" and that multi-currency
    accounts are not supported through it [T212-LIMITS]. Yet the schemas describe
    positions whose instrument currency differs from the account's (`fxImpact`) and
    fills with an `fxRate` [T212-DOCS], which suggests a GBP account buys US shares with
    automatic conversion. The only first-hand statements found are from users: one
    wrote that an account fixed to euros "basically prevents you to ever use API with
    US stocks" (mary74, 2026-01-13, [T212-FORUM7]); no staff reply. Not confirmed. We
    screen 167 US shares, so this decides whether Trading 212 can serve the US market at
    all. The demo check (PR B0) places a limit buy of one share of a US instrument from
    the GBP demo account and records the result. If it is refused, US entries are not
    sent to Trading 212 (the worker refuses them with a recorded reason): the paper
    phase trades LSE shares only and US shares stay in research (decision 15, taken).
    A second broker design follows either way (decision 21).
14. **Several pending stop sells on one instrument.** Whether Trading 212 accepts several
    GTC stop sells on the same instrument whose quantities add up to the position, and,
    with option A, a GTC limit sell for the whole position on top of them (so pending
    sells add up to twice the holding). Not documented. Section 7 depends on it.
15. **Partial fills before an order finishes.** Whether `GET /equity/orders/{id}` shows
    `filledQuantity` rising while a limit order is partly filled, and whether
    `/equity/history/orders` lists the fills before the order finishes. Not
    documented. Per-fill stops (7.1) use `filledQuantity`; fill records with prices
    may only arrive when the order finishes.
16. **Which costs appear in `walletImpact.taxes`** on the demo account, in which currency,
    and whether the currency conversion fee is charged on demo fills. Not documented.
17. **A sell stop at or above the current bid.** Whether Trading 212 accepts it (and so
    triggers it at once) or refuses it. Not documented. Section 6.5 depends on it.
18. **Out of hours** (asked for by the autopilot design). Whether a GTC stop or GTC
    limit sell placed outside the regular session is accepted and rests until the
    open; whether a resting stop can trigger in pre-market or after-hours trading (the
    docs say a stop triggers "During regular trading hours" [T212-DOCS], which suggests
    not); and what a market sell placed while the market is closed does (the docs say
    it "will be queued to execute when the market next opens" [T212-DOCS]). Not
    confirmed on the demo.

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
    name: str  # free text recorded in orders.broker, e.g. "trading212"
    mode: OrderMode  # PAPER or LIVE, fixed at construction
    capabilities: Capabilities

    def account(self) -> BrokerAccount: ...  # currency, cash free, cash reserved, total
    def positions(self) -> tuple[BrokerPosition, ...]: ...
    def open_orders(self) -> tuple[BrokerOrder, ...]: ...
    def order(self, broker_order_id: str) -> BrokerOrder | None: ...  # None if not pending
    def history(self, since: datetime) -> tuple[BrokerOrder, ...]: ...  # finished orders with fills
    def instruments(self) -> tuple[BrokerInstrument, ...]: ...
    def place(self, request: OrderRequest) -> PlaceResult: ...
    def cancel(self, broker_order_id: str) -> CancelResult: ...
    def server_time(self) -> datetime | None: ...  # from the last response, if known
```

- `OrderRequest`: `client_order_id`, `symbol` (ours), `side`, `qty`, `kind`
  (`market`, `limit`, `stop`, `stop_limit`), `limit_price`, `stop_price`,
  `time_in_force` (`day`, `gtc`), `currency`.
- `PlaceResult` is one of: `Accepted(broker_order_id, status, raw)`,
  `Refused(reason, detail, raw)` (the broker said no; `reason` is ours: `invalid`,
  `unauthorised`, `forbidden`, `insufficient_funds`, `market_closed`, `other`), or
  `Unknown(detail)` (the request may or may not have created an order). `place()`
  never retries by itself. Each adapter maps its own responses to these.
- `BrokerOrder`: `broker_order_id`, `symbol` (ours), `side`, `qty` (always positive),
  `filled_qty`, `kind`, prices (in the currency's main unit), `status` (ours, section
  8.2), `created_at`, `origin` (`ours` or `other`), `fills: tuple[BrokerFill, ...]`,
  `raw`. Contract: `filled_qty` is current; `fills` may lag it (a broker may report
  fill records only when the order finishes).
- `BrokerFill`: `broker_fill_id`, `qty`, `price`, `currency`, `costs: tuple[BrokerCost,
  ...]`, `fx_rate` (or None), `filled_at`.
- `BrokerCost`: `kind` (ours: `stamp_duty`, `fx_conversion`, `transaction_fee`,
  `other`), `amount`, `currency`, `broker_label` (the broker's own name for it, kept
  for the record only).
- `Capabilities`: `resting_stop`, `resting_take_profit`, `one_cancels_other`,
  `fractional`, `extended_hours_limit`, `live_allowed`. For Trading 212: `True`,
  `True`, `False`, `False` (we do not use it yet), `False`, `False`.
- There is no method that moves money, and none will be added. A test asserts the
  protocol's method names are exactly the list above.

### 5.1 Nothing specific to Trading 212 outside its adapter (decisions 3 and 21)

Trading 212 is the paper-phase broker only, so everything that is particular to it
stays in `broker/trading212.py` and its fixtures. Audit of this design:

| Trading 212 detail | Where it lives |
| --- | --- |
| Base URL, HTTP Basic key and secret, scopes, the path allow-list | adapter only |
| Sell quantity sent as a negative number | adapter: the interface quantity is always positive with a `side` |
| Ticker format (`AAPL_US_EQ`) | adapter, through `config/broker/trading212_symbols.csv`; the interface uses our symbols |
| LSE prices in pence, if confirmed (3.3 item 1) | adapter: the interface uses the currency's main unit |
| Order statuses (`LOCAL`, `CONFIRMED`, ...) | adapter's mapping to ours (8.2) |
| `initiatedFrom` | adapter maps it to `origin` `ours`/`other` |
| `walletImpact.taxes` names, `fxRate`, `netValue` | adapter maps them to `BrokerCost` kinds and `fx_rate`; raw kept in `raw` |
| Fills appearing only in history, `filledQuantity` on the pending order | adapter: `order()` returns a current `filled_qty`; the interface allows fills to lag |
| HTTP codes 400/401/403/408/429/5xx | adapter maps them to `Refused` reasons or `Unknown` |
| Rate limits (1 per 2 s for stops and limits, ...) | adapter: it waits for its own budget inside each call; the worker's send queue only decides the order of requests |
| The 50-pending-orders-per-ticker limit | adapter reports it through `Capabilities` as a number later if needed; today the worker's own cap (10 stops) is lower |
| Demo account id | `config/broker.toml` under `[trading212]` |

Store tables (8.1) name no broker: `orders.broker` is free text, `leg_broker_ids`
holds any broker's id as text, `fill_costs` holds our cost `kind` with the broker's
label as free text, and statuses are ours. A test checks that `broker/interface.py`,
`broker/models.py` and the migrations contain no Trading 212 term.

### 5.2 Implementations

1. `FakeBroker` (`broker/fake.py`): in memory, scripted by tests; can be told to return
   `Unknown`, refuse, partly fill, lose an order, or run its clock wrong.
2. `Trading212Broker` (`broker/trading212.py`): the HTTP adapter over the endpoints in
   3.2, using `httpx` (moved from the dev extras to a runtime dependency, decision 10).
   **Demo only in code:** its one base URL is `https://demo.trading212.com/api/v0`; the
   live URL is not in the adapter or its allow-list at all, and constructing it with
   `mode = LIVE` raises.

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
   `max_reconcile_age_seconds`; clock skew within limit (section 10.6); the symbol's
   regular session is open (entries are sent only then: decision 6, taken); the
   symbol maps to a broker ticker (6.4); no other unfinished leg for this symbol; no
   other entry of any symbol is still unfinished (one entry in flight at a time, so
   per-fill stops never compete for the order budget: 7.3); for a US symbol, the demo
   check of 3.3 item 13 passed.
2. **Fresh account state** from the broker (`BrokerAccountProvider`, section 9.2).
3. **Price check** (entries only; addition A, section 6.5). A refusal is recorded and
   nothing is sent.
4. **Send verdict.** In one store transaction: run `evaluate()` for this order behind the
   other approved-unsent orders, store it with `Store.add_risk_verdict`. If it is a
   BLOCK, commit and stop here: the order is not sent, and the card says "blocked at
   send" with the reasons.
5. **Order row before sending.** In the same transaction, if the verdict passed and
   `Verdict.permits(order, limits, account, now)` holds: generate a client order id
   (`f2x-` + 26-character ULID, sortable by time), insert the `orders` row
   (`Store.add_order`, `mode` from the trading mode) and its first `order_legs` row
   (section 8.1) with the exact request body, then **commit**.
6. **Send** with `Broker.place`. Then, in a new transaction, record the result as a
   `leg_events` row: `accepted` with the broker order id, `rejected` with the reason,
   or `unknown`.
7. **Follow up** by polling (section 8.3).

The gate run, the verdict and the order row are one transaction, so a crash leaves either
nothing or an order row with no result, never a sent order with no row.

### 6.3 What is sent

| Proposal | Broker order |
| --- | --- |
| Entry (buy, from an analysis) | `LIMIT`, `timeValidity = DAY`, `limitPrice` = proposal `entry_price`, `quantity` = proposal `qty` |
| Exit (sell; analysis, rule or manual) | First cancel this symbol's resting stop and target (7.3), then `MARKET`, `quantity` = −held qty, `extendedHours = false` |
| Stop for each newly filled quantity | `STOP`, `GOOD_TILL_CANCEL`, `stopPrice` = proposal `stop`, `quantity` = −(quantity filled since the last stop) (7.1) |
| Target once the entry finishes | `LIMIT`, `GOOD_TILL_CANCEL`, `limitPrice` = proposal `target`, `quantity` = −total filled (7.2) |

### 6.4 Symbols

`config/broker/trading212_symbols.csv`: `symbol,market,broker_ticker,isin,currency`,
for example `AAPL.US,US,AAPL_US_EQ,...`. Generated by a script from the recorded
instrument list and reviewed by a person before commit; the worker refuses to send a
symbol that is not in it, or whose instrument data (currency, ISIN) no longer agree
with the latest instrument list. No code derives a broker ticker from our symbol.

### 6.5 Price check at send (addition A)

The proposer prices an entry from the last run's close (`proposals.reference_price`,
`reference_date`, migration 0005). The limit order caps what we pay, but not what we
pay *less*: if a share opens far below that close after bad news, the buy fills lower,
the stop may already be above the market, and it triggers at once. So before an entry
is sent the worker needs a current price.

**Where a current price can come from** (all read 2026-12-08):

| Source | Gives a current price for a share we do not hold? | Delay | Terms |
| --- | --- | --- | --- |
| Trading 212 API | No. No quote endpoint; `currentPrice` only on open positions [T212-DOCS]. | n/a | n/a |
| Yahoo Finance, through `yfinance` (the platform's current importer, `data/importer/yahoo.py`, which today fetches daily history only) | Yes, unofficially. | London Stock Exchange: "20 min"; Nasdaq: "Real-time"; NYSE equities: not listed (only "NYSE Indices", 15 min) [YAHOO-DELAY]. Not confirmed for NYSE shares. | Yahoo states that "All data provided on Yahoo Finance is provided for informational purposes only" and that it is not meant for trading [YAHOO-DELAY]. `yfinance` is an unofficial library. |
| The paid provider planned for about 2026-12-19 | Not known: no provider is chosen yet. | Not confirmed. | Not confirmed. |

**Chosen:** a `QuoteSource` interface (`broker/quotes.py`: `quote(symbol) -> Quote`
with `price`, `currency`, `as_of`, `source`, `licensed_for_trading`). The first
implementation is `YahooQuoteSource` over `yfinance`, **for the practice account
only**. It is acceptable there because no money is at risk; it is not acceptable for
live, given Yahoo's own words above. A live broker refuses to start unless its quote
source is marked `licensed_for_trading`, which only a reviewed PR can set, after the
owner has read that provider's terms (decision 16). The paid provider, once chosen,
gets its own `QuoteSource` and replaces Yahoo if its terms and delay allow.

**The check** (a pure function, `risk/price_check.py` `check_entry_price`, so it lives
with the gate and is guarded; limits in `config/risk_limits.toml` with hard bounds in
`risk/config.py`):

1. The quote must be from the symbol's **current regular session** (its `as_of` after
   today's open on the market's calendar). With Yahoo's 20-minute delay for London, no
   LSE entry can be sent in roughly the first 20 minutes of the session. This is
   intended: the gap after bad news happens at the open.
2. The quote must be no older than `max_quote_age_seconds` for its market at the time
   of the check (proposed: LSE 1500, US 300; bounds 60 to 1800). Older: refused as
   stale.
3. `|quote − reference_price| / reference_price` must be no more than
   `max_entry_price_move_pct` (proposed 2; bounds 0.5 to 5), in either direction.
4. The quote must be above the proposal's `stop`.
5. The quote's currency must be the proposal's (after the pence conversion, 3.3 item 1).

A refusal is recorded with the quote and the reason, the entry is not sent, and the
card shows why. The approval stays unsent; the worker may check again at its next pass
until the approval lapses at the end of the market day (decision 13). Every check,
passed or refused, is a `price_checks` row (8.1), and the database refuses an entry
leg without a passed check for the same proposal made no more than
`verdict_max_age_seconds` before it. Exits are never price-checked: an exit is never
blocked.

**If an entry still fills at or below its stop** (a delayed quote, a fast fall, a source
that is wrong): the stop for that quantity is placed as usual (7.1). A sell stop at or
above the bid triggers at once, so this is an immediate market sell of that quantity,
carried out by the stop the user approved; no new approval is needed. The worker also
records the event (`leg_events` detail `filled_through_stop`), raises a broker halt
(9.4) and shows an alert. Whether Trading 212 accepts a sell stop above the bid or
refuses it is not confirmed (3.3 item 17); if it refuses, the worker sends a market sell
for that quantity instead, recorded as a `stop` leg of kind `market`. This is decision 17,
taken (15.1).

## 7. Stops and targets at the broker

Trading 212 offers resting GTC stop orders and resting GTC limit orders, but no bracket
or one-cancels-other order (3.1). The stop and target are part of the proposal the user
approved (its `order_hash` covers them), so placing, cancelling and re-placing them at
the proposal's prices needs no new approval.

### 7.1 A stop for each fill, as it arrives (decision 5, taken)

- The worker polls the unfinished entry with `Broker.order` (for Trading 212,
  `GET /equity/orders/{id}`). Each time its `filled_qty` has risen since the last stop, it places one more GTC sell stop at
  the proposal's stop price, for exactly the newly filled quantity. Several fills seen
  in one poll become one stop.
- A stop is **never cancelled and replaced to grow it**. A position bought in three
  tranches has three stops, all at the same price.
- Each stop records the cumulative filled quantity it covers up to (`fill_mark`, 8.1),
  so a restart never places a second stop for the same tranche.
- The stop triggers only "during regular trading hours", on the bid, and then becomes a
  market order: a gap through the stop fills at the next price, possibly far below the
  stop. The gate's loss per trade is measured at the stop, so a gap can lose more than
  the limit. This is a property of stop orders, not something code can remove.
- Whether Trading 212 accepts several pending stop sells on one instrument adding up to
  the position is not confirmed (3.3 item 14). If the demo refuses, per-fill stops
  cannot work as decided, and the owner chooses again (decision 18).

### 7.2 The target (decision 4, taken)

- **Option A, if the demo confirms 3.3 items 3, 4 and 14:** once the entry has
  finished (filled, cancelled, or expired at midnight exchange time), the worker places
  one GTC sell limit at the proposal's target for the total filled quantity. Several
  stops and one target are then pending together, and pending sells add up to twice
  the holding; the platform keeps them consistent itself (7.4).
- **Option B, otherwise:** only stops rest at the broker. The worker watches the price
  (the quote source of 6.5) and, when the target is reached, cancels all the stops and
  then sends a market sell for the holding. This only works while the worker runs, and
  the shares are without a stop between the cancels and the sell.

### 7.3 How fast a stop follows a fill, honestly

- Stops and limit orders are each limited to 1 request every 2 seconds per account
  [T212-DOCS]. Whether the two share one budget is not stated (3.3 item 12); the
  design assumes they do.
- The worker keeps one send queue for all placing requests, in this priority: stops
  first, then exits, then targets, then entries. A stop never waits behind anything but
  another stop.
- Only one entry is unfinished at a time (6.2 step 1), and each poll of it produces at
  most one stop. So at most one stop is ever waiting in the queue, apart from stops
  being re-placed after a start-up or a partial exit.
- Hence the bound: a newly filled share waits for its stop at most **one poll interval
  plus one 2-second placing slot plus the request time**. The worker polls the
  unfinished entry every 2 seconds (`GET /equity/orders/{id}` allows 1 per second), so
  the stated bound is about 4 seconds plus network time while the worker and Trading 212
  are up. It is not a bound when the worker is down, when Trading 212 is down or
  returns 429, or when a stop is rejected; those cases are in section 10, and on start
  the worker places missing stops before anything else (9.3).
- The broker allows "a maximum of **50 pending orders** allowed per ticker" [T212-DOCS].
  Because fills seen in one poll share one stop, a position rarely has more than a few.
  If one position's stops reach `max_stops_per_position` (proposed 10), the worker
  still places stops (protection comes first) but raises a halt for new entries and an
  alert.

### 7.4 Keeping stops and the target consistent

The rule: **the total of pending stops is never less than the shares held**, and is
brought as close to the holding as it can be without breaking that rule.

- **The target fills in full:** the worker cancels every stop of the position.
- **The target fills in part:** the holding drops. The worker cancels whole stops,
  newest first, while the remaining stops still cover the holding. What is left over
  is at most one stop's quantity too much; that excess can only cause a sell for shares
  no longer held, which we expect to be refused (3.3 item 4).
- **One stop fills:** the holding drops by that stop's quantity, and the other stops
  still cover exactly what is held. The target (option A) now exceeds the holding: the
  worker cancels it and places a new target for the remaining holding. A target is not
  protection, so cancel-then-place is acceptable for it.
- **All stops fill** (a gap triggers them together, as they share one price): the
  worker cancels the target.
- **Worker down when one side fills:** the other side stays pending until the worker
  starts again and reconciles (9.3). An orphan sell can at worst be refused for
  shares not held (not confirmed, 3.3 item 4); the platform refuses a new entry in a
  symbol that still has any open leg (6.2 step 1), so an orphan can never sell a new
  position's shares.

### 7.5 Exits, including partial exits

An approved exit cancels the position's target and every stop, waits until each is
confirmed cancelled or filled, then sends a market sell for what the broker says is
still held (or nothing, if a stop or the target already sold it). If a cancel is
refused because the order is already filling, the worker waits for the fill and re-reads
the position before sending. An exit is never refused for being an exit; it can only
wait for the broker. If the exit's market order fills only in part and the rest is
cancelled or rejected, the worker places a new stop at the entry proposal's stop price
for the shares still held (a `stop` leg with no `fill_mark`, reason
`after_partial_exit`), and a target if option A is in force.

**When a sent exit stops counting as "on its way" (owner, 8 Dec 2026).** Since PR #60, an
exit counts as on its way (so no second manual-exit form is offered) while it can still be
approved, or while it is approved and unsent, or while its order is sent and not finished.
Once orders go to a broker, a sent exit also stops counting as on its way, and the
manual-exit form shows again with the reason, when either:

- the broker reports its order `lost` (section 8.2), or
- the order has had no broker event (no `order_events` row and no change found by
  reconciliation) for longer than `exit_silence_limit_seconds`, a required setting in the
  broker config with no default.

The holding then appears under Action needed with that reason. The PR that adds order
events must include a test for both cases: a lost exit order offers the form again, and a
sent exit order with no event past the limit offers the form again, while one inside the
limit still offers no second form anywhere.

### 7.6 Brokers without resting orders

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
    fill_mark       INTEGER,                   -- stops only: cumulative entry fill covered up to
    reason          TEXT NOT NULL CHECK (reason IN ('send', 'per_fill', 'after_entry',
                        'replace_target', 'after_partial_exit', 'through_stop')),
    request_json    TEXT NOT NULL CHECK (json_valid(request_json)),
    created_at      TEXT NOT NULL              -- written before the request is sent
);
-- One stop per tranche: a restart can never place the same tranche's stop twice.
CREATE UNIQUE INDEX order_legs_stop_tranche ON order_legs (order_id, fill_mark)
    WHERE leg = 'stop' AND fill_mark IS NOT NULL;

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

CREATE TABLE fill_costs (                      -- addition C: each cost as the broker reports it
    id          INTEGER PRIMARY KEY,
    fill_id     INTEGER NOT NULL REFERENCES fills (id),
    kind        TEXT NOT NULL CHECK (kind IN ('stamp_duty', 'fx_conversion',
                    'transaction_fee', 'other')),
    broker_label TEXT NOT NULL,                -- the broker's own name, for the record only
    amount      NOT NULL,                      -- plain-text decimal, as reported
    currency    TEXT NOT NULL,
    charged_at  TEXT,
    UNIQUE (fill_id, broker_label)
);

CREATE TABLE price_checks (                    -- addition A: every check, passed or refused
    id              INTEGER PRIMARY KEY,
    proposal_id     INTEGER NOT NULL REFERENCES proposals (id),
    source          TEXT NOT NULL,             -- e.g. 'yahoo'
    quote_price     NOT NULL,                  -- plain-text decimal, in the proposal's currency
    quote_as_of     TEXT NOT NULL,
    reference_price NOT NULL,
    stop            NOT NULL,
    limits_hash     TEXT NOT NULL,
    result          TEXT NOT NULL CHECK (result IN ('pass', 'stale', 'moved', 'at_or_below_stop',
                        'wrong_session', 'currency', 'no_quote')),
    checked_at      TEXT NOT NULL
);

CREATE TABLE reconciliations (...);   -- section 9
CREATE TABLE broker_halts (...);      -- section 9.4
CREATE TABLE broker_halt_clears (...);
```

Columns follow the conventions in `0001_initial.sql` (timestamp GLOBs, plain-text
decimals). Triggers, all `BEFORE INSERT`:

- `order_legs_fit_order`: the leg fits the proposal, as `fills_side_leg_fit_proposal`
  does: an entry proposal has an `entry` leg (buy) and `stop`/`target` legs (sell); an
  exit proposal has only `exit` legs. An `entry` or `exit` leg's quantity equals the
  proposal's. A `stop` leg has `fill_mark` set exactly when its reason is `per_fill`.
- `order_legs_stop_cover`: a new `stop` leg, added to the stops of the same order that
  have no final event, never covers more than the entry quantity filled less the
  quantity already sold by stop, target and exit legs. Stops are only ever added for
  shares held, so the database refuses a stop that would grow cover past the holding.
- `order_legs_one_target`: no new `target` leg while another `target` leg of the same
  order has no final event, and its quantity is no more than the shares held.
- `order_legs_entry_needs_price_check`: an `entry` leg needs a `price_checks` row for
  the same proposal with `result = 'pass'`, made no more than 300 seconds (the hard
  ceiling of `verdict_max_age_seconds`) before the leg. The worker applies the
  configured, shorter limit; the trigger is the backstop.
- `order_legs_one_entry`: at most one `entry` leg per order: the entry is never sent
  twice, whatever the code does.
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

The worker polls `Broker.order` for its own open legs and `Broker.history` for
finished ones (for Trading 212, `GET /equity/orders/{id}`, 1 / 1 s, and
`GET /equity/history/orders`, 20 / min). Each new
fill is recorded once (`UNIQUE (order_id, broker_fill_id)` already stops duplicates).
The fill price is in the instrument's currency (pence converted to pounds for LSE if
3.3 item 1 holds).

The worker also polls the unfinished entry every 2 seconds for `filled_qty`, and
places a stop for each rise (7.1, 7.3). The fill records themselves, with their ids and
prices, may only appear in history when the order finishes (3.3 item 15); a stop does
not wait for them.

### 8.4 Costs (addition C; decisions 19 and 20)

- Every cost the adapter reports for a fill (`BrokerCost`) is stored in `fill_costs`
  with our `kind`, the broker's label, the amount and its currency. For Trading 212 the
  adapter maps `walletImpact.taxes` (for example `STAMP_DUTY_RESERVE_TAX` to
  `stamp_duty`, `CURRENCY_CONVERSION_FEE` to `fx_conversion` [T212-DOCS]); the fill's
  rate goes into `fills`' leg event detail as `fx_rate`.
- `fills.fee` is the sum of those costs in the fill's currency, converting any cost in
  the account currency at the fill's own rate. The items stay in `fill_costs`.
- **Measured conversion cost (decision 19, taken).** `python -m finaethrex.broker
  costs` reports the `fx_conversion` cost as a percentage of each foreign-currency
  fill's value in pounds, with the count, the mean and the highest. Once at least 20
  foreign-currency fills are recorded, a person sets `fx_conversion_cost_pct` (now
  0.25, `config/risk_limits.toml`) to the highest measured value rounded up to 0.05,
  in a reviewed PR that stops for the independent check. The code never writes the
  risk config.
- **Stamp duty in the gate (decision 20, taken).** The gate has no stamp duty term
  today (`risk/` has only `fx_conversion_cost_pct`). A guarded PR of its own (B6) adds
  `uk_stamp_duty_pct = 0.5` to `config/risk_limits.toml` (hard bounds in
  `risk/config.py`: at least 0.5, so it cannot be switched off, and at most 2), charged
  on every LSE buy in the gate's loss-at-stop and cash checks and so in sizing. The
  actual amount charged on each fill is still recorded (`kind = 'stamp_duty'`), and
  the costs report sets the two side by side: charged against 0.5% of the fill's
  value, per fill and in total.
- Demo fills may carry no costs at all (3.3 item 16). Then the measured figures must
  wait for the live broker, which is a different broker (decision 21).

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
   broker order id). A pending order we do not know (origin `other`; for Trading 212, `initiatedFrom` `WEB`, `IOS`,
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
4. Place missing stops for every filled quantity not yet covered (by `fill_mark`, and
   by comparing the broker's holding with the pending stops); then cancel orphan legs
   (a target or stop whose position is gone), and bring stops and target into line
   with the holding (7.4).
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

The DAY limit entry keeps working until it fills or expires. Each rise in its filled
quantity gets its own stop within the bound of 7.3; the fills are recorded when the
broker reports them. When the entry finishes, the target is placed for the total
filled (option A). Exits sell what the broker says is held (7.5). `fills_no_overfill` and `fills_close_within_entry` (existing)
stop the records claiming more than was ordered or bought.

### 10.4 Rejection

`Refused` or a `REJECTED` status is a final `rejected` event with the broker's reason,
shown on the proposal's card. Not retried. A rejected **stop** is a halt and an alert on
the dashboard: the position is unprotected and a person must act (place one by hand in
the dashboard, decision 9, taken, or exit).

### 10.5 Broker down or rate limited

- Reads fail: no reconciliation, so no new sends (the reconciliation age check in
  6.2). Resting stops at the broker still work.
- Rate limited (Trading 212: `429`): wait until the reset the broker gives (`x-ratelimit-reset`), never retry sooner. The client keeps its own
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

## 11. LIVE: not through Trading 212; the live broker is undecided

- **No live trading through Trading 212** (decisions 3 and 21). Trading 212 opens
  accounts for individuals only [T212-BIZ], and live trading will be in the company's
  name. Before live, a broker that offers company accounts with an API is chosen in a
  second broker design. That design must answer, for its broker, everything section 3
  answers here, including what a stolen key could do.
- **`Trading212Broker` is demo only in code.** The live base URL does not appear in the
  adapter or its allow-list, and constructing it with `mode = LIVE` raises. Its
  `Capabilities.live_allowed` is `False`, and the worker refuses to start in live mode
  with any broker whose `live_allowed` is false.
- The existing two keys still decide the mode: live needs `TradingMode.live` (both
  `live_trading = true` and `LIVE_TRADING_ENABLED=true`) **and** a store built with
  `allow_live=True` (as `api/app.py` already checks for the dashboard). `orders.mode`
  records the mode, and `Store.add_order` already refuses `live` otherwise.
- At start the worker reads the account summary and compares its account `id` with
  `config/broker.toml` `[trading212] demo_account_id`. A key for another account stops
  the worker.
- Any future live broker also refuses to start unless its quote source is licensed for
  trading (6.5, decision 16), and unless the owner has confirmed that broker's API
  terms allow automated trading (the rule of decision 12, carried to the live broker).
- Trading 212's own API terms: the owner said they will read them. Live through
  Trading 212 no longer arises, so no `api_terms_confirmed` flag is needed for it; if
  the terms forbid automated trading even on the practice account, the paper phase
  stops (B0 checklist).
- Live autopilot has its own extra key (see autopilot design).

## 12. Keys

### 12.1 Storage

- Environment variables, read only by the worker: `T212_DEMO_API_KEY`,
  `T212_DEMO_API_SECRET`. There are no live Trading 212 variables (section 11).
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
  (recommended)" [T212-KEY]). For the B0 demo check, run by hand from the owner's own
  machine, the key may be restricted to that machine's address or left unrestricted;
  it is deleted after B0 and a new one created for the server.

### 12.2 What a stolen key could do

- **Demo key:** trade play money and read the demo account. No real loss.
- With our scopes, a stolen demo key can read the demo account's cash, positions and
  order history, and place and cancel demo orders: buy anything tradable up to the
  demo cash, sell every holding, cancel our resting stops. That spoils the paper
  record but costs no money. It cannot withdraw or transfer: the API as published on
  2026-12-08 has no such endpoint (3.1).
- **Live key:** there will be no live Trading 212 key (section 11). The second broker
  design must state what a stolen key for the live broker could do.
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
  placed, pending and then filled, one partly filled if the demo can produce one, two
  GTC stops and a GTC limit sell on the same shares (3.3 items 3 and 14), a US buy from
  the GBP account (item 13), a stop above the bid (item 17), a cancel, a DAY order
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
- `tests/broker/test_mode.py`: `Trading212Broker` refuses `mode = LIVE`; the string
  `live.trading212.com` appears nowhere under `src/`; the worker refuses live mode with
  a broker whose `live_allowed` is false; wrong account id stops the worker.
- `tests/broker/test_neutral.py`: `broker/interface.py`, `broker/models.py` and the
  store migrations contain no Trading 212 term (`trading212`, `T212`, `walletImpact`,
  `initiatedFrom`, `_EQ`).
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
- `tests/broker/test_protective.py`: target placed once the entry finishes (option A);
  exit cancels every leg first; orphan legs cancelled at start; no entry while a leg is
  open; no second entry while one is unfinished.
- `tests/broker/test_reconcile.py`: clean; position mismatch; unknown pending order from
  `WEB`; missed fill picked up from history; snapshot written only on clean.
- `tests/test_import_boundaries.py`: importing `finaethrex.broker` does not import the
  web stack.
- `tests/broker/test_price_check.py`: `check_entry_price` passes inside the band and
  refuses above it, below it, at the stop, below the stop, a quote from the previous
  session, a stale quote, a wrong currency and no quote; limits outside their hard
  bounds are refused at load; the database refuses an entry leg with no passed check or
  one older than 300 s; `YahooQuoteSource` against a recorded fixture (no network).
- `tests/broker/test_per_fill_stops.py`: fills of 30, then 50, then 20 seen on three
  polls give three stops of 30, 50 and 20 and no cancel; two fills seen in one poll give
  one stop; a restart after a crash between leg write and send places no second stop
  for the same tranche (`order_legs_stop_tranche`); the send queue puts a stop ahead of
  a waiting target and entry; with the placing budget at 1 per 2 s, the stop for a fill
  is sent within one poll and one slot on the fake clock; the stop-count halt at
  `max_stops_per_position`.
- `tests/broker/test_consistency.py`: each case of 7.4 (target fills in full, in part;
  one stop fills; all stops fill; worker down when one side fills) leaves pending
  stops covering at least the holding and at most one stop over it; the database
  refuses a stop that would push cover past the holding; partial exit re-places a stop
  for the rest.
- `tests/broker/test_through_stop.py`: an entry filled at or below its stop places the
  stop (or a market sell, if the fake refuses a stop above the bid), records
  `filled_through_stop`, and raises a halt.
- `tests/broker/test_costs.py`: wallet-impact taxes stored per item in `fill_costs`;
  `fills.fee` summed in the fill currency at the fill's `fxRate`; the costs report's
  figures on a fixed set of fills.
- `tests/broker/test_live_guards.py`: a live broker refuses to start with a quote
  source not licensed for trading; a US entry is refused while the US demo check (3.3
  item 13) is not recorded as passed.
- `tests/risk/test_stamp_duty.py` (PR B6): an LSE buy's loss at the stop and cash need
  include 0.5% stamp duty; a US buy's do not; sizing gives fewer shares where the duty
  tips the loss over the limit; `uk_stamp_duty_pct` below 0.5 or above 2 is refused at
  load; the costs report compares charged and assumed stamp duty.
- No test opens a socket: a `conftest.py` fixture in `tests/broker/` replaces
  `socket.socket.connect` with one that fails.

## 15. Decisions taken (2026-12-08)

The owner's answers, verbatim, and where this document applies them.

| # | Owner's words | Applied in |
| --- | --- | --- |
| 1 | "Approved as the foundation, with the four additions at the end." | Additions A to D below. |
| 2 | "Yes, paper only through the demo account. Live is a separate later PR." | Section 11; PR plan. |
| 3 | "Not decided yet. See addition D: confirm what account types Trading 212 offers before this matters." | Overtaken by the second round (15.1): decision 3 no longer applies. |
| 4 | "Option A if the demo check confirms points 3 and 4 in your "not confirmed" list. Otherwise option B." | 7.2. Per-fill stops add 3.3 item 14 to what option A needs. |
| 5 | "Neither as written. Place a stop for each fill as it arrives, as an additional stop for the newly filled quantity. Never cancel and replace a stop to grow it, so no share is ever without a stop for more than one poll. The target is placed once the entry order is finished." | 7.1 to 7.5; 8.1 (`fill_mark`, `order_legs_stop_cover`); 10.3. |
| 6 | "Yes." | 6.2 step 1: entries only during the regular session. |
| 7 | "Yes." | 10.6: 5 s skew limit; no start without time sync if no broker time. |
| 8 | "Yes." | 9.2: the broker's reconciled state is the account; practice account used only by the platform. |
| 9 | "Yes, as guarded code." | Manual protective stop in the dashboard, PR B10, guarded. |
| 10 | "Yes." | `httpx` becomes a runtime dependency, PR B1. |
| 11 | "Yes." | Reconcile every 300 s; sends refused if the last clean one is over 120 s old; 300 s grace. |
| 12 | "Yes, I'll read the API terms. Add to the design that live use is blocked until I've confirmed they allow automated trading." | Overtaken for Trading 212 by decisions 3 and 21 (15.1); the rule carries to the live broker (section 11). |
| 13 | "Yes." | Approved entries lapse at the end of their market day (`approval_lapses`, PR B3). Exits never lapse. |
| 14 | "Yes." | PR B1 stops for the independent check. |

Additions, verbatim:

- **A.** "A price check at send time. The design sends a day limit order priced from the
  last run's close and never checks the current price. If a share opens far below that
  after bad news, the buy fills at the lower price and the stop, which is then above
  the market, triggers at once. Add: before an entry is sent, the worker needs a current
  price from a named source and refuses the entry if it is more than a configured
  distance from the reference price in either direction, or at or below the stop. The
  Trading 212 API has no quote endpoint in your list, so say where the price comes from.
  If there is no usable source, say so and define what happens when an entry fills at
  or below its stop." Applied in 6.5 (source: Yahoo via `yfinance`, practice account
  only; live needs a licensed source), 8.1 (`price_checks`), decisions 16, 17 and 22.
- **B.** "Add to the "not confirmed" list: whether a GBP account can buy US shares
  through the API. The documentation says orders execute only in the primary account
  currency and that multi-currency accounts are not supported. We screen 167 US shares,
  so this decides whether Trading 212 can serve the US market at all." Applied in 3.3
  item 13, 6.2 step 1, PR B0, decision 15.
- **C.** "Costs. Record stamp duty and the currency conversion fee from each fill's wallet
  impact, and feed the real conversion cost back into the risk config's
  fx_conversion_cost_pct once measured." Applied in 8.4, 8.1 (`fill_costs`), PR B11,
  decisions 19 and 20.
- **D.** "Account types. State whether Trading 212 offers accounts to companies or only
  to individuals, with the source. An ISA can only be held by an individual." Applied in
  3.1: "Currently, a business account cannot be opened with Trading 212. Trading
  accounts can only be set up for personal use." [T212-BIZ]. Section 11, decision 21.

### 15.1 Second round of answers (2026-12-08)

The owner's words, verbatim:

> "3 and 21. No live trading through Trading 212. It is for the paper phase only, on a
> demo account. Before live we will use a broker that offers company accounts with an
> API. Record in the design that the live broker is undecided, and that the Broker
> interface must stay free of anything specific to Trading 212. Decision 3 no longer
> applies.
> 15. If the demo refuses US shares, accept LSE-only trading for the paper phase and
> keep US shares in research. A second broker design follows either way, because of
> decision 21.
> 16. Yes: Yahoo for the practice account only, live blocked until a licensed quote
> source is reviewed.
> 17. Yes, the recommended option: let the stop sell at once, or a market sell if the
> stop is refused, then halt new entries and alert.
> 18. Yes. 19. Yes.
> 20. Yes, add stamp duty on UK buys to the gate's loss-at-stop and cash checks, at 0.5%
> for every LSE buy, as its own guarded PR that stops for the independent check. Keep
> recording the actual amount charged on each fill so the two can be compared.
> 22. Yes to all the proposed values."

| # | Applied in |
| --- | --- |
| 3, 21 | Summary; section 5.1 (nothing specific to Trading 212 outside its adapter); `Trading212Broker` demo only in code (5.2, 11); section 11 rewritten; 12; the live PR removed from the plan and replaced by a second broker design. Decision 3 no longer applies; the row for 3 in the table above is overtaken, and decision 12's `api_terms_confirmed` flag for Trading 212 is no longer needed (section 11). |
| 15 | Summary; 3.3 item 13; 6.2 step 1: if the demo refuses US buys, the worker sends LSE entries only and US shares stay in research. |
| 16 | 6.5; 11. |
| 17 | 6.5: the stop sells at once, or a market sell if the stop is refused; then a halt and an alert. |
| 18 | 7.1: if the demo refuses several pending stops on one instrument, no entries are sent to Trading 212 until the owner chooses again with the result. |
| 19 | 8.4. |
| 20 | 8.4; PR B6 (guarded, stops for the independent check); tests. |
| 22 | 6.5 (2% band, bounds 0.5 to 5; quote age LSE 1500 s and US 300 s, bounds 60 to 1800); 6.2 (one entry in flight); 7.3 (poll every 2 s; at most 10 stops per position). |

## 16. Decisions still open

None. Two results of the B0 demo check can bring a question back to the owner:

- 3.3 items 3, 4 and 14 decide between option A and option B for the target (decision
  4) and whether per-fill stops can work at Trading 212 at all (decision 18).
- 3.3 item 13 decides whether the paper phase includes US shares (decision 15).

## 17. Guarded files per PR

| PR | Guarded files touched |
| --- | --- |
| B0 | None (doc only: the demo checklist, `docs/design/broker-b0-demo-check.md`). |
| B1 | None of the listed guarded areas; stops for the independent check because it handles the broker key (decision 14). |
| B2 | `src/finaethrex/store/migrations/0011_broker.sql` (new: legs, broker ids, leg events, `fills.leg_id`, `fill_costs`, their triggers), `src/finaethrex/store/store.py`, `src/finaethrex/store/models.py`, `src/finaethrex/store/__init__.py` |
| B3 | `src/finaethrex/store/migrations/0012_broker_control.sql` (new: reconciliations, halts, halt clears, `price_checks`, `approval_lapses`, their triggers), `src/finaethrex/store/store.py`, `src/finaethrex/store/models.py` |
| B4 | `src/finaethrex/account.py` (`BrokerAccountProvider`, gate input), `src/finaethrex/store/store.py` (snapshot and halt writes) |
| B5 | `src/finaethrex/risk/price_check.py` (new), `src/finaethrex/risk/config.py` (new limits and hard bounds), `config/risk_limits.toml`, `src/finaethrex/risk/__init__.py` |
| B6 | Stamp duty in the gate: `src/finaethrex/risk/gate.py`, `src/finaethrex/risk/fx.py` (cost per share), `src/finaethrex/risk/sizing.py`, `src/finaethrex/risk/config.py`, `config/risk_limits.toml`, `src/finaethrex/proposer/proposer.py` if it reads the new limit |
| B7 | `src/finaethrex/broker/send.py` (order sending), `src/finaethrex/orders.py` (new), `src/finaethrex/api/decisions.py` and `src/finaethrex/api/queries.py` (moving `approved_unsent_orders`; lapses) |
| B8 | `src/finaethrex/broker/protective.py` (per-fill stops), `src/finaethrex/broker/queue.py` (send queue), `src/finaethrex/broker/send.py` |
| B9 | `src/finaethrex/broker/protective.py` (target, 7.4 consistency, exits, through-stop handling), `src/finaethrex/broker/send.py` |
| B10 | `src/finaethrex/api/app.py`, new `src/finaethrex/api/halts.py` (halt clear and manual protective stop: approve flow), `src/finaethrex/api/decisions.py` (switch to `BrokerAccountProvider`) |
| B11 | None: the costs report only reads. |

## 18. PR plan

Each PR under about 600 lines, one at a time, each merged before the next.
"Stop" means: stop at green CI for the independent check, do not merge.

| PR | Content | Approx. lines | Stop? |
| --- | --- | --- | --- |
| B0 | The demo checklist (`docs/design/broker-b0-demo-check.md`). The owner creates a demo account and a key, runs the probe one check at a time, and fills in each result. The owner reads the API terms. | doc only | merge on review |
| B1 | `broker/interface.py`, `broker/models.py`, `broker/fake.py`, `broker/trading212.py` read-only and demo only (account, positions, orders, history, instruments, exchanges), path allow-list, rate limiting, key from env, `scripts/record_trading212.py`, fixtures, client tests, neutrality and import-boundary tests. `httpx` to runtime deps. No `place` or `cancel`. | ~550 | **stop** |
| B2 | Migration `0011_broker.sql`: `order_legs` (with `fill_mark`, `reason`), `leg_broker_ids`, `leg_events`, `fills.leg_id`, `fill_costs`, their triggers; Store methods and models; migration tests. | ~550 | **stop** |
| B3 | Migration `0012_broker_control.sql`: `reconciliations`, `broker_halts`, `broker_halt_clears`, `price_checks`, `approval_lapses`, their triggers; Store methods; tests. | ~450 | **stop** |
| B4 | Reconciliation (read only), `BrokerAccountProvider`, `config/broker.toml`, symbol map and its generator, worker command `reconcile`, halts on mismatch. | ~500 | **stop** |
| B5 | `QuoteSource`, `YahooQuoteSource` (practice only), `risk/price_check.py`, new risk limits with hard bounds, recorded quote fixture, tests. | ~450 | **stop** |
| B6 | Stamp duty in the gate: `uk_stamp_duty_pct = 0.5` on every LSE buy in loss-at-stop, cash checks and sizing (decision 20). | ~300 | **stop** |
| B7 | The send path: `finaethrex/orders.py`, preconditions, price check, send verdict, order row before send, `place`/`cancel` in the Trading 212 adapter (demo only), unknown/lost handling, polling and fill recording (with costs), worker lock, worker `run`, approval lapses. | ~600 | **stop** |
| B8 | Per-fill stops: polling `filled_qty`, one stop per rise, `fill_mark`, the prioritised send queue, missing stops placed first at start-up, stop-count halt, rejected-stop halt. | ~450 | **stop** |
| B9 | Target per decision 4, 7.4 consistency cases, exits cancel all legs first, partial exit re-places a stop, entry filled through its stop (decision 17), orphan clean-up. | ~550 | **stop** |
| B10 | Dashboard: order and leg status on the proposal card and trace, price check results, reconciliation status, halts with a clear form, manual protective stop (decision 9), the account source line, the approve flow on `BrokerAccountProvider`. | ~550 | **stop** |
| B11 | `python -m finaethrex.broker costs`: measured conversion fee, and stamp duty charged against the 0.5% the gate assumes. | ~250 | merge on review |
| Later | **A second broker design**, for a broker with company accounts and an API; live goes there, not here (decisions 3, 21; and 15 for US shares). Then `fx_conversion_cost_pct` from measurement (decision 19); fractional quantities (section 13, with crypto). | | **stop** |

After B10, the platform can trade the Trading 212 practice account end to end with every
order approved by a person. Autopilot builds on B7 to B10.
