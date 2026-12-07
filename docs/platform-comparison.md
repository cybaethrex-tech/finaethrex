# Platform comparison: features other UK-available platforms offer

Research only. Nothing in this file is a plan of work, and nothing here should be built
until the owner chooses. Written 7 December 2026 from the platforms' own public websites,
help centres, terms documents and press releases (see [Sources](#sources)). Features are
described in our own words, for ideas only: no designs, wording, names, logos, icons or
code are to be copied from any of these platforms.

**Platforms covered.** Trading 212, eToro, Freetrade, Interactive Brokers (IBKR),
Robinhood (UK), plus two picked for contrast:

- **Hargreaves Lansdown (HL)**: the UK's largest DIY investment platform and the
  incumbent the others compete with. It shows the "traditional" UK feature set (full range
  of tax wrappers, in-house research, alerts on announcements and dividends) and it also
  runs a regulated advice service, which makes the advice boundary concrete.
- **Webull UK**: the closest product to ours in spirit. Its paper-trading simulator and
  deep charting are central to how it presents itself, so it shows what a research-first
  user expects from charts and a simulator.

**What "Us" means.** One of four:

- **Have it**: the platform does this today (README.md, the dashboard pages).
- **Build from data we hold**: possible from what is already stored (daily OHLCV with
  `adj_close`, market caps, annual fundamentals, news headlines, GBPUSD/GBPEUR rates, and
  the platform's own proposals, verdicts, fills, snapshots and traces), without a broker.
- **Needs the broker first**: only meaningful once a real broker is connected (IBKR is
  the intended one, paper by default).
- **Can't offer (why)**: outside what this platform is or can lawfully be, or needs data
  we do not hold and could not invent (see the "no invented figures" rule).

**UK regulated activity?** General information about the FCA perimeter only, not legal
advice. Activities are named as in the Regulated Activities Order (RAO): dealing as
agent (art. 21), arranging deals / making arrangements (art. 25), managing investments
(art. 37), safeguarding and administering investments (art. 40), advising on investments
(art. 53, a personal recommendation), plus client money (CASS), the ISA manager regime
(HMRC ISA Regulations, needs FCA permission), the retail CFD restrictions, and the
cryptoasset financial promotions regime. "Depends" means the feature itself is not
regulated, but the way it is used or presented can make it so.

**Size.** S = days, M = one to two weeks, L = several weeks or a new subsystem.
**Order** is given only for buildable rows (Have it rows that only need an extension are
marked as such).

## Feature table

| # | Feature | Who has it | What it does for the user | Us | UK regulated activity? | Size | Order |
|---|---|---|---|---|---|---|---|
| 1 | Paper / demo account | Trading 212, eToro, IBKR, Webull | Practise with virtual money at real prices, no risk | **Have it**: the whole platform is paper trading; live needs two flags that default to off | No: no real deal is made or arranged | – | – |
| 2 | Watchlists | Trading 212, eToro, Freetrade, IBKR, Robinhood, HL, Webull | Keep a short list of shares to follow without holding them | **Build from data we hold**: symbol pages and prices exist; a saved list per user is new | No | S | 1 |
| 3 | Price and event alerts (price level, % move, volume, ex-dividend, new announcement) | Trading 212, IBKR, HL, Webull, Robinhood | Be told when something you follow moves, instead of watching it | **Build from data we hold**: on daily closes only, shown on Attention/Home (and email later); no intraday prices, no announcements feed | No: information, not a recommendation | M | 2 |
| 4 | Portfolio analytics: benchmark, drawdown, volatility, return attribution | IBKR (PortfolioAnalyst), eToro (stats pages), Trading 212 | See how the account did against the market and where gains and losses came from | **Build from data we hold**: Performance page has the equity curve but says "no benchmark"; a benchmark can be computed from held bars (e.g. the screened universe, labelled as such); no index series is held | No | M | 3 |
| 5 | Risk score for a holding or portfolio | eToro (1–10 score from historical volatility) | One simple number for how bumpy something has been | **Build from data we hold**: volatility is already computed by the screener; must stay descriptive and come from the risk module, not the LLM | Depends: a descriptive score is not advice; using it to say "this suits you" moves toward advising | S | 4 |
| 6 | Export of transactions and decisions (CSV) | Trading 212, IBKR, HL, eToro (statements) | Take your history into a spreadsheet or to an accountant | **Build from data we hold**: proposals, verdicts, fills and traces are all logged | No | S | 5 |
| 7 | Interactive stock screener (user-set filters) | IBKR (scanners), Webull, eToro, HL | Find shares that meet your own criteria | **Build from data we hold**: the weekly screener exists but its filters are config, not user-facing | No | M | 6 |
| 8 | Charting with technical indicators and drawing tools | Webull (dozens of indicators), IBKR, Trading 212, eToro, Robinhood (desktop) | Read price action and trends on a chart | **Build from data we hold**: symbol pages have daily price charts today; indicators (moving averages, RSI, ATR, volume) can be computed from held bars; daily granularity only | No | M | 7 |
| 9 | Per-stock news feed | Trading 212, Robinhood, HL, Webull, eToro | Read recent headlines about a company in one place | **Build from data we hold**: headlines are held and shown only as the analyst's cited evidence; a plain list per symbol is small. Yahoo gives a handful of headlines, not a full feed | No | S | 8 |
| 10 | Compare two or more shares on one chart | Webull, IBKR | See relative performance side by side | **Build from data we hold** | No | S | 9 |
| 11 | AI-written explanation of why a share moved | Robinhood (UK, from early 2026) | Plain-language context on a price move | **Have it** (closest equivalent): the AI analyst writes research with cited evidence and a trace; a "why did it move" summary for held shares would be an extension | Depends: generic commentary is not advice; tailoring it to the user's holdings with a "do this" is a personal recommendation | – (extension M) | 10 |
| 12 | Strategy replay / backtest on past data | Webull (chart replay), IBKR (simulated trading) | See how an approach would have behaved historically | **Build from data we hold**: the pipeline already refuses look-ahead and runs at a given `--as-of`; running it over a range of past dates is new | No | L | 11 |
| 13 | Dividend history and calendar | HL (ex-dividend alerts), Trading 212, Webull, IBKR | Know when income is due and what a share has paid | **Build from data we hold** for past dividends only, approximately (implied by the gap between `close` and `adj_close`); **can't offer** forward dates: no dated source held | No | S | 12 |
| 14 | Tax-year realised gains / income report | IBKR, eToro, Trading 212, HL | Help with a Capital Gains Tax return | **Build from data we hold** for the paper account (realised P&L by UK tax year, 6 April); a real report **needs the broker first** | No: but must not be presented as tax advice | S | 13 |
| 15 | Model baskets / "pies" with target weights (tracking only) | Trading 212 (pies), eToro (themed portfolios) | Group shares into a theme and track it as one | **Build from data we hold** as a tracked basket only; buying or rebalancing it would need orders sized by the risk module and approved one by one | Depends: tracking is not regulated; ready-made baskets offered to users drift toward managing or advising | M | 14 |
| 16 | Mobile app | All seven | Check and act from a phone | **Build from data we hold** as a responsive web layout (the CSS has a few breakpoints today); a native app is L and not needed for a single-user tool | No | M | 15 |
| 17 | Education and glossary | Freetrade, Robinhood (Learn), IBKR (Campus), Webull, eToro | Learn the terms and the risks | **Have it** (in-dashboard glossary and help notes); longer explainers would be an extension | No | – (extension S) | 16 |
| 18 | Two-factor sign-in | All seven | Protect the account if a password leaks | **Have it**: username, password and an authenticator-app code | No | – | – |
| 19 | Company fundamentals / key stats page | Freetrade (paid tier), HL, eToro, Webull, IBKR | Quick view of a company's size, profitability and debt | **Have it** (Research page: quality, debt-to-equity, market cap, with the "debt assumed zero" flag) | No | – | – |
| 20 | Multi-currency holdings and FX conversion | Trading 212, eToro, IBKR, Robinhood, Freetrade (FX fee) | Hold and value shares in other currencies | **Have it** for paper: GBP base, US holdings valued at stored GBPUSD/GBPEUR with a margin and a conversion cost, foreign exposure capped; real currency accounts **need the broker first** | Yes – real currency conversion for a client is part of dealing/client money | – | – |
| 21 | Analyst ratings, price targets and EPS estimates (third-party consensus) | Freetrade (top tier), eToro, Robinhood, Webull, IBKR | See what professional analysts expect | **Can't offer** yet: we hold no licensed consensus data, and figures cannot be invented; possible after the planned paid data provider, if its licence allows display | No: but republishing third-party recommendations carries market-abuse disclosure rules | – | – |
| 22 | Earnings and economic calendar | Webull, Robinhood, IBKR, eToro | Know when results or data releases are due | **Can't offer** yet: Yahoo gives annual statements with no publication dates (the platform assumes a lag); needs the paid provider | No | – | – |
| 23 | Fractional shares | Trading 212, Freetrade, Robinhood, eToro, IBKR, Webull | Invest a fixed amount in an expensive share | **Needs the broker first**: whether fractions can be bought depends on the broker; the risk module sizes in whole shares today | Yes – the dealing itself is (art. 21/25); the fraction adds nothing new | – | – |
| 24 | Order types (limit, stop, stop-limit, trailing) | All seven | Control the price you buy or sell at | **Needs the broker first**: stops are already set by the risk module and modelled in paper; sending them is the broker's | Yes – arranging/dealing (art. 25/21) once orders are sent | – | – |
| 25 | Extended-hours / 24-hour trading | Trading 212, Robinhood | Trade outside normal exchange hours | **Needs the broker first** (and daily data cannot price it) | Yes – dealing/arranging | – | – |
| 26 | Dividend reinvestment | Trading 212 (in pies), IBKR, HL, AJ Bell | Turn income into more shares automatically | **Needs the broker first**; and an automatic purchase conflicts with "every order is approved by the user" | Yes – dealing/arranging | – | – |
| 27 | Recurring investments / auto-invest | Trading 212, eToro, Freetrade (top tier), HL (monthly direct debit) | Invest a set amount on a schedule without thinking about it | **Can't offer**: a standing instruction that buys without a per-order approval breaks a non-negotiable rule; would also need the broker | Yes – dealing/arranging; scheduled purchases into ready-made portfolios move toward managing | – | – |
| 28 | Stocks and shares ISA | Trading 212, eToro, Freetrade, IBKR, Robinhood (from Feb 2026), HL, Webull | Tax-free investing up to the annual allowance | **Can't offer**: only an HMRC-approved ISA manager with FCA permissions can run one; a paper "ISA" label would mislead | Yes – ISA manager (HMRC ISA Regulations) plus dealing, safeguarding and client money | – | – |
| 29 | ISA allowance / contribution tracker | Robinhood (UK ISA) | Avoid paying in more than the annual limit | **Needs the broker first** (and an ISA): there are no real contributions to track | No: the tracker itself is information | – | – |
| 30 | SIPP, Junior ISA, Lifetime ISA, Cash ISA | Freetrade, HL, IBKR (SIPP), eToro (Cash ISA via a partner) | Pensions and other tax wrappers | **Can't offer**: needs pension scheme administration or ISA manager status | Yes – operating a pension scheme / ISA manager, safeguarding, client money | – | – |
| 31 | Transfers in from other providers | Freetrade, HL, Robinhood (cash ISA transfers) | Consolidate accounts in one place | **Can't offer**: there are no real accounts | Yes – part of operating the account | – | – |
| 32 | Interest on uninvested cash | Trading 212, Freetrade, IBKR, eToro (tier-dependent), Robinhood (ISA bonus) | Earn something on cash waiting to be invested | **Can't offer**: paper cash earns nothing real, and a made-up rate would be an invented figure | Yes – holding client money (CASS), or arranging deposits/money-market funds | – | – |
| 33 | Ready-made / managed portfolios | eToro (themed portfolios), Freetrade, HL (choose a risk level) | Hand over the choice of what to hold | **Can't offer**: choosing and changing holdings for a user is managing investments, and matching to a risk level is advice | Yes – managing investments (art. 37) and/or advising (art. 53) | – | – |
| 34 | Copy trading (mirror another investor's trades) | eToro | Follow someone else's trades in proportion to your money | **Can't offer**: single-user platform; and the FCA treats copy trading as portfolio management | Yes – managing investments (art. 37); CFDs within copies add derivatives rules | – | – |
| 35 | Social feed / community | eToro, Freetrade (community), Trading 212 (forum) | Discuss ideas with other investors | **Can't offer**: single-user tool; publishing the AI's research to others would make it investment recommendations and possibly financial promotions | Depends – a forum is not regulated itself, but the firm's own published views on named shares are | – | – |
| 36 | Regulated financial advice service | HL | A qualified adviser recommends what you should do | **Can't offer**: the LLM and the platform must never give personal recommendations | Yes – advising on investments (art. 53) | – | – |
| 37 | CFDs and spread bets | Trading 212, eToro, IBKR | Leveraged bets on price moves without owning shares | **Can't offer**: out of scope; heavy retail restrictions | Yes – dealing in derivatives under the FCA's retail CFD restrictions (leverage limits, risk warnings, appropriateness tests) | – | – |
| 38 | Options and futures | IBKR, Robinhood (UK), Webull | Hedging or leveraged exposure with defined contracts | **Can't offer**: no options data; derivatives need appropriateness checks | Yes – dealing/arranging in derivatives; appropriateness rules | – | – |
| 39 | Margin and securities lending | IBKR, Robinhood (UK) | Borrow to invest; earn from lending shares | **Can't offer**: conflicts with a cash-only paper account and the risk module's limits | Yes – credit and safeguarding of client assets (CASS) | – | – |
| 40 | Crypto | eToro, Robinhood | Buy and hold cryptoassets | **Can't offer**: out of scope, no data | Yes – cryptoasset financial promotions regime and money-laundering registration; a fuller FCA crypto regime is being phased in | – | – |
| 41 | Trade from the chart / one-tap order | Webull, IBKR | Place an order straight from a chart | **Can't offer**: every order must come from a risk-module proposal and pass the gate; a free-form order button bypasses both | Yes – arranging/dealing when sent | – | – |

Rows where the source may not be current, or where only third-party pages confirmed the
feature, are listed under [Confidence](#confidence).

## Recommended first five

All five are information tools over data the platform already holds. None sends an order,
none needs the broker, none lets the LLM size anything, and none gives a personal
recommendation.

1. **Watchlists (S).** The cheapest gap to close and the one every platform has. It also
   gives the alerts something to watch, and gives the user a way to say "I am interested
   in this" without the screener having picked it.
2. **Alerts on daily closes (M).** Price-level, percentage-move and "fell below the risk
   module's stop" alerts for watchlist and held shares, shown on Attention and Home. Only
   daily data, so the alert must say which close it is about; no intraday promises.
   Every alert should be logged like any other decision.
3. **Benchmark and risk statistics on Performance (M).** The page already admits there is
   no benchmark. A benchmark computed from held bars (clearly labelled as what it is,
   not called "the FTSE 100" unless the index series is held), plus drawdown, volatility
   and per-holding contribution, answers "is any of this working?", which is the
   question a research platform most needs to answer honestly.
4. **Descriptive risk score per holding and for the portfolio (S).** Built by the risk
   module from realised volatility the screener already computes. Keeps the rule that
   only the risk module speaks about risk, and helps the user read proposals.
5. **CSV export of proposals, verdicts, fills and snapshots (S).** The decision log is the
   platform's most distinctive asset; letting the owner take it into a spreadsheet makes
   the audit trail usable outside the dashboard, and it is the base for the tax-year
   report later.

Next after these: the interactive screener (6) and chart indicators (7), which are the
features research users of Webull and IBKR lean on most.

## Notes on regulation

General information only, not legal advice. Take advice before any change that touches
real money or other users.

**Where the platform sits today.** A single-user, paper-trading research tool that makes
no real deals, holds no client money or assets, and gives its own owner research on
shares is, in plain terms, outside most of the FCA perimeter. Nothing is dealt or arranged
(no real order reaches a market), nothing is managed for anyone else, and the owner is
not receiving a personal recommendation from a firm in the regulated sense: they are
running their own tool.

**What moves it toward regulated activity.** Watch for these lines:

- **Connecting a real broker.** The platform would then be helping the owner place real
  orders. For the owner's own account through their own IBKR login that is still their
  own dealing, but offering it to anyone else would be **arranging deals** (art. 25), and
  holding their money or shares would add **safeguarding** and **client money** rules.
  The broker carries the dealing permissions; the platform must not look like it does.
- **Other users.** The moment a second person uses it, the AI analyst's views on named
  shares become research given to someone else. If the output is tailored to that person
  (their holdings, their goals, "you should buy X"), it is close to **advising on
  investments** (art. 53, a personal recommendation). Since April 2026 there is also a
  "targeted support" regime for firms that give suggestions to groups of similar
  customers without full advice; it needs permission too, so it is not a way around this.
- **Publishing research.** Research on named shares made public (a demo site, a feed, a
  newsletter) is an "investment recommendation" under UK market-abuse rules, which
  require disclosures (who wrote it, conflicts, basis). It may also be a **financial
  promotion** under section 21 of FSMA, which an unauthorised person may not communicate
  without approval. The public demo (`docs/deploy-demo.md`) should keep showing seeded or
  sample data, not live research on real named shares, unless this is checked first.
- **Automation.** Anything that buys or sells without the user approving each order
  (recurring buys, auto-rebalancing, dividend reinvestment, copying) turns a research
  tool into **managing investments** (art. 37) for anyone but the owner, and breaks the
  platform's own approval rule.
- **Suitability language.** Risk scores, "suits you" badges, ready-made portfolios by risk
  level, or ranking shares for a person's situation all push toward advice. Keep the
  language descriptive ("this has been more volatile than that"), never prescriptive.
- **Wrappers, cash and derivatives.** ISAs, pensions, interest on cash, CFDs, options,
  margin and crypto each bring their own regime (ISA manager approval, pension scheme
  rules, CASS, retail CFD restrictions and appropriateness tests, crypto promotions and
  registration). None of them fits a paper-trading research tool; all are "can't offer".

**Practical rule of thumb.** If a feature only reads data and shows it to the owner, it is
fine. If it sends anything to a market, acts without a per-order approval, holds money,
or shows the platform's views on named shares to someone other than the owner, stop and
check the perimeter first.

## Confidence

Sources were read on 7 December 2026. Where they were undated, third-party, or disagreed,
that is noted here so the row is not taken as settled:

- **Trading 212**: its main site returned "forbidden" to automated reading; features
  were confirmed from its help centre (section and article titles: price alerts, chart
  indicators, dividend reinvestment in pies), its UK pies/auto-invest terms PDF, and
  search snippets of its own pages. The practice account's virtual balance is not stated
  here because sources disagreed. Watchlists were confirmed only by third-party guides.
- **eToro**: the UK home page could not be fetched; features come from its global help
  centre and copy-trading pages, which are not all UK-specific. Whether interest on cash
  is paid to UK clients, and whether the Cash ISA is still open after its 31 December
  2025 date, are unconfirmed (sources disagree). Recurring investments are from an
  eToro announcement (May 2025).
- **Freetrade**: plan contents (interest rates, which tier has analyst ratings and
  recurring orders) come from its undated plan pages; these change often. Price alerts
  could not be confirmed from Freetrade's own pages. Fractional shares in an ISA were
  historically restricted by HMRC guidance; check the current rules before relying on it.
- **IBKR**: the UK site returned "forbidden" to automated reading; feature names come
  from search snippets of its own pages and its global support pages. The paper account's
  starting balance and whether every tool is available to UK retail clients are
  unconfirmed.
- **Robinhood UK**: from its own newsroom (UK launch 2023–24, ISA announced 2 February
  2026). Whether it offers recurring investments, crypto or UK-listed shares in the UK
  was not confirmed. The ISA cash bonus was time-limited.
- **HL**: from its home page and help/alerts pages; its own dividend-reinvestment terms
  were not found (the row cites AJ Bell and IBKR instead).
- **Webull UK**: charting and simulator details are from Webull's own global page;
  several UK specifics (ISA, simulator) come from third-party reviews.
- **Regulation**: the "targeted support" regime and the phased crypto regime are recent
  or still changing; check the FCA's current position before relying on either.

## Sources

Platform pages used (each platform's own site, help centre, terms or newsroom):

- Trading 212: <https://helpcentre.trading212.com/hc/en-us/sections/360002104617-Trading>,
  <https://helpcentre.trading212.com/hc/en-us/articles/360009635178-Dividend-reinvesting-DRIP->,
  <https://www.trading212.com/legal-documentation/uk/isa/Pies-and-AutoInvest-Terms_EN.pdf>,
  <https://www.trading212.com/interest>, <https://www.trading212.com/isa>
- eToro: <https://www.etoro.com/help/copy-trading-and-smart-portfolios/what-are-smart-portfolios/>,
  <https://www.etoro.com/copytrader/how-it-works/>,
  <https://www.etoro.com/help/copy-trading-and-smart-portfolios/how-does-etoro-calculate-and-present-risk/>,
  <https://www.etoro.com/help/my-account/what-is-the-isa-at-etoro/>,
  <https://www.etoro.com/news-and-analysis/etoro-updates/etoro-enhances-long-term-investing-offering-with-launch-of-recurring-investments-feature/>
- Freetrade: <https://freetrade.io/>, <https://freetrade.io/plus-plan>,
  <https://freetrade.io/standard-plan>,
  <https://help.freetrade.io/en/collections/1599171-account-types>
- Interactive Brokers: <https://interactivebrokers.co.uk/en/portfolioanalyst/overview.php>,
  <https://www.interactivebrokers.com/support/faq/content/paper-account-60341604>,
  <https://interactivebrokers.co.uk/en/trading/tws.php>
- Robinhood (UK): <https://robinhood.com/newsroom/stocks-and-shares-isa/>,
  <https://robinhood.com/newsroom/robinhood-is-now-available-to-all-customers-in-the-uk/>
- Hargreaves Lansdown: <https://www.hl.co.uk/>,
  <https://www.hl.co.uk/help/buying-selling-investments/shares-investment-trusts-etfs/set-up-share-alerts>,
  <https://www.hl.co.uk/watchlists>
- Webull: <https://www.webull.com/charts-tools>
- Dividend reinvestment comparison (row 26): <https://www.ajbell.co.uk/faq/there-deadline-choosing-reinvest-dividends>

Regulation (general background, not cited for any platform's features): the FCA
Handbook's Perimeter Guidance (PERG 2 and PERG 8), the Financial Services and Markets
Act 2000 (Regulated Activities) Order 2001, and the FCA's pages on financial promotions,
retail CFD restrictions, cryptoasset promotions and targeted support.
