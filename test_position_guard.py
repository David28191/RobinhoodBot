"""End-to-end checks of position_guard through cloud_decide. Run: python test_position_guard.py"""
import copy, datetime as dt, json, os, shutil, subprocess, sys, tempfile
import pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
T = dt.date.today().isoformat()
WATCH = json.load(open(os.path.join(HERE, "tank.json")))["watch"]
PAIRS = [s for p in json.load(open(os.path.join(HERE, "pairs.json")))["pairs"] for s in (p["a"], p["b"])]
BLANK = {"pairs_positions": {}, "swing": {}, "tank": {"positions": {}, "last_buy_date": None}}
SHARES = {"CRWD": .07, "META": .03, "GS": .15, "SO": .2, "QQQ": .3, "SPY": .1, "AMD": .0003}
row = lambda s, d="2026-12-01": {"shares": s, "basis": round(s * 100, 2), "entry_px": 100.0, "units": 2, "entry_date": d, "last_action_date": d}
FULL = {"pairs_positions": {"C/GS": {"direction": -1, "entry_date": "2026-10-13", "entry_z": 2.2, "steps": 0, "last_action_date": "2026-10-13"}},
        "swing": {"base_shares": .2, "trade_shares": .1, "trade_basis": 10, "steps": 1, "base_established": True, "last_action_date": T},
        "tank": {"positions": {"CRWD": row(.07, T)}, "last_buy_date": T, "cooldowns": {"META": T}}}


def run(ledger, shares, d=None, intraday=False, cash=0.5, dip=None, spot=None):
    d = d or tempfile.mkdtemp()
    for f in os.listdir(HERE):
        if f.endswith((".py", ".json")): shutil.copy(os.path.join(HERE, f), d)
    os.makedirs(d + "/data", exist_ok=True)
    days = [x.date().isoformat() for x in pd.bdate_range(end=dt.date.today(), periods=300)]
    px = {s: [{"date": a, "close": 100 + (i % 2) * .5 + (i % 7) * .1} for i, a in enumerate(days)] for s in set(WATCH + PAIRS)}
    for s, v in (dip or {}).items(): px[s][-1]["close"] = v
    if spot: json.dump(spot, open(d + "/data/spot.json", "w"))
    json.dump(px, open(d + "/data/mcp_prices.json", "w"))
    json.dump({**copy.deepcopy(ledger), "cash": cash, "account_value": 90, "account_number": "TEST", "shares": shares}, open(d + "/data/live_state.json", "w"))
    p = subprocess.run([sys.executable, "cloud_decide.py"], cwd=d, capture_output=True, text=True, env={**os.environ, "CC_INTRADAY": "1" if intraday else "0"})
    out = d + "/data/intended_orders.json"
    return d, p, json.load(open(out)) if os.path.exists(out) else None, json.load(open(d + "/data/updated_state.json")) if p.returncode == 0 else None


d, p, o, s1 = run(FULL, SHARES); assert p.returncode == 0, p.stderr
assert s1["tank"]["positions"]["META"]["entry_date"] == T and "DUK/SO" in s1["pairs_positions"]
print("ok  untracked shares adopted, dust ignored:", [n for n in o["notes"] if "GUARD" in n]); assert "AMD" not in s1["tank"]["positions"]
assert not [x for x in o["intended_orders"] if x["side"] == "sell"]; print("ok  adoption alone sells nothing")
_, _, o, s2 = run(BLANK, SHARES, d)
assert s2["tank"]["positions"] == s1["tank"]["positions"] and s2["pairs_positions"] == s1["pairs_positions"] and s2["swing"]["base_shares"] == .2 and s2["tank"]["cooldowns"] == {"META": T}
print("ok  blank state fully restored from journal")
_, _, _, s3 = run(BLANK, SHARES, d, intraday=True); assert s3["pairs_positions"] == s1["pairs_positions"]; print("ok  same on an intraday run")
_, _, o, s4 = run(BLANK, SHARES); assert {"CRWD", "META"} == set(s4["tank"]["positions"]) and {"C/GS", "DUK/SO"} == set(s4["pairs_positions"])
print("ok  blank state AND blank journal: still adopted")
_, _, o, s5 = run(s2, SHARES, d); assert not [n for n in o["notes"] if "GUARD" in n]; print("ok  healthy state: guard is silent")
_, _, _, s6 = run(BLANK, {k: v for k, v in SHARES.items() if k != "CRWD"}, d); assert "CRWD" not in s6["tank"]["positions"]; print("ok  a sold position is not resurrected")
j = d + "/data/bot_journal.jsonl"; e = json.loads(open(j).read().splitlines()[0])
e["records"]["tank"]["positions"]["NVDA"] = row(.05); open(j, "w").write(json.dumps(e) + "\n")
held = copy.deepcopy(s2); held["pairs_positions"]["NVDA/TSM"] = {**FULL["pairs_positions"]["C/GS"], "direction": 1}
_, _, _, s7 = run(held, {**SHARES, "NVDA": .1}, d); assert "NVDA" not in s7["tank"]["positions"]; print("ok  unfilled buy not restored from the pair's shares")
_, p, o, _ = run(FULL, {}, d); assert p.returncode and o is None and "ABORT" in p.stderr; print("ok  empty positions fetch aborts, no orders file")

# --- queued orders (market closed): nothing fills between runs, so nothing may be ordered twice
back = lambda st, n: json.loads(json.dumps(st).replace(T, (dt.date.today() - dt.timedelta(days=n)).isoformat()))
buys = lambda o: sorted(x["symbol"] for x in o["intended_orders"] if x["side"] == "buy")
flat = {"pairs_positions": {}, "swing": FULL["swing"], "tank": {"positions": {}, "last_buy_date": T}}
q = {"QQQ": .3}
d, p, o, a = run(flat, q, cash=60, dip={"MU": 85}); assert "MU" in buys(o), p.stderr
for n in (0, 1, 4):
    _, _, o, _ = run(back(a, n), q, cash=60, dip={"MU": 85}); assert "MU" not in buys(o), n
print("ok  queued buy not repeated same day, next day or after a 4-day weekend")
_, _, o, _ = run(back(a, 6), q, cash=60, dip={"MU": 85}); assert "MU" in buys(o); print("ok  buy that never filled is cleared and allowed again after 5 days")
held = {**flat, "tank": {"positions": {"CRWD": row(.07)}, "last_buy_date": T}}
_, _, o, b = run(held, {**q, "CRWD": .07}, dip={"CRWD": 130}); assert [x for x in o["intended_orders"] if x["side"] == "sell"]
_, _, o, b2 = run(b, {**q, "CRWD": .07}, dip={"CRWD": 130}); assert not o["intended_orders"] and "CRWD" not in b2["tank"]["positions"]
print("ok  queued sell is neither repeated nor re-adopted")
_, _, o, _ = run(flat, q, cash=60, intraday=True); assert not buys(o)
_, _, o, _ = run(flat, q, cash=60, intraday=True, spot={"MU": 85}); assert buys(o) == ["MU"]; print("ok  same-day dip in spot.json triggers a buy")
