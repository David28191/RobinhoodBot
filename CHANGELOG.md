# Changelog — RobinhoodBot

Notable changes to the autonomous trading bot. Newest first.
(Account: Agentic cash `••••596618249`, ~$120, +$10/week deposits.)

## 2026-12-23 - PAIRS: after a gap-close sale, buy the other leg (owner request)
### Added
- `after_gap_closes` in `pairs.json`: `other_leg` or `cash`. The sale's money (up to `capital_per_leg`) is reserved,
  survives T+1 settlement, and buys the other stock on a later full run (gives up after 10 days). That leg is held as a
  `runner` until the next |z| >= entry_z signal. Daytime tank runs cannot spend the reserved cash.
- Why: keeps the pair invested in its industry, so a sale at a loss is a switch, not an exit.
- 2014-2026 on the finished code: total P&L $202 vs $156 selling to cash, about the same yearly return on invested money
  (20.8% vs 20.6%), $78 vs $61 tied up. Weaker recently: 2023-2026 $61 vs $81.

## 2026-12-23 - PAIRS: sell when the gap closes
### Changed
- New `revert_exit_z` (0.0) in `pairs.json`: a long_only pair sells its whole book once the held leg is no longer cheap,
  instead of holding until the pair flips to the opposite extreme. Set to null for the old rule. `pairbot` backtest matches.
- Why (2014-2026, live code, 5 bps): 20.6%/yr on invested money vs 16.8%, $61 tied up vs $82. Total P&L $155 vs $171,
  and worse in 2020-2022 ($11 vs $26).
### Fixed
- Pair sells are sized to THIS pair's shares (`pair_shares`), so an exit cannot sell tank's NVDA or another pair's GS.
- Sells with no shares behind them are no longer emitted as orders.

## 2026-12-23 - Duplicate buys, live prices, true P&L
### Fixed
- **Duplicate orders while the market is closed.** Queued orders are not shares yet, so the ledger row looked stale, was
  reset, and the buy repeated (6x TSLA/QCOM 2026-09-29, 4x COIN 2026-10-06). Rows touched in the last `PENDING_DAYS` (5)
  are now trusted; queued sells (`tank.recent_sells`) are not re-adopted. Dropped swing orders are no longer booked.
- **Live prices never reached tank.** The routine writes `data/spot.json`; the code read `spot_quotes.json`. Reads either.
  Hourly test (11 start dates, 1 year, cash-tight): avg +30.8% vs +30.2% on stale closes, i.e. about even.
- **`review_trades.py`** now reports true P&L by strategy (average cost) vs the same cash flows in SPY. Use
  `sleeves.<name>.edge_pct` in `trade_review.json`; the old per-fill sum counted sold shares as still held.
### Tested, NOT changed
- Pairs `exit_z`/`stop_z`/`max_days` are ignored by long_only pairs. Closing when z crosses 0, 2014-2026: 21.1%/yr on
  invested money vs 16.8% live, with $61 vs $82 tied up; total P&L $159 vs $171.
- Tank per-stock cap of 2-4 buys, and stops of -15/-20/-35%: no variant clearly beat 5 buys / -25%.

## 2026-12-23 - TANK: the 40-day time limit no longer sells at a loss
### Changed
- New `timeout_min_gain` (0.0): after `timeout_days`, sell only if the gain vs average cost is >= 0. Losers wait
  for a recovery, `profit_target` or `stop_pct`. Set to -1 for the old behaviour.
- Why: 52% of 242 simulated timeouts were losses (avg -7.6%), and those names then beat SPY (+5.6% vs +2.2% over 40d).
- 150 staggered 12-month windows, cash-tight: median +46.7% -> +43.4%, worst -26.0% -> -15.2%, 2022 -44.5% -> -29.8%.
  Funded: median +28.3% -> +30.4%. Trade-off: losers tie up cash, so worse since 2026-10-01 when cash is tight.

## 2026-12-23 - POSITION GUARD: held shares can no longer fall off the books
### Added
- `position_guard.py`, called by `cloud_decide.py` before any decision. Held shares missing from the ledger are
  restored from the last snapshot in `bot_journal.jsonl` (new `records` field, written only when changed), else
  ADOPTED into tank/pairs with entry_date = today so they are not instantly sold. Adopted tank names use slots.
- An empty positions fetch while money is invested now ABORTS the run instead of clearing every record.
- `test_position_guard.py` - end-to-end checks.
### Why
- On 2026-10-28 the ledger was replaced by a blank one, orphaning CRWD/QCOM/AMZN and the GS/IBIT/SO pairs.
### Tested, not changed
- `timeout_days`: 40 vs 20-180 vs off (80 staggered 12-month windows): turning it off did not help
  (cash-tight median +40.8% vs +40.2%, worst -34.8% vs -8.9%).

## 2026-12-23 - TANK: stop booking buys that never placed; max_names 6 -> 10
### Fixed
- **Phantom positions.** `cash_guard` dropped unaffordable tank buys, but the ledger still booked them.
  The self-heal only caught ~zero real shares, so any leftover dust kept the phantom (and its slot) alive.
  `undo_dropped_tank` now reverts the row; `reconcile_tank` shrinks rows to real shares and drops <$1 dust.
### Changed
- `tank.json` `max_names` 6 -> 10 (owner request).
### Added
- `backtest_tank.py` - replays the real decide/cash_guard/ledger code. 40 staggered 6-month windows,
  2022-2026, cash-tight: median +15.0% (old code, 6) -> +19.2% (fixed, 10). Trade-off: 10 slots lost MORE in
  2022 (-44.5% vs -40.3%) and since 2026-10-01 (-5.8% vs -2.9%).
- Gotcha: `adjustment_type=all` returns corrupt AVGO bars for 2022; use `split` for AVGO.

## 2026-09-07 - DAMIAN: research-only market-wide stock scanner (new, separate from the trader)
### Added - Damian sleeve-less research agent
- New `damian.py` (pure stdlib, no pip) + `damian.json` + `docs/damian_routine.md`.
  **Research only: Damian never places an order and is never imported by `cloud_decide.py`.**
- **Discovery is market-wide, not a fixed list.** Three saved Robinhood screeners replace any
  hardcoded universe (the old `find_pairs.UNIVERSE` is a fallback only, and was always the wrong
  shape for discovery - it is 156 large caps chosen to *pair up*):
  - `Damian 1 - Forward P/E value`  `e45950fb-6e04-41a8-98d4-b1f89c7152ac`  (398 matches)
  - `Damian 2 - Earnings quality`   `73085aca-8b9a-4c8e-8417-1a96097cc5b5`  (212 matches)
  - `Damian 3 - Macro trend + val`  `e8af976c-5a06-47e1-801a-cf1f1cc0584d`  (218 matches)
  First run: 466 unique tickers, **144 of the top 200 were NOT in the old universe**.
- **Forward P/E is native after all.** The scanner exposes `FILTER_TYPE_FORWARD_PE` (plus `PEG`,
  `EPS`, margins, ROE/ROA, sector) - `get_equity_fundamentals` does NOT. Damian prefers the
  scanner's forward P/E and falls back to a constructed one (price / [last 3 reported quarters +
  next quarter's estimate]) only when a name did not come from a scan.
- **Three scored pillars** (weights in `damian.json`): VALUATION (level, discount vs sector median,
  trailing-vs-forward P/E compression), EARNINGS (beat rate, mean surprise, YoY EPS growth,
  net-margin trend), MACRO (sector 3mo trend, relative strength vs SPY, 52-week range position).
  Pillars renormalise when data is missing, so a dark pillar neither helps nor penalises a name.
- **Confluence bonus** - a name surfacing in 2-3 independent screens scores higher; value, quality
  and trend agreeing is the strongest single signal Damian has. 13 names cleared all three.
- **Two-stage funnel by necessity:** `get_earnings_results` is ONE symbol per call, so scanning 400+
  names that way would blow the routine's context. Stage 1 ranks everything on cheap data
  (scanner columns + prices); stage 2 spends per-symbol calls on ~20 survivors only.
- Outputs `data/damian_report.md`, `data/damian_picks.json`, and append-only
  `data/damian_journal.jsonl` (same convention as `bot_journal.jsonl`).
### Added - routine
- **`Damian - market scan`** `trig_01Ds7CYFws1XKHeJU4m1ZXXf`, Mon-Fri 12:20 UTC (7:20am CT).
  **Created DISABLED** per Golden Rule #2. Prompt is one line pointing at
  `docs/damian_routine.md`, so behaviour changes land by editing that file + `git push`.
  Google-Drive + Robinhood attached. The `schedule` skill says this session cannot attach the
  Robinhood connector (a local server shadows it, so it is not *listed*) - but the details can be
  **copied from an existing routine**: `RemoteTrigger get trig_01Y4...` -> `mcp_connections`.
  **`allowed_tools` must also list `mcp__Robinhood-trading` / `mcp__Google-Drive` /
  `PushNotification`** - attaching the connector alone leaves the tools uncallable (Damian's first
  run failed exactly this way and stopped loudly, as specified, writing nothing).
  **Damian's connector is restricted by `permitted_tools` to 10 read-only tools** (no order tool is
  reachable), so the never-trade rule is enforced by the platform, not just by the prompt.
### Verified
- **In-cloud dry run 2026-09-07** (`cse_013dr5zakVaJzDhmZBmdBRKz`): all three scans ran live
  (398 / 212 / 218 matches, matching local), ~95k-char payloads auto-saved to files and processed
  with `jq` without entering context.
- Local end-to-end: 466 discovered -> 440 scored, MU top at 91.8 (fwd P/E 6.6 vs trailing 23.0 -
  the memory-cycle earnings ramp, exactly the compression the valuation pillar is built to catch).
- Stage-2 path validated on a fixture: sector resolves, earnings pillar lights up, confluence
  carries through. Fixture deleted afterwards so it cannot pollute a real run.
### Gotchas found
- `FILTER_TYPE_EARNINGS_DATE` rejected both `YYYY-MM-DD` and RFC3339 ("Invalid Filter Value for
  date filter"); the earnings-window dimension uses `get_earnings_calendar` instead.
- `run_scan` / `create_scan` payloads are ~95k chars - must go to a file, never into context.
- Scanner PERCENTAGE filters take decimals (0.05 = 5%); a whole number silently matches nothing.

## 2026-08-18 — TANK exit rework: ACCUMULATE, trim only on a real move (stop churning pennies)
### Changed — sell-the-first-bounce → hold-and-take-real-gains
- **Problem:** the old exit trimmed on `RSI2>70 OR close>5-day-MA` — the 5-day reclaim is a very low bar,
  so it flipped positions ~4 days after buying for a ~+1.4% median (~$0.10 on a $10 position) and threw off
  hundreds of round-trips — max churn / max T+1-settlement drag / min dollars on a tiny cash account. And a
  flat stabilization tripped it near breakeven (not a real "bounce").
- **New exit (`tank.py` + `tank.json`):** BUY the tanks and **accumulate**; trim a tranche only on a real
  move — **+`profit_target` (20%) vs average cost**, a genuine overbought **RSI2 > `trim_rsi` (90)** rip, a
  soft **`timeout_days` (60)** on dead money, or a catastrophe **`stop_pct` (−25%)**. Now tracks per-tranche
  **`basis`** (avg cost); legacy positions with no stored basis fall back to `entry_px`.
- **Anti-whipsaw:** a **`reentry_cooldown_days` (7)** post-exit cooldown so a stop can't flip straight back in.
- **Backtest (18 liquid names, 2y, per-trade gross):** current 894 trades / +0.97% avg / $0.10 per $10 pos →
  reworked ≈150–400 trades / +3–9% avg / $0.30–0.95 per trade, ~same win rate. ~6× fewer trades, ~10× the
  gain each — and true to the "accumulate the tank" idea. (Absolute $ still small until the account grows.)
- Dropped the now-unused `ma_exit`/5-day-MA. Entry ladder, `max_names`, core + melt-ice-cube backstop unchanged.
- Verified: unit tests fire target/stop/timeout correctly and HOLD a small loser; full local dry-run clean.

## 2026-08-15 — TANK accumulator sleeve REPLACES the retired SPY weekly-DCA
### Added — TANK sleeve (active: buy the tank, sell the bounce, melt-ice-cube backstop)
- New `tank.py` + `tank.json`. Holds a **core** (SPY/QQQ, never sold); strikes with dry powder when a
  **watch** name has fallen a lot — drawdown-from-20d-high ladder (−5%→1u, −8%→2u, −12%→3u, −18%→4u)
  plus a deep **RSI(2)<10 → +1u** kicker — laddering bigger the harder it falls (`unit_dollars` $3.50).
  **Trims** the opportunistic tranche on the bounce (RSI2>70 or close>5DMA); the core is never trimmed.
  **Melt-ice-cube backstop:** if nothing tanks for `backstop_days` (15), deploy `backstop_dollars`
  into the core so cash never rots. Long-only, dollar-sized, fractional, `max_names` (4) concentration cap.
- Wired into `cloud_decide.py`: `decide_spy` **removed** (SPY weekly-DCA retired); `tank.decide` runs
  in its place, sized off `allocation.tank_budget`. `to_broker_orders` emits tank buys (dollar) / trims
  (share qty, **capped to REAL shares**). Tank ledger reconciled vs real shares each run + persisted.
### Changed — allocation → 40/35/25 (TANK / pairs / swing)
- `_bot_allocation`: `spy_accumulate_pct` retired → `tank_pct: 40`, `pairs_pct: 35`, `swing_pct: 25`.
  `allocation.py` returns `tank_budget` (folds a legacy `spy_accumulate_pct` into tank for back-compat).
- **Why:** the SPY weekly-DCA added ~zero value vs a plain recurring buy (10y backtest: dip-timing
  lagged DCA), and "buy every Monday" is not an active-trader strategy. That 40% now trades actively.
### Verified
- Full-brain local dry-run (real snapshot: $224 value / $114 cash / held SPY,MA,QQQ,C) → 4 sane tank
  buys (COIN 3u, AVGO 3u @ RSI2=5, META/GOOGL 2u; AMZN skipped at max_names), $35, within the $56 cap.
### TODO before full activation
- Add the tank `watch` list to the LIVE routines' `get_equity_historicals` fetch (they pull
  SPY+QQQ+pair tickers only today) so the whole watchlist gets prices. Until then tank is active on
  **SPY/QQQ only**. Per Golden Rule #2, run the **DRY-RUN routine** once to confirm in-cloud before LIVE.

## 2026-07-16 — Pairs: base + z-ladder ROTATION (long-only pairs are now a real pair trade)
### Changed — long_only pairs no longer exit to cash; they rotate + ladder
- **Root cause of the "sold IBIT, never bought" report:** `long_only` pairs ran an
  open-at-±entry / **close-to-cash** mean-reversion (`live.decide`), so a CLOSE was a lone
  SELL. That isn't a pair trade. Replaced with a **continuous rotation**: always hold the
  relatively-cheap leg, and at the OPPOSITE extreme **BUY the other leg then SELL the one we
  hold** (buy-first, so a failed/underfunded buy can never leave a naked half-close).
- **Base + z-ladder sizing around the held leg** (mirrors the QQQ swing sleeve): hold a
  **base** (`capital_per_leg`), **ADD** fixed `step_dollars` steps as |z| diverges past
  `entry_z + step_offsets` (up to `n_steps`), **TRIM** back as it converges (partial sell of
  the trade tranche, never the base), rotate the whole book at the flip. `cooldown_days` gates
  add/trim. **FIXED dollar steps** (not scaled to the account); the 40%-of-account
  `pairs_budget` cap still gates OPEN/ADD and grows with deposits. New `pairs.json` keys:
  `n_steps, step_dollars, step_offsets, cooldown_days`.
- New logic: `pairbot.ladder_target_steps` + `_backtest_pair_ladder` (dashboard/backtest now
  model the ladder); `live.decide` emits OPEN/ADD/TRIM/SWAP with a `steps` ledger;
  `cloud_decide` sizes TRIM as a fraction of REAL shares, keeps SWAP legs atomic via a shared
  `group` id in `cash_guard`, and **reconciles the pairs ledger against real shares** (drops a
  phantom leg so it re-enters instead of wedging). BSOL/IBIT keeps `entry_z: 2.5` (wider band).
- Backtest (2y, $15 base/$10 step, 6 pairs): ladder **$47.95** realized+open (66% win) vs flat
  rotation $43.11 vs old exit-to-cash $26.64. Classic long/short pairs are unchanged.

## 2026-07-09 — QQQ swing redesign + rolling anchor (swing & accumulator) + allocation + journal
### Changed — QQQ swing = "base + trade around it"
- Replaced the flat↔fully-in round-trip fade with an **always-net-long base+ladder**. Establishes a
  permanent **base long = `base_pct` (25%) of the sleeve, NEVER sold** (a protected floor), then
  trades the rest AROUND it via a **z-banded exposure ladder** so step size scales with the move:
  `add_ladder −1σ→1 / −2σ→2 steps`, `trim_ladder +1σ→1 / +2σ→0`, with a **±1σ dead-band** (small
  moves do nothing, a big move jumps straight to full/base). `n_steps=2`, `cooldown_days=3`. New
  logic: `spy_wtd.swing_ladder_decide` / `apply_swing_ladder` / `backtest_swing_ladder` /
  `_ladder_target`; `swing.json` reshaped. `cloud_decide.decide_swing` rewritten for the new ledger
  `{base_shares, trade_shares, trade_basis, steps, base_established}` + reconciliation (adopts
  untracked real QQQ as the base; resets a stale base). **TRIM sells a specific share quantity, never
  `sell_full_position`** — a trim can't dump the protected base.
### Changed — rolling-mean anchor (swing AND accumulator)
- New **`spy_wtd.rolling_frame` / `swing_frame`**: anchor = trailing **10-day** mean (continuous),
  `z = ln(price/mean)/rolling_std`, instead of the weekly-reset anchor (prior-Friday close). A price
  that keeps falling stays below its mean, so the ladder keeps buying a **multi-week decline** instead
  of re-baselining every Monday. Swing uses it via `anchor: "rolling_weekly_mean"` in `swing.json`.
- **SPY accumulator switched to the same rolling signal** (`spy_accumulate.py::rolling_signal`,
  `strategies[0].signal="rolling"`, `rolling_ma_days=10`). Backtest (2y SPY): the old `weekly` signal
  fired only **1 dip buy / 0 trims** in 2 years (nearly inert); rolling → **4 buys / 2 trims**, similar
  ROI (~18%). Recalibrated because rolling z is a different scale (`|z|>1` ~25% of days vs ~12%).
### Changed — allocation 50/40/10 → 40/40/20
- QQQ swing **10%→20%** (from the accumulator 50%→40%), so trades are ~$10 not ~$2 (base ~$8, steps
  ~$12 at the real ~$158 account). Pairs unchanged at 40%. Existing positions untouched; only future
  sizing changes. Swing backtest at $24: **+$3.97, max DD $2.10, 3 adds/2 trims** (still trails
  buy-hold by design — small base).
### Added — recording
- **Append-only run journal** `data/bot_journal.jsonl` — `cloud_decide` appends one JSON line per run
  (timestamp, as-of, bankroll, cash before/after, decision notes, intended orders w/ `ref_id`),
  never overwritten. **Drive round-trip WIRED same day:** both LIVE routines (`trig_01Y4…` 9:40am,
  `trig_013D…` 3:45pm) now download `robinhood_bot_journal.jsonl` from Drive → `data/bot_journal.jsonl`
  (step 2b) and upload it back on the no-orders (step 6) and success (step 8) paths — so the history
  accumulates across cloud runs. First Drive copy appears after the next LIVE run. Optional next:
  append CONFIRMED `place_equity_order` fills (order id), not just intent.

## 2026-07-01 — Swing sleeve unwedged (Robinhood-as-source-of-truth guard)
### Added
- **Second daily LIVE run at 3:45pm ET** (`trig_013DVtkwfVswcdxdQ59QWEqC`, Mon–Fri) — same brain, same rails, notifications prefixed `RH LIVE PM`. Lets the swing/pairs react intra-day before the close instead of only at 9:40am. (Cron is UTC: 19:45Z = 3:45pm EDT; in winter EST it drifts to 2:45pm — still inside regular hours, fine for fractional market orders.)
- Both LIVE routine prompts now say: if Drive has **duplicate `robinhood_live_state.json`** files, load the **most recently modified** (the Drive connector can only create, not update, so duplicates accumulate).
### Fixed
- **QQQ swing never traded** — root cause: on the first live run (6/29) the routine placed the SPY + IBIT orders but never placed the intended QQQ buy, then persisted the *optimistic* state (which assumes fills) to Drive. Every run since read `swing.open=true` → "holding" → no action, and a phantom SELL was queued to fail on reversion.
- **`decide_swing` now reconciles state against REAL shares** (Robinhood is the source of truth): state says open but account holds no QQQ → reset to flat (logged) and trade normally; account holds QQQ the state doesn't track → block OPEN (no double-buy) until reconciled. The reset persists via `updated_state.json`.
### Known follow-ups
- Routine should persist state only **after confirming each `place_equity_order` succeeded** (the optimistic-state design is what let one missed order poison the ledger).
- Drive has **duplicate `robinhood_live_state.json` files** (connector can only create, not update) — routine must load the newest; stale older copies should be trashed manually.

## 2026-06-29 — Allocation tweak + dashboard scope
### Changed
- Allocation **50 / 40 / 10** (accumulator / pairs / QQQ swing) — swing 5%→10% (~$12), taken from the accumulator (55%→50%). Pushed; live brain picks it up next run.
### Added
- **Dashboard "Pair-finder scope" panel** (Pairs tab): universe size, candidate pairs, tickers with data, passed-correlation, cointegrated count, currently trading.
- **"Changes since last update"** on the dashboard — diffs vs the prior run: tickers that dropped out (no data), pairs that gained/lost cointegration, signals that came/went. Persisted via `data/scope_prev.json` (stored in Drive by the daily routine for day-over-day diffs).
- Fuller **ACTIONABLE-NOW** detail in the scout + dashboard: which leg to BUY, sector (3mo + vs-200d trend), cointegration ✓spring/weak + ADF, correlation, half-life, backtest win%.

## 2026-06-28 — Went LIVE; QQQ swing; dashboards; macro awareness
### Added — computer-off autonomy
- **`cloud_decide.py`** — the data-agnostic decision brain (runs all strategies from Robinhood-MCP prices, no yfinance) so it works in the cloud. Emits `data/intended_orders.json` + `data/updated_state.json`.
- **GitHub repo** `David28191/RobinhoodBot` (public, no secrets/state) — cloud routines clone it.
- **Cloud routines** (Anthropic-hosted, PC-off): LIVE trader (`trig_01Y4…`), Pair Scout (`trig_01RF…`, Mon), Trade Review (`trig_01T6…`, Fri), Dashboard Refresh (`trig_019h…`, daily), DRY RUN (`trig_01D4…`, disabled).
- **State persistence** via Google Drive `robinhood_live_state.json` (each run is a fresh cloud session); **SPY base-buy guard** (checks Robinhood order history) as belt-and-suspenders against stale state.
### Added — strategies & research
- **QQQ swing sleeve** (`swing.json`, `spy_wtd.swing_live_decide`) — fade weekly QQQ dips, round-trip, frozen anchor. Chosen over SPY-swing (which is redundant with the accumulator's buy-dip/trim). Backtest 10y: +$550, 71% win, Sharpe 0.46 (vs SPY 0.14).
- **3-way allocation + deposit-aware bankroll** — `allocation.py` sizes off *real account value* (so $10/wk deposits + gains grow every sleeve); per-run cap = **25% of account** (hard ceiling $150).
- **`scout_pairs.py`** — weekly pair discovery (cloud-runnable) with ADD-candidates + per-pair **sector macro trend** (recent 3mo + structural vs-200d), flags long-into-a-falling-sector. Universe widened to **28 sectors / 156 tickers / 388 pairs**.
- **`review_trades.py`** — hindsight trade scorecard (return, MAE/MFE, entry timing, vs-SPY).
- **`build_dashboard.py`** — unified tabbed `bot_dashboard.html` (Overview + 3 strategy tabs).
- **`screen_value.py`** — S&P 500 buy-low value screener.
- **`robinhoodbot` skill** (`.claude/skills/robinhoodbot/SKILL.md`) — operating manual.
### Changed
- **Went LIVE** — enabled the live trader (first real autonomous run Mon 2026-06-29 9:40am ET).
- SPY accumulator weekly base buy **$25 → $5** (accumulate cash for pairs); dip ladder scaled to the small account (15/25/35).
- Bankroll **$1,000 paper → real account value**; allocation 60/40 → 55/40/5 → 50/40/10.
### Fixed
- **Google Drive token expiry** — root cause of silent skipped uploads; refreshed by revoking at Google + reconnecting. Drive read+write confirmed.
- **Read-only repo** — `.gitignore` now excludes all routine outputs (`data/*.json,*.csv,*.txt,*.html`) so routines can't push code changes (one had pushed a report file).
- UTF-8 report write (Windows cp1252 choked on `⚠`); robust datetime index in `cloud_decide`.

## 2026-06-27 — Reality-check + sizing
### Changed
- Reconciled the real account; sized everything to the actual ~$75 cash (not the $1,000 paper bankroll). Confirmed Agentic account `596618249` is the only `agentic_allowed` account; equities-only, long-only (no shorts/options).
### Verified
- Robinhood MCP reachable from a scheduled cloud session (read-only `get_portfolio` probe); MCP `get_equity_historicals` can supply all needed price history (replacing the cloud-blocked yfinance).

---
_See `.claude/skills/robinhoodbot/SKILL.md` for the current operating manual (sizing, routines, safety rails, gotchas, workflows)._
