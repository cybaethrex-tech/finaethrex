# Design: crypto

Status: **design only, for the owner's approval.** Nothing here is built. Written
8 December 2026 against `main` at `b93e657`.

Goal (owner's brief, Design 2): research and trade major cryptoassets alongside shares.

This document covers the brief's points 1 to 6 in order, then the decisions needed, the
guarded files per PR, the tests and the PR plan. It depends on the broker design
(`docs/design/broker.md`, written in parallel). Where this document says "see broker
design", it means the parts that design must specify: the `Broker` interface, the
paper/practice implementation, idempotent submission with a client order id stored
before sending, the order states (pending, accepted, partially filled, filled, rejected,
cancelled), resting stop and take-profit orders, reconciliation on start-up and on a
schedule, fractional quantities as a later extension, and no withdrawal capability.

Every figure about a third party below is quoted from the linked page, read on
**8 December 2026** unless another date is given. Anything I could not confirm from a
primary source says **not confirmed**. Market figures (volumes, pair counts) are one
reading on that day, not a measure of anything over time.

Contents:

1. [Research](#1-research)
2. [What must change, and how big each change is](#2-what-must-change-and-how-big-each-change-is)
3. [Risk](#3-risk)
4. [Security](#4-security)
5. [Custody and tax](#5-custody-and-tax)
6. [Regulation (for legal review)](#6-regulation-for-legal-review)
7. [Decisions needed from the owner](#7-decisions-needed-from-the-owner)
8. [Guarded files per PR](#8-guarded-files-per-pr)
9. [Tests](#9-tests)
10. [PR plan](#10-pr-plan)
11. [Sources](#11-sources)

---

## 1. Research

### 1.1 Exchanges compared

Four exchanges were looked at: Kraken (UK entity Payward Ltd), Coinbase Advanced Trade
(UK entity CB Payments Ltd), Bitstamp (Bitstamp UK Limited) and Crypto.com (Foris DAX UK
Limited). Gemini was dropped: the FCA says "From 6 April 2026, Gemini is closing all
customer accounts in the UK" ([FCA, 6 Feb 2026][fca-gemini]).

| | Kraken | Coinbase Advanced Trade | Bitstamp | Crypto.com Exchange |
|---|---|---|---|---|
| **FCA status** | Payward Ltd, FRN 928768: "Current FCA status for firm: Registered", listed under "Registered crypto firms" ([FCA firm checker][fca-payward]) | CB Payments Ltd, FRN 900635: Authorised Electronic Money Institution, and listed under "Registered crypto firms": "a crypto firm registered with us for anti-money laundering purposes" ([FCA firm checker][fca-cbpl]). FCA fined CB Payments £3,503,546 in July 2024 for serving high-risk customers in breach of a requirement ([FCA final notice][fca-cbpl-fine]) | Bitstamp UK Limited, FRN 978690: "Registered", listed under "Registered crypto firms" ([FCA firm checker][fca-bitstamp]) | Foris DAX UK Limited, FRN 941745: "Registered", listed under "Registered crypto firms" ([FCA firm checker][fca-foris]) |
| **GBP pairs** | 26 GBP-quoted pairs in the public AssetPairs list, including BTC, ETH, SOL, XRP, ADA, DOT, LINK, LTC ([AssetPairs][kr-pairs]) | 20 GBP-quoted spot products online, including BTC, ETH, SOL, ADA, DOT, LINK, LTC ([Advanced Trade public products][cb-products]) | 4: BTC, ETH, LINK, XRP ([markets][bs-markets]) | Not confirmed |
| **One-day GBP volume (one reading, ~11:50 UTC)** | BTC/GBP ≈ £4.5m, ETH/GBP ≈ £1.7m, SOL/GBP ≈ £0.37m (24h volume × VWAP, [Ticker][kr-ticker]) | BTC-GBP ≈ £3.9m, ETH-GBP ≈ £0.82m, SOL-GBP ≈ £0.75m (`approximate_quote_24h_volume`, [products][cb-products]) | Not read | Not read |
| **Fees (lowest tier)** | UK Kraken Pro spot, $0+ 30-day volume: 0.40% maker, 0.80% taker; $10K+: 0.22% / 0.38% ([Kraken Pro fees, UK][kr-fees]) | **Not confirmed.** Coinbase's fee pages refused automated reading (HTTP 403). A search snippet of [Coinbase's help page][cb-fees] shows $0–10K: 0.60% taker, 0.40% maker | **Not confirmed** (fee page returned no content; third-party figures disagree) | Not confirmed |
| **Stop and take-profit resting at the exchange (spot)** | Yes. Order types include `stop-loss`, `take-profit`, `stop-loss-limit`, `take-profit-limit`, `trailing-stop`. A "conditional close" can be attached to an entry: "Conditional close orders are triggered by execution of the primary order in the same quantity" ([AddOrder][kr-addorder]). Stop trigger may be `last` or `index` price. One conditional close per entry; a stop and a target that cancel each other (OCO) is **not confirmed** | Yes. `stop_limit_stop_limit_gtc`, and a bracket `trigger_bracket_gtc` (take-profit limit plus stop trigger). An attached TP/SL can ride on the entry: "Only TriggerBracketGtc is eligible" ([Create Order][cb-create]). "As soon as a fill occurs for the order at one of the specified price levels, the other side is automatically disabled", and "Execution of downside protection is not guaranteed during high market volatility" ([orders guide][cb-orders]). Whether the stop side becomes a market or limit order is **not confirmed** | **No for spot.** Stop fields are marked "(Derivatives only)" on the API page ([Bitstamp API][bs-api]) | Not confirmed |
| **Client order id** | `cl_ord_id` "uniquely identifies an open order for each client"; whether a duplicate is refused is **not confirmed** ([AddOrder][kr-addorder]) | "If the ID provided is not unique, the order will not be created"; the existing order is returned instead ([Create Order][cb-create]) | Duplicates allowed since November 2023 ([Bitstamp API changelog][bs-api]) | Not confirmed |
| **Dry run** | `validate=true`: "the order will be validated only, it will not trade" ([AddOrder][kr-addorder]) | Preview order endpoint (named in the official SDK; detail **not confirmed**) | Not found | Not confirmed |
| **API limits** | REST counter max 15 (Starter) / 20 (Intermediate, Pro), decaying 0.33 / 0.5 / 1 per second ([REST rate limits][kr-rest-rl]). Orders: per-pair counter 60 / 125 / 180, with extra cost for cancelling young orders; max open orders per pair 60 / 80 / 225 ([trading rate limits][kr-trade-rl]) | **Not confirmed.** No official Advanced Trade rate-limit page was found. Third-party sources say about 30 requests a second private, 10 public | "all clients can make 400 requests per second"; "10,000 requests per 10 minutes" ([Bitstamp API][bs-api]) | Not confirmed |
| **Sandbox / test** | Spot: "Spot UAT is available on request — contact your Account Manager." Futures demo is self-service ([quickstart][kr-quickstart]) | Static sandbox at `api-sandbox.coinbase.com`, no authentication: "All responses are mocked but have the same format as production"; "Only Accounts and Orders related endpoints are currently available" ([sandbox][cb-sandbox]) | Test server `sandbox.bitstamp.net` listed per endpoint; scope not described ([Bitstamp API][bs-api]) | Not confirmed |
| **Key permissions** | Separate permissions incl. "Create & Modify Orders", "Cancel/Close Orders", "Query Funds", "Withdraw Funds". "Withdrawal permissions should only be enabled on keys that genuinely need to move funds" ([API keys][kr-keys]) | `view`, `trade`, `transfer`. "If someone obtains your `api_secret` with the `transfer` permission, they will be able to send all the digital currency" ([key auth][cb-keyauth]). Keys are tied to one portfolio. A `key_permissions` endpoint returns `can_view`, `can_trade`, `can_transfer` and `portfolio_uuid` ([key permissions][cb-keyperm]) | API errors name per-endpoint permissions ("API key doesn't have permission for calling this api endpoint", [Bitstamp API][bs-api]); the permission list itself is **not confirmed** from Bitstamp's own pages | Not confirmed |
| **IP allow-list** | "Lock your API key to the IP addresses your trading system runs from" ([API keys][kr-keys]) | "allowlist IP addresses" that can use a key, "recommended but not required" ([key auth][cb-keyauth]) | Error API0002 "IP address not allowed" shows one exists ([Bitstamp API][bs-api]); setup **not confirmed** | Not confirmed |
| **Leverage on spot pairs** | AssetPairs lists `leverage_buy` [2,3,4,5] on BTC/GBP and ETH/GBP; AddOrder `leverage` "default: none" ([AssetPairs][kr-pairs], [AddOrder][kr-addorder]) | Create Order has `leverage` (default 1.0) and `margin_type` fields ([Create Order][cb-create]); BTC-GBP `margin_enabled: false` on the public Exchange product record ([Exchange product][cb-exch-product]) | Not checked | Not checked |

Crypto.com was not researched further: its developer page could not be read
automatically, and nothing confirmed GBP pairs or resting stops for UK spot. It stays on
the list only because its FCA registration was confirmed.

### 1.2 How leading crypto platforms work, and what matters here

Ideas only, in our own words. No design, wording or code is taken from any platform.

| Feature seen | Where | Matters here? | Why |
|---|---|---|---|
| Stop and target attached to the entry, resting at the exchange, one cancelling the other | Coinbase bracket; Kraken conditional close (one leg) | **Yes, essential** | The market never closes. Our server will be down at some point while a position is open. |
| Order preview / validate-only | Kraken `validate`, Coinbase preview | **Yes** | Lets the broker check an order's shape and fee before the approval is used, and lets tests run against the real endpoint shape with no trade. |
| Idempotent client order id | Coinbase (duplicate returns the existing order) | **Yes** | The broker design stores the client order id before sending; a retry must never make a second order. |
| Dead man's switch (cancel all orders if the client stops calling) | Kraken `CancelAllOrdersAfter` ([docs][kr-dms]) | **No, harmful here** | It would cancel the resting stops exactly when our system is down, which is when they are needed. Whether it touches stop orders is not confirmed. Do not enable. |
| Keys scoped to a sub-account or portfolio | Coinbase portfolios; Kraken sub-accounts | **Yes** | A key that can only see and trade one portfolio limits what a stolen key reaches. |
| Key self-description endpoint | Coinbase `key_permissions` | **Yes** | The platform can refuse to start if its key can transfer funds. |
| Trailing stops | Kraken | Later | Useful, but the autopilot design owns trailing exits. Not in the first crypto PRs. |
| Index-price stop trigger | Kraken `trigger=index` | Useful | A stop on an index price is less likely to be hit by one thin trade on a GBP book. Not available on Coinbase (stops trigger on last trade price, [orders guide][cb-orders]). |
| Proof of reserves | Kraken ([PoR][kr-por]) | Context only | Helps judge custody risk; it is not segregation and not insurance. |
| Ledger and trade exports for tax | Common | **Yes, but our own** | We keep our own record (section 5); an exchange export is a cross-check, not the record. HMRC notes exchanges "may only keep records of transactions for a short period" ([CRYPTO10400][hmrc-10400]). |
| Staking, earn, lending, margin, perpetuals | All of them | **No** | Excluded by the brief (section 3). |
| Recurring buys, copy trading, social feeds | Retail apps | No | Not what this platform is. |

### 1.3 Recommendation: Coinbase Advanced Trade, Kraken as the fall-back

**Recommend Coinbase Advanced Trade.** Reasons, in order of weight:

1. **The stop and the target rest together and cancel each other.** The attached bracket
   (`trigger_bracket_gtc`) puts both exits at the exchange as one order, with the other
   side disabled once one fills. With Kraken one conditional close can be attached; a
   second resting sell for the target would be a separate order, and if both filled the
   account would sell twice. (On a spot-only account the second would most likely be
   refused for lack of funds, but that is not confirmed, and Kraken's pairs offer
   leverage, which is the case where it would not be refused.)
2. **Idempotent submission is the exchange's own rule.** A repeated `client_order_id`
   returns the existing order. That matches the broker design's "client order id stored
   before sending" with no extra work.
3. **A key can be checked and scoped.** Keys are tied to one portfolio, and
   `key_permissions` reports `can_transfer`. The platform can refuse to run unless it is
   `false`.
4. **A free test target for the plumbing.** The static sandbox needs no account, so
   adapter tests can be recorded from it into fixtures. It is not a paper-trading
   account: paper trading stays on our own simulator (section 2.6).
5. **GBP pairs and volume** are comparable to Kraken's for BTC and ETH (one-day
   reading above), and enough for the small sizes this platform will use.

Against Coinbase, plainly:

- Its fees could not be read from Coinbase's own pages (not confirmed). If the search
  snippet is right (0.40% maker, 0.60% taker at the bottom tier), Kraken's UK bottom
  tier (0.40% / 0.80%) is not cheaper. Confirm on the account's fee page before going
  live; the order preview shows the fee per trade.
- Its rate limits are not confirmed from an official page. The platform sends a handful
  of orders a week, so this is unlikely to bind, but it must be checked.
- Stops trigger on the last trade price, and Coinbase says execution of downside
  protection "is not guaranteed during high market volatility". The risk limits assume
  a stop can fill badly (section 3).
- The FCA fined CB Payments in 2024. That was about its own customer onboarding, not
  about client money, but the owner should know it.
- API keys must be ECDSA; "Ed25519 (EdDSA) keys are **NOT** supported" ([key auth][cb-keyauth]).

**Kraken is the fall-back**, and the broker adapter is written so the exchange can be
swapped: stronger documentation of limits and permissions, index-price stops and
trailing stops, but no confirmed OCO, no self-service spot sandbox, and leverage offered
on the pairs we would trade. **Bitstamp is ruled out**: no resting stops on spot.

---

## 2. What must change, and how big each change is

Sizes are lines of source plus tests, estimated from the files named.

### 2.1 Fractional quantities (large; guarded)

Today a quantity is a whole number everywhere:

- `risk/gate.py` `_parse_order`: `qty must be an integer`; `_init_running`: a position's
  qty "must be a positive integer"; `_Parsed.qty: int`; `_Running.positions: dict[str, int]`.
- `risk/models.py`: `Position.qty: int` (Order.qty is `Any` and validated by the gate).
- `risk/sizing.py`: `size_position` returns `int`, floors with `_floor`, and requires
  `held_qty` to be an `int`.
- `store/migrations/0001_initial.sql`: `proposals.qty` and `fills.qty` are
  `INTEGER ... typeof(qty) = 'integer'`; the triggers `fills_no_overfill` and
  `fills_close_within_entry` add up fill quantities.
- `store/store.py`: `_int(order.qty, ...)` in `_proposal_values`, `add_fill` and
  `add_snapshot` (positions in `positions_json`); `store/models.py` `qty: int`.
- `api/workspace.py`, `api/queries.py` (`held_qty: int | None`), `data/packs.py`, the
  templates that print quantities.

**Proposal: a crypto quantity is a whole number of the pair's smallest step.** Store
`qty` as today (an integer) plus `qty_scale` (0 to 8): the real quantity is
`qty × 10^-qty_scale`. Shares keep `qty_scale = 0`, so nothing about them changes and
existing `order_hash` values stay the same. In Python the crypto quantity is a `Decimal`
(`Decimal("0.00123000")`), converted at the store boundary.

Why scaled integers and not decimal text: the overfill triggers stay exact integer sums.
SQLite would add decimal text as binary floating point, and a fill check that compares
floats could pass an overfill or block a good fill. A trigger checks that a fill's
`qty_scale` equals its proposal's.

The broker design (section 13, "Fractional quantities: later") sketches the other
route: decimal-text quantity columns beside the integer ones, with the triggers
rewritten for decimal text. This document recommends scaled integers for the reason
above; the two designs must settle on one before either builds it (decision 5). Either
way the broker design's new `order_legs.qty` (its migration `0011_broker.sql`) needs the
same treatment as `proposals.qty` and `fills.qty`.

Changes:

| Where | Change | Size |
|---|---|---|
| `risk/gate.py` | Accept a `Decimal` qty only for `instrument = "crypto"`; it must be positive, finite and a whole multiple of the pair's lot step. Shares stay `int`-only. Positions likewise. | ~120 |
| `risk/sizing.py` | `size_position` takes a `step` (1 for shares, the pair's lot step for crypto) and floors to it; returns `int` or `Decimal` by instrument; a result below the pair's minimum order size or minimum order value returns 0. | ~80 |
| `risk/models.py`, `risk/hashing.py` | `Position.qty: int \| Decimal`; `hashing.canonical` already tags `int` and `Decimal` apart, so a share's hash is unchanged (test it). | ~30 |
| `store` migration + `store.py` + `models.py` + `codec.py` | `qty_scale` on `proposals`, `fills`, and in `positions_json`; scale-match trigger; Decimal ↔ scaled integer at the boundary. | ~250 |
| `api/*`, templates | Show crypto quantities to the pair's precision, never in scientific notation. | ~100 |

### 2.2 A 24-hour, 7-day market (medium)

There is no closing auction and no closing price. Define:

- **Daily bar**: 00:00:00 to 23:59:59 UTC. Open is the first trade, close the last trade
  before 00:00 UTC. This is how exchange candle endpoints cut days (Kraken's daily
  interval is 1440 minutes; the time zone of its boundaries is **not confirmed** on its
  page, [OHLC][kr-ohlc]; Coinbase's candle boundaries are **not confirmed** either). The
  importer checks the boundaries on the fixture data before relying on them.
- **The bar for day D is complete at 00:00 UTC on D+1.** A bar still forming is never
  used: Kraken's OHLC returns "the current, not-yet-committed timeframe" as its last
  entry, and the importer drops it.
- **As-of**: a crypto symbol's data date in a run is the last complete UTC day on or
  before the run's `as_of`: `min(run_as_of, today_utc - 1 day)`. This is what
  `markets.market_date` already does for the US; the change is a market whose calendar
  has every day as a trading day.

Changes:

| Where | Change | Size |
|---|---|---|
| `markets.py` | Add `CRYPTO` (`currency GBP`, zone UTC, symbols like `BTC-GBP`, `currency_required=True`). | ~30 |
| `screener/calendar.py` | A calendar where every day is a trading day (`is_trading_day` always true), so staleness and gaps count calendar days for crypto. | ~40 |
| `screener/models.py` `Bar.volume` | Volume is in base units and fractional: `int` becomes `int \| Decimal`; validation in `screener/validate.py` follows. | ~60 |
| `proposer/config.py` | `max_reference_age_trading_days` counts calendar days for crypto, and per-pair price precision replaces the single `price_precision` (BTC/GBP is priced to 1 decimal on Kraken, 0.01 on Coinbase). | ~80 |
| `account.py` `day_window`, `week_window` | Unchanged for the account's daily loss (London day). The crypto daily loss limit (section 3) uses the same London day, so the owner sees one "today". | 0 |
| data importer | A public-candles source for the chosen exchange (no key), with saved fixtures; plugs into `data/importer/sources.py` beside yfinance. | ~250 |

### 2.3 GBP-quoted pairs only (small)

Only pairs quoted in GBP are allowed: `BTC-GBP`, `ETH-GBP` to start. Then there is no
second currency: `risk/fx.py` is not involved, the gate's foreign-exposure checks do not
apply, and P&L is in pounds. A USD or stablecoin pair is blocked by the allow-list
(section 3). Size: the allow-list check only (~30).

What is not small: **the cash is in a different place.** GBP for crypto sits at the
exchange; GBP for shares sits at the share broker. Today `AccountState.cash` is one
figure. An entry must be checked against the cash at its own venue, while equity, the
daily loss and the position count stay account-wide. Proposal: `AccountState` gains
`venue_cash: Mapping[str, Decimal]` (venue → GBP cash), with `cash` kept as the total;
the gate's cash and cash-buffer checks use the entry's venue. Size ~150 in the gate,
`account.py`, `pipeline/account.py` and `store` snapshots. Guarded.

### 2.4 The screen and the analyst's evidence (medium)

There are no company fundamentals, so the `quality` factor and the `fundamentals` part of
the pack do not apply.

**Screen** (a `[crypto]` section in `config/screener.toml`, scored by the existing
`screener/metrics.py` functions over calendar-day bars):

| Factor | Definition | Proposed start |
|---|---|---|
| Momentum | Return from 180 days ago to 7 days ago (`momentum_return`) | 180 / 7 |
| Trend | Close against its 50- and 200-day simple averages (`sma`, `ratio_minus_one`) | 50 / 200 |
| Volatility | Realised volatility of daily returns over 30 days, annualised with 365 days | 30 days; lower ranks better |
| Liquidity | Median daily GBP traded value on the GBP pair over 30 days (`median_traded_value`) | An eligibility floor, set from data (decision 4) |

With an allow-list of two to five pairs the "screen" is less a ranking than an
eligibility check plus scores for the analyst. Say so on the page.

**Evidence the analyst gets** (`data/packs.py` `build_pack`, `analyst/prompt.py`):

- The price summary it already gets (`PriceSummary`: last close, 52-week high and low,
  1- and 12-month change), on UTC days.
- The screen's scores, the 30-day realised volatility against its own one-year median,
  and the drawdown from the 90-day high.
- For a pair other than BTC, the same summary for BTC-GBP as context.
- News headlines only if a source is chosen (decision 11), as `EvidenceKind.NEWS`, in
  `<evidence>` blocks, untrusted as today.
- No fundamentals block. A crypto prompt variant says there are none and that a thin or
  conflicting pack should get a low confidence.

The analyst still returns only a verdict, a confidence, a thesis and evidence ids
(`analyst/schema.py`). It never sees or sets a size, stop or limit.

Size: screener ~250, packs and prompt ~200. Neither is on the guarded list.

### 2.5 Stops must rest at the exchange (large; guarded)

No weekend gives the system time to catch up, so every crypto entry goes to the
exchange **with its stop and target attached** (Coinbase: `attached_order_configuration`
with `trigger_bracket_gtc`). The proposal already carries `stop` and `target`, the
user approves the three together, and the store already has the legs `entry`, `stop`,
`target`, `exit` in `fills.leg`, with `fills_close_within_entry` stopping the stop and
target together from selling more than the entry bought. The broker design owns the
`Broker` interface and the order states; crypto needs from it:

- an entry that carries its resting exits. The broker design (section 7) places the
  stop as a separate leg after the entry fills, because Trading 212 has no bracket;
  that leaves a short window with no stop, and a long one if the worker is down. For
  an exchange whose `Capabilities.one_cancels_other` is true, crypto needs the
  `OrderRequest` to carry the stop and target with the entry, sent as one request, and
  recorded as three `order_legs`. This is an extension to the broker interface, to be
  agreed with the broker design. Its rule that an entry is refused at a broker without
  `resting_stop` (section 7.4) stands;
- client order ids that fit the exchange. The broker design's `client_leg_id` is the
  order's client id plus `-leg-n`. Coinbase's limit on its length is not confirmed;
  Kraken's free-text `cl_ord_id` is at most 18 characters, so on Kraken the id would be
  a UUID kept in `order_legs`;
- reconciliation that compares the resting orders at the exchange with what the store
  expects, on start-up and on a schedule, and raises an alert if a stop is missing
  (see broker design, reconciliation);
- partial fills: the attached exits follow the filled quantity at the exchange; the
  store records each fill on its leg.

**If the stop does not fill** (a gap through a stop-limit, or an exchange outage), the
position is still open. The platform must not send an exit without approval
(CLAUDE.md: "Every order must pass the risk gate and be approved by the user before it
is sent"). Proposal: reconciliation creates a rule exit (`proposals.source = 'rule'`,
already allowed), alerts the owner, and waits for approval. That can mean hours of
exposure overnight. The alternative, a pre-approved protective exit, needs a change to
the CLAUDE.md rule, which is the owner's call (decision 8), and overlaps with the
autopilot design's exits.

Size: proposer pricing for crypto ~200, broker paper simulator ~450 (section 2.6),
exchange adapter ~500.

### 2.6 Paper trading for crypto (medium; guarded)

No exchange offers a practice account we can use: Coinbase's sandbox returns fixed
responses, Kraken's spot test environment is "available on request". Paper crypto is
therefore our own simulator, implementing the broker design's `Broker` interface: it
fills a limit entry when a later public trade price crosses the limit, then fills the
stop or the target, whichever is crossed first, at the trigger price **less the stop
slippage assumed by the risk limits** (section 3). Public prices need no key. This is
the "paper/practice implementation" for crypto (see broker design).

---

## 3. Risk

Crypto has its own limits in `config/risk_limits.toml` under `[crypto]`, loaded by
`risk/config.py`, each capped by a ceiling in `HARD_BOUNDS` that config cannot pass. The
account-wide limits (daily loss, open positions, trades per week, cash buffer, reward to
risk) still apply on top.

| Key | Meaning | Proposed | Hard ceiling in code |
|---|---|---|---|
| `max_crypto_exposure_pct` | Value of all crypto held plus the new entry, as % of equity | 10 | 20 |
| `crypto_max_loss_per_trade_pct` | Loss at the stop, after assumed stop slippage, as % of equity | 0.5 | 1.0 |
| `crypto_max_position_pct` | Value of one crypto position, % of equity | 5 | 10 |
| `crypto_max_open_positions` | Crypto positions at once | 2 | 3 |
| `crypto_max_new_trades_per_week` | Crypto entries per week | 2 | 5 |
| `crypto_stop_slippage_pct` | How far past the stop the gate assumes a stop fills | 3 | floor 1, ceiling 10 |
| `crypto_atr_multiple` (proposer) | Stop = limit − this × ATR(14 daily bars) | 3 | floor 2, ceiling 5 |
| `crypto_max_quote_age_seconds` | Age of the exchange price the approval is checked against | 60 | 300 |
| `crypto_max_price_band_pct` | Entry blocked at approval if the live price is further than this from the proposal's reference | 2 | 5 |
| `crypto_allowed_pairs` | Pairs that may be entered | `["BTC-GBP", "ETH-GBP"]` | at most 5 entries; every one GBP-quoted |
| `crypto_min_median_gbp_volume` | Liquidity floor for a pair to stay eligible | set from data | floor fixed in code (decision 4) |

Notes:

- **Wider, volatility-based stops.** ATR on daily crypto bars is much wider than on
  shares; `crypto_atr_multiple` of 3 widens it further. The size falls to match, because
  the loss at the stop is what is capped. The stop slippage assumption is added to the
  loss per unit in both `risk/sizing.py` and the gate, so they agree, as today.
- **Fresh price at approval.** A proposal's reference price can be a day old by the time
  the owner approves it, and crypto can move several per cent in that time. The gate gets
  a quote (price, time) as an input and blocks an entry when the quote is too old or too
  far from the reference. Exits are never blocked by this.
- **No leverage, margin, derivatives or lending, enforced four ways:**
  1. The gate blocks any crypto order whose instrument is not `crypto` spot, as it blocks
     short, margin and options today (`allow_margin` etc. stay blocked "until each has a
     risk model").
  2. The exchange adapter builds its request from an allow-list of fields. It never
     sends `leverage`, `margin_type`, or any perpetuals, futures, staking or lending
     endpoint; a test fails if such a field or path appears.
  3. The account at the exchange is spot only; the owner does not enable margin or
     futures there. (Whether margin can be switched off per account is not confirmed.)
  4. The key has no transfer permission (section 4), so nothing can move assets into
     an earn or lending product elsewhere.
- **No selling short.** A crypto sell is only ever an exit of what is held, as for
  shares (`_derive_intent`).

---

## 4. Security

- **Key permissions.** Coinbase: `view` and `trade` only, never `transfer`. Kraken (if
  chosen): Query Funds, Query Open/Closed Orders & Trades, Create & Modify Orders,
  Cancel/Close Orders; never Withdraw Funds, Deposit Funds or Earn.
- **Start-up check.** The adapter calls Coinbase's `key_permissions` and refuses to run,
  with an alert, if `can_transfer` is true or `portfolio_uuid` is not the expected one.
  Kraken has no confirmed equivalent; there the check is the owner's written record of
  the key's settings, which is weaker.
- **IP allow-list.** Set on the key to the server's address. Both exchanges offer it.
- **Its own portfolio.** On Coinbase the key is tied to one portfolio holding only the
  crypto trading capital.
- **Storage.** The key name and private key come from environment variables
  (`COINBASE_API_KEY_NAME`, `COINBASE_API_PRIVATE_KEY`), as CLAUDE.md requires. They are
  never in the repo, the store, a log line, an exception message or a page. The adapter
  wraps the secret in a type whose `repr` and `str` print `***`, and a test checks the
  secret never appears in any captured log output. Live keys are only read when the
  trading mode is live (`trading_mode.py`).
- **Separate keys per purpose.** Market data uses the public endpoints with no key.

**What an attacker could do with a stolen key** (trade and view, no transfer):

- **Read** balances, orders and fills: a privacy loss.
- **Sell everything** at a bad price, or **buy** up to the GBP cash in the portfolio.
- **Cancel the resting stops**, leaving positions unprotected until reconciliation
  notices.
- **Drain value by trading against themselves**: buy a thin pair at a high price from
  their own resting sell order elsewhere on the exchange. This moves money to them
  without a withdrawal. It is the main real loss a trade-only key allows. Limits: only
  the GBP pairs the exchange lists (keys cannot be limited to pairs, not confirmed
  otherwise), and only what is in the portfolio.
- **Run up fees** by churning.
- **Not**: withdraw crypto or GBP, add withdrawal addresses, or reach other portfolios.

Mitigations: the IP allow-list (a stolen key alone is then not enough); only the crypto
capital in the portfolio (capped by `max_crypto_exposure_pct` plus a cash ceiling the
owner sets, decision 14); reconciliation alerts on any order or fill the store did not
expect; rotating the key on any suspicion.

---

## 5. Custody and tax

### 5.1 Where the assets are, and the risk

Bought crypto is held by the exchange in its own wallets, in the exchange account's
name. The platform has no withdrawal capability (see broker design), so it cannot move
assets to self-custody, and that is deliberate.

Risks of holding on an exchange:

- **No compensation scheme.** The FCA's register pages for these firms say crypto
  products have no Financial Ombudsman Service access and no FSCS protection
  ([FCA firm checker, CB Payments][fca-cbpl]).
- **Insolvency or loss** at the exchange: assets may be lost or frozen. Kraken publishes
  proof-of-reserves reports ([Kraken PoR][kr-por]); that shows balances at a date, not
  segregation or insurance.
- **Account closure or market exit.** Gemini closed every UK account from
  6 April 2026 ([FCA][fca-gemini]). Positions would have to be sold or moved by hand.
- **Account freeze** during an investigation or outage.

Mitigations: keep only the crypto trading capital at the exchange; the owner withdraws
surplus GBP to the bank by hand; crypto exposure is capped (section 3). Self-custody is
out of scope.

### 5.2 A record sufficient for UK capital gains reporting

HMRC expects, for each transaction, "the type of cryptoasset", "date of the
transaction", "if they were bought or sold", "number of units involved", "value of the
transaction in pound sterling (as at the date of the transaction)", "cumulative total of
the investment units held", and "bank statements and wallet addresses"
([CRYPTO10400][hmrc-10400]).

The store already has most of this, append-only: `fills` (`qty`, `price`, `fee`,
`currency`, `side`, `filled_at`, `broker_fill_id`, no UPDATE or DELETE). Added for
crypto:

- `qty_scale` (section 2.1), so units are exact;
- the exchange's own trade id (`broker_fill_id`) and order id;
- the fee's currency. Fees must be taken in GBP: a fee paid in crypto is itself a
  disposal. (Kraken's `fciq` flag takes the fee in the quote currency; Coinbase's fee
  currency is not confirmed.)

The **matching is a report, not stored state**: a function over the fills that applies
the rules and produces disposals, matched acquisitions, allowable costs and gains, with
a CSV export. The rules depend on who owns the account (decision 2):

- **An individual** (Capital Gains Tax): same-day rule, then the 30-day rule, then the
  section 104 pool: "the tokens acquired to which the 30 day rule applies don't go into
  the section 104 pool" ([CRYPTO22200][hmrc-22200]).
- **A company** (Corporation Tax on chargeable gains): same-day rule, then a disposal
  "is matched with the acquisition within the previous nine days" (the 10-day rule),
  then the pool ([CRYPTO41350][hmrc-41350]).

Tests use HMRC's own worked examples (CRYPTO22251 to 22257, [contents][hmrc-22250]). The
"day" for matching is taken as the UK date of `filled_at`; an accountant should confirm
that. **The report supports a return; it is not tax advice.**

---

## 6. Regulation (for legal review)

**FOR LEGAL REVIEW. Nothing in this section is legal advice.** It records what the
public FCA pages say, read on 8 December 2026, so a lawyer can start from it.

**Today, the company trading its own money.**

- The Money Laundering Regulations require registration of "cryptoasset exchange
  providers" and "custodian wallet providers": firms that "by way of business" provide
  exchange or safeguarding services ([FCA: who needs to register][fca-who]). A company
  buying and selling for its own account, through a registered exchange, does not appear
  to provide such a service. **Legal review to confirm.**
- The exchange must be FCA-registered for us to use it lawfully as a UK customer. All
  candidates in section 1.1 are on the register.

**Before anyone other than the company uses this.**

- **Financial promotions.** Since 8 October 2023 qualifying cryptoassets are
  restricted mass market investments. A communication that invites people to buy them
  must be made or approved by an authorised firm, or by an MLR-registered cryptoasset
  business, and is subject to risk warnings, a 24-hour cooling-off period for new
  customers, client categorisation and an appropriateness assessment (FCA good and poor
  practice reviews: [back-end rules][fca-finprom], [preparations][fca-finprom-prep]).
  A dashboard showing "buy" proposals for crypto to another person is likely to be a
  financial promotion. **Legal review.**
- **Services for others under the MLRs.** Exchanging cryptoassets for others, or holding
  them for others, needs FCA registration before starting ([FCA: who needs to
  register][fca-who]).
- **The new cryptoasset regime.** The FCA says the scope of regulated activities will
  "expand from 25 October 2027" and covers, among others, "dealing as principal or
  agent, and arranging deals", operating a trading platform, custody, staking, and
  lending and borrowing. The application window for firms wanting the transitional
  provisions is "scheduled to open on 30 September 2026 and close on 28 February 2027"
  ([FCA: cryptoasset regime policy statements][fca-regime], updated 30 June 2026).
  Running this platform for others (placing orders for them, or deciding for them as
  autopilot would) is likely to need authorisation from that date. **Legal review, with
  the window's closing date in mind.**
- **Investment advice and portfolio management** for shares already need authorisation;
  the platform comparison (`docs/platform-comparison.md`, row 40) records crypto as
  "Can't offer" for the same reasons.

Until a lawyer has reviewed this, the crypto features are for the company's own account
only, and the dashboard says so.

---

## 7. Decisions needed from the owner

1. **Exchange.** Coinbase Advanced Trade (recommended), or Kraken.
2. **Whose account.** The company or an individual. This decides the tax matching rules
   (10-day or 30-day) and who signs up at the exchange.
3. **Allowed pairs at the start.** `BTC-GBP` and `ETH-GBP` (recommended), or add
   `SOL-GBP`.
4. **The limit values** in section 3, and the liquidity floor in pounds once the
   importer has 90 days of real volume to set it from.
5. **Quantity storage.** Scaled integers (`qty` + `qty_scale`, recommended here) or
   decimal text (the broker design's section 13). One choice for both designs.
6. **The proposals table rebuild.** `proposals.instrument` has
   `CHECK (instrument IN ('equity', 'option'))`, and SQLite cannot change a CHECK in
   place. Either rebuild `proposals` in one migration to allow `'crypto'`
   (recommended: honest data, one careful PR with a test that every trigger survives),
   or add an `asset_class` column and keep `instrument = 'equity'` for crypto (smaller,
   but the stored instrument would be wrong).
7. **Run cadence.** Crypto runs with the weekly pipeline (recommended), or daily.
8. **When a resting stop does not fill.** Keep "every order approved": reconciliation
   proposes a rule exit and alerts, and the position stays open until the owner
   approves (recommended for now). Or change CLAUDE.md to allow a protective exit
   without approval. Proposed wording, only if the owner wants it: "Every order must
   pass the risk gate and be approved by the user before it is sent, except a
   protective exit that only closes a position whose approved resting stop failed to
   fill; such an exit is logged and the user is alerted at once." This overlaps the
   autopilot design and should be decided once for both.
9. **Price data.** The exchange's public candles (recommended: the prices we trade on),
   yfinance, or the paid provider planned for late December.
10. **Live switch for crypto.** Crypto live needs the two existing keys
    (`live_trading` and `LIVE_TRADING_ENABLED`) plus a third, `crypto_live = true`
    (recommended), or the two alone.
11. **News evidence.** Give the analyst crypto headlines (and from which source), or
    prices and scores only.
12. **Minimum paper record** before live crypto: proposed 3 months and 10 closed crypto
    trades on the simulator, with every stop seen resting at reconciliation.
13. **Legal review** of section 6 before any use by anyone other than the company.
14. **Cash ceiling at the exchange**: the most GBP the owner will keep there.
15. **Fees**: accept the exchange's fee tier once confirmed from the account page.
16. **Broker interface extension**: an entry request that carries its stop and target
    as one bracket at exchanges that support it (section 2.5), agreed with the broker
    design before C8.

---

## 8. Guarded files per PR

Guarded areas (shared rules): the risk gate, sizing, the store and its triggers, the
approve/reject/manual-exit flow, the proposer, login/sessions, PAPER/LIVE mode, and the
broker's order sending. PRs that touch any of them stop at green CI for the independent
check.

| PR | Guarded files touched |
|---|---|
| C1 crypto market and data | none (`markets.py`, `screener/calendar.py`, `screener/models.py`, `screener/validate.py`, `data/importer/*`) |
| C2 crypto screen | none (`screener/*`, `config/screener.toml`) |
| C3 analyst pack and prompt | none (`data/packs.py`, `analyst/prompt.py`) |
| C4 fractional quantities in risk | `risk/gate.py`, `risk/sizing.py`, `risk/models.py`, `risk/hashing.py` |
| C5 store: quantity scale and `crypto` instrument | `store/migrations/00NN_crypto.sql` (new; the next free number after the broker design's `0011_broker.sql`), `store/store.py`, `store/models.py`, `store/codec.py` |
| C6 crypto risk limits | `risk/config.py`, `risk/gate.py`, `config/risk_limits.toml` |
| C7 venue cash and crypto pricing | `risk/models.py`, `risk/gate.py`, `risk/sizing.py`, `account.py`, `pipeline/account.py`, `proposer/proposer.py`, `proposer/pricing.py`, `proposer/config.py`, `store/store.py` |
| C8 paper exchange | `broker/*` (order sending, simulated), `trading_mode.py` (read only, no change expected) |
| C9 dashboard and approve flow | `api/decisions.py` (fresh quote at approval), `api/queries.py`, templates |
| C10 tax report | none (reads `fills` only) |
| C11 live exchange adapter | `broker/*` (real order sending), `trading_mode.py` (third key), `config/trading.toml` |

---

## 9. Tests

All offline, on saved fixtures in `tests/fixtures/` (CLAUDE.md). Exchange responses are
recorded once from public endpoints or the Coinbase sandbox and committed.

- **Markets and data (C1):** every day is a trading day for `CRYPTO`; the forming
  candle is dropped; a bar on day D is not used before 00:00 UTC on D+1; `market_date`
  for crypto around midnight UTC in both GMT and BST; fractional volume round-trips.
- **Screen (C2):** factor values on a fixture against hand-worked numbers; a pair below
  the liquidity floor is excluded with its reason; a non-GBP pair is excluded.
- **Analyst (C3):** the crypto pack has no fundamentals block; the prompt variant is
  used for crypto only; a crypto answer that tries to set a size or stop is refused as
  today.
- **Fractional risk (C4):** a share order with a Decimal qty is still malformed; a
  crypto qty off the lot step, zero, negative, NaN or infinite is malformed; sizing
  floors to the lot step and returns 0 below the minimum order; sizing and the gate
  agree at the boundary (`tests/risk/test_sizing.py`
  `test_sized_order_passes_gate_and_one_more_share_does_not`, extended to "one more lot
  step");
  an `int` qty hashes exactly as before.
- **Store (C5):** migration from a database at the previous version, with data, keeps
  every row and every trigger (compare `sqlite_master` before and after); overfill and close-within-entry
  triggers with scaled quantities; a fill whose scale differs from its proposal's is
  refused; Decimal ↔ scaled integer round-trips with no float.
- **Crypto limits (C6):** each limit at, below and above its value; config past a hard
  ceiling refuses to load; a non-allowed pair, a USD pair, an order with leverage or a
  non-spot instrument is blocked; exits are never blocked by any crypto limit; a stale
  or far quote blocks an entry and not an exit.
- **Venue cash and pricing (C7):** an entry is checked against its venue's cash only;
  the daily loss stays account-wide; stops use `crypto_atr_multiple` and per-pair
  precision.
- **Paper exchange (C8):** entry, stop and target fills on recorded price paths; the
  target and the stop never both fill; a gap fills at the stop less the assumed
  slippage; a repeated client order id returns the same order; partial fills.
- **Dashboard and approval (C9):** fractional quantities shown to the pair's precision;
  approval re-checks with a fresh quote; the custody and "company's own account only"
  notices show on crypto pages.
- **Tax report (C10):** HMRC's worked examples CRYPTO22251–22257 for individuals, and
  same-day and 10-day examples for a company, reproduced exactly; fees in GBP; a
  disposal across a 5 April boundary.
- **Live adapter (C11):** the request builder never emits `leverage`, `margin_type` or
  any non-spot path; start-up refuses a key with `can_transfer = true` or the wrong
  portfolio; the secret never appears in logs, errors or pages; the adapter is not
  constructed unless all three live keys say live.

---

## 10. PR plan

Order of work follows the owner's brief: the broker module first, then autopilot, then
crypto. C1 to C3 touch nothing guarded and could start earlier if the owner wants.
Sizes are source plus tests. "Stop" means stop at green CI for the independent check;
never merge those.

| PR | Content | Size | Guarded |
|---|---|---|---|
| C1 | `CRYPTO` market, every-day calendar, fractional bar volume, public-candles importer with fixtures | ~450 | no |
| C2 | Crypto screen profile and config | ~350 | no |
| C3 | Crypto evidence pack and prompt variant | ~300 | no |
| C4 | Fractional quantities in the gate, sizing and risk models | ~500 | **stop** |
| C5 | Crypto migration (after the broker's 0011): `qty_scale`, `proposals` rebuild for `crypto` (if decision 6 is the rebuild), store boundary | ~550 | **stop** |
| C6 | Crypto risk limits with hard ceilings, allow-list, no leverage, fresh quote | ~550 | **stop** |
| C7 | Venue cash in the account state; crypto pricing in the proposer | ~500 | **stop** |
| C8 | Paper exchange simulator behind the broker interface, with resting brackets and reconciliation | ~550 | **stop** |
| C9 | Dashboard: crypto on Research, holdings and the approval card; fresh quote at approval | ~500 | **stop** |
| C10 | Tax matching report and CSV export | ~450 | no |
| C11 | Live Coinbase (or Kraken) adapter behind three live keys, key permission check | ~550 | **stop** |

C11 is not started until the paper record in decision 12 is met and section 6 has been
reviewed.

---

## 11. Coinbase Advanced Trade and the market data terms (read 2026-12-09)

> **Not legal advice.** From public pages read on 9 December 2026; a lawyer should
> review it, and the open points need written answers from Coinbase.

Question (owner, 9 Dec 2026): is placing orders through Coinbase Advanced Trade later
affected by the Market Data Terms, given that the price check at send time uses
Coinbase's data?

**How the pages were read.** coinbase.com/legal/\* refuses automated reading (403); those
pages were read through a third-party reader proxy, which returned their full text, and
are marked **[proxy]**: open them in a browser and confirm before relying on them.
docs.cdp.coinbase.com was read directly **[direct]**.

### Which terms govern Advanced Trade and its prices

- The Advanced Trade docs bind users to the Developer Platform terms, not the Market Data
  Terms [direct]: "By accessing the Coinbase App APIs, you agree to be bound by the Terms of
  Use." (https://docs.cdp.coinbase.com/coinbase-app/introduction/welcome, linking to
  https://www.coinbase.com/legal/developer-platform/terms-of-service, "Last modified: June
  23, 2026" [proxy]). Their scope includes "data, or content obtained from, through or in
  connection with a Coinbase API".
- The UK User Agreement (https://www.coinbase.com/legal/user_agreement/uk, "Last updated: 3
  December 2026" [proxy]) is with CB Payments Ltd and binds Advanced Trade users to the
  Trading Rules: "By accessing Advanced Trading or the Coinbase API for Advanced Trading,
  you accept and agree to be bound by the Trading Rules". The Trading Rules
  (https://www.coinbase.com/legal/trading_rules [proxy]) call that data Market Data: "Market
  Data is made available through the Web Interface or the Coinbase Advanced Trade or
  Coinbase Exchange APIs."
- The Market Data Terms (https://www.coinbase.com/legal/market_data, "Last updated: August
  7, 2026" [proxy]) define "Market Data" as "all data made available to you by Coinbase",
  and clause 12 says "In the event of a conflict between these Terms and any agreement(s)
  between you and Coinbase, these Terms shall control." The only page that binds users to
  them in so many words is the Exchange docs [direct]: "By accessing the Exchange Market
  Data API, you agree to be bound by the Market Data Terms of Use."

**Answer: unclear, so plan as if they apply.** The definition is broad enough to cover
Advanced Trade's ticker and order-book endpoints, and those terms win any conflict.

### Is there a clause allowing their prices to be used for trading on Coinbase?

**None found** in the Market Data Terms, the Developer Platform terms, the UK User
Agreement or the Trading Rules. The only grant is Market Data Terms §2: "Your use of
Market Data is exclusively for you or your entity's personal or research purposes and may
not be used to build an application intended for use by end users other than for you or
your officers/employees." Nothing bans automated or algorithmic trading as such: the API
exists for "programmatic trading", and the rules target abuse, manipulation and excessive
request volume.

### Reading

**A deterministic pre-send check (no AI anywhere in its path) of an order the owner
approved: plausibly within the terms, moderate confidence.** The company uses the data
itself, through its own staff, for its own order; nothing is shown outside the company; an
accept-or-reject check creates no "fair value prices" or "valuations" (§3.3); and §3.5's
verbs (develop, train, fine-tune, validate, benchmark, improve) are about building
systems, not running a plain check.

What could break that reading even without AI:

1. **Display (§3.2):** no Coinbase price on any public page. Already the rule.
2. **Internal valuations (§3.3)**, barred "whether for internal use or otherwise":
   valuing holdings or the portfolio at Coinbase prices is the riskiest everyday use. Ask.
3. **Backtesting** a strategy on Coinbase history may be "validate, benchmark … any …
   algorithm … or other automated system … whether generative or non-generative" (§3.5).
4. **Storage** (Developer Platform terms §9): do not "collect, cache, aggregate, or store"
   API data beyond the allowed purposes. Keep only what the audit log needs (the price
   seen at the check), and build no price history from it.

**If AI is involved:**

- The analyst or any model seeing Coinbase prices, order books or candles is very likely
  "for any other purpose related to the … operation of artificial intelligence
  technologies": written consent needed, whoever approves the order.
- **Scoring the AI's picks with Coinbase prices or fills (the outcome ledger)** is probably
  "validate, benchmark, or otherwise improve any artificial intelligence … model". The
  ledger must not use Coinbase data for crypto unless Coinbase consents.
- The most defensible design: the AI proposes from licensed data (section 2.4, via
  `analysis_coins`); only deterministic risk code checks against Coinbase prices at send
  time, and the AI never sees them. Even that is not clearly safe, because §3.5's tail is
  very broad. Coinbase's own "Coinbase for Agents" product (AI agents that "check prices"
  and trade) suggests it does not object to AI-assisted trading in principle, but it is
  not consent for our system.

**Design consequences.** Keep Coinbase prices out of everything AI-facing: the analyst,
the prompt, the evidence pack and the outcome ledger. The pre-send check reads Coinbase's
price only in the broker adapter (C11), compares and accepts or rejects, and logs only the
price it saw. Ask the questions below before C11 starts.

### UK companies

The UK User Agreement is with CB Payments Ltd (England and Wales, company 09708629) and
covers non-individual customers; Advanced Trading is offered to "eligible users".
Coinbase Business says it "is currently available in the US and Singapore" (possibly a US
view of the page). **Unclear** whether a UK-incorporated company can get Advanced Trade
API access, and with which entity.

### Ask Coinbase in writing (marketdata@coinbase.com and institutional sales)

1. Do the Market Data Terms apply to the authenticated Advanced Trade API (product, ticker, best_bid_ask, product_book) and its public `/api/v3/brokerage/market/*` endpoints, or only the Developer Platform terms and the Trading Rules?
2. Can a UK-incorporated company open an account with Advanced Trade API access; which entity and which agreement?
3. Does "you or your entity's personal or research purposes" cover a company using prices for its own trading on Coinbase, checked before sending?
4. Does an accept-or-reject pre-send check, or marking our own Coinbase holdings to market, create "generic or fair value prices" or "valuations" under §3.3?
5. Under §3.5: is a deterministic, non-AI pre-trade check allowed; is backtesting a deterministic strategy on Coinbase candles?
6. If an AI suggests trades from non-Coinbase data, and Coinbase data is used only by deterministic risk code the AI never sees, is that "related to the … operation of artificial intelligence technologies"? If so, what consent is available, on what terms and fee?
7. May our own fills and order history be used to measure an AI's suggestions; are they "Market Data"?
8. How long may we keep the price seen at each check in an internal audit log?
9. Is Coinbase for Agents, or an equivalent consent, available to UK business accounts?
10. Which law and forum apply to a UK company: California (Market Data and Developer Platform terms) or the UK agreement's?

**Owner's decisions, 9 Dec 2026 (crypto data).** No Coinbase market data goes to the
analyst, the screen or the server; C1 to C3 do not run on Coinbase data. The local
`--crypto` pages stay view only. C1 to C3 are built provider-independent: every price
source declares what its licence allows (`DataUse` in `data/crypto.py`), Coinbase's
importer is marked "view only, not for analysis", and the screen and analyst read only
through `analysis_coins`, which refuses a view-only source (PR #81). Candidate licensed
sources are compared in docs/data-provider-comparison.md. Any part touching the store,
proposer, risk gate or markets table is guarded and waits for the independent check.

## 12. Sources

All read 8 December 2026.

FCA:

- `fca-payward`: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-928768
- `fca-cbpl`: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-900635
- `fca-cbpl-fine`: https://www.fca.org.uk/publication/final-notices/cb-payments-limited-2024.pdf (fine amount as reported in the FCA press release, https://www.fca.org.uk/news/press-releases/fca-takes-first-enforcement-action-against-firm-enabling-cryptoasset-trading)
- `fca-bitstamp`: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-978690
- `fca-foris`: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-941745
- `fca-gemini`: https://www.fca.org.uk/news/news-stories/gemini-exit-uk-market
- `fca-who`: https://www.fca.org.uk/firms/cryptoassets/who-needs-register (updated 1 Dec 2026)
- `fca-regime`: https://www.fca.org.uk/publications/policy-statements/cryptoasset-regime (updated 30 Jun 2026)
- `fca-finprom`: https://www.fca.org.uk/publications/good-and-poor-practice/assessing-compliance-back-end-cryptoasset-financial-promotions-rules (read from search summary; full page not opened)
- `fca-finprom-prep`: https://www.fca.org.uk/publications/good-poor-practice/firms-preparations-cryptoasset-financial-promotions-regime (read from search summary; full page not opened)

HMRC Cryptoassets Manual (pages updated 28 November 2025):

- `hmrc-10400`: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto10400
- `hmrc-22200`: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto22200
- `hmrc-22250`: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto22250
- `hmrc-41350`: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto41350

Kraken:

- `kr-addorder`: https://docs.kraken.com/api/docs/rest-api/add-order
- `kr-rest-rl`: https://docs.kraken.com/api/docs/guides/spot-rest-ratelimits
- `kr-trade-rl`: https://docs.kraken.com/api/docs/guides/spot-ratelimits
- `kr-fees`: https://www.kraken.com/en-gb/pro/fees
- `kr-keys`: https://docs.kraken.com/exchange/guides/rest/api-keys
- `kr-quickstart`: https://docs.kraken.com/home/guides/quickstart
- `kr-dms`: https://docs.kraken.com/api/docs/rest-api/cancel-all-orders-after
- `kr-ohlc`: https://docs.kraken.com/api/docs/rest-api/get-ohlc-data
- `kr-pairs`: https://api.kraken.com/0/public/AssetPairs (public data)
- `kr-ticker`: https://api.kraken.com/0/public/Ticker?pair=XBTGBP,ETHGBP,SOLGBP (public data)
- `kr-por`: https://www.kraken.com/proof-of-reserves and https://blog.kraken.com/news/december-2025-proof-of-reserves (from search summary)

Coinbase:

- `cb-create`: https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/create-order
- `cb-orders`: https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/orders
- `cb-sandbox`: https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/sandbox
- `cb-keyauth`: https://docs.cdp.coinbase.com/coinbase-app/authentication-authorization/api-key-authentication
- `cb-keyperm`: https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/data-api/get-api-key-permissions
- `cb-products`: https://api.coinbase.com/api/v3/brokerage/market/products?product_type=SPOT (public data)
- `cb-exch-product`: https://api.exchange.coinbase.com/products/BTC-GBP (public data, Coinbase Exchange)
- `cb-fees`: https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/advanced-trade-fees (refused automated reading; figure from a search snippet, not confirmed)

Bitstamp:

- `bs-api`: https://www.bitstamp.net/api/
- `bs-markets`: https://www.bitstamp.net/api/v2/markets/ (public data)

[fca-payward]: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-928768
[fca-cbpl]: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-900635
[fca-cbpl-fine]: https://www.fca.org.uk/publication/final-notices/cb-payments-limited-2024.pdf
[fca-bitstamp]: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-978690
[fca-foris]: https://www.fca.org.uk/consumers/fca-firm-checker/firm-10821-941745
[fca-gemini]: https://www.fca.org.uk/news/news-stories/gemini-exit-uk-market
[fca-who]: https://www.fca.org.uk/firms/cryptoassets/who-needs-register
[fca-regime]: https://www.fca.org.uk/publications/policy-statements/cryptoasset-regime
[fca-finprom]: https://www.fca.org.uk/publications/good-and-poor-practice/assessing-compliance-back-end-cryptoasset-financial-promotions-rules
[fca-finprom-prep]: https://www.fca.org.uk/publications/good-poor-practice/firms-preparations-cryptoasset-financial-promotions-regime
[hmrc-10400]: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto10400
[hmrc-22200]: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto22200
[hmrc-22250]: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto22250
[hmrc-41350]: https://www.gov.uk/hmrc-internal-manuals/cryptoassets-manual/crypto41350
[kr-addorder]: https://docs.kraken.com/api/docs/rest-api/add-order
[kr-rest-rl]: https://docs.kraken.com/api/docs/guides/spot-rest-ratelimits
[kr-trade-rl]: https://docs.kraken.com/api/docs/guides/spot-ratelimits
[kr-fees]: https://www.kraken.com/en-gb/pro/fees
[kr-keys]: https://docs.kraken.com/exchange/guides/rest/api-keys
[kr-quickstart]: https://docs.kraken.com/home/guides/quickstart
[kr-dms]: https://docs.kraken.com/api/docs/rest-api/cancel-all-orders-after
[kr-ohlc]: https://docs.kraken.com/api/docs/rest-api/get-ohlc-data
[kr-pairs]: https://api.kraken.com/0/public/AssetPairs
[kr-ticker]: https://api.kraken.com/0/public/Ticker?pair=XBTGBP,ETHGBP,SOLGBP
[kr-por]: https://www.kraken.com/proof-of-reserves
[cb-create]: https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/create-order
[cb-orders]: https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/guides/orders
[cb-sandbox]: https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/sandbox
[cb-keyauth]: https://docs.cdp.coinbase.com/coinbase-app/authentication-authorization/api-key-authentication
[cb-keyperm]: https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/data-api/get-api-key-permissions
[cb-products]: https://api.coinbase.com/api/v3/brokerage/market/products?product_type=SPOT
[cb-exch-product]: https://api.exchange.coinbase.com/products/BTC-GBP
[cb-fees]: https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/advanced-trade-fees
[bs-api]: https://www.bitstamp.net/api/
[bs-markets]: https://www.bitstamp.net/api/v2/markets/
