---
name: robinhoodbot
description: Operating manual + control surface for the RobinhoodBot autonomous trading system (TANK accumulator + stat-arb pairs + QQQ swing) running on the Robinhood Agentic MCP via scheduled cloud routines. Use when adding/removing pairs, adjusting sizing or allocation, running backtests, managing the cloud routines (enable/disable/run), reading the scout or trade-review reports, or diagnosing the bot. This is the manual for HOW to change the bot safely — the trading itself runs in the cloud, not in this skill.
---

# RobinhoodBot — operating manual

A small, real-money autonomous trader on Robinhood's **Agentic** account `596618249`
(~$120, +$10/week deposits). Three strategies run unattended via **cloud routines**
that pull data from the Robinhood MCP, decide with `cloud_decide.py`, and place real
orders — your PC can be off. This skill is the manual for operating and improving it.

> **Repo:** https://github.com/David28191/RobinhoodBot (public; **no secrets/state committed**)
> **Account:** Agentic cash account `596618249` ONLY (the only `agentic_allowed` account).
> Other accounts (margin `5QZ75881`, Roth `475671004`) are **off-limits** to the agent.

## Golden rules (never violate)
1. **Trade only account `596618249`.** Never any other account.
2. **Never wire a strategy live without (a) a backtest and (b) a dry run.**
3. **Equities only, long-only** (cash account: no shorts, no options). Pairs trade the cheap leg only.
4. **Sizing is small and capped.** Per-run cap = 25% of account value, hard ceiling $150.
5. **The code repo is read-only to the routines.** Never let an unattended session commit/push.
6. **Robinhood is the source of truth** for positions/cash. Treat Google Drive state as a convenience, not gospel.
7. Changes to live behavior land by **editing configs + `git push`** — the live routine clones latest each run.

---

## The three strategies (exact sizing)

Bankroll = **real account value** (so weekly deposits + gains grow every sleeve). Split in
`spy_accumulate.json` → `_bot_allocation` (read via `allocation.py`):

| Sleeve | % | ~$ at ~$224 | What it does |
|---|---|---|---|
| TANK accumulator | 40% | ~$90 | hold a core (SPY/QQQ) + actively buy names that TANK (drawdown/RSI ladder), trim the bounce, melt-ice-cube backstop |
| Pairs | 35% | ~$78 | "pair" stat-arb, but LONG-ONLY = a directional long of the cheap leg |
| QQQ swing | 25% | ~$56 | base long + trade around it (always net long) |
_Sizing tracks the REAL account value each run (allocation.py off `get_portfolio`), so these $ grow with deposits/gains._

**1. TANK accumulator** (`tank.json`, logic in `tank.py`) — RETIRED the SPY weekly-DCA on 2026-08-15
(dip-timing lagged plain DCA in a 10y backtest, and "buy every Monday" isn't an active-trader strategy):
- **Core** (`core`: SPY, QQQ) — held, never sold.
- **Buy the tank**: scan `watch` (index + liquid volatile names). Drawdown from the 20-day high → target
  UNITS (−5%→1u, −8%→2u, −12%→3u, −18%→4u); **RSI(2)<10 adds +1u**. Deeper fall = bigger buy. `unit_dollars` $3.50.
- **Sell the bounce**: TRIM the opportunistic tranche when it bounces (RSI2>`trim_rsi` 70, or close>5-DMA);
  the core is never trimmed. Trim qty is capped to REAL shares in `cloud_decide`.
- **Melt-ice-cube backstop**: if nothing tanks for `backstop_days` (15), deploy `backstop_dollars` into the
  core so cash never rots (buy the melt-up).
- Long-only, dollar-sized, fractional, `max_names` (10) concentration cap. Ledger
  `{positions:{sym:{shares,entry_px,units,...}}, last_buy_date}`, reconciled vs real shares each run.

**2. Pairs** (`pairs.json`, logic in `live.py` / `pairbot.py`):
- Traded pairs: C/GS, JPM/WFC, XOM/CVX, V/MA, BSOL/IBIT
- **Open BUY $15** of the cheap leg when |z| ≥ 2.0; close on revert (≤0.5) / stop (3.5) / 90-day time-stop
- Max **5** open positions; z = rolling-`lookback`(120) ratio z-score

**3. QQQ swing** (`swing.json`, logic in `spy_wtd.py::swing_ladder_decide`) — v2 "base + trade around it":
- Always net long. Establish a permanent **base = `base_pct` (25%) of the sleeve** (~$8 at ~$32
  budget) that is **NEVER sold** (a protected floor). Trade the other ~75% around it in
  **`n_steps` (2) steps of ~$12** (your ~$10 trade).
- **10-day rolling-mean anchor** (`anchor: "rolling_weekly_mean"`, `anchor_window_days=10`) via
  `spy_wtd.swing_frame`/`rolling_frame` — z = `ln(price / 10-day mean)/rolling_std`, continuous (no
  weekly reset) so a multi-week decline keeps the ladder buying.
- **Z-banded exposure ladder** — step size scales with the move (aggressive on big dips/rips, nothing
  inside ±1σ). `add_ladder` maps a dip z → target steps (`−1σ→1, −2σ→2`=full); `trim_ladder` a rip z →
  target (`+1σ→1, +2σ→0`=base). Dips only raise exposure, rips only lower it (never sell into a dip /
  buy into a rip); a **big move jumps straight to full/base in one order**, a small move moves one, the
  ±1σ dead-band holds. `cooldown_days` (3) gates add/trim (not the base). Deployed ~$8 (base) → ~$32
  (full). Ledger `{base_shares, trade_shares, trade_basis, steps, base_established}`; ADD/TRIM carry `to_steps`.
- Reconciles to Robinhood as source of truth: stale base w/ no real shares → reset & re-establish;
  untracked real shares → **adopted as the base** (no double-buy). Backtest (2y QQQ, $24): **+$3.97,
  max DD $2.10, 3 adds/2 trims** — lower drawdown than buy-hold (+$5.88) but trails it in a strong
  up-market (the trade-off of a small base). Tune `base_pct`/`n_steps`/`add_ladder`/`trim_ladder`/
  `anchor_window_days` in `swing.json`.
  *(Old v1 was a flat↔fully-in round-trip fade via `swing_live_decide`, still in `spy_wtd.py` for the SPY-WTD dashboard.)*

---

## Files (the map)

| File | Role |
|---|---|
| `cloud_decide.py` | **The brain.** Reads MCP prices + state, runs all 3 strategies, emits `data/intended_orders.json` + `data/updated_state.json`. Data-agnostic (no yfinance) so it runs in the cloud. |
| `live.py` | Pure `decide()` for pairs (reused by the brain; also paper-run locally). |
| `tank.py` / `tank.json` | **TANK accumulator** — pure `decide()` + config. Buy tanks / trim bounces / melt-ice-cube backstop. Local dry-run via `python tank.py`. |
| `spy_wtd.py` | Swing engine: `weekly_frame`; v2 base+ladder = `swing_ladder_decide` / `apply_swing_ladder` / `backtest_swing_ladder` / `_ladder_target`; plus the old SPY round-trip `backtest` / `swing_live_decide`. |
| `spy_accumulate.py` | Legacy SPY-DCA engine (RETIRED as a live sleeve 2026-08-15); still holds `_bot_allocation`. `live_spy.py` likewise legacy. |
| `pairbot.py` | Pair engine: `fetch_prices` (yfinance, **local only**), `compute_spread`, `backtest_pair`. |
| `allocation.py` | Single source of truth for the tank/pairs/swing split; `load_allocation(bankroll)` sizes off real account value → `tank_budget` / `pairs_budget` / `swing_budget`. |
| `find_pairs.py` | Discovery universe (28 sectors / 156 tickers) + cointegration math (ADF, half-life). |
| `scout_pairs.py` | Weekly pair-discovery report (cloud-runnable); ADD-candidates, full ACTIONABLE-NOW detail (which leg to BUY, coint/ADF, corr, half-life, win%), and per-pair **sector macro trend** (3mo + vs-200d, flags long-into-a-falling-sector). |
| `review_trades.py` | Hindsight scorecard of real fills (return, MAE/MFE, entry timing, vs-SPY). |
| `damian.py` / `damian.json` | **Damian** - research-only market-wide stock scanner (forward P/E + earnings + macro) via 3 saved Robinhood screeners. Never trades, never imported by the brain. Spec: `docs/damian_routine.md`. Local dry-run `python damian.py`. |
| `screen_value.py` | S&P 500 buy-low value screener (separate research tool). |
| `build_dashboard.py` | Unified tabbed `bot_dashboard.html` (Overview + 3 strategy tabs): allocation, trades+P&L, recommendations, and pair-finder **scope + "changes since last update"**. Reads `data/account_snapshot.json` + `data/pair_scout.json`. |
| Configs | `pairs.json`, `spy_accumulate.json`, `swing.json`, `spy.json` |
| Local-only | `run.py`, `optimize*.py` (legacy dashboards/backtests on your PC) |

---

## The cloud routines (manage via `RemoteTrigger` / claude.ai/code/routines)

| Routine | ID | Schedule | Does |
|---|---|---|---|
| **Cloud Brain (LIVE)** | `trig_01Y4CUVbxd9P3SkjXZYp5bQu` | Mon–Fri 9:40am ET | **ENABLED** — places real trades (live since 2026-06-28). |
| **Cloud Brain (LIVE, PM)** | `trig_013DVtkwfVswcdxdQ59QWEqC` | Mon–Fri 3:45pm ET | **ENABLED** — second daily run (added 2026-07-01) so swing/pairs can react intra-day before the close; same prompt, notifications prefixed `RH LIVE PM`. |
| Pair Scout | `trig_01RF4emscfykPKgba1Adcjaj` | Mon 8:05am ET | Pair candidates + sector trend → push + Drive (`pair_scout_latest.txt`). |
| Trade Review | `trig_01T669GazXXPoWNijRGeowGw` | Fri 5:08pm ET | Hindsight scorecard → push + Drive (`trade_review_latest.txt`). |
| Dashboard Refresh | `trig_019hbuAg3ij4oPZAFh4xbt81` | Daily 6:05pm ET | Rebuilds dashboard (account + recs) → Drive (`bot_dashboard_latest.html`); persists `scope_prev.json` for day-over-day diffs. |
| **Damian - market scan** | `trig_01Ds7CYFws1XKHeJU4m1ZXXf` | Mon-Fri 7:20am CT | **DISABLED** - research-only market-wide stock scan (fwd P/E + earnings + macro). Places NO orders - its Robinhood connector is locked by `permitted_tools` to 10 READ-ONLY tools, so no order tool is even reachable. |
| Cloud Brain (DRY RUN) | `trig_01D42gNNUFWG3Ykw1CH5qafs` | Mon–Fri 9:40am ET | **Disabled** — rehearsal (decide + notify, no trades); re-enable to test before risky changes. |

All clone the repo, `pip install pandas numpy yfinance plotly`, pull data from the
Robinhood MCP, and have the **Robinhood-trading** + **Google-Drive** connectors attached.

**Kill switches:** disable the routine at claude.ai/code/routines/`<id>`, OR disconnect the
Robinhood agent in the Robinhood app, OR ask Claude to disable it.

---

## How it trades unattended (the data + state flow)
1. Cloud routine clones the repo (read-only) and installs deps.
2. Loads prior **state** from Google Drive file `robinhood_live_state.json`.
3. Pulls **prices** via Robinhood `get_equity_historicals` (NOT yfinance — sandbox blocks Yahoo)
   for SPY + QQQ + pair tickers + every `tank.json` `watch` symbol → `data/mcp_prices.json`.
4. Reads live **cash + account_value + positions** via `get_portfolio` / `get_equity_positions`.
5. Runs `python cloud_decide.py` → `data/intended_orders.json` (+ `updated_state.json`, and
   **appends one line to `data/bot_journal.jsonl`** — the durable run history).
6. For each intended order: `review_equity_order` → `place_equity_order` (fresh `ref_id`).
7. Saves updated state back to Drive; pushes a notification.

**Recording (durable history):** every `cloud_decide` run appends a JSON line to
`data/bot_journal.jsonl` (never overwritten): timestamp, as-of date, bankroll, cash before/after,
the decision `notes`, and the `intended_orders` (source/symbol/side/amount/reason/`ref_id`).
**Drive round-trip WIRED (2026-07-09):** both LIVE routines (`trig_01Y4…` 9:40am, `trig_013D…`
3:45pm) now **download `robinhood_bot_journal.jsonl` from Drive → `data/bot_journal.jsonl` (step 2b)**
before `cloud_decide` appends this run's line, and **upload it back to Drive** on the no-orders path
(step 6) and the all-placed-success path (step 8). Drive file: `robinhood_bot_journal.jsonl` (in the
shared-drive root; the connector can only create, so dated duplicates accumulate — routine loads the
MOST-RECENTLY-MODIFIED, same as state). First copy appears after the next LIVE run.
_Still optional/nice-to-have:_ append a second line per order with the CONFIRMED `place_equity_order`
id/fill so the journal records what actually filled, not just intent (currently intent only).

**Caps enforced:** `cloud_decide` drops buys exceeding `min(cash, 25%-of-account)`; the live
routine adds a $150 absolute backstop. (The old **SPY base-buy guard** is now a vestigial no-op —
the weekly-DCA sleeve it protected was retired 2026-08-15; tank orders never carry that reason.)

---

## Common workflows

**Add a pair (the expansion loop):** read the weekly Scout report's **ADD-CANDIDATE** list
(cointegrated + profitable + not yet traded). To add: append `{ "a": "X", "b": "Y" }` to
`pairs.json` → `pairs`, `git push`. The live routine trades it next run. (Also add the tickers
to a `find_pairs.UNIVERSE` group if not already there so the scout keeps watching them.)

**Adjust a sleeve size or %:** edit `spy_accumulate.json` → `_bot_allocation`
(`tank_pct` / `pairs_pct` / `swing_pct`) and/or the per-strategy dollar knobs (tank `unit_dollars` /
`dd_ladder` / `max_names` / `backstop_dollars` in `tank.json`, pairs `capital_per_leg`, swing `capital`),
then `git push`. Bankroll auto-tracks real account value, so deposits grow everything — don't hardcode totals.

**Backtest before changing anything live:**
- Pairs: `python find_pairs.py` (discovery) or `pairbot.backtest_pair`.
- Tank: `python tank.py` (local dry-run readout of what it would buy/trim today).
- Swing: `python spy_wtd.py` (compares variants; tune in `swing.json`/`spy.json`).

**Enable / disable / run a routine:** `RemoteTrigger {action:"update", trigger_id, body:{enabled:true|false}}`
or `{action:"run", trigger_id}`. Always **verify with the DRY RUN** before enabling LIVE.

**Read the reports:** Scout = what to add. Trade Review = how trades did (entry timing,
vs-SPY). Improvement = (signal from reports) + (this skill's rules for changing safely).

---

## Known gotchas (hard-won — read before debugging)
- **Cloud sandbox blocks yfinance/Yahoo.** Cloud code must get prices from the Robinhood MCP
  (`get_equity_historicals`), never yfinance. `cloud_decide.py`/`scout_pairs.py` are built for this.
- **`get_equity_historicals` payloads are huge.** In a routine, save raw to a file and extract
  `{date, close}` with a script — never read the full payload into context.
- **OAuth connector tokens EXPIRE** (Google Drive token expired once → silent skipped upload; confirmed 2026-06-28). **The real limit on "computer-off"** — applies to the **Robinhood** connector too (if it lapses, the live trader silently can't trade). **To refresh when the claude.ai UI shows no "reconnect":** revoke Claude at **myaccount.google.com/connections**, then reconnect Google Drive at claude.ai (pick the right Google account — files go *there*). Reconnecting restored Drive read+write 2026-06-28.
- **The repo is read-only to routines** — handled via `.gitignore` (every routine output `data/*.json,*.csv,*.txt,*.html` is ignored, so a routine has nothing to commit → nothing to push). A routine DID push once (an un-ignored report) before this fix. Don't grant the Claude GitHub app write to the repo.
- **Don't rely on Drive for trade correctness.** Prefer reconstructing critical state (open
  positions, weekly base-buy done?) from Robinhood `get_equity_positions` + `get_equity_orders`.
- **Fractional/dollar orders are market + regular-hours only**, ≤6 decimals, no fractional shorts;
  placed after-hours they queue to the next open.
- **Account number is not committed** to the repo (read from `live_state.json` / `$ROBINHOOD_ACCOUNT`).

## Status / open items (update as we go)
- **LIVE since 2026-06-28** — first real autonomous run Mon 2026-06-29 9:40am ET. Drive read+write confirmed working; the dashboard refreshes daily.
- **TANK sleeve REPLACED the SPY weekly-DCA (2026-08-15)** — allocation → **tank 40 / pairs 35 / swing 25**. `cloud_decide` runs `tank.decide` (SPY-DCA `decide_spy` removed). All three routines (LIVE AM, LIVE PM, DRY-RUN) updated to fetch the tank `watch` list + persist the tank ledger. DRY-RUN validated in-cloud before the first live tank run. Hardening TODO: tank ledger is loosely reconciled (drops positions with ~0 real shares; a cash_guard-dropped buy self-heals next run) — consider deriving units from real shares (full RH-as-truth).
- Email delivery from routines unverified — reports go via **push + Google Drive**; connect a Gmail connector for real inbox email.
- **Pair expansion paused this week** — all current ADD-candidates are energy (long-into-a-falling-sector); waiting for a cointegrated candidate in a sector OK to be long. Widen scope by editing `find_pairs.UNIVERSE`.
- Swing sleeve = **20% (~$32)** (raised from 10% on 2026-07-09, funded from accumulator 50→40%); base+ladder, rolling anchor, grows with the account.
- **Journal Drive-persistence WIRED (2026-07-09)** — both LIVE routines download/upload `robinhood_bot_journal.jsonl` (steps 2b/6/8); first Drive copy appears after the next LIVE run. Optional next: log CONFIRMED fills (order id) per order, not just intent.
- **Ladder step-tracking is trusted from the saved ledger, only loosely reconciled** — `decide_swing` checks base-established vs shares-exist, NOT exact `steps`/`trade_shares` vs real QQQ qty. Hardening idea: derive `steps` from the real share count each run (full Robinhood-as-source-of-truth) so a missed/partial fill can't drift the ladder.
- Optional next: **Robinhood-as-source-of-truth** state so Drive is never load-bearing for trade correctness; a sector-trend *filter* (vs the current flag) in the live pair logic.
