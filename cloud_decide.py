"""
cloud_decide.py  --  data-agnostic decision brain for COMPUTER-OFF (cloud) trading
==================================================================================
This is the piece that lets the bot trade with your PC OFF. A cloud routine
(Anthropic-hosted, scheduled) can reach the Robinhood MCP but CANNOT use yfinance
(the sandbox blocks Yahoo) and CANNOT see your Desktop files. So this script:

  * gets NO data itself -- it reads prices the cloud agent already pulled from the
    Robinhood MCP (get_equity_historicals) and dropped into data/mcp_prices.json
  * reuses the EXACT same decision logic as live.py / live_spy.py (it imports their
    pure decide() functions + pairbot.compute_spread + spy_accumulate signals), so
    the orders it proposes match what your local scripts would propose
  * reads account state (cash + open positions + SPY ledger) from data/live_state.json
  * prints a JSON list of INTENDED ORDERS and writes data/intended_orders.json

It NEVER touches the broker. Execution is the cloud agent's job: for each intended
order it calls review_equity_order -> place_equity_order using the ref_id here.

INPUT FILES (the cloud agent builds these from MCP calls):
  data/mcp_prices.json  {ticker: [{"date":"YYYY-MM-DD","close":float}, ...], ...}
  data/live_state.json  {
      "cash": float,                         # from get_portfolio buying_power
      "account_number": "<your agentic account number>",
      "pairs_positions": { <positions.json shape> },
      "spy": { <spy_positions.json shape> }, # core/sleeve ledger carried between runs
      "shares": { ticker: float, ... }       # real shares held (from get_equity_positions)
  }

  python cloud_decide.py        # decide; prints + writes intended_orders.json
"""

import datetime as dt
import json
import os
import uuid

import numpy as np
import pandas as pd

import pairbot
import allocation
import live                      # reuse live.decide (pairs) -- pure function
import spy_wtd                   # swing engine (base + z-ladder)
import position_guard            # restores/adopts held shares the ledger lost
import tank                      # TANK accumulator — replaced the retired SPY weekly-DCA sleeve (2026-08-15)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = pairbot.DATA_DIR
PRICES_FILE = os.path.join(DATA, "mcp_prices.json")
STATE_FILE = os.path.join(DATA, "live_state.json")
OUT_FILE = os.path.join(DATA, "intended_orders.json")
JOURNAL_FILE = os.path.join(DATA, "bot_journal.jsonl")   # append-only run history
SWING_CFG_FILE = os.path.join(HERE, "swing.json")
# Optional: written by the routine before cloud_decide runs (get_equity_quotes midpoints).
# If missing, the intraday-recovery guard is silently skipped.
SPOT_FILES = [os.path.join(DATA, n) for n in ("spot.json", "spot_quotes.json")]   # routines write spot.json

# Orders placed while the market is shut sit QUEUED and do not show up as shares until the next open
# (a holiday weekend is 4 days). For this long, trust the ledger over the share count; otherwise the
# row looks stale, gets reset, and the same buy is placed again (6x TSLA/QCOM on 2026-09-29).
PENDING_DAYS = 5


def is_pending(iso_date, today=None):
    if not iso_date:
        return False
    return 0 <= ((today or dt.date.today()) - dt.date.fromisoformat(iso_date)).days < PENDING_DAYS


def append_journal(result):
    """Append ONE line per run to bot_journal.jsonl (never overwritten), so there
    is a durable record of what the bot decided/ordered each run. `intended_orders`
    are the orders handed to the executor; the routine should also append the
    CONFIRMED fills (with broker order ids) after placing them -- see SKILL.md.
    Returns the entry written."""
    entry = {
        "logged_at": dt.datetime.now().isoformat(timespec="seconds"),
        "as_of": result.get("as_of"),
        "bankroll": result.get("bankroll"),
        "cash_before": result.get("cash_before"),
        "cash_after_est": result.get("cash_after_est"),
        "notes": result.get("notes", []),
        "orders": [{"source": o.get("source"), "symbol": o.get("symbol"),
                    "side": o.get("side"),
                    "amount": o.get("dollar_amount") or o.get("quantity"),
                    "reason": o.get("reason"), "ref_id": o.get("ref_id")}
                   for o in result.get("intended_orders", [])],
        "dropped": len(result.get("dropped_orders", [])),
    }
    rec = result.get("records")          # ledger backup; only written when it changed (keeps the file small)
    if rec and rec != position_guard.last_snapshot(JOURNAL_FILE):
        entry["records"] = rec
    with open(JOURNAL_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


# ---------------------------------------------------------------------------
# Prices: build the SAME DataFrame shape pairbot.fetch_prices() returns, but
# from the MCP JSON instead of yfinance.
# ---------------------------------------------------------------------------
def prices_df(prices_json):
    cols = {}
    for ticker, bars in prices_json.items():
        s = pd.Series(
            {pd.Timestamp(b["date"]): float(b["close"]) for b in bars}
        ).sort_index()
        cols[ticker] = s
    df = pd.DataFrame(cols)
    df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    return df.dropna(how="all").ffill()


# ---------------------------------------------------------------------------
# Decide
# ---------------------------------------------------------------------------
def _pair_deployed(pair, pos):
    """$ currently in a pair's book = base + steps * step_dollars."""
    return (float(pair["capital_per_leg"])
            + int(pos.get("steps", 0)) * float(pair.get("step_dollars", 0)))


def decide_pairs(cfg, close, state, today, al):
    """Mirror live.main()'s pair loop for the base+ladder rotation. OPEN and ADD
    consume the pairs budget (gated); TRIM/SWAP free or recycle it. FIXED dollar
    steps -- the growing budget just lets more pairs ladder, it does NOT resize a
    step."""
    traded = cfg["pairs"]
    cfg_by_name = {p["name"]: p for p in traded}
    positions = state.get("pairs_positions", {})
    pairs_budget = al["pairs_budget"]
    deployed = sum(_pair_deployed(cfg_by_name[nm], pos)
                   for nm, pos in positions.items() if nm in cfg_by_name)
    max_positions = cfg.get("max_positions")
    open_slots = (max_positions - len(positions)) if max_positions is not None else None

    orders, notes = [], []
    for pair in traded:
        try:
            z = float(pairbot.compute_spread(close, pair)["z"].dropna().iloc[-1])
        except (KeyError, IndexError):
            notes.append(f"{pair['name']}: no data — skipped")
            continue
        prev = positions.get(pair["name"])
        if prev and prev.get("waiting"):          # first leg sold; money is reserved for the other leg
            fresh = live.decide(pair, z, None, today)      # a real signal beats the plan
            d = fresh["direction"] if fresh else prev["direction"]
            tkr = pair["a"] if d == 1 else pair["b"]
            usd = float(pair["capital_per_leg"]) if fresh else float(prev["dollars"])
            notes.append(f"{pair['name']}: z={z:+.2f} -> OPEN {tkr} ${usd:.2f} (other leg after selling the first)")
            orders.append({"pair": pair["name"], "action": "OPEN", "direction": d, "z": round(z, 2), "steps": 0,
                           "runner": not fresh, "reason": "move into the other leg",
                           "legs": [{"ticker": tkr, "side": "BUY", "dollars": usd}]})
            continue                              # slot and budget were already counted via `positions`
        if prev and prev.get("runner") and (-z if prev["direction"] == 1 else z) >= pair["entry_z"]:
            prev["runner"] = False                # now genuinely cheap -> back to normal rules
        order = live.decide(pair, z, prev, today)
        if order is None:
            notes.append(f"{pair['name']}: z={z:+.2f} no action")
            continue
        act = order["action"]
        buy_cost = sum(l["dollars"] for l in order["legs"]
                       if l["side"] == "BUY" and "dollars" in l)
        if act == "OPEN" and open_slots is not None and open_slots <= 0:
            notes.append(f"{pair['name']}: OPEN skipped (at max {max_positions})")
            continue
        if act in ("OPEN", "ADD") and deployed + buy_cost > pairs_budget:
            notes.append(f"{pair['name']}: {act} skipped (over ${pairs_budget:.0f} pairs budget)")
            continue
        notes.append(f"{pair['name']}: z={z:+.2f} -> {act} ({order['reason']})")
        orders.append(order)
        if act == "OPEN":
            if open_slots is not None:
                open_slots -= 1
            deployed += buy_cost
        elif act == "ADD":
            deployed += buy_cost
        elif act == "TRIM":
            freed = (int(prev.get("steps", 0)) - int(order["steps"])) * float(pair.get("step_dollars", 0))
            deployed -= max(0.0, freed)
        elif act == "CLOSE":
            if not order.get("next_leg"):         # moving to the other leg keeps its slot and budget
                deployed -= _pair_deployed(pair, prev or {})
                if open_slots is not None:
                    open_slots += 1
        elif act == "SWAP":
            deployed += float(pair["capital_per_leg"]) - _pair_deployed(pair, prev or {})
    return orders, notes


def decide_swing(cfg_swing, close, state, al):
    """Base+ladder swing sleeve on its own symbol (e.g. QQQ): always hold a base
    long, then ADD on weekly dips / TRIM on weekly rips AROUND it (never selling
    the base). Sized to the swing budget. Returns (orders, price, notes)."""
    sym = cfg_swing["symbol"]
    if sym not in close.columns:
        return [], None, [f"swing {sym}: no data — skipped"]
    px = close[sym].dropna()
    wf = spy_wtd.swing_frame(cfg_swing, px)
    price = float(px.iloc[-1])
    notes = []

    # Robinhood is the source of truth: reconcile the ledger against REAL shares.
    # Mutates `state` so the reconciliation is persisted via updated_state.json.
    real_q = float(state.get("shares", {}).get(sym) or 0.0)
    sw = state.get("swing", {}) or {}
    if sw.get("base_established") and real_q <= 0 and not is_pending(sw.get("base_date")):
        # ledger thinks we hold a base but the account is empty -> stale; drop it
        # so the base gets re-established this run instead of wedging.
        notes.append(f"swing {sym}: ledger holds a base but account has no {sym} "
                     f"-- stale, reset (will re-establish the base)")
        state["swing"] = sw = {}
    elif not sw.get("base_established") and real_q > 0:
        # untracked {sym} already in the account -> adopt it AS the base (no
        # double-buy); the ladder then trades around it.
        sw = {"base_shares": round(real_q, spy_wtd.SHARE_DECIMALS), "trade_shares": 0.0,
              "trade_basis": 0.0, "steps": 0, "base_established": True,
              "last_action_date": None}
        state["swing"] = sw
        notes.append(f"swing {sym}: adopted existing {real_q:.6f} {sym} as the base "
                     f"(now trading around it)")

    budget = al.get("swing_budget", 0)

    # RECONCILE the ladder step-count from REAL shares (Robinhood = source of truth). The ledger's
    # optimistic post-trade state can drift ABOVE reality if an add was capped/dropped and never
    # filled -- leaving steps pinned at 'full' so the ladder thinks it's maxed and stops buying dips
    # (the exact bug that made it sit out a QQQ selloff). Derive the TRUE step count from the real
    # trade shares (real_q - base) each run so any drift self-heals and dip-buying can never wedge.
    if sw.get("base_established") and real_q > 0 and price > 0:
        _base_pct = float(cfg_swing.get("base_pct", 0.25))
        _n_steps = int(cfg_swing.get("n_steps", 3))
        _step_dollars = (budget * (1 - _base_pct) / _n_steps) if _n_steps else 0.0
        _step_sh = (_step_dollars / price) if _step_dollars > 0 else 0.0
        _base_sh = float(sw.get("base_shares", 0.0) or 0.0)
        _actual_trade_sh = max(0.0, real_q - _base_sh)
        _actual_steps = int(round(_actual_trade_sh / _step_sh)) if _step_sh > 0 else 0
        _actual_steps = max(0, min(_n_steps, _actual_steps))
        _old_steps = int(sw.get("steps", 0))
        _queued = is_pending(sw.get("last_action_date")) and _actual_trade_sh < float(sw.get("trade_shares", 0.0) or 0.0)
        if _queued:
            pass                                      # an ADD may still be queued -- keep its steps
        elif _actual_steps != _old_steps or abs(_actual_trade_sh - float(sw.get("trade_shares", 0.0) or 0.0)) > 1e-4:
            notes.append(f"swing {sym}: reconciled steps {_old_steps}->{_actual_steps} from real "
                         f"{real_q:.6f} sh (ledger drift corrected)")
            sw["trade_shares"] = round(_actual_trade_sh, spy_wtd.SHARE_DECIMALS)
            sw["steps"] = _actual_steps
            sw["trade_basis"] = round(_actual_trade_sh * price, 2)   # true basis unknown post-hoc; approx at current px
            state["swing"] = sw

    orders = spy_wtd.swing_ladder_decide(cfg_swing, wf, sw, budget)
    zlast = float(wf["z"].iloc[-1]) if not np.isnan(wf["z"].iloc[-1]) else float("nan")
    if orders:
        notes.append(f"swing {sym} z={zlast:+.2f} -> {orders[0]['action']} ({orders[0]['reason']})")
    else:
        held = f"base+{int(sw.get('steps', 0))} step(s)" if sw.get("base_established") else "flat"
        notes.append(f"swing {sym} z={zlast:+.2f} ({held}) -> no action")
    return orders, price, notes


# ---------------------------------------------------------------------------
# Turn internal decisions into broker-ready intended orders (dollar/share sized)
# ---------------------------------------------------------------------------
def pair_shares(symbol, pair_name, state):
    """Shares of `symbol` that belong to THIS pair: what the account holds, minus tank's own tranche,
    split by dollars with any other pair holding the same ticker (e.g. GS in C/GS and GS/MS).
    Without this a pair exit would also sell tank's NVDA."""
    q = float((state.get("shares") or {}).get(symbol) or 0.0)
    q -= float(((state.get("tank") or {}).get("positions") or {}).get(symbol, {}).get("shares") or 0.0)
    cfg = {p["name"]: p for p in pairbot.load_config()["pairs"]}
    held = {nm: _pair_deployed(cfg[nm], pos) for nm, pos in (state.get("pairs_positions") or {}).items()
            if nm in cfg and not pos.get("waiting") and symbol == (cfg[nm]["a"] if pos.get("direction") == 1 else cfg[nm]["b"])}
    if pair_name in held and len(held) > 1:
        q *= held[pair_name] / sum(held.values())
    return max(0.0, q)


def to_broker_orders(pair_orders, tank_orders, swing_orders, swing_symbol, state, account):
    shares = state.get("shares", {})
    out = []

    # --- pairs (long_only: legs are BUY $ / SELL $) ---
    for o in pair_orders:
        # A SWAP's two legs share a group id so cash_guard can keep them atomic
        # (never place the SELL if the paired BUY can't be funded).
        group = str(uuid.uuid4()) if o["action"] == "SWAP" else None
        for leg in o["legs"]:
            base = {"ref_id": str(uuid.uuid4()), "source": "pairs", "group": group,
                    "pair": o["pair"], "reason": f"{o['action']}:{o['reason']}",
                    "account_number": account, "symbol": leg["ticker"], "type": "market"}
            if leg["side"] == "BUY":
                out.append({**base, "side": "buy", "dollar_amount": f"{leg['dollars']:.2f}"})
            elif leg["side"] == "SELL":
                q = pair_shares(leg["ticker"], o["pair"], state)
                if leg.get("trim_fraction") is not None:
                    # TRIM: sell a FRACTION of the real held shares (never the base)
                    sell = {**base, "side": "sell"}
                    if q:
                        sell["quantity"] = f"{float(q) * float(leg['trim_fraction']):.6f}"
                    else:
                        sell["note"] = "TRIM skipped: no real shares to size against"
                    out.append(sell)
                else:
                    # SWAP/close: sell the FULL real position of this ticker
                    sell = {**base, "side": "sell"}
                    if q:
                        sell["quantity"] = f"{float(q):.6f}"
                    else:
                        sell["note"] = "sell skipped: no real shares belong to this pair"
                    out.append(sell)
            else:
                out.append({**base, "side": leg["side"].lower(), "note": "SHORT/COVER unsupported in cash acct"})

    # --- TANK accumulator (buy tanks / trim bounces / melt-ice-cube core buy) ---
    for o in tank_orders:
        base = {"ref_id": str(uuid.uuid4()), "source": "tank",
                "reason": o["reason"], "account_number": account,
                "symbol": o["symbol"], "type": "market"}
        if o["side"] == "BUY":         # tank buy or backstop core buy -> dollar-sized
            out.append({**base, "side": "buy", "dollar_amount": f"{o['dollars']:.2f}"})
        elif o["side"] == "SELL":      # bounce TRIM -> sell the tranche, capped to REAL shares
            real = float(shares.get(o["symbol"]) or 0.0)
            qty = min(float(o["shares"]), real)
            if qty > 1e-6:
                out.append({**base, "side": "sell", "quantity": f"{qty:.6f}"})
            else:
                out.append({**base, "side": "sell", "note": "TRIM skipped: no real shares to size against"})

    # --- swing sleeve (base + ladder on swing_symbol, e.g. QQQ) ---
    for o in swing_orders:
        base = {"ref_id": str(uuid.uuid4()), "source": "swing",
                "reason": o["reason"], "account_number": account,
                "symbol": swing_symbol, "type": "market"}
        if o["side"] == "BUY":                   # BASE_BUY / ADD -> dollar-sized buy
            out.append({**base, "side": "buy", "dollar_amount": f"{o['dollars']:.2f}"})
        elif o["side"] == "SELL":                # TRIM one step -> sell a SPECIFIC qty
            # NOT sell_full_position: the base is a protected floor and must never
            # be sold. Only the trimmed step quantity goes out.
            out.append({**base, "side": "sell", "quantity": f"{o['shares']:.6f}"})
    # a sell with nothing behind it is not an order -- never hand it to the executor
    return [o for o in out if o.get("quantity") or o.get("dollar_amount")]


def cash_guard(orders, cash):
    """Drop buys that don't fit remaining real cash (most-conservative). If a
    dropped buy belongs to a SWAP group, drop that group's SELL too, so a
    rotation can never half-execute (sell a leg without its paired buy). Relies
    on the BUY leg being listed before the SELL leg (buy-first ordering)."""
    kept, dropped, remaining = [], [], float(cash)
    dropped_groups = set()
    for o in orders:
        grp = o.get("group")
        if grp and grp in dropped_groups:
            dropped.append({**o, "dropped_reason": "swap aborted (paired buy unfunded)"})
            continue
        if o["side"] == "buy":
            amt = float(o.get("dollar_amount", 0))
            if amt > remaining + 1e-9:
                dropped.append({**o, "dropped_reason": f"insufficient cash (${remaining:.2f} left)"})
                if grp:
                    dropped_groups.add(grp)
                continue
            remaining -= amt
        kept.append(o)
    return kept, dropped, remaining


def reconcile_tank(positions, shares, min_dollars=1.0, today=None):
    """Shrink tank ledger rows to the shares the account REALLY holds (Robinhood =
    source of truth) and drop rows with no meaningful holding left. The old check
    only caught ~zero shares, so leftover dust kept a phantom position (and its
    max_names slot) alive. Mutates `positions`; returns notes."""
    notes = []
    for sym in list(positions):
        p = positions[sym]
        if is_pending(p.get("last_action_date"), today):
            continue                                  # a just-placed buy may still be queued
        real = float(shares.get(sym) or 0.0)
        led = float(p.get("shares") or 0.0)
        px = float(p.get("entry_px") or 0.0)
        if real <= 1e-6 or (px > 0 and real * px < min_dollars):
            positions.pop(sym)
            notes.append(f"tank {sym}: ledger held but account has none/dust -> reset")
        elif led > real * 1.02:
            k = real / led
            p["shares"] = real
            p["basis"] = round(float(p.get("basis") or 0.0) * k, 2)
            p["units"] = max(1, round(int(p.get("units", 1)) * k))
            notes.append(f"tank {sym}: ledger {led:.6f} sh > account {real:.6f} -> corrected")
    return notes


def undo_dropped_tank(led, before, dropped):
    """A tank BUY that was dropped never reached the broker, so put that symbol's
    ledger row back the way it was before tank.decide() booked it."""
    syms = {o["symbol"] for o in dropped
            if o.get("source") == "tank" and o.get("side") == "buy"
            and not str(o.get("dropped_reason", "")).startswith("dedup")}
    for sym in syms:
        old = before.get("positions", {}).get(sym)
        if old is None:
            led["positions"].pop(sym, None)
        else:
            led["positions"][sym] = old
    return syms


def main():
    with open(PRICES_FILE) as f:
        prices_json = json.load(f)
    with open(STATE_FILE) as f:
        state = json.load(f)

    account = state.get("account_number") or os.environ.get("ROBINHOOD_ACCOUNT")
    if not account:
        raise SystemExit("No account_number in live_state.json and ROBINHOOD_ACCOUNT not set.")
    if os.path.exists(OUT_FILE):
        os.remove(OUT_FILE)               # an aborted run must never leave stale orders behind
    position_guard.check_shares(state)
    close = prices_df(prices_json)
    today = dt.date.today()

    # INTRADAY runs (30-min cadence, env CC_INTRADAY=1) run the fast opportunistic TANK sleeve only
    # — which includes SPY/QQQ — and SKIP pairs + swing. Pairs/swing stay on the twice-daily full
    # runs (they're slower by design). The tank's own cooldown_days + max_names + the per-run cash
    # cap below prevent the 30-min cadence from over-trading.
    intraday = os.environ.get("CC_INTRADAY") == "1"

    cfg_pairs = pairbot.load_config()
    cfg_tank = tank.load_config()
    with open(SWING_CFG_FILE) as f:
        cfg_swing = json.load(f)

    spot_quotes = {}
    spot_file = next((p for p in SPOT_FILES if os.path.exists(p)), None)
    if spot_file:
        with open(spot_file) as f:
            spot_quotes = {s: float(v) for s, v in json.load(f).items() if v}

    # Bankroll = REAL account value when provided (so weekly deposits + gains grow
    # every sleeve AND the per-run cap automatically); else the static config.
    bankroll = float(state.get("account_value") or allocation.load_allocation()["total"])
    al = allocation.load_allocation(bankroll)
    max_run_spend = min(round(0.25 * bankroll, 2), 150.0)   # 25% of account, hard ceiling $150

    # Reconcile pairs ledger against REAL shares (Robinhood = source of truth):
    # if we think we hold a leg but the account has ~none of that ticker, drop
    # the stale position so this run re-enters cleanly instead of wedging.
    _shares = state.get("shares", {})
    guard_notes = position_guard.restore(
        state, {c: float(close[c].dropna().iloc[-1]) for c in close.columns if close[c].notna().any()},
        cfg_tank, cfg_pairs, cfg_swing["symbol"], today,
        position_guard.last_snapshot(JOURNAL_FILE), intraday)
    if not intraday:
        _cfgmap = {p["name"]: p for p in cfg_pairs["pairs"]}
        recon_notes = []
        for _nm, _p in list(state.get("pairs_positions", {}).items()):
            _cf = _cfgmap.get(_nm)
            if not _cf:
                continue
            _held = _cf["a"] if _p.get("direction") == +1 else _cf["b"]
            if _p.get("waiting"):                 # nothing held yet by design; give up after 10 days
                if (today - dt.date.fromisoformat(_p["last_action_date"])).days >= 10:
                    state["pairs_positions"].pop(_nm, None)
                    recon_notes.append(f"{_nm}: could not fund {_held} for 10 days -> flat")
                continue
            if float(_shares.get(_held) or 0.0) <= 1e-6 and not is_pending(_p.get("last_action_date"), today):
                state["pairs_positions"].pop(_nm, None)
                recon_notes.append(f"{_nm}: ledger held {_held} but account has none -> reset to flat")

        pair_orders, pair_notes = decide_pairs(cfg_pairs, close, state, today, al)
        pair_notes = recon_notes + pair_notes
    else:
        pair_orders, pair_notes = [], ["intraday run — pairs skipped (twice-daily run handles pairs)"]

    # TANK reconciliation (Robinhood = source of truth): drop a tank position the account no longer
    # actually holds so a stale ledger can't phantom-trim or wedge. A buy dropped by cash_guard also
    # self-heals here next run (no real shares -> position reset).
    _tank_pos = state.setdefault("tank", {"positions": {}, "last_buy_date": None}).setdefault("positions", {})
    tank_recon = reconcile_tank(_tank_pos, _shares, today=today)
    tank_before = json.loads(json.dumps(state["tank"]))
    tank_orders, tank_notes, tank_led = tank.decide(cfg_tank, close, state, al["tank_budget"], today, spot=spot_quotes)
    tank_notes = tank_recon + tank_notes

    if not intraday:
        swing_orders, swing_price, swing_notes = decide_swing(cfg_swing, close, state, al)
    else:
        swing_orders, swing_price, swing_notes = [], None, ["intraday run — swing skipped (twice-daily run handles swing)"]

    broker = to_broker_orders(pair_orders, tank_orders, swing_orders, cfg_swing["symbol"], state, account)
    # Money from a pair sale is spoken for: daytime tank runs must not spend it first. (On full runs the
    # pair buy is ahead of tank in the list, so it is funded first anyway.)
    reserved = sum(float(p.get("dollars") or 0) for p in state.get("pairs_positions", {}).values()
                   if p.get("waiting")) if intraday else 0.0
    broker, dropped, cash_left = cash_guard(broker, min(max(0.0, float(state.get("cash", 0)) - reserved), max_run_spend))

    # Dedup: if state didn't persist between the AM and PM runs, both runs can fire
    # a first-unit BUY for the same symbol (they each see held_u=0). Keep the first
    # occurrence; drop extras so we never place 2–4 identical orders in one batch.
    _seen, _deduped, _dedup_dropped = set(), [], []
    for _o in broker:
        if _o.get("source") == "pairs":
            _key = (_o.get("source"), _o.get("pair"), _o.get("symbol"), _o.get("side"))
        else:
            _key = (_o.get("source"), _o.get("symbol"), _o.get("side"))
        if _key not in _seen:
            _seen.add(_key)
            _deduped.append(_o)
        else:
            _dedup_dropped.append({**_o, "dropped_reason": f"dedup: duplicate {_o.get('source')} {_o.get('symbol')} {_o.get('side')} in single run"})
    if _dedup_dropped:
        dropped = dropped + _dedup_dropped
    broker = _deduped

    # Pairs whose order was (partially) dropped for cash must NOT update the
    # optimistic ledger below -- otherwise a swap that never placed would record
    # us into the new leg and poison next run (the classic stale-state bug).
    dropped_pairs = {o.get("pair") for o in dropped if o.get("source") == "pairs"}

    # Optimistic post-trade state (assumes the market orders fill) so the live
    # routine can persist an accurate ledger AFTER it confirms the places.
    import copy
    new_state = copy.deepcopy(state)
    undone = undo_dropped_tank(tank_led, tank_before, dropped)   # never book a buy that wasn't placed
    if undone and not any(o.get("source") == "tank" and o.get("side") == "buy" for o in broker):
        tank_led["last_buy_date"] = tank_before.get("last_buy_date")
    new_state["tank"] = tank_led
    pos = new_state.setdefault("pairs_positions", {})
    for o in pair_orders:
        if o["pair"] in dropped_pairs:
            continue                              # order didn't place -> don't move the ledger
        act = o["action"]
        if act in ("OPEN", "SWAP"):
            pos[o["pair"]] = {"direction": o["direction"], "entry_date": today.isoformat(),
                              "entry_z": o["z"], "steps": int(o.get("steps", 0)),
                              "last_action_date": today.isoformat()}
            if o.get("runner"):
                pos[o["pair"]]["runner"] = True
        elif act in ("ADD", "TRIM"):
            p = pos.get(o["pair"], {})
            p["steps"] = int(o.get("steps", p.get("steps", 0)))
            p["last_action_date"] = today.isoformat()
            pos[o["pair"]] = p
        elif act == "CLOSE":
            pos.pop(o["pair"], None)
            sold = next((b for b in broker if b.get("pair") == o["pair"] and b["side"] == "sell"), None)
            if o.get("next_leg") and sold:
                cap = float(next(p["capital_per_leg"] for p in cfg_pairs["pairs"] if p["name"] == o["pair"]))
                got = float(sold["quantity"]) * float(close[sold["symbol"]].dropna().iloc[-1])
                if got * 0.98 >= 1:
                    pos[o["pair"]] = {"direction": o["next_leg"], "waiting": True, "dollars": round(min(cap, got * 0.98), 2),
                                      "steps": 0, "entry_z": o["z"], "entry_date": today.isoformat(),
                                      "last_action_date": today.isoformat()}
    sw = new_state.setdefault("swing", {})
    swing_dropped = any(o.get("source") == "swing" for o in dropped)
    for o in swing_orders:
        if not swing_dropped:                         # never book an order that wasn't placed
            spy_wtd.apply_swing_ladder(o, sw, swing_price)
    # Remember sells too: until they fill the shares are still held and must not be re-adopted.
    sold = new_state["tank"].setdefault("recent_sells", {})
    sold.update({o["symbol"]: today.isoformat() for o in broker if o["side"] == "sell" and o.get("quantity")})
    new_state["tank"]["recent_sells"] = {s: d for s, d in sold.items() if is_pending(d, today)}
    with open(os.path.join(DATA, "updated_state.json"), "w") as f:
        json.dump(new_state, f, indent=2)

    result = {
        "as_of": str(close.index[-1].date()),
        "account_number": account,
        "bankroll": round(bankroll, 2),
        "max_run_spend": max_run_spend,
        "cash_before": state.get("cash"),
        "cash_after_est": round(cash_left, 2),
        "notes": guard_notes + tank_notes + pair_notes + swing_notes,
        "records": position_guard.snapshot(new_state),
        "intended_orders": broker,
        "dropped_orders": dropped,
    }
    with open(OUT_FILE, "w") as f:
        json.dump(result, f, indent=2)
    append_journal(result)                       # durable, append-only run history

    print(json.dumps(result, indent=2))
    print(f"\n[{len(broker)} intended order(s); {len(dropped)} dropped] -> {OUT_FILE}")
    print(f"[journal] appended run to {JOURNAL_FILE}")


if __name__ == "__main__":
    main()
