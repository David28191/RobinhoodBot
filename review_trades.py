"""
review_trades.py  --  hindsight analysis of REAL fills ("did the strategy add value?")
=======================================================================================
Closes the learning loop: it takes the orders the bot actually got FILLED on and,
with the benefit of hindsight (later prices), scores each one:

  * unrealized/realized return since the fill
  * MAE  -- worst drawdown after entry (how far underwater it went)
  * MFE  -- best gain available after entry
  * entry timing vs the LOCAL low/high in the `window` trading days AFTER the fill
    ("did we buy near a short-term bottom, or did it keep dropping right after?")
  * for buys: a "patience cost" = how much cheaper the next-`window`-day low was
    (positive = we could have waited and paid less)

It also benchmarks the whole thing against a naive "put the same dollars into SPY
on the same day" alternative, so you can see if the timing/selection beat just
buying the index.

Data-agnostic like cloud_decide.py, so it can run in the cloud too:
  data/fills.json       [{ "symbol","side","dollars","qty","price","date","strategy"? }, ...]
                         (the agent builds this from Robinhood get_equity_orders,
                          placed_agent='agentic', state='filled')
  data/mcp_prices.json  {ticker:[{"date","close"},...], ...}  (incl. SPY for the benchmark)

  python review_trades.py [--window 10]

Output: console scorecard + data/trade_review.json. RESEARCH ONLY -- it suggests,
it does not place anything.
"""

import argparse
import json
import os

import numpy as np
import pandas as pd

import pairbot

DATA = pairbot.DATA_DIR
FILLS_FILE = os.path.join(DATA, "fills.json")
PRICES_FILE = os.path.join(DATA, "mcp_prices.json")
OUT_FILE = os.path.join(DATA, "trade_review.json")


def series_for(prices_json, ticker):
    bars = prices_json.get(ticker)
    if not bars:
        return None
    s = pd.Series({pd.Timestamp(b["date"]): float(b["close"]) for b in bars}).sort_index()
    return s


def score_fill(f, prices_json, spy, window):
    sym = f["symbol"]
    s = series_for(prices_json, sym)
    if s is None or s.empty:
        return {**f, "note": "no price data"}
    entry = float(f["price"])
    qty = float(f.get("qty") or (float(f["dollars"]) / entry))
    dollars = float(f.get("dollars") or qty * entry)
    sign = 1 if f["side"].lower() == "buy" else -1

    after = s[s.index > pd.Timestamp(f["date"])]
    now = float(s.iloc[-1])
    ret = (now / entry - 1) * sign
    pnl = qty * (now - entry) * sign

    win = after.iloc[:window] if len(after) else pd.Series(dtype=float)
    lo = float(win.min()) if len(win) else np.nan
    hi = float(win.max()) if len(win) else np.nan
    # MAE/MFE over the FULL post-entry path
    mae = (float(after.min()) / entry - 1) * sign if len(after) else np.nan   # worst
    mfe = (float(after.max()) / entry - 1) * sign if len(after) else np.nan   # best
    # patience cost for BUYS: how much cheaper the next-window low was
    patience = (entry / lo - 1) if (sign == 1 and not np.isnan(lo) and lo > 0) else np.nan

    # benchmark: same dollars into SPY on the same day
    bench = None
    if spy is not None and not spy.empty:
        spy_after = spy[spy.index >= pd.Timestamp(f["date"])]
        if len(spy_after):
            spy_entry = float(spy_after.iloc[0])
            spy_now = float(spy.iloc[-1])
            bench = (spy_now / spy_entry - 1)

    return {
        "date": f["date"], "symbol": sym, "side": f["side"], "strategy": f.get("strategy", "?"),
        "dollars": round(dollars, 2), "entry": round(entry, 4), "price_now": round(now, 4),
        "return_pct": round(ret * 100, 2), "pnl_$": round(pnl, 2),
        "MAE_pct": None if np.isnan(mae) else round(mae * 100, 2),
        "MFE_pct": None if np.isnan(mfe) else round(mfe * 100, 2),
        "patience_cost_pct": None if (patience is None or np.isnan(patience)) else round(patience * 100, 2),
        "spy_same_day_pct": None if bench is None else round(bench * 100, 2),
        "vs_spy_pct": None if bench is None else round((ret - bench) * 100, 2),
    }


def infer_sleeve(f):
    """Which strategy placed this fill. The routines only label fills 'agentic', so use the configs:
    pair tickers -> pairs, swing symbol -> swing, SPY -> core, everything else -> tank. A ticker in
    BOTH (NVDA) is pairs when the buy is a pair-sized order ($15 base / $10 step)."""
    given = str(f.get("strategy") or "").lower()
    if given and given not in ("agentic", "?"):
        return given
    here = os.path.dirname(os.path.abspath(__file__))
    cfg = lambda n: json.load(open(os.path.join(here, n), encoding="utf-8"))
    p, sym = cfg("pairs.json"), f["symbol"]
    if sym == cfg("swing.json")["symbol"]: return "swing"
    if sym == "SPY": return "core"
    if sym not in {x[k] for x in p["pairs"] for k in ("a", "b")}: return "tank"
    if sym not in cfg("tank.json")["watch"]: return "pairs"
    d = p["defaults"]
    if f["side"].lower() == "sell": return "pairs?"       # resolved by lots in ledger()
    return "pairs" if round(float(f.get("dollars") or 0), 2) in (d["capital_per_leg"], d["step_dollars"]) else "tank"


def ledger(fills, prices_json, spy):
    """TRUE P&L by average cost: realized on sells, unrealized on what is still held, next to the
    same cash flows put through SPY. (Scoring each fill on its own counted sold shares as still
    held and treated every sell as a short.)"""
    books, unmatched = {}, 0
    # buys first within a day; order across days by date
    for f in sorted(fills, key=lambda f: (f["date"], f["side"].lower() != "buy")):
        s = series_for(prices_json, f["symbol"])
        if s is None or s.empty: continue
        px = float(f["price"]); q = float(f.get("qty") or float(f["dollars"]) / px); sl = infer_sleeve(f)
        if sl == "pairs?":
            have = {k: books.get((k, f["symbol"]), {}).get("q", 0) for k in ("pairs", "tank")}
            can = [k for k in have if have[k] >= q * .98]      # only a sleeve that holds enough can sell it
            sl = min(can, key=lambda k: have[k] - q) if can else "pairs"
        b = books.setdefault((sl, f["symbol"]), dict(q=0., cost=0., bought=0., real=0., spy_q=0., spy_cash=0., wins=0, closes=0))
        at = spy[spy.index <= pd.Timestamp(f["date"])] if spy is not None else []
        spx = float(at.iloc[-1]) if len(at) else np.nan
        if f["side"].lower() == "buy":
            b["q"] += q; b["cost"] += q * px; b["bought"] += q * px
            b["spy_q"] += q * px / spx; b["spy_cash"] -= q * px
        else:
            m = min(q, b["q"])
            if m < q * .98: unmatched += 1          # bought before the fills window: basis unknown
            if m <= 0: continue
            basis = b["cost"] * m / b["q"]; got = m * px
            b["real"] += got - basis; b["cost"] -= basis; b["q"] -= m
            b["spy_q"] -= got / spx; b["spy_cash"] += got
            b["closes"] += 1; b["wins"] += got > basis
    out = {}
    for (sl, sym), b in books.items():
        now = float(series_for(prices_json, sym).iloc[-1])
        spy_now = float(spy.iloc[-1]) if spy is not None and len(spy) else np.nan
        row = {"symbol": sym, "bought": b["bought"], "realized": b["real"], "open": b["q"] * now - b["cost"],
               "held": b["q"] * now, "spy_equiv": b["spy_q"] * spy_now + b["spy_cash"], "closes": b["closes"], "wins": b["wins"]}
        out.setdefault(sl, []).append(row)
    table = {}
    for sl, rows in list(out.items()) + [("OVERALL", [r for v in out.values() for r in v])]:
        t = {k: sum(r[k] for r in rows) for k in ("bought", "realized", "open", "held", "spy_equiv", "closes", "wins")}
        t["pnl"] = t["realized"] + t["open"]
        t["return_pct"] = 100 * t["pnl"] / t["bought"] if t["bought"] else 0.0
        t["spy_pct"] = 100 * t["spy_equiv"] / t["bought"] if t["bought"] else 0.0
        t["edge_pct"] = t["return_pct"] - t["spy_pct"]
        table[sl] = {k: round(v, 2) for k, v in t.items()}
    names = sorted((r for v in out.values() for r in v), key=lambda r: r["realized"] + r["open"])
    return table, names, unmatched


def observations(rows):
    out = []
    buys = [r for r in rows if r["side"].lower() == "buy" and r.get("return_pct") is not None]
    if not buys:
        return ["No scored buys yet."]
    avg_ret = np.mean([r["return_pct"] for r in buys])
    win_rate = np.mean([1 if r["return_pct"] > 0 else 0 for r in buys]) * 100
    out.append(f"{len(buys)} buys scored: avg move since entry {avg_ret:+.2f}%, {win_rate:.0f}% above entry now.")
    pcs = [r["patience_cost_pct"] for r in buys if r.get("patience_cost_pct") is not None]
    if pcs:
        ap = np.mean(pcs)
        if ap > 0.5:
            out.append(f"Entries averaged {ap:.2f}% above the next-{'%d'%10}-day low — "
                       f"buying on slightly DEEPER dips (raise entry_z) may have paid less.")
        else:
            out.append(f"Entry timing was tight (avg only {ap:.2f}% above the local low).")
    vss = [r["vs_spy_pct"] for r in buys if r.get("vs_spy_pct") is not None]
    if vss:
        av = np.mean(vss)
        verb = "BEAT" if av > 0 else "TRAILED"
        out.append(f"On average these picks {verb} a same-day SPY buy by {abs(av):.2f}%.")
    return out


def main():
    ap = argparse.ArgumentParser(description="Hindsight trade review (research only).")
    ap.add_argument("--window", type=int, default=10, help="Trading days after a fill for local low/high.")
    args = ap.parse_args()

    with open(FILLS_FILE) as f:
        fills = json.load(f)
    with open(PRICES_FILE) as f:
        prices_json = json.load(f)
    spy = series_for(prices_json, "SPY")

    rows = [score_fill(f, prices_json, spy, args.window) for f in fills]
    scored = [r for r in rows if r.get("return_pct") is not None]
    table, names, unmatched = ledger([f for f in fills if f.get("price")], prices_json, spy)
    overall = table["OVERALL"]
    invested, total_pnl = overall["bought"], overall["pnl"]

    result = {
        "fills_reviewed": len(rows),
        "invested_$": invested,
        "pnl_$": total_pnl, "realized_$": overall["realized"], "unrealized_$": overall["open"],
        "edge_vs_spy_pct": overall["edge_pct"],
        "sleeves": table,                    # USE edge_pct HERE for per-sleeve / overall edge vs SPY
        "sells_without_known_buy": unmatched,
        "open_pnl_$": overall["open"],
        "open_return_pct": overall["return_pct"] if invested else None,
        "observations": observations(rows),
        "trades": rows,
    }
    with open(OUT_FILE, "w") as f:
        json.dump(result, f, indent=2)

    print("=== HINDSIGHT TRADE REVIEW ===")
    cols = ["date", "symbol", "side", "dollars", "entry", "price_now",
            "return_pct", "MAE_pct", "MFE_pct", "patience_cost_pct", "vs_spy_pct"]
    df = pd.DataFrame(rows)
    if not df.empty:
        for c in cols:
            if c not in df:
                df[c] = None
        print(df[cols].to_string(index=False))
    print("\n(The per-fill rows above show price moves SINCE each fill. Sell rows are not P&L: "
          "negative there only means the stock rose after we sold.)")
    print("\n=== TRUE P&L BY STRATEGY (average cost; same cash flows in SPY alongside) ===")
    print(pd.DataFrame(table).T[["bought", "realized", "open", "pnl", "return_pct", "spy_pct", "edge_pct", "closes", "wins"]].to_string())
    print("\nWorst:", ", ".join(f"{r['symbol']} ${r['realized'] + r['open']:+.2f}" for r in names[:3]),
          "| Best:", ", ".join(f"{r['symbol']} ${r['realized'] + r['open']:+.2f}" for r in names[::-1][:3]))
    if unmatched:
        print(f"NOTE: {unmatched} sell(s) had no matching buy in fills.json, so their gain is left out. Fetch fills from 2026-06-01.")
    print(f"\nBought ${invested:,.2f} | total P&L ${total_pnl:+,.2f} ({overall['return_pct']:+}%) = realized "
          f"${overall['realized']:+,.2f} + open P&L ${overall['open']:+,.2f} | edge vs SPY {overall['edge_pct']:+}%")
    print("\nObservations:")
    for o in result["observations"]:
        print("  -", o)
    print(f"\nWrote {OUT_FILE}  (research only — no orders placed)")


if __name__ == "__main__":
    main()
