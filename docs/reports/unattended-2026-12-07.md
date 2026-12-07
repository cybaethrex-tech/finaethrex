# Unattended work, 7 December 2026

The brief: bring the logged-in dashboard up to the sign-in page's look (part 1), show
where every share is listed and break holdings down by country and currency (part 2),
and write a platform comparison (part 3). Each piece was a small PR, built test-first,
checked in a browser at 1440 and 390 wide in both themes, and reviewed up to three
times. A PR was merged only when CI was green and its last review found nothing
important. Minor review findings are in `docs/followups.md`, one section per PR.

Main is now at `aeb2d4d`. **The live site was not deployed** and still runs `eab84d0`.

## Merged

| PR | What |
| --- | --- |
| #29 | `docs/platform-comparison.md`: 41 features across the platforms, and the first five to build |
| #30 | Palette and design system: teal, coral, gold and violet tokens, gradients, icons beside the nav items, tiles with an accent, icon and 3-month trend line, brief transitions (nothing loops), a reduced-motion block |
| #31 | "Listed in": a flag, country and exchange beside every symbol, from the data source's market field (never guessed from the `.US` suffix) |
| #33 | Research: filters by country and by currency (with counts), a "By country" grouped view, 3-month price lines, and a compact phone table |
| #34 | Research market heatmap: day and week, one map per market and currency |
| #35 | Home: top movers, world markets strip (OPEN or CLOSED only for London and New York, from their holiday lists), 3-month price lines in positions, phone nav fix |
| #36 | Holdings by country and by currency on Portfolio (full) and Home (compact): stacked bars plus tables, with the foreign-exposure limit beside them, using the risk module's own measures read-only |
| #37 | Heatmap redesign: calmer graded colours, labels sized to fit, a summary per map, a graded legend, compact small maps, and a hover/focus detail card. Every tile is kept, as you asked |

## Still open

- **#32, colourful real-data charts**: professional candles with volume and moving
  averages, an equity area curve, an allocation donut, and coloured score bars.
  - Still has an important finding after the three allowed rounds, so it is not merged.
  - The finding: `allocation()` rounds each donut slice's angle to 4 decimals and then
    checks the total against `360.0001`. About 11% of portfolios with several holdings
    fail that check and fall back to plain bars.
  - Details are in a comment on the PR. The fix is small: check the unrounded angles.
    It needs its own test and one more review.
  - Its screenshots are `C-*`.

## Guard tests changed

All the guard changes are in `tests/api/test_contrast.py`, plus the new
`tests/api/test_dashboard_look.py`. `test_escaping.py` and `test_security.py` were not
changed.

**#30, changed:**
- Replaced `test_the_page_has_no_gradients_glows_or_outside_assets` with
  `test_the_page_uses_no_outside_assets_and_no_text_glow`. Gradients and glows are now
  allowed, as the brief asked. Outside URLs, imports and fonts are still banned, and so
  is glowing text.
- Extended the token sets the contrast pairs check, to cover the new palette.

**#30, added:**
- Keyframes may animate only `transform` and `opacity`.
- No looping (`infinite`) animation.
- A `prefers-reduced-motion` block is required.
- Gains and losses use teal and coral and pass contrast in both themes.
- A hover lift keeps help popovers on top.
- The new `test_dashboard_look.py`.

**#34:**
- Changed the token regex to accept digits, so names like `--heat-up-1` are checked.
- Added `test_heatmap_tile_text_meets_aa_on_every_tile_colour`.

**#35:** added `test_home_world_strip_and_movers_use_only_contrast_tested_colours`.

**#36:** added `test_holdings_bars_use_only_contrast_tested_colours`.

**#37:**
- Changed `test_heatmap_tile_text_meets_aa_on_every_tile_colour`: each shade now has its
  own text colour, dark on the pale light-theme shades, and each must pass 4.5:1.
- Added `test_heatmap_shades_step_evenly_away_from_flat`: each step moves further from
  neutral, and the first step differs visibly from neutral and from the page.
- Added `test_heatmap_rules_use_only_contrast_tested_colours`.

No guard test was weakened beyond the gradient and glow change the brief asked for.

## Skipped because of a hard limit

Nothing.

The holdings breakdown (#36) needed the risk gate's own figures. It calls the risk
module's public functions read-only: `equity_for_risk`, `holdings_value`, `conversions`
and `foreign_exposure`. Nothing under `src/finaethrex/risk/` changed.

The local-display retry for failed listings in #35 runs in its own middleware. The
session `guard` middleware is unchanged.

## Decisions I made for you that you may want to reverse

1. **The accent colour is violet instead of blue (#30).** In the light theme, gains and
   losses are a darker teal and coral, so they pass contrast.
2. **US listings read "US exchange (NYSE or Nasdaq)" (#31).** The data doesn't say which
   of the two. A share the data source doesn't list reads "Listed in: unknown".
3. **One heatmap per market and currency (#34).** The London lines priced in dollars or
   euros get their own small maps, because their sizes can't be compared with pounds
   without a rate. In #37 the maps with fewer than 4 companies became compact strips.
4. **Heatmap shade edges are 1, 2.5 and 5% for a day, and 2, 5 and 10% for a week
   (#37).** A change of exactly an edge takes the stronger shade. In the light theme the
   pale shades use dark text.
5. **Heatmap tile labels drop `.US` (#37).** The map's heading already says United
   States. The link, the accessible name and the hover card keep it.
6. **Tile sizes come from each company's latest published market value.** Those figures
   date from Dec 2024 to Nov 2026, and the hover card shows the date of each. BRK.B.US is
   "too small to draw" because its value looks wrong in the data. HONA.US and SPCX.US
   have no market value, so they are left out and named under the map.
7. **The holdings breakdown is measured now, the way the risk gate would check an order
   (#36),** not taken from the snapshot's stored equity.
   - Dollar holdings are converted at the gate's rate, less its margin and conversion
     cost. The rate and its date are printed beside each figure.
   - The exposure uses the gate's own (higher) valuation.
   - The older Allocation card still leaves dollars out. Making the two agree is in
     followups.
8. **Top movers rank the whole run universe (#35)**, and the panel shows the reason
   whenever it can't be worked out. Its cost per request is in followups.
9. **The world markets strip** shows OPEN or CLOSED only for London and New York. Frankfurt,
   Tokyo, Hong Kong and Mumbai show their local time and hours only, because we have no
   holiday lists for them.

## Proposals (not built)

- **Exact exchange:** Yahoo's exchange code could tell NYSE from Nasdaq at import time.
- **Sector and headquarters country:** not reliable from the current source. I didn't
  guess them. Better to wait for the paid provider (~19 Dec 2026).
- **First five features to build:** from the comparison, watchlists, daily-close alerts,
  benchmark and risk statistics, a risk score, and CSV export.

## Screenshots

All are in `/home/singh/finaethrex-platform/screenshots/` (not in git). Each page was
taken at 1440 and 390 wide, in dark and light, named `<prefix>-<page>-<width>-<theme>.png`.

| Prefix | PR | Pages |
| --- | --- | --- |
| `A-` | #30 | Activity, attention, data quality, Home, Performance, Portfolio, proposal, Recommendations, Research, symbol |
| `B-` | #31 | Every page showing a symbol, including the LSE, US and unknown symbol pages, and the demo-data versions |
| `C-` | #32 (open) | Performance, Portfolio, proposal, Research, and the AAPL, IMI and MELI symbol pages |
| `D-` | #33 | Research: flat, filtered, and grouped by country |
| `E-` | #34 | The first heatmap, day and week |
| `F-` | #35 | Home and Portfolio |
| `G-` | #36 | Home and Portfolio with a fresh rate |
| `Gnorate-` | #36 | Home and Portfolio without a rate, the "can't be measured" case |
| `H-` | #37 | The redesigned heatmap, day and week, plus `hover-1440` in both themes |

## Local dashboard

Running from main `aeb2d4d` at **http://127.0.0.1:9099**. It is read-only, with no token,
so nothing can be approved.

The database is a scratch copy of the real UK and US data: run #2, 100 UK and 166 US
shares, from the **stub analyst** (not real AI output). It has a snapshot holding AZN,
HSBA and AAPL.US, with a GBPUSD rate so that the converted case shows. Your own databases
were not touched.

## Reminders

- The live site still runs `eab84d0`. Deploying main is a separate step; say when you
  want it.
- Re-enrol the authenticator on the server
  (`sudo python -m finaethrex.api.enrol --user admin --env-file /etc/finaethrex/env`),
  because the earlier key was pasted into chat.
- Still waiting on you: the PR 4 design (screening per market), and the broker module
  design (Trading 212 practice account first), if you want it.
