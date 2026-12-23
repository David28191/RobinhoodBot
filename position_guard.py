"""
position_guard.py -- never lose track of shares the account really holds.

Why: the ledger lives in one Drive file. When a run could not load it, it started blank and
saved the blank version (2026-10-28 wiped every sleeve), orphaning real shares with no exit.

restore() runs before any decision and, for shares the account HOLDS but the ledger lacks:
  1. puts back the row from the last snapshot in bot_journal.jsonl (a second, separate file);
  2. failing that, ADOPTS the shares: basis = avg cost if known else last price, and
     entry_date = today, so a re-adopted position is not instantly timed out or sold.
It only adds rows for shares that exist. Removing stale rows stays with reconcile_tank().
Pure stdlib; mutates `state`, returns notes.
"""
import datetime as dt
import json
import os

MIN_DOLLARS = 1.0          # ignore dust


def last_snapshot(journal_file):
    if not os.path.exists(journal_file):
        return {}
    with open(journal_file, encoding="utf-8") as f:
        for line in reversed(f.read().splitlines()):
            try:
                rec = json.loads(line).get("records")
            except (ValueError, AttributeError):
                continue
            if rec:
                return rec
    return {}


def snapshot(state):
    return json.loads(json.dumps({k: state.get(k) or {} for k in ("pairs_positions", "swing", "tank")}))


def check_shares(state):
    """An empty positions fetch must stop the run, not look like 'everything was sold'."""
    held = any(float(q or 0) > 1e-6 for q in (state.get("shares") or {}).values())
    invested = float(state.get("account_value") or 0) - float(state.get("cash") or 0)
    if not held and invested > 5:
        raise SystemExit(f"ABORT: positions came back empty but ~${invested:.0f} is invested. "
                         "No orders; do NOT save state. Re-fetch get_equity_positions.")


def _leg(pair, pos):
    return pair["a"] if pos.get("direction") == 1 else pair["b"]


def restore(state, prices, cfg_tank, cfg_pairs, swing_symbol, today, snap=None, intraday=False):
    """prices: {sym: last close}."""
    snap, notes, iso = snap or {}, [], today.isoformat()
    shares = {s: float(q or 0) for s, q in (state.get("shares") or {}).items()}
    cost = state.get("avg_cost") or {}
    worth = lambda s: shares.get(s, 0) * float(prices.get(s) or 0)
    pairs = {p["name"]: p for p in cfg_pairs["pairs"]}
    if not state.get("pairs_positions"): state["pairs_positions"] = {}
    if not state.get("tank"): state["tank"] = {}
    pos, tk = state["pairs_positions"], state["tank"]
    rows = tk.setdefault("positions", {})
    st = snap.get("tank") or {}
    blank = not rows                       # blank ledger = a real wipe, not one odd row

    # sells placed in the last few days may still be queued: those shares are on their way out
    leaving = {s for s, d in (tk.get("recent_sells") or st.get("recent_sells") or {}).items()
               if 0 <= (today - dt.date.fromisoformat(d)).days < 5}
    if not tk.get("recent_sells"): tk["recent_sells"] = dict(st.get("recent_sells") or {})

    # --- 1. put back what the last snapshot knew about ---
    for nm, p in (snap.get("pairs_positions") or {}).items():
        if nm in pairs and nm not in pos and shares.get(_leg(pairs[nm], p), 0) > 1e-6:
            pos[nm] = dict(p); notes.append(f"GUARD: restored pair {nm} from journal")
    if not state.get("swing") and snap.get("swing") and shares.get(swing_symbol, 0) > 1e-6:
        state["swing"] = dict(snap["swing"]); notes.append("GUARD: restored swing from journal")
    # A symbol pairs already holds proves nothing about tank: those may be the pair's shares and
    # the snapshot row a buy that never filled. Only trust it after a full wipe.
    by_pairs = {_leg(pairs[nm], p) for nm, p in pos.items() if nm in pairs}
    for s, r in (st.get("positions") or {}).items():
        if s not in rows and worth(s) >= MIN_DOLLARS and (blank or s not in by_pairs):
            rows[s] = dict(r); notes.append(f"GUARD: restored tank {s} from journal")
    if not tk.get("last_buy_date"): tk["last_buy_date"] = st.get("last_buy_date")
    if not tk.get("cooldowns"): tk["cooldowns"] = dict(st.get("cooldowns") or {})

    # --- 2. adopt held shares that no record explains ---
    claimed = {_leg(pairs[nm], p) for nm, p in pos.items() if nm in pairs and not p.get("waiting")}
    core = set(cfg_tank["core"]) | {swing_symbol}
    unit = float(cfg_tank["unit_dollars"])
    max_u = max(u for _, u in cfg_tank["dd_ladder"]) + 1
    units = lambda basis: max(1, min(max_u, round(basis / unit)))
    for s in cfg_tank["watch"]:
        if s in core or s in claimed or s in leaving or worth(s) < MIN_DOLLARS: continue
        px, r = float(cost.get(s) or prices[s]), rows.get(s)
        if r is None:
            basis = round(shares[s] * px, 2)
            rows[s] = {"shares": shares[s], "basis": basis, "entry_px": px, "units": units(basis),
                       "entry_date": iso, "last_action_date": iso, "adopted": True}
            notes.append(f"GUARD: adopted untracked tank {s} {shares[s]:.6f} sh (${worth(s):.2f})")
        else:
            extra = shares[s] - float(r.get("shares") or 0)
            if extra * float(prices[s]) >= MIN_DOLLARS:
                r["basis"] = round(float(r.get("basis") or 0) + extra * px, 2)
                r["shares"], r["units"] = shares[s], units(r["basis"])
                notes.append(f"GUARD: tank {s} record raised to the {shares[s]:.6f} sh really held")
    if not intraday:                                   # pair tickers are only priced on full runs
        taken = core | claimed | set(rows) | leaving
        for nm, p in pairs.items():
            if nm in pos: continue
            for d, s in ((1, p["a"]), (-1, p["b"])):
                if s not in taken and worth(s) >= MIN_DOLLARS:
                    pos[nm] = {"direction": d, "entry_date": iso, "entry_z": 0.0, "steps": 0,
                               "last_action_date": iso, "adopted": True}
                    taken.add(s); notes.append(f"GUARD: adopted untracked pair {nm} (holding {s})")
                    break
        for s in shares:
            if s not in taken and worth(s) >= MIN_DOLLARS:
                notes.append(f"GUARD: WARNING {s} ${worth(s):.2f} is held but no strategy manages it")
    return notes
