"""Dollar backtest of the 5m models at the live stake (5 shares per entry), capped fills, per period.

usage: python -I research/live_table.py [MODELS=V1,V4,V5] [SHARES=5]
Per trade: stake = shares x max(seen ask, print fill), $PnL = stake x (PnL per $1 at max(seen, fill)).
Reports per period and lag (L3 = prints shifted 3 s, about the bot's speed; L4 = one second slower):
trades, $ total, $ per day, worst peak-to-trough drawdown of the running $ total, and win rate.
Read-only report: nothing here is tuned (the gates are the deployed N rule, fastsim defaults).
"""
import glob, os, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastsim as FS

MODELS = (sys.argv[1] if len(sys.argv) > 1 else "V1,V4,V5").split(",")
SHARES = float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
FWD = sorted(glob.glob("research/fwd/1*"))
PERIODS = [("Aug 14-Sep 20 (holdout)", ["research/data3"]),
           ("Sep 21-Oct 18 (tuning)", ["research/data2", "research/data"]),
           (f"Oct 19-{time.strftime('%b %-d', time.strptime('2026' + os.path.basename(FWD[-1]), '%Y%m%d'))} (forward)", FWD)]


def row(dirs, model, L):
    tr = np.concatenate([FS.sim(FS.load(d, model, L)) for d in dirs])
    tr = tr[np.argsort(tr[:, 0])]
    stake = SHARES * np.maximum(tr[:, 3], tr[:, 4])
    usd = stake * tr[:, 7]
    days = len({time.strftime("%Y-%m-%d", time.gmtime(w)) for w in np.concatenate([FS.load(d, model, L)["W"] for d in dirs])})
    cum = np.cumsum(usd)
    dd = float(np.max(np.maximum.accumulate(np.concatenate([[0], cum])) - np.concatenate([[0], cum])))
    return len(tr), usd.sum(), usd.sum() / days, dd, tr[:, 5].mean() if len(tr) else 0, days


print(f"{SHARES:g} shares per entry, capped fills (max(seen ask, print))")
for label, dirs in PERIODS:
    for model in MODELS:
        cells = []
        for L in (3, 4):
            n, tot, per, dd, win, days = row(dirs, model, L)
            cells.append(f"L{L}: n={n:4d} ${tot:+7.1f} ${per:+5.1f}/day DD ${dd:5.1f} win {win:.0%}")
        print(f"{label:26s} {model} ({days}d) | " + " | ".join(cells), flush=True)
