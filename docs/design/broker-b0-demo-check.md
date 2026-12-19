# B0: checks on the Trading 212 practice (demo) account

Status: checklist only. Nothing in the platform changes. This is PR B0 of the broker
design (`docs/design/broker.md`, PR #39; section numbers below are that document's).
Written 2026-12-08.

The broker design depends on things Trading 212's documentation does not say (design
section 3.3, items 1 to 17, plus the out-of-hours item the autopilot design asked for,
item 18). Each is settled here, by hand, on the practice account, before the code that
depends on it is written. Nothing here uses real money: the probe only talks to
`https://demo.trading212.com/api/v0` and refuses any other address.

The owner runs every step. Claude does not run anything against Trading 212.

## Part 1. Before starting: account, key and probe (owner)

### 1.1 The practice account

Trading 212's help centre, "What is the difference between practice and real money
accounts?" (<https://helpcentre.trading212.com/hc/en-us/articles/360007380937>, read
2026-12-08, no date on the page), gives these steps for the mobile app:

1. "Tap ☰."
2. "Select Switch to practice at the bottom of the screen."

The same page states a "virtual fund limit of $50,000". It does not say which account
types exist in practice mode, nor the practice account's currency. The platform's
account currency is GBP; item 0 below checks it.

### 1.2 The API key

Trading 212's help centre, "Trading 212 API key"
(<https://helpcentre.trading212.com/hc/en-us/articles/14584770928157-Trading-212-API-key>,
read 2026-12-08), says, in summary: you first accept a risk warning; then, on web or
mobile, open the menu, select **Settings**, then **API (Beta)**, then **Generate API
key**; you name the key and choose its IP setting, "Unrestricted (less secure)" or
"Restrict access to trusted IPs (recommended)"; and you "review the available
permissions (e.g., account data, history, orders, portfolio)". The secret is shown
once.

Steps:

1. Switch the app to **practice** first (1.1), so the key belongs to the practice
   account.
2. Generate a key named `finaethrex-b0`.
3. Permissions: tick only those the checks need. In the API's own names these are
   `account`, `portfolio`, `metadata`, `orders:read`, `orders:execute` and
   `history:orders`. Leave everything else off: pies, dividends, transactions. The app's
   labels may differ from these names; write down the labels you saw (item 11).
4. IP: choose "Restrict access to trusted IPs" with your current public address if you
   know it; otherwise "Unrestricted" is acceptable for this practice-only session,
   because the key is deleted when B0 is done (step 7 of 1.4).
5. Write down whether the app shows an expiry for the key (item 11).

### 1.3 Where to keep the key

On your own machine, outside every git repository:

```bash
mkdir -p ~/.config/finaethrex
chmod 700 ~/.config/finaethrex
( umask 077 && nano ~/.config/finaethrex/t212-demo.key )
chmod 600 ~/.config/finaethrex/t212-demo.key
```

The file holds two lines, with your values after the `=` and no spaces or quotes:

```
api_key=
api_secret=
```

**Never paste the key or the secret into a chat, an issue, a PR, a commit or a
terminal command line.** Claude does not need them and must not see them. If either is
ever shown anywhere, delete the key in the app and make a new one.

### 1.4 The probe

The probe is a single Python file kept outside the repository, at
`/tmp/claude-1000/s/430549862998/scratchpad/b0/probe.py`. It needs only Python 3.11 or
later, with no packages. (That folder can be cleared by a reboot; copy the file
somewhere of your own, such as `~/finaethrex-b0/`, if you want to keep it.)

1. Read it before running it. It is about 570 lines.
2. Every check is one command, run by hand:
   `python3 probe.py --key-file ~/.config/finaethrex/t212-demo.key <check> [options]`.
   `python3 probe.py --help` and `python3 probe.py --key-file X <check> --help` list
   them.
3. It refuses: any base URL but the demo's; a key file that is not mode 600, is a
   link, is not yours, or sits inside a git repository; following redirects; an order
   check without `--yes`; more than 5 shares or a part share.
4. It never prints or writes the key, the secret or the `Authorization` header, and
   scrubs all of them from everything it prints or saves. It redacts the account id.
5. It waits between calls to stay inside the documented rate limits.
6. Each check saves the raw responses to
   `/tmp/claude-1000/s/430549862998/scratchpad/b0/results/<check>-<time>.json`
   (mode 600). These files are what PR B1 turns into test fixtures, after review.
7. When B0 is finished: cancel any open demo orders (item checks end with this), then
   **delete the `finaethrex-b0` key in the app**.

If a send is unclear (a timeout or a server error), the probe prints **OUTCOME
UNKNOWN** and stops. Do not send the order again: run `orders` and `history` first. This
is the behaviour the broker design requires of the platform too.

### 1.5 Instruments used

The smallest orders that answer the questions:

- **LSE:** Lloyds Banking Group (our symbol `LLOY`), a low-priced and heavily traded
  FTSE 100 share. At most 3 shares at a time.
- **US (item 13 only):** Pfizer (our symbol `PFE.US`), a heavily traded S&P 100 share.
  1 share.

The Trading 212 tickers are found in item 2. Prices: read the bid and ask in the
practice app at the moment of each order; this checklist gives no prices.

## Part 2. The checks

Order of work: session A (London hours, read-only then LSE orders), session B (New York
hours, item 13), session C (outside hours and overnight, items 5 and 18). For each
item: how it is checked, the steps, what result confirms or refutes it, and a line for
the result. Record the result file names beside each result.

### Item 0. The practice account's currency (prerequisite)

- **How:** API, read-only.
- **Steps:** `account`.
- **Confirms:** `currency` is `GBP`. **Refutes:** anything else. Then stop: the
  platform's risk limits are in GBP and orders execute "only in the primary account
  currency"; record the currency and ask the owner before going on.
- Result (date):

### Item 0b. API terms (owner)

- **How:** reading. The owner reads Trading 212's API terms,
  <https://www.trading212.com/legal-documentation/API-Terms_EN.pdf>.
- **Confirms:** the terms allow automated trading on the practice account through the
  API. **Refutes:** they forbid it; then the paper phase stops (design section 11).
- Result (date):

### Item 1. LSE prices in pence

- **How:** API, read-only, then one order.
- **Steps:** (session A) `instruments --find LLOY` and note `currencyCode`. Then
  `buy-limit --ticker <LLOY ticker> --qty 3 --limit-price <price> --yes`, with the price
  set to the app's current ask written the way `currencyCode` suggests (in pence if it
  says `GBX`). Then `watch --id <order id> --seconds 60` and `history --ticker <LLOY
  ticker>`.
- **Confirms "pence":** `currencyCode` is `GBX` and the order is accepted and fills at a
  price in pence. **Confirms "pounds":** `currencyCode` is `GBP` and pound prices work.
  A price refused as out of range tells which unit was expected; record the message.
- Result (date):

### Item 2. LSE ticker format

- **How:** API, read-only.
- **Steps:** `instruments --find LLOY PFE BARC VOD` (waits 50 s between calls).
- **Confirms:** the printed `ticker` for each, e.g. whether LSE tickers end in `l_EQ`
  and US ones in `_US_EQ`. Record the exact strings and the ISINs.
- Result (date):

### Item 3. Two pending sells on the same shares

- **How:** API, orders.
- **Steps:** (session A, holding the 3 `LLOY` shares from item 1) `sell-stop --qty 3
  --stop-price <well below the bid> --yes`, then `sell-limit --qty 3 --limit-price
  <well above the ask> --yes`, then `orders` and `positions`.
- **Confirms:** both are accepted and both show as pending; record
  `quantityAvailableForTrading` from `positions`. **Refutes:** the second is refused
  (record the message): then target option B applies (design 7.2).
- Result (date):

### Item 14. Several pending stop sells adding up to the position

- **How:** API, orders. First cancel both of item 3's orders (`cancel --id <id> --yes`
  for each) and check with `orders` that nothing is pending.
- **Steps:** with 3 shares held: `sell-stop --qty 1 --stop-price <well below the bid>
  --yes` three times (the probe waits between them), then `sell-limit --qty 3
  --limit-price <well above the ask> --yes`, then `orders`.
- **Confirms:** three stops of 1 and a limit sell of 3 all pending together.
  **Refutes:** any of them refused (record which and the message): then decision 18
  applies, and no entries go to Trading 212 until the owner chooses again.
- Result (date):

### Item 12. Whether limit and stop placement share one rate budget

- **How:** API headers, no extra orders.
- **Steps:** open the result files of the last `sell-stop` and `sell-limit` in item 14
  and read `x-ratelimit-limit`, `x-ratelimit-period`, `x-ratelimit-remaining`,
  `x-ratelimit-used`.
- **Confirms "shared":** the limit sell's `used` counts the stop placed just before it.
  **Confirms "separate":** each starts its own count. Record the header values.
- Result (date):

### Item 17. A sell stop at or above the current bid

- **How:** API, one order (it may sell 1 share).
- **Steps:** with the item 14 orders still pending, `sell-stop --qty 1 --stop-price
  <a price above the current bid> --yes`, then `watch --id <id> --seconds 30`, then
  `positions` and `history --ticker <LLOY ticker>`.
- **Confirms "accepted and triggers at once":** it fills within seconds as a market
  sell. **Confirms "refused":** HTTP 400 with a message (record it): then the worker
  sends a market sell instead (design 6.5, decision 17).
- Result (date):

### Item 4. A sell for shares no longer held

- **How:** API, orders.
- **Steps:** cancel the limit sell from item 14 (`cancel --id <id> --yes`). Sell the
  remaining shares: `sell-market --qty <held> --yes`. Then `orders`: are the remaining
  stops still pending, or did Trading 212 cancel them? If any stop is still pending,
  `cancel` it and place `sell-stop --qty 1 --stop-price <above the bid> --yes` with no
  shares held; `watch` it.
- **Confirms "refused":** the market sell is accepted while stops are pending, leftover
  stops are cancelled by Trading 212 or refused when triggered, and the last stop is
  refused or rejected. **Refutes:** a sell of shares not held is accepted (record
  exactly what happened, including any short position in `positions`). If the market
  sell itself is refused because shares are reserved by pending stops, record that:
  it answers item 3 too.
- Result (date):

### Item 9. Whether demo fills are realistic

- **How:** compare, for every fill above: the fill price in `history` with the bid and
  ask the app showed when the order was sent (write them down when sending).
- **Confirms "realistic":** buys fill at or near the ask, sells at or near the bid, and
  market orders take the time a real market would. **Refutes:** fills at the last
  price or mid-price, or always in full at once. Record each pair.
- Result (date):

### Item 15. Partial fills before an order finishes

- **How:** API, the `watch` output from items 1 and 13.
- **Steps:** look at the `filledQuantity` readings and at whether `history` listed any
  fill before the order showed `FILLED`.
- **Confirms:** `filledQuantity` rose in steps and `history` listed fills while the
  order was pending. **Refutes:** a single jump. **Likely result:** with 1 to 3 shares
  of a liquid share, no partial fill will be seen; then record "not observed". The
  design already allows fills to lag `filled_qty` (design 5).
- Result (date):

### Item 16. Costs in `walletImpact.taxes`

- **How:** API, read-only.
- **Steps:** `history --ticker <LLOY ticker>` after item 1's buy, and `history --ticker
  <PFE ticker>` after item 13's buy. Look in each fill's `walletImpact` for `taxes`,
  `fxRate` and `netValue`.
- **Confirms:** stamp duty (`STAMP_DUTY_RESERVE_TAX`) on the LSE buy, a currency
  conversion fee on the US buy, with amounts and currencies. **Refutes:** no taxes on
  demo fills; then measured costs wait for the live broker (design 8.4).
- Result (date):

### Item 10. Clock reference

- **How:** response headers.
- **Steps:** in any result file, read the `date` header and compare it with
  `received_at` (the probe's own clock, UTC), and the order's `createdAt` with
  `sent_at`.
- **Confirms:** a `Date` header is sent, to the second. Record the largest difference
  seen. **Refutes:** no `Date` header; then the worker relies on time sync (design
  10.6).
- Result (date):

### Item 11. Key permissions and expiry, as the app shows them

- **How:** looking in the app, while making the key (1.2).
- **Confirms:** a list of permissions that can be chosen one by one, and whether an
  expiry is shown. Record the labels exactly.
- Result (date):

### Item 13. Whether a GBP account can buy US shares through the API

- **How:** API, one order. Session B, during New York regular hours (14:30 to 21:00 UK
  time on most days).
- **Steps:** `instruments --find PFE` for the ticker (if not already found in item 2);
  `buy-limit --ticker <PFE ticker> --qty 1 --limit-price <the app's current ask, in
  dollars> --yes`; `watch --id <id> --seconds 60`; `history --ticker <PFE ticker>`;
  `positions`. Then `sell-market --ticker <PFE ticker> --qty 1 --yes`.
- **Confirms:** accepted and filled from the GBP account, with an `fxRate` in the fill.
  **Refutes:** refused (record the message). Then the paper phase trades LSE shares
  only and US shares stay in research (decision 15).
- Result (date):

### Item 5. What a DAY order looks like after expiry

- **How:** API, one order that should not fill.
- **Steps:** in session A, `buy-limit --ticker <LLOY ticker> --qty 1 --limit-price
  <well below the bid> --yes` (a DAY order). Next morning: `orders` (it should be gone),
  `history --ticker <LLOY ticker>` and find it.
- **Confirms:** its final `status` in history (for example `CANCELLED`) and any field
  that says it expired. Record the whole item.
- Result (date):

### Item 18. Out of hours

- **How:** API, orders. Session C: hold 1 `LLOY` share overnight (buy it in session A).
- **Steps:**
  1. In the evening, after the London close: `sell-stop --qty 1 --stop-price <well
     below the last price> --yes` and `sell-limit --qty 1 --limit-price <well above>
     --yes`. Record whether each is accepted.
  2. Next morning before the open, then after it: `orders`. Are both still pending?
  3. Record from `history` the time of any stop or limit fill on the following days,
     and whether it was before 08:00 UK time (the regular session's open).
  4. Cancel both. Then, in the evening again, `sell-market --qty 1 --yes`. Record its
     status (queued?), and next morning its fill time and price from `history`.
- **Confirms:** GTC stops and limits are accepted out of hours and rest until the open;
  stops trigger only in the regular session; a market sell out of hours queues to the
  open. **Refutes:** any of these; record which.
- Result (date):

### Items not checked in B0

- **Item 6, fractional shares:** not checked. The platform sends whole shares only; the
  probe refuses part shares. Left for the fractional extension (design 13).
- **Item 7, separate demo and live keys:** no longer matters; there is no live
  Trading 212 account (decisions 3 and 21).
- **Item 8, an ISA practice account:** no longer matters (decision 3 no longer
  applies).

## Part 3. Finishing

1. `orders`: cancel anything still pending. `positions`: sell anything still held
   (`sell-market`).
2. Delete the `finaethrex-b0` key in the app.
3. Fill in every "Result (date):" line above, with the result file names.
4. Tell Claude the results are in. Claude reads the result files (they hold no key or
   account id), updates design section 3.3, and prepares the fixtures for PR B1.
