# Paid market data provider: comparison

Read on 2026-12-08, for the owner's choice of a paid provider to replace Yahoo (yfinance).
Research only: no sign-ups, no API calls, no money spent. Figures come from each provider's
own pages unless marked otherwise. Some sites block automated reading (Financial Modeling
Prep returned 403; the Finnhub and Interactive Brokers pricing pages did not load), so those
cells say "n/c" (not confirmed). Re-check every figure before signing anything.

## Shortlist: display on our own website (read 2026-12-09)

Asked for on 9 Dec 2026: three providers whose own terms **explicitly** allow showing their
prices on our own website, with monthly cost, markets and the exact licence wording, so the
owner can choose this week. Research only: no sign-ups, API calls or purchases. Quotes are
copied from the URL beside them. **n/c** = not confirmed. No exchange's own fee schedule
(LSE, Deutsche Börse) was read, so every exchange-fee statement is the provider's claim.

**No provider meets everything on its own published pages.** That would mean display on
our site, LSE + US + Xetra, and filing dates on fundamentals, with nothing contradicting it.
Each of the three below has a stated gap; ask the questions at the end of this section in
writing before signing.

| Provider | Cheapest plan with display on our site | Monthly cost | Markets and delay | History, corporate actions, fundamentals |
|---|---|---|---|---|
| **Twelve Data** | Venture (business) | $149 monthly, or $124 a month billed annually. Plus "additional approval" for non-US prices (cost n/c); US external display looks like an add-on "From $2,400/year" | LSE, Xetra and Euronext end-of-day; Tokyo and Hong Kong listed, delay n/c; US: plan says "Real-time US stocks", exchanges page says "Data add-on" | History depth n/c; splits and dividends yes; statements yes but **no filing date** (only `fiscal_date`) |
| **Eulerpool** | Builder | $99 a month; the pricing page shows annual only, $990 a year | "90+ exchanges", "85,000+ stocks across 130 countries"; no exchange list published, so **LSE, Xetra and US are n/c**; paid plans real-time | "100+ years" of prices (claimed); filings access "No" on Builder (Startup, $4,990 a year, has it); splits, dividends and filing dates n/c |
| **EODData** | Commercial data feed (quote-based) | No list price. Their example: "US$750 per month for AMEX, NASDAQ, NYSE and OTCBB"; LSE and Frankfurt n/c | End-of-day only: LSE, NYSE, Nasdaq, AMEX, Euronext, "Frankfurt Exchange (FRA)" (Xetra not named); no Tokyo or Hong Kong | Up to 30 years, bought separately; splits and symbol changes; fundamentals are snapshot ratios only, **no filing dates** |

### Twelve Data: the licence wording

From https://twelvedata.com/pricing-business.md (the text copy of the business pricing page):

> "This page lists the business plans: Venture, Enterprise and Enterprise+. They are licensed for commercial use, including showing the data to customers, clients, users of your app or website or the public, subject to exchange licensing. Price data for regions outside the United States needs additional approval for commercial use. Redistribution needs a separate agreement with Twelve Data."

The Venture plan card says "External display data access".

**Contradicted by its own help page**
(https://support.twelvedata.com/en/articles/5332349-commercial-and-personal-usage): business
plans "allow the use of data for commercial display and internal usage, subject to exchange
licensing requirements", yet "These plans do not permit: redistribution of data / commercial
display of data to third parties"; and "The Venture plan permits: public display of derived
analytics for non-real-time dashboards". Terms of Use (https://twelvedata.com/terms) 2.2(e):
"Redistribute or provide external display of Data only if and as expressly authorized by a
Redistribution…"; 3.1: access may require "(c) Payment of exchange fees or professional
subscriber rates".

### Eulerpool: the licence wording

From https://eulerpool.com/financial-data-api/licensing:

> "Display to your end users (charts, tables, apps)" (Builder plan)
>
> "Yes, from the Builder plan ($99/month) upward." (FAQ: displaying data in a product)
>
> "Displaying data inside your product UI is NOT redistribution — that is licensed from Builder up."
>
> "Plain-language summary, not legal advice — the Terms of Service and your order form govern."

On exchange fees, from https://eulerpool.com/financial-data-api: "Every paid plan is
real-time, and exchange fees for delayed/EOD display to non-professionals are included."
That covers delayed and end-of-day display to non-professionals only. The Terms of Service
were seen only as a search snippet and say nothing on display. No exchange list or data
origin is published, and real-time on 90+ exchanges at $99 is unusually cheap: get LSE,
Xetra and US coverage and the fee position in writing.

### EODData: the licence wording

From https://eoddata.com/products/datafeed.aspx:

> "EODData can provide you with end of day stock prices and charts for your application or website."
>
> "If you plan to re-publish or re-distribute our data in any form (eg: chart) then a commercial license is required."
>
> "Pricing for a commercial feed is dependent on the exchanges required. For example; The cost would be US$750 per month for AMEX, NASDAQ, NYSE and OTCBB."

From https://eoddata.com/products/default.aspx: "If you are wanting to display the data on a
website … then you will need a commercial license." The licence agreement itself is not
published (the terms page did not render). End-of-day only, which usually avoids exchange
display fees (n/c). Its fundamentals are too thin for the publication lag.

### Clear display rights, but US only

If US coverage alone were acceptable:

- **Intrinio Startup:** "$333/mo to start", "6 mo at $333, 6 mo at $666, $999 thereafter" (billed quarterly); "Commercial Use and Display Rights", "No exchange fees or paperwork" (https://intrinio.com/pricing); "Commercial display is supported under the Startup Plan, subject to the applicable license." (https://help.intrinio.com/licensing-data-usage-requirements).
- **Massive (formerly Polygon) Stocks Business:** $2,499 a month, "No Exchange Fees or Approvals"; covers "A web app, mobile app or dashboard where other people see prices, charts or derived figures" (https://massive.com/knowledge-base/article/which-plan-do-i-need-to-show-massive-data-in-my-app). Financials are $699 a month extra.

### Rejected this round, with the reason

- **EODHD:** the £499 internal tier says "Displaying it or sharing it with people outside your company is not permitted."; Enterprise (£2,499) and Custom (from £499) have no display wording (https://eodhd.com/commercial-pricing). Still the best research data, but display needs a negotiated contract.
- **Financial Modeling Prep:** "Displaying or redistributing data sourced from FMP requires a specific Data Display and Licensing Agreement with FMP." Enterprise only, no published price.
- **Tiingo:** "you may not display or share the data with another person or organization" at $50 a month; a "$250/Month for Start-ups" redistribution add-on covers US and Chinese shares only.
- **Alpha Vantage:** commercial use means "please contact us at: premium@alphavantage.co"; premium page names US data only.
- **Finnhub:** "You hereby agree to not redistribute or share access to data or derived results from the data obtained from Finnhub with anyone or any 3rd party without written approval from Finnhub".
- **Marketstack:** "Commercial Use" only, no display wording found.
- **Finage:** "Redistribution of the information displayed on or provided by Finage is strictly prohibited".
- **Barchart OnDemand:** pages did not load (bot challenge); not assessed.

### Ask in writing before choosing

1. Twelve Data: does Venture cover public display of LSE and Xetra end-of-day prices, given that its help page contradicts its pricing page; and what does the "additional approval" for non-US prices cost?
2. Eulerpool: the exchange list (LSE, Xetra, NYSE, Nasdaq), where the data comes from, splits and dividends, and filing dates.
3. EODData: the licence text, and the price for LSE and Frankfurt.
4. All three: do LSE or Deutsche Börse fees apply to public end-of-day display?

## Crypto price data: shortlist (read 2026-12-09)

Asked for on 9 Dec 2026: the crypto screen and analyst may not run on Coinbase's market
data (its Market Data Terms bar use related to operating AI, and display outside our
organisation, without written consent). Candidates for BTC, ETH and SOL in GBP, each with
the exact licence wording on (a) AI or automated use and (b) display on our own website.
Research only: no sign-ups or API calls. Quotes are copied from the URL given; the
reading tool cut some at about 125 characters, so a few are verbatim fragments.
**Unconfirmed** marks anything from a search snippet or a third-party page.

**Coinbase's authorised redistribution partners** (unconfirmed: coinbase.com returned 403;
search snippets of https://www.coinbase.com/institutional/market-data list "authorized
redistribution partners" including Kaiko, Lukka, NinjaTrader, Polygon, Tardis.dev and
Digital Asset Research, and in another locale Amberdata, Architect, "CC Data", Coin Metrics
and CoinRoutes). Kaiko's own page confirms its Coinbase licence (below). Amberdata now
belongs to Kaiko. "CC Data" is now CoinDesk Data.

| Provider | Cheapest plan that fits | Monthly cost | BTC/ETH/SOL in GBP | Daily history | AI or automated use | Display on our website |
|---|---|---|---|---|---|---|
| **Kaiko** (Coinbase partner, confirmed on Kaiko's page) | Custom enterprise plan | Contact sales (about $1,000 a month floor, 1-year term: third-party figure, unconfirmed) | Direct prices by pair; GBP quote unconfirmed; USD-to-GBP conversion exists for reference rates | "back to 2010" | Terms **silent**; internal business use only | To customers only, with no download and with credit; a commercial product on derived works needs consent |
| **CoinDesk Data** (formerly CCData/CryptoCompare; "CC Data" on Coinbase's list, unconfirmed) | Sales-quoted | Contact sales (no public price) | Unconfirmed | Unconfirmed | Terms **silent**; "internal use only" | **No**, without written agreement |
| **CoinGecko API** (independent) | Analyst (Basic if 2 years of history is enough) | $129 a month ($103.20 billed yearly); Basic $35 ($29 billed yearly) | Any `vs_currency`; GBP is **converted** from USD at Open Exchange Rates, not a GBP pair | Analyst: daily from 2013; Basic: 2 years | Terms **silent** | **Yes** on paid plans, with "Powered by Coingecko" |
| **CoinMarketCap API** (independent) | Startup | $79 a month ($948 a year) | 93 fiat currencies; GBP unconfirmed | From 2010 | Terms silent; bans "robot or similar automated" access | Only in a product for end users' "personal, non-commercial purposes" |
| **Kraken** (exchange's own data) | n/a | n/a | Has GBP pairs (not checked) | Free download: each pair from its first trade to 30 Sep 2026 (support article, read 21 Dec 2026) | Bans bots without written consent | **No** |

### Kaiko

- Coinbase licence: https://kaiko.com/exchange-agreements lists "CoinBase" under Exchange Licenses; "Established redistribution contracts enable Kaiko clients to use our data".
- Price: https://www.kaiko.com/about-kaiko/pricing-and-contracts: "Kaiko creates custom data plans for our enterprise clients dependent on: number of assets/instruments, data type…"
- Terms, https://kaiko.com/terms (no date shown):
  - "use solely in connection with Client's internal business purposes"
  - "including the creation of derived works to be used internally by Client solely for its general business purposes"
  - (b) display: "display to Client's customers in connection with Client's general business purposes", but "any customers shall not have any ability to download, copy, modify, or store the Data"; "any permitted display of the Data by Client shall credit, Supplier or any other source of the Data"
  - "Client shall be prohibited from providing or redistributing the Data to any third party, including customers" (where it substitutes for a licence); a client-facing product built on derived works needs consent
  - "Any right not otherwise granted herein shall be prohibited"
  - (a) AI: **silent**.

### CoinDesk Data (formerly CCData / CryptoCompare)

- https://data.coindesk.com/api-licence-agreement (22 April 2026): "for your own internal use only and for no other purpose whatsoever"; "must not be used in connection with any commercial product or service"
- (b) display: "Except as otherwise agreed in writing by CoinDesk Data, you shall not" use Licenced Data "for Display purposes"
- (a) AI: **silent**.

### CoinGecko API

- Pricing, https://www.coingecko.com/en/api/pricing: Basic $35, 2 years; Analyst $129, "13 years historical data"; paid plans allow commercial use with "Data provided by Coingecko" and a link; Enterprise adds a "Commercial redistribution license".
- Terms, https://www.coingecko.com/en/api_terms ("Latest Version: 5 Sept 2025"):
  - 3.1: "a limited, non-exclusive, non-assignable, non-transferable and irrevocable license to use the Coingecko API" ("irrevocable" checked on the page again, 9 Dec 2026). Despite that word, the same clause ends the licence automatically on a breach of section 4 and lets CoinGecko suspend or end access at any time without notice, and 10.3 lets it end use "without notice or reasons to you". So access can end, and with it stored history (6.1.4).
  - 4.1.6: "You are entitled to charge for your services and products that incorporate or integrates our Coingecko API." But "you are not permitted to sell, rent, lease, sub-license, re-distribute or syndicate access to the Coingecko API"
  - (b) display, 4.3: "displaying prominently the message "Powered by Coingecko" in a legible font"
  - **Storage, a risk for our saved history:** 6.1: "We do not encourage caching or storage of Data. However, if you must cache or store Data:-"; 6.1.1: "You should refresh the cache at least every 24 hours"; 6.2: "you are not allowed to duplicate, reproduce, copy, store," "derive from or translate any Data" (except as expressly permitted); 6.1.4: delete stored data when access ends
  - (a) AI: **silent**.
- GBP: https://www.coingecko.com/en/methodology: fiat prices apply "the corresponding /USD exchange rate from Open Exchange Rates". Prices are a VWAP across unnamed "reputable exchanges"; Coinbase is likely one input (unconfirmed), but the output is an aggregate.

### CoinMarketCap API

- https://coinmarketcap.com/api/pricing/: Startup $79 a month, history from 2010; one product, "up to 100k users".
- https://coinmarketcap.com/legal/pro-api-terms-commercial/: "licence to use, reproduce, display, adapt, perform and store the Content solely on Your Product provided solely to end users of Your Product who are utilizing Your Product for their own personal, non-commercial purposes"; bans "download or store Content (unless expressly authorized by CMC)" and "any data mining, crawling, "scraping", robot or similar automated" access. (a) AI: silent. **A poor fit for a company's own research tool.**

### Kraken

- https://www.kraken.com/gb/legal/global-terms (2 Dec 2026), section 9 bans "otherwise commercially exploit or make available to any third party Our Content in any way" and "create, use, operate, or employ any bots, robots, parsers, spiders, scripts, programs, routines". The same problem as Coinbase.

### Recommendation

**Owner's decision, 9 Dec 2026: no purchase yet.** The emails below ask CoinGecko and
Kaiko in writing first; the owner sends them.

1. **CoinGecko Analyst** ($129 a month, or $103.20 billed yearly) is the only self-serve
   option whose terms allow commercial use and display on our own site (with attribution).
   It covers BTC, ETH and SOL in GBP (converted) from 2013. Before paying, get in writing
   that clause 6 lets us keep daily history and compute scores, and that sending the data
   to an LLM is allowed: the terms say nothing on AI.
2. **Kaiko**, if a Coinbase-licensed source is wanted and the quote is affordable:
   enterprise-priced, internal use only, display needs consent.
3. Avoid CoinDesk Data (internal only, no display), CoinMarketCap (personal,
   non-commercial end users, no storing) and Kraken (written consent needed).

The importer stays pluggable: a new source is one adapter registered in
`data/crypto_importer.py` (`SOURCES`) and marked `analysis` (`DataUse` in
`data/crypto.py`); the screen and analyst read only through `analysis_coins`. **Before a
second source is added**, fix the High-priority item from PR #81 in docs/followups.md (the
Crypto pages must agree with the gate about a pair another source wrote; owner, 9 Dec 2026).

### Ask in writing

1. CoinGecko: may we store daily GBP prices for BTC, ETH and SOL indefinitely in our own database and compute scores from them, given 6.1.1 and 6.2?
2. CoinGecko: may we pass the data, or values derived from it, to a third-party LLM (the Anthropic API) for analysis? Nothing is used for training.
3. CoinGecko: on Basic or Analyst, may we show daily prices and charts on our company website with "Powered by Coingecko"? Must stored history still be refreshed every 24 hours?
4. CoinGecko: which exchanges feed BTC, ETH and SOL, and does any upstream licence (for example Coinbase's) pass restrictions to customers?
5. Kaiko: minimum price and term for daily BTC, ETH and SOL in GBP; is LLM processing within "internal business purposes"; what do public display rights cost?
6. Kaiko: does Coinbase's licence to Kaiko pass any restriction (benchmarks, AI) to Kaiko's clients?
7. Any provider: is an AI analyst's output that cites prices a "derived work", and may we show it to users?

### Emails to send (the owner sends them)

Fill in the bracketed parts. They name no figures from either provider and ask only
what the terms leave open.

**To CoinGecko** (API sales, via the contact form on https://www.coingecko.com/en/api/pricing):

> Subject: Licence questions before subscribing to the Analyst plan
>
> Hello,
>
> We are [company name], a company registered in England and Wales. We are building an
> internal research tool and are considering the CoinGecko API Analyst plan for daily
> prices of BTC, ETH and SOL in GBP. Before subscribing we would like your written
> answers to three questions, as your API Terms of Service (version of 5 September 2025)
> do not settle them:
>
> 1. May we use the data as input to an AI model (for example sending prices, or values
>    derived from them, to a third-party large language model through its API) and to an
>    automated trading system, for our own internal use only? The data would not be used
>    to train any model.
> 2. May we show prices and charts from the data on our own website, to logged-in users
>    only, with "Powered by Coingecko" displayed as clause 4.3 requires?
> 3. May we store the daily price history in our own database for as long as we
>    subscribe, and compute our own scores from it, given clauses 6.1.1 and 6.2 on
>    caching, storing and deriving from the data? If stored history must be deleted when
>    the subscription ends (6.1.4), please confirm that is the only condition.
>
> If any of these needs a different plan or a separate agreement, please tell us which,
> and its price.
>
> Kind regards,
> [name], [role], [company name]

**To Kaiko** (sales, via https://www.kaiko.com/about-kaiko/pricing-and-contracts):

> Subject: Pricing and licence questions: daily BTC, ETH and SOL prices in GBP
>
> Hello,
>
> We are [company name], a company registered in England and Wales, building an
> internal research tool. We need daily prices for BTC, ETH and SOL quoted in GBP
> (Direct Price or a GBP reference rate), with several years of history. Please send the
> minimum price and term for that, and your written answers to three questions about
> your standard data licence (https://kaiko.com/terms):
>
> 1. May we use the data as input to an AI model (for example sending prices, or values
>    derived from them, to a third-party large language model through its API) and to an
>    automated trading system, for our own internal use only? The data would not be used
>    to train any model. Does Coinbase's licence to Kaiko pass any restriction on AI use or
>    benchmarks on to Kaiko's clients?
> 2. May we show prices and charts from the data on our own website, to logged-in users
>    only, with credit to Kaiko and the source exchange? If that needs extra rights, what
>    do they cost?
> 3. May we store the daily price history in our own database for the length of the
>    contract, and compute our own scores from it?
>
> Kind regards,
> [name], [role], [company name]

### Daily BTC and ETH history for a past-price test (21 Dec 2026)

The owner wants to test one crypto strategy on past prices before any crypto paper trading
(owner, 21 Dec 2026). The test needs daily BTC and ETH prices, in pounds or dollars, back
to at least 2017, under terms that clearly allow it. No free source was found:

- **Gemini**: its Market Data Agreement (12 Oct 2025) allows "personal and/or internal use"
  and "analysis of prices and markets", and to "download, store, and copy" for that, but the
  free daily candles return only the last 364 days (checked 21 Dec 2026). Its Market Data
  Fee Schedule page would not load. The downloaded year was deleted, unused.
- **Kraken**: its support article (read 21 Dec 2026) says "the full history is available
  covering all available candlestick history for every currency pair — each pair from its
  first trade on Kraken through 30 September 2026", but its terms (section 9, above) need
  written consent.
- **Bitstamp**: its API page sends companies to a signed data licence
  (partners@bitstamp.net); the price is not published.
- **Binance**: its dataset terms (26 Aug 2026) allow backtesting only "for purely personal
  non-production research". Not usable.

**Crypto stays parked until a supplier answers in writing (owner, 21 Dec 2026).** No crypto
building in the meantime.

**Any data bought or licensed this way is for internal analysis only:** no result, chart or
figure derived from it goes on the portal or to anyone outside the company, and a passing
strategy could not become a client product on it without the supplier's written permission
or another licensed source.

#### Who was asked what

Questions: **(a)** may it be stored; **(b)** may it be used to test an automated trading
strategy; **(c)** may it be used as input to an AI model; **(d)** may results derived from it
be shown to clients. Record each answer here, with its date, as it arrives.

| Supplier | Asked | Drafted | Sent | Price | (a) Store | (b) Test strategy | (c) AI input | (d) Show clients | Other |
|---|---|---|---|---|---|---|---|---|---|
| CoinGecko | Contact form, API sales | 9 Dec 2026 | [date] | | | | | | 24-hour refresh rule (6.1.1) |
| Kaiko | Contact form, sales | 9 Dec 2026 | [date] | | | | | | Coinbase restrictions passed on? |
| Bitstamp | partners@bitstamp.net | 21 Dec 2026 | [date] | | | | | | |
| Gemini | Market data contact form | 21 Dec 2026 | [date] | | | | | | Are the public candles free? |
| Kraken | Contact form or support | 21 Dec 2026 | [date] | | | | | | Which licence covers the download? |

The CoinGecko and Kaiko emails above were written for the Crypto section and ask about
display on the website, not about (b) or (d) as worded here. If they were not sent yet,
add those two questions before sending.

#### Emails to send (the owner sends them)

**To Bitstamp** (partners@bitstamp.net):

> Subject: Data licence: daily BTC and ETH history for internal research
>
> Hello,
>
> We are [company name], a company registered in England and Wales. Your API page directs
> companies that want to use Bitstamp exchange data for their own purposes to you for a
> Data License Agreement. We would like a price and your written terms for full daily
> price history (open, high, low, close and volume) for BTC and ETH, quoted in GBP or USD,
> back to at least 2017, for internal research by our company.
>
> Please answer plainly:
>
> (a) May we store the data in our own systems, and for how long?
> (b) May we use it to test an automated trading strategy on past prices?
> (c) May we use it as input to an AI model (for example sending prices, or values
>     derived from them, to a third-party large language model through its API)? It
>     would not be used to train any model.
> (d) May results derived from it, such as a strategy's returns or charts, be shown to
>     our clients?
>
> Kind regards,
> [name], [role], [company name]

**To Gemini** (the market data contact form: https://gemini24.zendesk.com/hc/en-us/requests/new):

> Subject: Market data: full daily BTC and ETH history for internal research
>
> Hello,
>
> We are [company name], a company registered in England and Wales. Your public candles
> endpoint returns the last year of daily prices. We would like a price and your written
> terms for full daily price history (open, high, low, close and volume) for BTC and ETH,
> quoted in GBP or USD, back to at least 2017, for internal research by our company.
>
> Please answer plainly:
>
> (a) May we store the data in our own systems, and for how long?
> (b) May we use it to test an automated trading strategy on past prices?
> (c) May we use it as input to an AI model (for example sending prices, or values
>     derived from them, to a third-party large language model through its API)? It
>     would not be used to train any model.
> (d) May results derived from it, such as a strategy's returns or charts, be shown to
>     our clients?
>
> Also: your Market Data Agreement says that by using Gemini Market Data we accept your
> Market Data Fee Schedule, but that page (https://www.gemini.com/fees/market-data-fee-schedule)
> shows no fees, and the link in the User Agreement returns "page not found". Are the
> public daily candles from the REST API free for internal use? And which user agreement
> applies to a UK company using only public market data, without an account?
>
> Kind regards,
> [name], [role], [company name]

**To Kraken** (the support contact form, https://support.kraken.com, or your account manager):

> Subject: Licence for downloadable historical OHLCVT data: internal research
>
> Hello,
>
> We are [company name], a company registered in England and Wales. Your support article
> "Downloadable historical OHLCVT data" offers full daily history for each pair, but does
> not say which licence covers it, and section 9 of your Terms of Service restricts
> commercial use of Our Content. Please tell us which licence covers the downloadable
> historical data when used by a company for internal research, send us its written terms,
> and tell us whether there is a price for that. We would use daily data for BTC and ETH, in GBP or USD, back to at least
> 2017.
>
> Please answer plainly:
>
> (a) May we store the data in our own systems, and for how long?
> (b) May we use it to test an automated trading strategy on past prices?
> (c) May we use it as input to an AI model (for example sending prices, or values
>     derived from them, to a third-party large language model through its API)? It
>     would not be used to train any model.
> (d) May results derived from it, such as a strategy's returns or charts, be shown to
>     our clients?
>
> Kind regards,
> [name], [role], [company name]

## Requirements

The owner's, verbatim: "current quotes whose terms allow use for trading decisions, sector
and country of headquarters, global coverage including the markets above, corporate actions,
and crypto if it offers it." The markets are London and the US now, Germany next, then likely
France, the Netherlands, Japan and Hong Kong.

Two more that the platform needs:

- **Display rights.** The demo site shows prices, charts and company data to logged-in
  viewers. Many plans are personal-use only, forbid business use or forbid showing data to
  anyone outside the company.
- **History and publication dates.** At least 10 years of daily bars, and fundamentals with
  their filing or publication date, which the publication lag (look-ahead protection) needs.

## Comparison

✓ = confirmed on the provider's own page, ✗ = confirmed absent there, partial = part of
the requirement, n/c = not confirmed. A mark followed by † comes only from a search snippet or
a third-party copy, not the provider's own page: treat it as unconfirmed. EODHD's prices are
in pounds on its own page as read from the UK (re-read 2026-12-08; confirm the billing
currency in the quote); Interactive Brokers' figure is in pounds from a snippet; the others
are in dollars as published.

| Provider | Cheapest business price / month | Quotes (LSE / US / Xetra) | For trading decisions | LSE | US | Xetra | Euronext | Tokyo | Hong Kong | Sector + country | Corporate actions | Fundamentals with filing date | 10+ years of bars | Crypto in GBP | Display to viewers | Free trial |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **EODHD** | £499 internal-only (no display outside the company); £2,499 Enterprise (5 seats, display terms not stated); Custom from £499 | 15–20 min delayed; real-time streaming only on Custom | ✗ (terms: "not appropriate for trading purposes") | ✓ | ✓ | ✓ | ✓ | n/c | partial | ✓ (country is where registered) | ✓ splits and dividends; delisted from 2018; symbol changes US only | ✓ `filing_date`, from 2000 outside the US | ✓ 30+ years | n/c | ✗ on internal tier; n/c on others | Free tier |
| **Twelve Data** | $149 (Venture, "External display") | Real-time US; Europe via a Cboe Europe licence (Cboe fees); Xetra end-of-day only† | n/c | partial (via Cboe UK) | ✓ | partial† (end-of-day) | partial (via Cboe) | n/c | n/c | n/c | ✓ splits and dividends; delistings n/c | ✗ only `fiscal_date` | n/c | n/c | partial (pricing page says external display; help page contradicts it) | No paid trial; free tier n/c |
| **Financial Modeling Prep** | n/c (needs a "Data Display and Licensing Agreement") | n/c | n/c | ✓† | ✓† | n/c | n/c | n/c | n/c | n/c | n/c | n/c | ✓† 30 years | n/c | Enterprise only† | Free tier† |
| **Massive** (Polygon.io, renamed 30 Oct 2025) | $2,499 + $699 for financials | US real-time, no exchange fees | n/c | ✗ | ✓ | ✗ | ✗ | ✗ | ✗ | n/c | ✓ | n/c | ✓ 20+ years | n/c | n/c | No paid trial; free tier n/c |
| **Finnhub** | Enterprise only†, price n/c | LSE 15 min delayed†; others end-of-day† | n/c | ✓† | ✓† | partial† | partial† | n/c | n/c | n/c | n/c | n/c | n/c | n/c | Enterprise only† | Free tier |
| **Marketstack** | $149.99 (Business, "Commercial Use") | Real-time stated, exchanges not named; US intraday from IEX | n/c | n/c | ✓ | n/c | n/c | n/c | n/c | n/c | n/c | n/c (looks SEC-only) | ✓ 15+ years | n/c | n/c | Free tier |
| **Interactive Brokers** (with a broker account) | Professional rates per exchange; LSE Level I+ about £50† | Real-time with a subscription† | ✓† for own trading | ✓† | ✓† | ✓† | ✓† | ✓† | ✓† | n/c | n/c | ✗† | n/c | n/c | n/c (normally not allowed) | n/a |

Ruled out:

- **Tiingo:** "Internal use only" at $50 a month for commercial use; US and Chinese shares.
- **Intrinio:** US only; display rights from $333 to $999 a month.
- **Alpha Vantage:** premium page covers US data only and states no commercial or display terms.
- **Databento:** US equities $4,000 a month†, no fundamentals.
- **LSEG Workspace / Data Platform:** no published price; third-party estimates about
  $12k–$40k per seat a year.
- **FactSet, Morningstar:** quote-only institutional contracts.

## Best fits

**EODHD.** The strongest on research data: statements carry `filing_date`, 30+ years of daily
bars, delisted tickers from 2018, splits and dividends, and Xetra, Paris and Amsterdam. Tokyo
is not confirmed and Hong Kong only partly, though both are planned markets. The
catches: personal plans can't be used by a company; the £499 commercial tier forbids showing
data outside the company; its terms say prices are "not appropriate for trading purposes";
quotes are 15–20 minutes delayed. The demo site needs Enterprise (£2,499) or a Custom quote,
and neither states display rights.

**Twelve Data Venture ($149 a month).** The cheapest plan whose own page says "External
display data access", with 70+ markets, crypto, real-time US prices, splits and dividends.
The catches: fundamentals have no filing date, so the lag would be estimated; Xetra is
end-of-day only; European real-time comes from Cboe Europe (its own fees), not the primary
exchanges; non-US prices need "additional approval for commercial use"; its help page both
allows and forbids commercial display to third parties.

**Interactive Brokers.** From search snippets only (its pages refused automated reading): the
only option with real-time quotes on every market listed, meant for trading. A company pays
professional rates per exchange, there are no fundamentals, and showing the data on a website
is almost certainly not allowed (n/c). It could feed live quotes next to a research provider;
it can't be the main source.

## Recommendation

1. Ask EODHD for a Custom commercial quote first. It is the only one that confirms on its
   own pages the research core: filing dates on fundamentals, 30+ years of daily bars
   (delisted companies only from 2018, so earlier history has survivorship bias), and
   Xetra, Paris and Amsterdam. Tokyo is not confirmed and Hong Kong only partly.
   **It does not meet your first requirement:** its terms say prices are "not appropriate
   for trading purposes", and quotes are 15–20 minutes delayed. That is workable while the
   platform only paper trades, but choosing it means accepting that gap for now; the
   trading-use wording and the display rights must be settled in writing first.
2. Fallback: Twelve Data Venture at $149 a month, if EODHD's quote with display rights is
   above a budget you set (its own published tiers are £499 internal-only, which forbids
   display, and £2,499 Enterprise, whose display terms are not stated). Twelve Data needs an
   estimated publication lag, and its UK and European prices come from Cboe rather than LSE
   and Xetra.
3. For live trading, real-time quotes probably come from the broker, with a research provider
   alongside. No candidate confirms that real-time LSE or Xetra prices may be shown to outside
   viewers; exchange fees will likely decide that.

## Questions for sales teams, in writing

1. May we show prices, charts and fundamentals to a few logged-in viewers who are not
   employees, on a password-protected site? Please give the clause.
2. May a UK company use the quotes for trading decisions, including automated use by software?
   Do exchange non-display fees apply?
3. Which exchange fees apply to real-time LSE and Xetra for a company: per user, per display or
   for redistribution? Is 15-minute delayed data free to display?
4. Does every financial statement, including non-US ones, carry a filing or publication date,
   and from what year?
5. Is the country field the headquarters or the place of registration?
6. Are Tokyo and Hong Kong included, and how far back do their daily bars go?
7. Are symbol changes and delistings covered outside the US?
8. Is crypto priced directly in GBP, such as BTC/GBP, or converted from USD?
9. (Twelve Data) What does "additional approval" for non-US commercial use cost, and does
   Venture cover the demo site?
10. Is there a paid trial, or a monthly contract with no notice period?

## Sources (read 2026-12-08)

- https://eodhd.com/pricing
- https://eodhd.com/commercial-pricing
- https://eodhd.com/financial-apis/commercial-vs-personal-license-use
- https://eodhd.com/financial-apis/terms-conditions
- https://eodhd.com/financial-apis/live-realtime-stocks-api
- https://eodhd.com/financial-apis/stock-etfs-fundamental-data-feeds
- https://eodhd.com/financial-apis/delisted-stock-companies-data-2
- https://eodhd.com/financial-apis/api-splits-dividends
- https://eodhd.com/list-of-stock-markets
- https://eodhd.com/financial-apis/exchanges-api-list-of-tickers-and-trading-hours
- https://twelvedata.com/pricing
- https://twelvedata.com/pricing-business.md
- https://support.twelvedata.com/en/articles/5332349-commercial-and-personal-usage
- https://support.twelvedata.com/en/articles/12656239-european-equities-market-data
- https://support.twelvedata.com/en/articles/5735196-deutsche-borse-xetra-xetr (search snippet only; page returned 404)
- https://twelvedata.com/docs/fundamentals/income-statement
- https://site.financialmodelingprep.com/pricing-plans?planType=commercial (403; display wording from a search snippet)
- https://apis.io/plans/financialmodelingprep/financialmodelingprep-plans-pricing/ (third-party copy, dated 2026-10-28)
- https://massive.com/pricing
- https://massive.com/business
- https://massive.com/blog/polygon-is-now-massive
- https://finnhub.io/pricing and https://www.finnhub.io/lse-delayed-level-1-data (search snippets only)
- https://www.tiingo.com/about/pricing
- https://marketstack.com/pricing
- https://www.alphavantage.co/premium/
- https://intrinio.com/pricing
- https://databento.com/blog/updates-to-subscription-pricing (search snippet)
- https://www.interactivebrokers.com/en/pricing/research-news-marketdata.php (search snippet; page returned 403)
- https://multiples.vc/compare/lseg-api-alternatives (third-party estimates)
