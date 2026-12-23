"""
backtest_tank.py -- portfolio backtest of the TANK sleeve, bookkeeping included.

Replays tank.decide() + cloud_decide's real cash_guard / ledger code one day at a time:
signal on day t's close, fill at day t+1's OPEN, 2 bps cost. It keeps the bot's LEDGER
separate from the REAL shares, so it can reproduce ledger drift (buys booked, never placed).

  python backtest_tank.py data/hist_a.json [data/hist_b.json ...]
  (inputs: raw get_equity_historicals results, interval=day, adjustment_type=all)

Caveats: daily bars only (no intraday runs); watch list was picked with hindsight, so
absolute returns are flattered -- compare VARIANTS, not the headline return.
"""
import copy, json, sys
import numpy as np, pandas as pd
import tank, cloud_decide as cd

COST = 2 / 1e4


def load(files):
    op, cl = {}, {}
    for f in files:
        for r in json.load(open(f))["data"]["results"]:
            ix = [pd.Timestamp(b["begins_at"][:10]) for b in r["bars"]]
            op[r["symbol"]] = pd.Series([float(b["open_price"]) for b in r["bars"]], ix)
            cl[r["symbol"]] = pd.Series([float(b["close_price"]) for b in r["bars"]], ix)
    op, cl = pd.DataFrame(op).sort_index(), pd.DataFrame(cl).sort_index()
    # Robinhood's adjustment_type=all feed has served corrupt history (AVGO 2022: -91% then +237%).
    bad = (op / cl.shift() - 1).abs().gt(0.5).sum()
    if bad.any():
        raise SystemExit(f"corrupt bars (>50% overnight jumps): {bad[bad > 0].to_dict()} -- refetch those "
                         "with adjustment_type=split and pass that file LAST (later files win)")
    return op, cl


def metrics_table(cfg, close):
    out = {}
    for s in cfg["watch"]:
        c = close[s].dropna()
        out[s] = pd.DataFrame({"price": c, "dd": c / c.rolling(cfg["hi_lookback"]).max() - 1,
                               "rsi2": tank._rsi(c, cfg["rsi_len"])}).iloc[cfg["hi_lookback"] + 1:]
    return {s: d.to_dict("index") for s, d in out.items()}


def simulate(cfg, op, cl, start, end, cash0, budget, fixed=True, mt=None):
    mt = mt or metrics_table(cfg, cl)
    days = cl.loc[start:end].index
    cash, real = float(cash0), {}
    state = {"tank": {"positions": {}, "last_buy_date": None}}
    eq, invested, buys, sells, dropped_n, phantom = [], [], 0, [], 0, 0
    cost_basis = {}
    orig = tank._metrics
    try:
        for i, d in enumerate(days[:-1]):
            tank._metrics = lambda c, _cl, s, spot_px=None, d=d: mt[s].get(d)
            pos = state["tank"]["positions"]
            if fixed:
                cd.reconcile_tank(pos, real)
            else:                                   # the check this replaced
                for s in list(pos):
                    if real.get(s, 0.0) <= 1e-6: pos.pop(s)
            before = copy.deepcopy(state["tank"])
            orders, _, led = tank.decide(cfg, cl, state, budget, d.date())
            br = cd.to_broker_orders([], orders, [], "QQQ", {"shares": real}, "BT")
            acct = (cash + sum(q * cl.at[d, s] for s, q in real.items())) / 0.4
            kept, dropped, _ = cd.cash_guard(br, min(cash, 0.25 * acct, 150))
            dropped_n += len(dropped)
            if fixed: 
                und = cd.undo_dropped_tank(led, before, dropped)
                if und and not any(o["side"] == "buy" for o in kept):
                    led["last_buy_date"] = before.get("last_buy_date")
            state["tank"] = led
            nx = days[i + 1]
            for o in kept:
                s = o["symbol"]; px = op.at[nx, s]
                if o["side"] == "buy":
                    a = float(o["dollar_amount"]); q = round(a * (1 - COST) / px, 6)
                    real[s] = real.get(s, 0) + q; cost_basis[s] = cost_basis.get(s, 0) + a
                    cash -= a; buys += 1
                elif "quantity" in o:
                    q = float(o["quantity"]); have = real[s]; b = cost_basis[s] * q / have
                    got = q * px * (1 - COST); cash += got; real[s] = have - q
                    cost_basis[s] -= b; sells.append(got - b)
            val = sum(q * cl.at[nx, s] for s, q in real.items())
            eq.append(cash + val); invested.append(val / (cash + val))
            phantom += sum(1 for s, p in led["positions"].items()
                           if real.get(s, 0) < 0.5 * p["shares"])
    finally:
        tank._metrics = orig
    e = pd.Series(eq, days[1:])
    return dict(ret=e.iloc[-1] / cash0 - 1, dd=(e / e.cummax().clip(lower=cash0) - 1).min(),
                inv=np.mean(invested), buys=buys, sells=len(sells),
                win=(np.mean([x > 0 for x in sells]) if sells else float("nan")),
                dropped=dropped_n, phantom=phantom / len(e), eq=e)


def main(files):
    op, cl = load(files)
    base = tank.load_config(); mt = metrics_table(base, cl)
    last = cl.index[-1]
    windows = [("Full", "2022-02-03", last)] + \
              [(str(y), f"{y}-01-01" if y > 2022 else "2022-02-03", min(pd.Timestamp(f"{y}-12-31"), last)) for y in range(2022, last.year + 1)] + \
              [("Since Oct 1", f"{last.year}-10-01", last)]
    print("data", cl.index[0].date(), "->", last.date(), "| missing bars:", int(cl.isna().sum().sum()))
    for label, cash0 in [("FUNDED: cash = budget $155", 155), ("CASH-TIGHT: $75 cash, $155 budget", 75)]:
        print("\n###", label)
        for w, a, b in windows:
            spy = cl.at[cl.loc[a:b].index[-1], "SPY"] / op.at[cl.loc[a:b].index[1], "SPY"] - 1
            print(f"\n{w}  (SPY buy&hold {spy:+.1%})")
            for name, n, fx in [("old code, 6 slots", 6, False), ("fixed, 6 slots", 6, True),
                                ("old code, 10 slots", 10, False), ("fixed, 8 slots", 8, True),
                                ("fixed, 10 slots", 10, True), ("fixed, 14 slots", 14, True)]:
                r = simulate({**base, "max_names": n}, op, cl, a, b, cash0, 155, fx, mt)
                print(f"  {name:<19} ret {r['ret']:+7.1%}  maxDD {r['dd']:+6.1%}  invested {r['inv']:4.0%}  "
                      f"buys {r['buys']:>3}  exits {r['sells']:>3}  win {r['win']:4.0%}  dropped {r['dropped']:>4}  phantoms/day {r['phantom']:.2f}")

    # Robustness: 40 staggered 6-month windows, median result per variant.
    print("\n### ROBUSTNESS: staggered 6-month windows")
    ix = cl.index[25:]; starts = np.linspace(0, len(ix) - 127, 40).astype(int)
    for label, cash0 in [("funded", 155), ("cash-tight", 75)]:
        res = {}
        for name, n, fx in [("old 6", 6, False), ("fixed 6", 6, True), ("fixed 8", 8, True),
                            ("old 10", 10, False), ("fixed 10", 10, True), ("fixed 14", 14, True)]:
            rs = [simulate({**base, "max_names": n}, op, cl, ix[k], ix[k + 126], cash0, 155, fx, mt) for k in starts]
            res[name] = np.array([[r["ret"], r["dd"]] for r in rs])
        for name, a in res.items():
            print(f"  {label:<10} {name:<9} median ret {np.median(a[:,0]):+6.1%}  mean {a[:,0].mean():+6.1%}  worst {a[:,0].min():+6.1%}  "
                  f"median DD {np.median(a[:,1]):+6.1%}  beats old-6 in {(a[:,0] > res['old 6'][:,0] + 1e-9).mean():.0%}")


if __name__ == "__main__":
    main(sys.argv[1:])
