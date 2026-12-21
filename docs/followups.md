# Follow-ups

Review findings recorded instead of fixed on the branch where they were found. One line
each, with where it came from.

## High priority

Rated important by review, but outside the lines of the final fix round and outside the
guarded areas (approve, reject, manual exit, login and sessions, the risk gate, sizing,
paper/live mode), so they did not block the merge. Fix these before other follow-ups.

- [ ] **For the owner, found 18 Dec 2026 in the £10,000 trial: a price bar imported the next morning can still be provisional, and a later correction rewrites a fill already reported.** On 16 Dec at 06:30 the source's New York bars for 15 Dec were not final: 21 of run 5's 25 US candidates have a different 15 Dec close today (up to 0.53%; ABNB 179.2013 then, 180.12 now). Runs 3 and 4 match on every close. The report of 16 Dec said V, ADP and ABNB were stopped out on 15 Dec (a loss of £106.71); the corrected lows are just above all three stops, so the book now sells them at the 16 Dec open (a loss of £125.08). Run 5's gate therefore saw no US holding while three were still held, and passed four US buys; at the fill, the foreign-exposure check cancelled three. Nothing compares the stored gate state with the book worked out again (`trial/book.py`), and a change under the 1% revision check passes in silence. Guarded (the simulator), and how a correction is treated is a trial rule: the owner decides.
- [ ] From review round 4 of PR #97 (T4a, display only): a malformed `proposer_runs.result_json` (not an object, `skipped` not a list, or an item not an object) makes `/trial` return a 500 instead of its alert: `trial/view.py` `_proposals` should check the shapes and raise `ValueError`. The proposer writes these rows itself, so it needs a damaged database.
- [ ] Owner, 13 Dec 2026: **the next trial researches candidates in screener-score order, best first** (not the trial now running: its rules are fixed). Today held reviews come first, then the candidates with the markets interleaved in proportion (`data/packs.py` `analysis_order`, decision 14 of docs/design/screening-per-market.md), so a budget stop does not always fall on the lowest scores: on 13 Dec the cost cap left out ranks 33, 34, 36, 38, 39 and 40 of 40, while 35 and 37 were researched. Keep held reviews first (a missed review could leave a sell unmade). This replaces decision 14's order for that trial: update the design and its tests, and have the run report say that those not researched were the lowest-ranked.
- [ ] Owner, 13 Dec 2026: **the next trial's per-share cost reserve is based on the largest cost seen, plus a margin** (not the trial now running). The cap sets aside the worst case, about $0.75 a share (two calls, each writing all 16,000 tokens), while a share costs about $0.07 on average and $0.121 at most over the four live runs of 5 to 13 Dec (estimates from the recorded tokens), so run 3 stopped at $2.26 of $3.00. Proposal, for the owner to confirm: reserve = 1.5 x the largest share cost recorded in earlier live runs, rounded up to a cent ($0.19 today), and the worst case while there is no history or the model, effort or prices have changed. The $3.00 then becomes the point where no new share starts, not a limit that cannot be passed (at worst about $3.56: $2.81 spent plus one $0.75 share). So it needs a separate hard limit (say $3.60) that every call and retry is still checked against at its worst case, and that the approved-total check and the "over its cap" early-stop rule use. Tests: a share at its worst case never passes the hard limit, and no history means the worst case.
- [ ] Owner, 11 Dec 2026: **fractional shares before any real-money stage on a small account.** At £1,000 every buy that passed (V, ADP, COST, MA) sized to zero whole shares, which closed trial 1. Sizing in fractions is a guarded change (sizing and the risk gate), and needs a broker that supports them.
- [ ] Owner, 11 Dec 2026: **before any broker goes live, the real risk gate must count unfilled orders towards the position-count and foreign-exposure limits.** Today a waiting order takes no slot and adds no exposure, so several filling in one week could take the real book past 10 positions or 30% foreign exposure. The trial's simulator cancels such fills (T3b); the real account has no such check. Guarded change (the risk gate).
- [ ] From review round 3 of PR #84 (measurement only; nothing shows the baseline yet, L5 will): the baseline's revised-price check compares the screener's last close with the last bar now on or before the data date, but not that this is **the same day** the screener saw. The screener does not record its last bar's date (a bar may be up to `max_stale_trading_days` old). A bar backfilled after the run for a day it lacked, within 1% of the old close, passes, and an "avoid" candidate without a proposal twin would be priced from it. Fix: the screener records `raw.last_close_date`, and the baseline refuses a candidate whose last bar on or before the data date has another date. Before L5 shows the baseline.
- [ ] From review round 4 of PR #81 (display only; the server runs without `--crypto`). **Owner, 9 Dec 2026: fix before a second crypto source is ever added.** the local Crypto pages can show a pair as screenable when the analysis gate leaves it out because another licensed source wrote its file. `CryptoSection.load` drops the name `source_marking` returns, and `coin_view` checks only `coin.use`. Keep the name on `CryptoSection`, treat `coin.source != name` as view only in `coin_view` (and so in the Trading page's list), with a page test using a second licensed source.
- [x] Done in the release-folder deploy (`scripts/deploy.py`, docs/deploy-demo.md §3 and §9; code only, the check is over SSH: `systemctl is-active`, `/login` 200, the release's VERSION): From the 8 Dec 2026 deploy: a deploy must never delete the running code before the new code is installed. `docs/deploy-demo.md` step 3 ran `rm -rf /opt/finaethrex/app` first, so a failed install left nothing to run (the site was down about a minute that day). Use release folders (`/opt/finaethrex/releases/<sha>`), install there, check it, switch a symlink, restart, check `/healthz`, and keep the previous release for a one-command rollback.
- If database steps are added back to the deploy tool (the owner cut them from PR #62; data is replaced by hand, docs/deploy-demo.md §4), three findings from the last review of #62 must be handled first: (1) the undo of a database swap could pair a database with another file's -wal (a set-aside file moved back beside a -wal/-shm left at the live name), which SQLite would apply to the wrong file; (2) recovery renamed database files even when `systemctl stop` had failed, so files were moved under a running service; (3) a backup's -wal that is a symlink was followed when copying it in, so a link could pull in another file as the -wal.
- News history deeper than the latest 10 headlines: the free source gives only each company's 10 latest headlines, so on 8 Dec 2026 five large US companies (AAPL, LLY, JNJ, COST, PANW) had no news on or before the run date (7 Dec) and got no analysis. Keep news across imports or use the paid provider's history.
- From the last review of PR #42: Portfolio's "loss at the stops" adds up the snapshot's positions but divides by the equity measured from the live account. Take both from the same state (`api/pages.py`).
- From the last review of PR #42: in the snapshot fallback, `snapshot_state` treats the snapshot's cash and equity as the limits' base currency, ignoring `snapshot.currency`. Refuse to measure (and say why) when they differ (`api/holdings.py`).
- From the review of PR #43: when the Largest position meter leaves holdings out (no fresh rate), its bar and over-limit flag count only the valued ones, so it can look green while an unvalued holding is far over the limit; only a muted note says otherwise. Mark the figure as partial at a glance (a warning badge or "valued holdings only" in the meter head) (`api/workspace.py` `meters`).
- One helper for the latest verdict: ProposalView.latest and the four risk_verdicts[-1] reads in decisions.py should all go through queries.latest_verdict, as its own small PR with a test that the approve path follows the shared rule.
- PR #17 review (pre-existing, also on main): an answer with a number like `1E+99999999999999999999` makes `json.loads(parse_float=Decimal)` raise `decimal.InvalidOperation`, which `answer_faults` does not catch, so one answer ends the whole analyst run (`analyst/schema.py:162`). Catch it and return an unparseable fault.
- PR #17 review (pre-existing, also on main): an answer of deeply nested brackets makes `json.loads` raise `RecursionError`, which nothing catches, so one answer ends the whole analyst run (`analyst/schema.py:152`). Catch it and return an unparseable fault.
- PR #16: the quality report's repair count is blunt: yfinance marks every bar before a dividend it corrects, so a real price repair is hidden among rebuilt dividend adjustments (`data/importer/yahoo.py`, `data/quality.py`). Count price repairs and dividend repairs separately, or compute the dividend-adjusted series ourselves from traded prices and dividends so repair is only needed for prices. One history request per symbol is kept on purpose: a second one raises the chance of throttling, and a throttled symbol is skipped.
- A genuine one-day move over the limit excludes a symbol for the whole lookback. Add a reviewed-moves list in config (symbol, date, note) that the guard accepts, so a verified real move doesn't keep a company out for two years. (Found on the first US import, 2026-12-07: MRNA.US, +177% on 2026-08-19.)
- From the review of PR #56: a held position with no bars in the year before its market's date still fails the whole run, from its review pack (`data/packs.py` `build_subjects`). Catch DataError around the review pack, skip that review with `on_skip`, and record a holding issue.
- From the review of PR #56: the dropped-candidate path catches only DataError, but `_scores` can raise TypeError or ValueError on malformed stored components, so one bad candidate could still fail the run (`data/packs.py`). Make `_scores` raise DataError, or catch those too.
- Owner, 8 Dec 2026 (for the broker work, design PR #39 §7.5): an exit whose order the broker reports as lost, or that has had no broker event for longer than a configured time (`exit_silence_limit_seconds`, required, no default), must stop counting as "on its way" (`_ON_ITS_WAY` in `api/queries.py`, from PR #60), so the manual-exit form shows again under Action needed with the reason. The broker PR that adds order events must include a test for both cases.
- From the last review of PR #63 (outcome ledger design; fix in the design and in L3 before the baseline comparison is shown): the baseline's revised-price check compares only closes, so a bar backfilled after the run that becomes the new last bar before the data date passes the 1% check and is used to price an avoid or disagreed candidate, data the run never saw. Record or derive the screener's last-bar date and treat a different last-bar date as a revision too; test with a backfilled bar.
- From the last review of PR #65 (crypto pages): nothing enforces "local dashboard only". `--crypto` is accepted together with `--public-url`, `--read-only` or a non-loopback `--host`, so adding the flag to the server's start command would show Coinbase data publicly, which the terms forbid without written consent. Make `build()` refuse `crypto` with `public_url` (and with `read_only` or a non-loopback host), with a test.

## Other follow-ups

- [ ] Nit, from Trial 2 (PR #98): `trial status` on a closed trial prints its budget line against the current trial's config ("paid runs 1 of 3 approved; spent 2.241232 of 9.758768 USD" for the £1,000 trial). Display only, since nothing runs on a closed trial: print the closed trial's own spend without the current approval.
Rated below important. One line each.

- Sign-in world markets strip: London and New York show OPEN until the normal close on early-close days (Christmas Eve, the day after Thanksgiving, etc.): the holiday lists hold full-day closures only. Add early closes (date, closing time) to the calendar config and use them in the strip.
- PR #13: the proposer sizes against `store.latest_snapshot()` (latest by time), not the snapshot its own run just wrote (`pipeline/weekly.py`, proposer step); they differ if a later snapshot exists.
- PR #13: the proposer skips entries when cash < 0 or equity <= 0, but not when start-of-day equity <= 0, which the gate blocks (`proposer/proposer.py`); those entries show as blocked instead of skipped with a reason.
- PR #13: the proposal card's "Equity used for risk" note shows the latest verdict's equity beside the run snapshot's stale list (`api/queries.py` `_stale_in_run`); after a re-check against a newer snapshot they disagree. It also leaves out foreign-currency holdings.
- PR #13: the `run_weekly` docstring lists only PipelineRefused and StepFailed; it can also raise FailureNotRecorded and StoreError (`pipeline/weekly.py`).
- PR #13: `config/screener.toml` lists only 25 and 26 Dec for 2024, so the calendar counts 2024 as covered and the proposer's year check passes for 2024 dates whose other closures (1 Jan, 29 Mar, 1 Apr, 6 May, 27 May, 26 Aug) are missing; list them all or start the list in 2025.
- PR #13: `FailureNotRecorded` always says "the run is still open: abandon it", but recording the failure also fails when the run was already abandoned (`pipeline/weekly.py` execute); re-read the run's status before advising.
- PR #13: `abandon` crashes with a traceback (exit 1) on a database error in `migrate` or Store setup instead of "refused" with exit 2 (`pipeline/__main__.py` abandon_command).
- PR #13: the card's stale value adds stale holdings of different currencies into one figure in the order's currency (`api/queries.py` `stale_value`, `_card.html`).
- PR #13: `PipelineAccount.describe()` prints "starting cash None" when there is no snapshot and no starting cash (`pipeline/account.py`).
- [x] Done in the dashboard redesign: Home's "waiting for your decision" leaves expired proposals out and counts them apart. PR #14: Overview's "Undecided … waiting for you" tile and the History page count expired proposals as undecided (`api/queries.py` `run_summary`); count them apart.
- [x] Done in the dashboard redesign: `latest_run` is the highest run that succeeded (else the highest), `all_runs` is ordered by id. PR #14: `latest_run` and `all_runs` order runs by `started_at`, while expiry takes the most recent successful run by id (`api/queries.py`); with a clock that steps back, the default run shown can be an expired one. Order both by id.
- PR #14: `proposal_view` queries the latest successful run id once per card (`api/queries.py`); fetch it once per page in `run_proposals` and `exits_outside_runs`.
- Dashboard redesign: the proposer's `no_slots` skip detail names the binding limit as counted before the run (e.g. "0 of 5 entries placed this week") even when the run's own entries filled it (`proposer/proposer.py` `capacity`); say how many this run already proposed.
- PR #15: the data source's cut cache evicts first-in-first-out, not least-recently-used, so Performance and Recommendations rebuild whole-universe cuts on every load once there are more than 4 run dates (`data/files.py:323`).
- PR #15: a broken or missing data directory is re-read once per lookup and every chart says the symbol "is not listed"; cache the load failure until the files change and report it as a directory failure (`data/files.py:312`, `api/pages.py:37`).
- PR #15: templates still use the old `money`/`pct` filters (hyphen for negatives) beside `fmt.money`/`signed_money` (U+2212), so one page can show both (`api/app.py:64`).
- PR #15: Performance counts break-even trades as losses (`pnl <= 0`), and the card is titled "Equity against the benchmark" though no benchmark is drawn (`api/pages.py:678`, `performance.html:8`).
- PR #15: closed trades are counted per sell fill, not per trade: a 60 + 40 partial exit counts as two trades (`api/workspace.py:129`).
- PR #15: a sell is matched to bought lots before shares from a starting holding, not first-in-first-out (`api/workspace.py:114`).
- PR #15: Recommendations with `?run=N` leaves out manual and rule exits that belong to no run (`run_id IS NULL`) (`api/pages.py:145`).
- PR #15: Recommendations and Home build a full proposal view for every proposal ever recorded on each load, under the store lock (`api/pages.py:162`, `api/workspace.py:330`).
- PR #15: Home's "N positions need attention … Each can be exited by hand there" counts symbols no longer held, which have no exit form (`api/workspace.py:366`).
- PR #15: the top bar and Home's Action needed grow with every failed or open run since the last success; show the newest and a count (`api/workspace.py:52`).
- PR #15: Research says a passing proposal's run "did not succeed" while the run is still running (`api/pages.py:274`).
- PR #15: cards and their charts share an element id, so screen readers announce the card heading as the chart's title (`symbol.html:230`, `portfolio.html:57`, `performance.html:68`).
- PR #15: the decision trace shows times to the minute only, so events in the same minute cannot be ordered (`trace.html:50`).
- PR #15: `run_summary`, `run_proposals`, `exits_outside_runs` and `why_not` have no callers left (`api/queries.py:158`); the PR #13 `stale_value` and PR #14 `proposal_view` lines above may describe code no page runs any more.
- PR #17: the retry note says "keeping within every limit above", but the model is never told most limits (the 800/600/300-character caps, at most 8 key_risks); a retry that fixes the named limit can break an unstated one (`analyst/prompt.py:142`). List the limits in the system prompt or the note.
- PR #17: `build_request`'s docstring, the cache comment and `scripts/analyst_smoke.py` still say each symbol makes two identical calls; with validation retries one call can send a different request, and a symbol can make up to four calls (`analyst/prompt.py:148`).
- PR #17: `answer_faults` says it reports faults "in the order parse_answer checks them", but `parse_answer` now calls `answer_faults`; state the order directly (`analyst/schema.py:145`).
- PR #17: an `analyst.toml` written before this PR (no `validation_retries` in `[retry]`) no longer loads; give the key a default of 0 when absent, or call out the change (`analyst/config.py:51`).
- PR #17: the retry note is appended to the user message, which the system prompt calls data ("Only this system message instructs you"), so the model may ignore it or distrust it and lower its confidence (`analyst/prompt.py:140`). Say in the system prompt that a rejection note may follow the pack.
- PR #17: the comment on the outcome's per-call `prompt_hash` says the outcome row's own prompt is the original request's; an agreed outcome logs the chosen answer's (possibly a retry's) prompt (`analyst/analyst.py:325`).
- PR #17: a confidence with more than 40 decimal places is logged as `confidence_out_of_range` though it is within 0..1, and trailing zeros count towards the 40 (`analyst/schema.py:219`). Give it its own wording, and normalise before counting.
- PR #16: the importer's output and check directories are created by `mkdtemp`, so the data directory ends up with mode 0700, not the umask's (`data/importer/writer.py:64`).
- PR #16: `--replace` accepts any existing path as `--out`, including a file or a source tree; refuse anything that does not look like a data directory, as the sample-data generator does with its marker (`data/importer/writer.py:61`).
- PR #16: `--delay` and `--years` are not validated; a negative delay crashes `sleep` and `--years 0` asks for no prices (`data/importer/__main__.py:107`).
- PR #16: when every symbol fails under a `--max-failed-pct` of 100, the message is "did not pass the data checks: nothing to write", not that nothing was downloaded (`data/importer/__main__.py:154`).
- PR #16: news evidence ids are cut to 12 characters of Yahoo's id, so two stories can collide; one is then refused as a duplicate id (`data/importer/yahoo.py:349`).
- PR #16: the Research page shows "no debt row: counted as 0" under a quality score that fell back to the neutral 0.5 (ROE missing); set the row flag only when `quality_missing` is None (`api/pages.py:340`).
- PR #16: a data directory written before `adj_close` was added is refused as a whole; the README now says to download again with `--replace`, but the error itself does not say so (`data/files.py:180`).
- PR #16: a failed rename during the swap (permission denied, full disk) is reported as "the download did not pass the data checks"; word an OSError as a filesystem failure (`data/importer/__main__.py:153`).
- PR #16: a symlinked `--out` has the link itself swapped, not its target, and the cleanup warning names the link as a leftover copy; and an interrupt between `mkdtemp` and `rmdir` leaves an empty `.out.old-*` behind (`data/importer/writer.py:74`).
- PR #16: `RawValues.momentum_return`'s comment still says `close[...]`; momentum now uses `adj_close` (`screener/models.py:140`).
- PR #16: `check_pack` accepts `debt_assumed_zero` with a non-zero debt-to-equity, though the loader and the screener refuse it (`analyst/validate.py:119`).
- PR #16: the move check compares bars that are next to each other in the list, so a split dated on a bar `convert` dropped is named as "no split that day"; treat a split anywhere in `prev.date < split <= bar.date` as on that step (`data/importer/checks.py`).
- PR #16: one bar with an absurd price (a high of 1e30) raises `InvalidOperation` in `_plain`'s quantize and skips the whole symbol instead of dropping the bar; the ROE and debt-to-equity quantizes do the same with tiny equity (`data/importer/yahoo.py:263`, `:319-327`).
- PR #16: `/data-quality` lists nearly every symbol under "something to note", because `problems()` counts `bars_repaired`, mostly routine rebuilt dividend adjustments; leave it out until price and dividend repairs are split (`data/quality.py:62`).
- PR #16: `bars_repaired` counts raw rows marked repaired that were then dropped or deduplicated, so it double-counts with `bars_dropped`; count only written bars (`data/importer/yahoo.py:225`).
- PR #16: a universe CSV saved from Excel with a UTF-8 BOM is refused ("first columns must be symbol,name"), and the file is read in the locale's encoding; open it with `encoding="utf-8-sig"` (`data/importer/__main__.py:46`).
- PR #16: `--universe ftse100` is read as a path when a file or folder named `ftse100` exists in the current directory; treat the value as a path only with a `.csv` suffix or a separator (`data/importer/__main__.py:69`).
- PR #18: the exchange rates a run marks (and whether each is stale or missing) are only printed, not stored with the run; PR 2 binds the rate to each verdict, but the run itself should record the rates it marked (`pipeline/weekly.py`, packs step).
- PR #18: `data/fx.py`, `weekly.py` and the README say a stale or missing rate leaves a holding uncounted, but nothing reads `FxRate.stale` yet; true in effect only because every foreign holding is left out of equity until PR 2 wires it in.
- PR #18: `convert_rates` counts the fetch day's unfinished rate as dropped, so a clean download reports 1 dropped; skip rows on or after the fetch day without counting them (`data/importer/yahoo.py` `convert_rates`).

## From the review of PR #23 (Tradaethrex name, login page)

- Authenticator entries made before the rename keep the name "Finaethrex", while the login hint says "Tradaethrex". No account had been set up when it merged; if one is, word the hint for both names or note it in the deploy guide.
- `login.html` no longer extends `base.html`: it lacks the skip link and `tabindex="-1"` on `<main>`, and it copies the head, live bar and mode banner by hand. Add the skip link, or extend the base and override its blocks.

## From the review of PR #24 (US market data)

- `DashboardDataSource.universe` (`api/data_source.py`) doesn't take the `market_dates` keyword that the `DataProvider` contract now has. Nothing calls it that way yet; add it, passing it through to `self.current.universe`, before anything does.
- `load_universe` numbers its errors from the file's lines, but the CSV reader skips blank lines (and joins quoted multi-line fields), so after a blank line the line numbers in error messages are off. Number from `reader.line_num`, or drop blank lines from the count too.

## From the review of PR #26 (mixed-currency display)

- A proposal whose run has a proposer record but no saved snapshot now shows its loss at the stop with no "% of equity" and no reason: `equity_currency` comes from the snapshot only (`api/queries.py:291`). Take the currency from the proposer record too, or say why the share is missing.
- The largest-position meter leaves out holdings counted at an exchange rate, so it can understate the largest position; and `api/demo.py:244` adds the demo holdings whatever their currency (all pounds today). Both wait for the conversion PR.

## From the review of PR #28 (stops and closed books)

- "If every stop were hit" disappears for the whole account when one symbol's recorded lots are all sold while shares of it are still held (e.g. a starting holding): its stop is cleared, and `portfolio()` withholds the total if any counted row has no stop (`api/pages.py:615`). Count such a holding as unknown in the reason and keep the others' figure.
- "Every recorded trade in X is closed" also shows when the platform only ever sold X (a starting holding, no recorded buy): `cost_basis` makes a book for any sell. Use the "closed" wording only when a buy was matched (`api/workspace.py:255`).
- `PositionRow.through_stop` is true for stale and foreign rows, but `loss_if_stopped` covers counted rows only; the template filters, but give both the same condition (`api/workspace.py:176`).
- Pre-existing: `to_stop_pct` and `to_target_pct` divide by `last_price` with no zero guard, so a priced holding at 0 with a stop returns a 500 on Home and Portfolio (`api/workspace.py:171`).

## From the review of the rich sign-in page

- The chart SVG uses `preserveAspectRatio="none"`, so at window heights other than about 900 the last-close dot is drawn slightly oval and the crisp pixel snapping is lost (on phones too). Draw the dot outside the stretched SVG, or keep the aspect ratio and size the box to it.
- The area fill under the average line ends in a hard vertical edge at the last bar; fade it out horizontally.
- In LIVE mode the live bar adds about 57px, so at 1440×900 the feature row scrolls slightly.
- The 2024 London holiday list holds only 25 and 26 December, yet counts as covering 2024; it matters only for past dates.

## From the review of PR #30 (dashboard palette)

- The tile sparkline's note "Line: the last N snapshots" can hide a gap: `home_tiles_history` takes the newest 30 snapshots, then keeps only those in the latest currency, so points weeks apart can be joined as one line (`home_tiles_history` in `api/workspace.py`). Name the currency in the note, or stop at the first snapshot in another currency.
- Snapshots that all share one `taken_at` draw the sparkline as a vertical stroke at the left edge: `(t1 - t0) or 1` puts every x at 0 (`sparkline` in `api/charts.py`). Return None, or space the points by index.
- The sparkline's viewBox is hard-coded as `0 0 100 28` in the `sparkline` macro in `_charts.html`, apart from `SPARK_W`/`SPARK_H` in charts.py; pass the size on `Spark`.
- The motion guards in `tests/api/test_contrast.py` (`rules()`) cut the stylesheet at the reduced-motion block, so any rule placed after it goes unchecked. Remove only the block itself.
- Pre-existing: Portfolio's "If every stop were hit" shows "+£0.00" when nothing is held; the symbol page's 50-day and 200-day line-end labels overlap.
- Gradients and glows are no longer limited by a guard: a test could assert they appear only on the named selectors (cards, tiles, top bar, sidebar, card headers).
- The tile stamps ("as of", "Line: the last N snapshots") sit in a `<div>` inside the `<dl class="tiles">`, outside its `dt`/`dd`: invalid, and a screen reader may not tie them to the tile. Move them into the `dd` (`_ui.html`, `stat_tile`).
- Performance tiles pick their icon by display label, falling back silently to "overview"; key them by a stable id, or test that every label has its own icon (`_icons.html`, `TILE_ICONS`).

## From the review of PR #31 (Listed in)

- `Listings.markets()` calls `source.universe(today)` just to read each instrument's market: that builds a whole `today` cut, which pushes a run date's cut out of the data source's four-cut cache and copies every symbol's bars (`api/listing.py`). Read the markets from the loaded manifest instead.
- `/activity`, `/attention` and `/proposals/{pid}/trace` don't refresh the data source before drawing listings, so a newly imported symbol can show "unknown" there until another page refreshes it; the comment in `api/app.py` saying every page refreshes is wrong.
- Screen readers read the hidden "Listed in …" text as part of headings (attention) and table row headers; keep it out of `h2`/`th` or use `aria-describedby` (`_ui.html`, `symbol`).
- On Activity fill entries the flag follows the price ("… at $12.30 [flag] US") and reads as a price marker; put it beside the symbol (`activity.html`).

## From the review of PR #33 (Research filters and price lines)

- One failed data-source call on the Research page makes `_Guarded` stop asking for the rest of the page, so one bad symbol's `currency()` leaves every later row "Unknown" and drops every price line (`api/pages.py`). Stop only on errors that mean the directory is unreadable, or guard currency and bars separately.
- The company name is still looked up once per row through `workspace.symbol_name`, so an unreadable data directory is re-read once per row on Research; the same guard could cover it.
- `Trend.text` always says "3 months (63 trading days)" whatever `window` `close_trend` was called with (`api/charts.py`). Store the window on `Trend`, or drop the parameter.
- On phones the Status header (the only Status sort link) and the Rank header are hidden, so the table can't be sorted by status there (`app.css`, `table.research`).
- The empty-state hint says "Try another search or status"; mention country and currency too (`research.html`).

## From the review of PR #34 (Research heatmap)

- Tiles are sized by each company's latest published market value with no age limit; in the real data these run from Dec 2024 to Nov 2026, so an old figure can make a tile far too big or small beside current ones (`latest_cap` in `api/heatmap.py`). Leave out, or mark, caps older than a limit (e.g. 400 days).
- One failed fundamentals read for a single symbol blanks every map ("The data source could not be read for the heatmap.") because `_Guarded` stops after the first error (`_heatmap` in `api/pages.py`). Leave that symbol out with a reason instead.
- Tile links use the raw symbol in the URL; use `| urlencode` as `_ui.html` does (`_charts.html`, heatmap macro).
- `compact_money` picks precision and unit before rounding: £9.996bn prints "£10.00bn", £999.7m prints "£1,000m".
- `_fit` drops one tiny tile per pass and re-lays everything, under the app's request lock; drop every tile below the minimum share in one pass first.
- Without holiday lists loaded, every company leaves the map the day after a holiday (and for a week in Week view), each named "a close is missing in the period". Say on the page that holidays are unknown instead.
- BRK.B.US is "Too small to draw": its market value in the data looks wrong; check the importer's figure for it.

## From the review of PR #35 (Home: top movers, world markets, position lines)

- Home now does the movers' work on every request: a name, a currency and the bars for each of the ~270 symbols in the run's universe, under the app's request lock (`home_movers` in `api/pages.py`). Cache the result per data-directory change and day, or read names and currencies from the loaded manifest in one pass.
- The positions' price lines ask the data source for bars once per holding (`workspace.with_trends`); ask once for every listed holding.
- One symbol whose name, currency or bars read fails blanks the whole movers panel ("could not be read for the movers"), because `_Guarded` stops after the first error. Leave that symbol out instead, and count it as not measured.
- `Listings.failed` isn't cleared when a later read in the same request succeeds (only `retry()` clears it), so after a data-source refresh mid-request the movers can still say "could not be read". Set `_failed = False` on a successful read (`api/listing.py`, `markets`).
- `Listings.retry()` runs in its own middleware outside the app lock, so overlapping requests can clear each other's cache mid-page; keep the failure per request instead.

## From the review of PR #36 (holdings by country and currency)

- The Portfolio Allocation card and the "Largest position" meter still leave dollar holdings out ("not added to pounds without an exchange rate"), while the new holdings card converts them at the risk gate's rate; make them agree.
- The breakdown says "as the risk gate would measure an order now" but skips the gate's account checks (e.g. the same symbol held twice makes the gate block orders while the card shows "within the limit"). Run the gate's account parsing and show its problem, or soften the wording (`api/holdings.py`).
- The new `.stack` CSS class collides with the existing `.stack` utility later in app.css, which wins (`display: grid`); rename it (e.g. `.holdings-stack`).
- The rates note lists every fresh rate in the snapshot, even for currencies not held; build it from the counted lines only.
- With negative cash the stacked bars run past 100% and are cut off; scale to the positive shares or note it.
- A stale holding with no price date is shown as "unknown … no price" though its last price is known; show the value and say "stale price (date unknown)".

## From the review of PR #37 (heatmap redesign)

- The hover card hides on scroll and doesn't come back until the pointer leaves the tile; for a keyboard-focused tile it stays fixed on screen while the tile scrolls away. Re-place it on scroll instead (`static/app.js`).
- The legend sentence screen readers hear says "at each figure printed under the scale", but the figures are aria-hidden; put the edges in the sentence as text.
- The focus and hover rings are partly covered by later tiles on the right and bottom; inset the ring or paint the focused tile last.
- The detail card's period wording ("the last 5 trading days") is typed in `_layout` instead of coming from `BARS_BACK`.

## From the last review of PR #32 (charts)

- With exactly 50 or 200 daily prices the matching average isn't drawn (one point in the window) and no note says why; base the note on the same "2 or more points" test the drawing uses (`api/charts.py`).
- A benchmark with fewer than 2 points inside the equity period isn't drawn, yet still stretches the y-axis, with no note; only include it in the scale when drawn, and say why it's missing.
- The moving averages use Catmull-Rom curves, which can bulge past the real values (even into the volume band) on a sharp turn; use a monotone cubic or straight segments.
- The level labels' right margin is measured as monospace, but they're drawn in the sans font, so a wide "Target US$…" label can be clipped at 390; draw them in mono or measure for sans.
- With more than 5 holdings the donut slice colours repeat; add colours or fold the smallest into "Other".

## From the last review of PR #42 (allocation agrees)

- A Home tile's line joins stored snapshot equities, each measured at its own time's rates, to a point measured now; an expired rate makes it look like a fall nobody traded. Mark the last point as a different measure, or leave it off when the measure or currency differs.
- The open-positions meter counts lots, but the gate counts distinct symbols (`run.slots`); count `len({p.symbol for p in state.positions})`. (Pre-existing.)
- `equity_note` marks every lot of a symbol as not counted when only one lot is; decide per position.


## From the review of PR #43 (largest position meter)

- A symbol held in lots of two currencies, one without a rate, is both sized (from its valued lots only) and named as "not sized"; treat it as not sized if any lot lacks a rate.
- A symbol with unvalued lots in two currencies names only the last lot's missing rate; collect every reason.

## From the review of PR #46 (repo hygiene guard)

- The guard doesn't flag `secrets.*`/`credentials.*` names (only ignored), nor id_dsa, .jks, .der, .netrc, .kdbx; add them with an allow-list for real source files.
- Compressed or renamed database copies (`.db.gz`, `.db.old`, `.sqlite.bak`, `.db~`) pass the name rule and the header sniff; widen the pattern and mirror it in `.gitignore`.
- The test skips silently when `git rev-parse` fails (e.g. "dubious ownership" in a container); fail instead when a `.git` entry exists.
- A tracked path that isn't valid UTF-8 crashes the test; decode with `os.fsdecode`.
- The header sniff reads the working tree, not the committed blob; read from the index.
- The `.env.example` check rejects harmless forms (`X=""`, inline comments); strip them first or document bare empty values.

## From the review of PR #47 (Research blank scroll)

- `test_screen_reader_text_takes_no_room` crashes with AttributeError if the `.sr-only` rule is renamed or combined; assert the match first.
- The scroll-box guard only reads overflow auto/scroll in app.css; inline styles, login.css and `max-height` with `overflow: hidden/clip` aren't checked.
- `.sr-only` still hides with the deprecated `clip` alone; add `clip-path: inset(50%)`. (Pre-existing.)

## From the review of PR #48 (database backups)

- One broken foreign key in the live database makes every backup fail from then on (a faithful copy has the same violation); fail only on violations the source doesn't have, or say plainly the source is the problem.
- A second run deletes a running backup's temp file; take a lock (`flock`) or only delete temp files older than a set age.
- After the database moves, its old copies (old path hash) are never pruned; document it and write the resolved path into the sidecar.
- A `--dest` written with `..` through the repo folder is refused though it resolves outside; test only the resolved path.
- Two runs in the same UTC second: the second fails; add a counter or treat it as success.
- A leftover sidecar without its copy is overwritten silently; check it too.

## From the review of PR #50 (deploy doc)

- `set -e` in section 3 doesn't stop on a failure on the left of `&&` (`rm -rf`, `chown`); put each command on its own line.
- backup-and-restore.md's restore steps are for a laptop; add the server restore (`/opt/finaethrex/backups`, `/opt/finaethrex/data/finaethrex.db`, the `finaethrex` user, `systemctl stop finaethrex`, `chown`).

## From the review of PR #51 (market columns)

- `DashboardDataSource.universe` drops the protocol's `market_dates` keyword (pre-existing); pass it through and make the conformance test compare signatures.

## From the review of PR #57 (proposal card pounds lines, funnel per market)

- Funnel "Analysed" counts `invalid_pack` (and `failed`/`disagreed`) outcomes; skip `invalid_pack`, decide on the others.
- The plain pounds line says "At the run's rate" but uses the latest verdict's rate (a re-check's); relabel "At the verdict's rate" and take the percentage from the same verdict.
- Pounds figures are labelled with the snapshot's currency, not `f.pair[:3]`; "No figure in pounds" is hard-coded.
- A GBX entry shows "no usable GBPGBX rate"; return no pounds figure for pence.
- Screen summary can print "None" for a per-market figure; keep ints only (`funnel._int`).
- Funnel rows missing from the screen figures all get the "written before markets" reason; only true for `unknown`.
- The Analyst step's "N analysed" and the funnel's Analysed column count differently; align or label.
- Any limits change hides the gate's pounds figure (hash of all limits) and still shows the check icon; compare only the FX limits, drop the icon when withheld.

## From the review of PR #58 (Research and Home per market)

- "At least k from each market" reads wrong when a market is thin or has fewer than k eligible; word it from the stored per-market counts.
- `rank_note` and the displaced branch print "minimum of None" when `min_per_market` is missing from the result; leave the figure out instead.
- The thin-market texts print "only None shares were eligible" when `eligible` is missing; leave the count out instead.
- `rec_card` reads the screen run twice (`_screen_entry` and `_min_per_market`); read it once.
- Two tests check the implementation, not the behaviour: `inspect.getsource` for DISTINCT in `budget_skips`, and a manual patch of `queries.budget_skips` instead of `monkeypatch`.

## From the round-4 review of PR #54
- Corrections for symbols that are not held could fail the universe step. Round 5 applies only held symbols' own markets to the universe, and a market that does not fit is a note, not a failure; check it stays so.
- `old_market` in a new correction should come from the last correction entered (by id) for the symbol, not only from one entered since the latest snapshot.
- `_bought_since` (the correction tool's "held in the account" check) counts fills through proposals only, so it accepts a share sold outside the proposal flow.
- Home's no-market item should say the holding "is not reviewed", and its link goes to /attention, which does not list it; link somewhere that does.
- 0012 was edited in place across review rounds. No real database has run it (the real DB is at migration 8, the server at 10), but check that before release, and do not edit a migration in place once it has run anywhere.
- The "screened in" notes were written for every corrected symbol; round 5 writes them only for held symbols moved to their own market. Consider whether a note per run per moved holding is wanted at all.

## From the review of PR #55 (proposer per market)

- Proposer warnings reach the CLI notes and `proposer_runs.result["warnings"]` (Home reads it) but not the stored pipeline run (`add_pipeline_run` is written at start); persist them with the run or reword the comment.
- `price_entry`'s `market` defaults to London: make it keyword-only with no default, so a US calendar passed without `market="US"` cannot mislabel the warning.
- "Already proposed today" uses London's day for US entries; key it on each market's date if wanted.
- `tests/proposer/test_markets.py` uses `pytest.raises(Exception, ...)` for London's calendar on US bars; catch the specific bad-bars skip.

## From the last review of PR #56
- `market_day` falls back to London's date without a word when a non-London market has no date. When the run recorded market dates, raise or add a note instead.
- A held position that is not stale but has no bars in the last year still fails the run. This was already so before #56; skip it with a note instead.
- `check_pack` runs `check_listing` before the GBX check, so a GBX pack gets the listing error rather than the clearer GBX one.
- An unpriced holding whose market has no calendar gets two notes (the no-calendar note and the stale/no-price listing); keep one.
- A London holding with no market is priced at the earlier US date: dating at the run's earliest market date avoids look-ahead, but gives a London share a day-old price.
- A review whose market rank or eligible count is unknown loses its rank text without any note; add one.
- A dropped candidate gets only a run note and no outcome row. CLAUDE.md says every decision is logged with its inputs, reasoning and outcome; record an outcome for it.
- `eligible_by_market` accepts 0 or a negative count; require a positive one.
- Dropped candidates give one note each; give one note per market instead, plus an Action needed item when a whole market is dropped.
- Skipped or blocked AI sells (PR #60) are listed only for holdings in the latest snapshot, the account of record. The reviewer noted that a newer snapshot that wrongly lacks a holding would drop its item. Consider a check that compares the snapshot with the broker before an item is dropped.

## From the review of PR #61 (currency mismatch)
- Home's generic needs-attention item leaves out every item for a symbol with a currency issue, which can hide a proposer reason from another run. Filter by outcome ("currency mismatch") instead (`actions` in `api/workspace.py`).
- `holding_markets`' docstring says a mismatched holding gets no market note, but the note for a `provider.market` DataError is still added (`data/packs.py`).
- `on_unfit` always blames the held currency. Pass the MarketError text and keep the correction hint for an unfit market that is not about currency (`holding_markets`, `pipeline/weekly.py`).
- `build_subjects(unreviewed=...)` covers every stale holding, and its drop note says "see its note" even when the holding has no note of its own.
- `mark_to_market` indexes `currencies[p.symbol]` with no default, so a `currencies` mapping that is missing a holding raises KeyError. Treat a missing entry as unknown (unpriced).

## From the last review of PR #63 (outcome ledger design)

- A candidate row with no `scores_json.raw.last_close` needs its own reason, "not simulated: the screener's last close is not recorded", with a test (L3).
- Decision K's row in section 11 still states the narrower twin rule; reword it to match section 1 (pairs dropped for any reason, either direction; every revised-price candidate dropped).
- When the reference dates match, drop or flag a pair whose recomputed limit, stop or target differs from the stored terms beyond the price precision, with a test (L3).
- The status line says "after two review rounds" while listing three rounds, numbered 1, 2 and 4: fix both the count and the numbering; and two edited lines (section 2 Start, section 5) are not re-wrapped.

## From the last review of PR #66 (ledger engine, L1)

- `simulate` says it never raises on bad input, but a calendar without `is_trading_day`, or a bars iterable that raises partway, still raises: check the calendar and catch errors while reading bars, or narrow the docstring.
- `benchmark_window` raises on a series that is not iterable or a result that is not a TradeResult; return `Unavailable` instead.
- Bars must be in date order: an out-of-order but valid row the outcome never needed still gives NOT_SIMULATED. Sort the known bars (duplicates still caught) or document the requirement.
- `_significant_digits` is quadratic in trailing zeros (copies the digits tuple per zero); count them once.
- `BenchmarkWindow` accepts a `change` that does not match its levels when built directly; compute it in `__post_init__` or mark the constructor internal; annotate `between()`.
- A fill on `date.max` with `evaluate_to = date.max` is NOT_SIMULATED rather than OPEN (only the reason's wording).

## From the last review of PR #64 (crypto price fetcher)

- `trading_disabled` missing from Coinbase's product record is treated as disabled, so a pair could go stale for good; fail only on a definite `True` or a known bad status.
- A good fetch silently replaces an unreadable (perhaps newer-format) coin file; keep a copy such as `<PAIR>.json.unreadable`, or document it.
- The refresh-level test fakes the read failure by patching `read_coin`; also write real corrupt bytes and assert `CoinKeptError` and unchanged bytes.

## From the last review of PR #65 (crypto pages)

- A local clock a few minutes slow marks every coin "in the future" because the exchange's trade time is held to the local clock with 5 minutes' slack; apply the future check to the local fetch time only, or widen the tolerance for trade time.
- Unexpected config-loading errors become a page message with only a WARNING log; log at ERROR, or catch only OSError and ValueError.

## From the last review of PR #62 (deploy tool)

- When the switch back itself fails in `rollback_failed`, the error still says "switched back"; track whether the switch happened and say "the switch back failed; app -> <previous>".
- The "DID NOT COME BACK" message after a failed deploy no longer names the backup path; keep one line naming it (without the restore script), as the test's name promises.
- The switch back trusts `max(version)` in `schema_migrations`; confirm migrations run inside one transaction in `store`, or note the assumption in the docstring.
- `--health-wait` accepts 0, negative or odd values and rounds them silently; refuse values below 2 or document the rounding.

## From the last review of PR #67 (benchmarks, L2)

- If `market_data/benchmarks` is itself a symlink, the two importers lock different files; lock the data directory before resolving `out`, or refuse a symlinked benchmarks directory.
- `Series.notice` holds the raw template with `{publisher}`; keep it private, or expose the notice only through a method that calls `notice_text()`.
- Every cash series now has a Gap on its first rate's date; check the ledger does not count it as missing data.

## From the review of PR #71 (Crypto Trading page)

Display fixes are in a follow-up PR (scheduled-fetch wording, mode-aware safety wording, step-state styles, `allow_options`, units for crypto limits, "are view only"). The crypto routes are registered in read-only mode too; that is covered by the High priority entry from PR #65.

## From the review of PR #72 (Crypto Trading page display fixes)

- In paper mode the safety rule repeats itself ("Paper trading: no real orders can be recorded. Paper only: no real money moves."); add the second sentence only when the flags disagree, or shorten one.
- The Daily prices step's green "Working" badge can suggest an automatic fetch; label it "Files up to date" instead.
- `.pipe-step.is-not-reached .pipe-name` in app.css changes nothing (the parent rule already mutes it); drop it.
- `crypto_allowed_pairs`' "pairs" unit is never shown and an empty list renders blank; show "None".
- The trading-mode test imports `seeded_store` inside the function and wraps its connection in a second Store; move the import up and use a fixture.
- From the review of PR #77 (pre-existing): an error in a benchmark the page does show (SOFR; or the benchmarks folder missing) puts its absolute server path and the import command in the line's reason, which the public demo shows to every visitor. Show a plain reason on the page and log the detail (`ledger/build.py` `benchmark_lines`).
- From the review of PR #77 (owner's decision needed): the ledger card's own entry price, last close and returns, and the share prices elsewhere on the public demo, come from Yahoo through yfinance, whose terms forbid automated collection and redistribution. Hiding the trackers does not cover them; decide whether the demo may show Yahoo-derived share prices until the paid provider is in. Owner, 9 Dec 2026: leave the server's prices as they are (no newer copies), keep the site login-only and unpublicised, footers say the prices are delayed sample data (#79); choose a provider from the shortlist in docs/data-provider-comparison.md.
- [x] Done in PR "ledger settings hold only the publisher": From the reviews of PR #74 (ledger card): `LedgerSetup.environ` holds the whole process environment, API keys included, in a field the dataclass repr prints. Nothing prints it today, but CLAUDE.md forbids keys in logs: store only `FINAETHREX_PUBLISHER`, or mark the field `repr=False` (`ledger/build.py`, `api/main.py`).

## From the reviews of PR #74 (outcome ledger card, L3a)

- A spread whose half plus stamp duty (and conversion) has more than 15 significant digits passes the load check but makes every card of that market say "Not simulated"; check the real per-market sums at load (`ledger/costs.py`).
- Stamp duty is added to every London buy, including ETFs, AIM shares and non-UK companies (often the dollar lines), which HMRC does not charge; limit it, or say in the cost notes that it is assumed on every London buy (`ledger/costs.py`).
- A London line in dollars measures SOFR on the London calendar, so a window edge on a US holiday shows "no level" instead of the cash figure; use the benchmark's own calendar (`ledger/build.py` `benchmark_lines`).
- The symbol page reloads the benchmarks directory and the market's whole universe once per proposal under the dashboard's lock; load them once per request (`ledger/build.py` `symbol_outcomes`).
- [x] Done in PR "ledger card: market at read time": Proposals from before migration 0011 have market None and say "no trading calendar for market None"; treat None as LSE or say they predate market tracking.
- The proposal page calls `data_source()` twice (rec card, then ledger), so the two cards can use different snapshots; call it once and pass it in (`api/app.py`).
- The converted row is always labelled "In pounds" and formatted as GBP, though it uses `limits.base_currency`; pass the base currency to the template.
- `rules_hash` does not cover the `[costs]` table, so results made under different cost settings look alike by hash; hash the costs too before results are stored (`ledger/config.py`).
- The card shows on approved and sent entries too, under a heading that suggests the order was never placed; reword or hide it once an order exists (`templates/proposal.html`).
- `today` is the London date for US proposals too, so a partial US bar written in the London evening could count as a finished session; cut each market at its own last finished session (`api/app.py` `if_placed`).

## From the reviews of PR #77 (benchmarks on the public site)

- A local dashboard without `--private-benchmarks` also says "not shown on the demo"; name the flag in the reason so a local user knows how to see them.
- With the tracker hidden, the card still prints the note that the tracker's figures include reinvested dividends; show it only when the tracker line has a figure (`templates/_ledger.html`).
- With `public_only`, a SOFR manifest entry with a mistyped role or a lower-case currency is skipped silently, so the page says "no USD cash benchmark" instead of naming the bad entry; check those fields first.
- With `public_only`, a stray CSV named after any skipped symbol passes in either folder; skip a file only in its own role's folder.
- Nothing refuses `--private-benchmarks` together with `--read-only` (the demo); refuse or warn on the pair.

## From the reviews of PR #78 (ledger card: market at read time)

- When the market is worked out at read time, the card does not say so; add a note ("market not stored; taken from the owner's correction or the data source's listing").
- Any data source failure reads "the data does not list SYMBOL"; catch `UnknownSymbol` for that wording and show other `DataError`s' own text.
- A correction that does not fit gives no result, where `apply_holding_markets` falls back to the data source's listing; fall back the same way, or say why it differs.
- The skip reason names the symbol twice (`check_listing` is given the symbol as `where`); pass a context word.
- `store.market_corrections()` is read once per market-less proposal under the dashboard's lock; read it once per request.
- The test's check that "the store still holds what it held" cannot fail; read the row back by id after the call.

## From the reviews of PR #79 (sample-data note in the footers)

- Owner's call: what live mode should say about prices. The note is hidden in live mode (it would contradict "orders are real"), so live mode currently carries no price disclaimer although prices are still delayed and free-source.
- Owner's call: the note follows the trading mode; the owner's reason was public display, which the read-only demo flag (`demo`) decides. Choose the flag that gates it.
- Pre-existing: in live mode the dashboard footer still opens "Paper trading research tool."; make it follow `mode.live` as the sign-in note does, with a test.
- "Sample data" also names the invented `sample_data/` set; the imported prices are real but delayed. Confirm the wording.
- Tests: assert `login(client).status_code == 303` before reading the live-mode home page, and assert status 200 for each footer path (an error page also carries the footer).


## From the reviews of PR #81 (crypto sources say what their licence allows)

- The Trading page's "AI analyst" step still names Coinbase's terms when the configured source is licensed for analysis. Base it on `section.for_analysis` and `config.source`, as the screen step is.
- `api/crypto.py`: the comment about the future-time slack was left above `CryptoSection` when `FUTURE_SLACK` moved to `data/crypto.py`. Move or delete it.
- The dashboard builds the configured source (`source_marking`) to read its marking. A paid source's factory may read keys or call out. Read the marking from the class or a registry entry, or require side-effect-free factories.
- A source whose factory fails to start (say a missing key in the dashboard's environment) is shown as "view only, not for analysis" with nothing in the log. Keep `source_marking`'s note on `CryptoSection`, log the exception, and show the note.
- The Trading page calls a pair whose file holds another source's figures "view only and never screened", though the next good fetch makes it screenable. Word those as "left out until fetched again from <source>".
- `tests/api/test_crypto_pages.py` (about line 73): with Coinbase view only every coin carries the badge, so `"View only" in text` no longer checks the config's `view_only`. Assert the badge per pair, with a licensed source.
- The gate tells sources apart by the display `name` in each file, which need not be unique across registry keys. Write the config's source key into each file and compare that, or check names are unique.
- A configured source with no string `name` makes every pair "fetched from X, not the configured source", which fetching again cannot fix. Refuse once with a clear reason instead.

## From the review of PR #82 (crypto provider shortlist)

- CoinGecko's GBP prices are converted from USD at Open Exchange Rates, but the crypto design accepts only GBP-quoted pairs so there is no second currency. Note the mismatch in the recommendation, or put it to the owner.
- "Ask in writing" questions 4 (which exchanges feed CoinGecko, and whether upstream licences pass restrictions on) and 7 (whether AI output citing prices is a "derived work") are in neither email. Add them or mark them as asked separately.
- The High-priority #81 item: the owner's note sits mid-sentence and the next sentence starts lowercase. Move the note to the end.
- The CoinGecko email asks to store history "for as long as we subscribe", but "Ask in writing" question 1 says "indefinitely" and question 3 asks about Basic and the 24-hour refresh. Make them agree.
- The Kaiko table row says display to customers is allowed; the quoted terms and the recommendation say our website needs consent. Use one wording.
- "Amberdata now belongs to Kaiko" and "CC Data is now CoinDesk Data" carry no source or **Unconfirmed** mark. (The Basic $29 billed yearly price was checked on the page on 9 Dec: correct.)

## From the reviews of PR #83 (several sign-in accounts; guarded)

- Owner to confirm the trade-off: per-account lockout (owner, 9 Dec) also lets anyone who knows a username keep that account locked out, with five wrong tries every 15 minutes from rotating addresses. Options: lock only when failures come from more than one visitor, or let a visitor who recently signed in pass. (A single account set in the environment is exempt since review round 2: it is the only way in.)
- A used code can be used again within its 90-second window if the account is disabled and re-enabled, or the file is briefly broken, because the rebuilt account forgets its last code. Keep the last step per username in the book.
- Running `finaethrex-accounts` as root (without `-u finaethrex`) leaves a root-owned file the dashboard cannot read, so nobody can sign in. Refuse when the user differs from the file's owner, or keep the old owner.
- `grep sign-in` misses the "account … locked" line, and a disabled account's attempts are logged as "an unknown username". Prefix the lock line with "sign-in:" and log disabled accounts by name.
- A broken accounts file is read and parsed again on every request. Remember the broken file's signature too.
- The decoy account is built on the first refusal (an extra scrypt), so that one refusal is slower. Build it when Sessions starts.
- Approvals, rejections and exits do not record which account made them (`Session.user` is not used yet). Do it with the sign-ins in the decision log (store, guarded).
- `add` for a new name can replace an account another admin enrolled meanwhile without asking, and a confirmed re-enrol can restore one deleted meanwhile. Refuse when whether the account exists no longer matches what was asked.
- A write error (folder missing, wrong user) ends `finaethrex-accounts` with a traceback after the whole enrolment. Catch `OSError`, say nothing was written, and check the folder is writable before asking for the password.
- One failed read of the accounts file signs everyone out and forgets used codes, even if fixed seconds later. Keep the previous accounts for existing sessions while refusing new sign-ins.
- The dashboard starts from an accounts file whose accounts are all disabled. Refuse it at load.
- The README example writes `accounts.json` into the current directory (often the checkout), and `.gitignore` does not cover it. Point it outside the repo, or ignore `accounts.json` and `.accounts.lock`.
- Pre-existing: every sign-in runs scrypt on the event loop while holding the lock; the decoy adds more. Run the check in a worker thread.
- A re-enrolled or re-enabled account keeps its per-account lock (keyed by username) for up to 15 minutes. Clear the lock and count when the book hands out a new account object.
- docs/deploy-demo.md says other accounts are unaffected by one user's wrong sign-ins, but people sharing an address still share the 5-minute per-visitor lock. Reword.
- docs/deploy-demo.md's `A="sudo -u …"` then `$A add …` recipe does not word-split in zsh. Use a shell function or write each command out.
- A permission error reading the accounts file is reported as "is not an accounts file". Report "cannot be read: <reason>".
- With an environment account, per-account failures are counted but never used. Skip the counting.
- `write_entries` does not fsync the folder after the rename, so a change can be lost on power loss. Sync the folder.
- `finaethrex-accounts` crashes under `python -OO` (`__doc__` is None). Use a literal description.

## From the reviews of PR #84 (ledger L3b, screener-only baseline)

- `paired`: when neither a proposal nor its twin was simulated, the proposal's own reason is replaced by its twin's. Keep the proposal's own reason, or both.
- `_twins` keeps one entry proposal per candidate. A candidate with two entry proposals in a run pairs only the last. Map each candidate to all of them.
- Entry proposals from candidates not chosen by the screener (for example held symbols) have no twin and stay in the AI side of the comparison. Mark them or document it in L5.
- `pricing_fields` checks that the fields decode, not that they are in range (`atr_period` 0, bools). Check the ranges `ProposerConfig` checks, with exact types.
- The baseline cuts bars with `b.date <= as_of`, not `proposer.bars.cut`, so a duplicated or out-of-order bar the proposer would skip as BAD_BARS is priced. Use `cut` and turn `BadBars` into the reason.
- Whole-run store reads (`get_run`, `get_pipeline_run`, `_twins`) can raise `StoreError` and lose the whole baseline. Make a failure the reason on every entry, as for a missing proposer record.
- `data_end` is worked out once per candidate, re-reading the market's bars each time. Work it out once per market.
- `BaselineEntry` drops the cost notes `trade_costs` returns, so placeholder spreads would not be flagged on baseline figures. Add `cost_notes`.
- `test_a_candidate_with_no_bars_says_so` only checks that there is a reason. Assert the expected one.
- `_last_close_seen` says real rows hold `{"$decimal": …}`, but the store already decodes it to a Decimal, so that branch never runs for real rows. Fix the docstring and test the real path with a candidate written and read back through the store.

## From the reviews of PR #85 (sign-in record; guarded)

- ~~docs/deploy-demo.md §5: the closing code fence of the sign-ins command has text after it ("``` With"), so the rest of the page renders as code. Put the fence on its own line.~~ Fixed in part C (invites deploy docs).
- Attempts on a disabled account are recorded with no username (the book does not find disabled accounts). Record the name when it names any account, enabled or not.
- Retention: the table is append-only with no pruning. Decide how long sign-ins are kept.
- The "about 16,000 rows a day" bound in 0014's comment holds for refusals and for accounts (one-use codes), not for the shared token: a token holder can sign in in a loop. Limit token sign-ins, or correct the comment.
- `sign_ins` is not in `tests/store/test_append_only.py`'s `APPEND_ONLY`, so INSERT OR REPLACE and UPSERT are not tested for it. Add it, with a row in the `full` fixture.
- `test_the_read_only_demo_still_records_sign_ins` asserts only `status_code` (always truthy). Assert the redirect to "/".
- `test_an_unknown_result_is_refused` also accepts ValueError. Expect StoreError only.
- `Store.sign_ins(limit)` accepts 0 or a negative limit (SQLite reads -1 as no limit). Refuse `limit < 1`.
- `SignIn` and `SignInResult` sit at the top of `store.__all__`. Sort them.
- When a sign-in can't be recorded, the log line says only "StoreError", so a busy database cannot be told from a bad value or a full disk. Log the cause's kind, plus the result.
- The 250 ms wait still blocks the event loop while the pipeline writes. Accept it and say so, or run the write in the thread pool while holding the lock.
- docs/deploy-demo.md §5 should say the table can miss a sign-in made while the pipeline writes; the journal has them all.
- The busy-database test compares the restored timeout with the literal 5000. Use `BUSY_TIMEOUT_MS`.

## From the reviews of PR #86 (Crypto section on the public demo)

- In public mode the Trading subtitle still says it is read from the fetched coin files, and each hidden card links as "daily prices and details". Change both wording when the coins are hidden.
- In public mode a config that cannot be used keeps the data folder in the section (nothing reads it, since there is no config). Drop it there too.
- The flag test calls `crypto_section()` directly; nothing checks that `main()` passes `--crypto-public` through `build()`. Test through `main.main([...])`.
- Under a licensed source, a leftover file's hidden card says "the current source's terms do not allow public display", which is wrong then. Say the figures came from another source.
- The Prices subtitle depends on the first coin's state. Base it on the section being hidden.
- The `--crypto-public` help and the deploy note say a non-displayable source "is never read". That holds only while it is the configured source. Say "never shown".
- docs/deploy-demo.md: limit "never copy crypto data files" to files that do not allow display, and say how a licensed source's files reach the server.
- In public mode with a licensed source, the Trading steps still describe Coinbase's free candles and terms. Build that wording from the configured source.
- When a licensed source's first fetch of a coin fails, its file gets `public_display` False and the card says the terms forbid display, when it should say there is no price yet. Pass the source's own marking in that branch.
- In public mode with a licensed source, the Prices subtitle still says "the exchange's free public market data". Build it from the configured source.
- Once another source's error hides a licensed coin, only a successful licensed fetch shows it again; a later licensed failure keeps it hidden. Record the error's source separately if that matters.
- The Trading step's "not shown (another source's figures)" can now mean another source's error. Reword it to cover both.
- The comment on `CoinData.public_display` should say it also turns False when the recorded error came from a source that may not be shown.

## From the reviews of PR #87 (invites, part A; guarded)

- If recording `invited` fails after the file is saved, the invite stands with no record (a message only). Record first or undo the invite, and return non-zero.
- Approving an awaiting account (`enable`) and cancelling an invite (`delete`) are not in the sign-in record. Record them too.
- `invite`'s database check uses `connect()`, which switches the file to WAL and creates `schema_migrations` in whatever file `--db` names, and leaves the connection open if that fails. Open read-only (`mode=ro`) and close on every path.
- One open invite makes the accounts file version 2, which earlier releases refuse, so everyone is locked out on an older release. Have `invite` say so, or keep invites in a separate file.
- `add` over an invite warns that "the old key stops working and its sessions end"; a pending account has neither. Say it ends the invite and makes an enabled account.
- ~~`add` can turn an invite made meanwhile (after its first read) into an enabled account without asking.~~ Fixed after #88 (it could also overwrite a setup finished on the site): `add` refuses when the entry changed.
- ~~`enable` on an awaiting account asks for no typed name, and neither it nor `list` shows when setup was finished.~~ Done in part B: both show the setup time; `enable` asks for the name and refuses if the entry changed since it was read.
- ~~docs/deploy-demo.md still says `list` shows "names and enabled/disabled only". Name the new states.~~ Fixed in part C (invites deploy docs).
- `normalize_temporary` drops only "-" and " ". A pasted en dash, non-breaking space or tab makes the right password fail. Drop all whitespace and Unicode dashes.
- (Before this PR) `invite` and `add` crash with a traceback when the accounts folder cannot be written. Catch `OSError`, say so, and return 2.
- `tests/store/test_sign_ins_0015.py` imports `NOW` from `tests.api.helpers`, so the store tests cannot run without the web libraries (FastAPI, httpx). Give it its own time constant. (Owner, 9 Dec 2026.)

## From the check of PR #88 (invites, part B; guarded)

- On the setup page, a submission that fails the password rules is not counted as a failure, yet the "not the temporary password" rule costs one scrypt check each time. Count such submissions towards the limits (the rule is already checked last, after the cheap ones). (Owner, 9 Dec 2026.)
- `enable` on a *pending* account: if the person finishes setup between the read and the lock (milliseconds), it approves a setup the owner never saw (no prompt, no setup time). Refuse when `old.state == AWAITING and old != found`. (Review of #88.)
- `delete` says "Cancelled the invite" for an awaiting account, race or not; and a setup finished while the owner types the name is deleted under that message. Word the message by the state removed, and refuse when the entry changed since it was read. (Review of #88.)
- The route-walk test covers routes and middleware, not other ways to answer a request (an exception handler serving content, a lifespan hook). None exists today. (Review round 2 of the #88 follow-up.)
- setup.html repeats the key in a `data-key` attribute that nothing but the tests reads. Drop it and have the tests read the grouped key. (Review of #88.)

## Paper trial T1 (docs/trial.md, #92) — review nits

- §2 table header still reads "Proposed threshold" in a section headed "confirmed 9 Dec 2026"; change to "Threshold".
- §3: "After-costs figures carry 'placeholder spreads'" also covers the informational "with cited spreads" line; say "that use the placeholders".
- §2 early stop: say "On an early stop, the runner writes a stop file…" so the timing is explicit.

## From the review of the crypto screen (C2)

- `screen_crypto` given a naive `now` raises a bare TypeError inside the gate; check for an aware time first and raise a clear ValueError. The command always passes an aware time.
- The floor's error message says "above 0" but not the upper bound (10^15); name both.
- The command prints "£": on a non-UTF-8 stdout (cron with LANG=C) that raises UnicodeEncodeError. Write "GBP" or set the stream's encoding.
- `read_coin` does not check that candles run oldest first (the screen now refuses such a pair); refuse such a file where it is read, for every reader.

## Paper trial T2 (trial runner) — review round 3 nits

- `test_a_real_database_runs_exactly_as_before` compares runs with the stub analyst, so the cost-cap changes in `analyst.py` are compared only through the analyst tests. Add a live run with a fake client (one transport error), comparing main's analyst with this one without a cap.
- `test_a_real_database_still_reads_its_own_holdings` checks the values are passed through; also assert where the held symbol ends up in `result.universe`, using a symbol whose recorded market can apply.
- `test_the_real_pipeline_command_never_passes_the_trial_option` searches one file's text: walk `src/` with `ast` and allow `own_runs_after=` only in `trial/runner.py`.
- The half-mark test hashes only the `.db`: also hash the marker and assert no `-wal`, `-shm` or `.trial-lock` appears.
- The same-day refusal test uses noon on a GMT date: add a summer case at 23:30 UTC (00:30 London the next day) and check it agrees with the proposer's `_proposed_today`.
- `runner.py`: the same-day check and the proposer read separate `clock()` values; add a comment that a forward-only clock makes this safe.
- **For T3:** the proposer also skips symbols in `account.placed_today`. The simulated account must never return copied real orders there.

## Paper trial T3 (simulator, #94) — review notes

- [x] **For the owner (round 1):** the placeholder spreads in `config/ledger.toml` also apply to the real dashboard's outcome ledger. Owner, 11 Dec: keep them there and label them; done in T4a (`placeholder_spreads` in `[costs]`: every cost note using one says "placeholder spread").
- **For the owner (round 1):** an order still waiting to fill takes no position slot and adds no foreign exposure; only its cash is held back. Over a week the book could therefore pass 10 positions or 30% foreign exposure when several waiting orders all fill. The real account works the same way. Options: accept this, or have the simulator cancel a waiting order whose fill would take the book over a limit.
- A price revision below the ledger's 1% split check can change past fills when the book is worked out again. The stored states keep what the gate saw, but nothing compares the two.
- `Placed.market_as_of` is not taken as the later of the market date and the reference date (as `ledger/build._market_as_of` does). It is harmless because `Terms` refuses it.
- For T4: a trade closed by a passed exit holds the exit in `Trade.exit_*`. Its `result` is the engine's mark from the day before, so compute R from the trade, not from `result`.
- Round 2 nits:
  - Add regression tests for three cases: an exit link cleared when the stop comes first, an exit bar outside its range, and an unreadable rate file.
  - `placed_orders(before=...)` is never used.
  - Narrow the provider catch in `_Data` to `DataError`/`KeyError`.
  - `record.py` and docs/trial.md still list "every placed order has a PASS" as a check, but the placed set is defined by PASS.
  - The comment "it had already ended" also covers an entry still waiting.

## Trial 2b (daily step, #99) — review round 4 nit

- Done in PR #102: `daily`: a paid run refused before its price import (a missing key file, say) is followed by an update that does not import either, so with open positions the update fails too ("no bar on <day>"). Both failures are said and the exit is not OK, but the account is not followed that day. Import in the update unless the run got as far as importing.
- Trial backup on the server (PR #102): a waiting backup can take the trial's lock between a failed paid run and its free update, which is then refused that day (only if a missed backup starts after a missed daily step).

## From the reviews of PR #103 (the trial on every page, demo only)

- A failed run's error whose figures are hidden ends with two full stops in the red banner (`base.html`).
- `_LIMITS` in `api/trial_summary.py` hides any sentence with "exceeds" and a later digit, so a failed run's config error such as "exceeds top_n 5" is replaced by "Its figures are the demo account's". Match only the gate's own sentences.
- A proposal's trace page scrolls sideways on a phone (390 px); it did before #103 too.

## From the last review of PR #104 (the trial's restore command)

- A `set-aside-*` folder the trial's user cannot list (made by root, say) is skipped without a word, so its stop reasons and closed file are missed. The restore's own stop still blocks paid runs. List each folder and refuse on `PermissionError`.
- A restore of a closed backup whose very last folder sync fails says "Run it again", and the retry says "the trial is closed". It is complete, closed and stopped by then. A kill at that point also leaves a `.restoring-*` folder behind.

## From the last review of PR #105 (the trial's Recommendations, demo only)

- `_BY_HAND` in `api/trial_summary.py` misses "it can still be exited by hand" (`data/packs.py`) and "It can still be exited." (`queries.py`, `foreign_reason`), so Needs attention could offer a manual exit the read-only demo refuses. Only for a share the demo account holds; it holds none.

## From the reviews of PR #107 (weekly paid runs)

- The restore steps must also say to set `paid_run_dates`, not only the run count and total.
- The 29 Dec run needs the 24 Dec GBPUSD rate to be present: check it before that run.
- Some text still describes the older budget rule (`docs/trial-install.md`, `docs/trial.md`, `trial/daily.py`, the service file). Say "once per date" plainly, and fill the test gaps the review listed.

## From the reviews of PR #108 (unsettled last bar; open on 18 Dec 2026)

- The last bar is not checked once the next session has opened.
- The "no usable bar yet" rule does not read the trading calendar.
- A suspended share could be refused every day.
- The docs mention only shares whose prices disagree, not the other reasons for a refusal.

## From the review of PR #110 (16 Dec record, marks, index mix)

- No test covers the whole path that puts the marks on the pages: removing them from the local page, the summary command, or the waiting and cancelled rows still passes. Add one through `trial_section` and `page`, one through `cli.main(["summary", ...])`, and one for those rows.
- `load_corrections` catches only `TOMLDecodeError`. A file that is not valid UTF-8 stops the summary; catch `UnicodeDecodeError` too.
- The index mix cuts IVV at London's end date. If the account's New York date is behind, cut it at that date (`trial/index_mix.py`).
- The local page's index prices are refreshed only by hand (`python -m finaethrex.data.importer.benchmarks`).
- The open entry above on the 16 Dec prices predates `docs/trial.md` section 6, which records how that correction was treated. What stays open there is the check of the stored gate state against the book.

## From the review of PR #114 (crypto history emails)

- The Gemini email goes to the form at https://gemini24.zendesk.com/hc/en-us/requests/new, which Gemini's REST market-data docs link "for information about Gemini market data". Check it is still Gemini's own form before sending.
- The Kraken table row says "Free download", but the article quoted does not say it is free (the Kraken email asks for a price). Drop "Free" or cite where it says so.
- In the Gemini email, the line with the fee-schedule URL is about 120 characters; the lines around it wrap at about 90.
