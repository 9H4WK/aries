"""Paper bot vs the print backtest of the same deployed rule, in the windows the bot covered.

Rule = forward2's xN line (C1, 230-290s, model limit floor 1c, skip setups standing before 230s), L=3.
Coverage = windows with a window_pnl row in the bot's database (the bot was running at settlement).
usage: python -I research/session_vs_bt.py BOT_DB MODEL DIR [DIR ...]      MODEL = V1 | V4 | V5
"""
import json, math, os, sqlite3, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tolerance import arrays
import weekly_deployed as WD

db, mname, dirs = sys.argv[1], sys.argv[2], sys.argv[3:]
c = sqlite3.connect(db)
covered = {int(r[0]) for r in c.execute("select window_start from window_pnl")}
orders = {}
for ws, ca, side, lim, status, meta in c.execute(
        "select window_start, created_at, side, price, status, metadata_json from paper_orders order by id"):
    m = json.loads(meta or "{}")
    orders.setdefault(int(ws), []).append((round(ca - ws, 1), side, lim, status))
fills = {}
for ws, side, price, notional, shares in c.execute("select window_start, side, price, notional_usdc, shares from paper_fills"):
    fills.setdefault(int(ws), []).append((side, price, notional, shares))
pnl = {int(r[0]): (r[1], r[2]) for r in c.execute("select window_start, realized_pnl, total_cost from window_pnl")}

hm = lambda w: time.strftime("%m-%d %H:%M", time.gmtime(w))
tot = dict(bt=0, bt_pnl=0.0, bt_cap=0.0, paper=0, paper_pnl=0.0, paper_cost=0.0, both=0, same=0)
for d in dirs:
    arr = arrays(d); W, PM, WONUP, SIDEM, ASK = arr
    P = WD.models(d, arr)[mname]
    sim = WD.nopre_sim(W, P, WONUP, ASK, 3)
    bt = {int(r[0]): r for r in sim}
    side_of = {}
    for i, w in enumerate(W):  # backtest side at its entry second
        if int(w) in bt:
            t = int(bt[int(w)][1]); side_of[int(w)] = "UP" if P[i, t] >= 0.5 else "DOWN"
    win = {int(w): ("UP" if WONUP[i] else "DOWN") for i, w in enumerate(W)}
    for w in sorted(set(bt) | set(fills) | set(orders)):
        if w not in covered or w not in win: continue
        b = bt.get(w); f = fills.get(w, []); o = orders.get(w, [])
        bs = f"bt {side_of[w]:4s}@{int(b[1])}s {b[2]:+.2f} cap {b[3]:+.2f}" if b is not None else "bt -"
        ps = " ; ".join(f"{st} {sd}@{t}s lim={lim:.2f}" for t, sd, lim, st in o) or "paper -"
        rp, cost = pnl.get(w, (0.0, 0.0))
        if f: ps += f" | fill {f[0][1]:.2f} pnl {rp:+.2f}/{cost:.2f}"
        print(f"{hm(w)} win={win[w]:4s} | {bs:34s} | {ps}")
        if b is not None: tot["bt"] += 1; tot["bt_pnl"] += b[2]; tot["bt_cap"] += b[3]
        if f: tot["paper"] += 1; tot["paper_pnl"] += rp or 0.0; tot["paper_cost"] += cost or 0.0
        if b is not None and f:
            tot["both"] += 1; tot["same"] += f[0][0] == side_of[w]
print(f"\n{mname} {db}: backtest {tot['bt']} trades {tot['bt_pnl']:+.2f} per $1 (capped {tot['bt_cap']:+.2f}); "
      f"paper {tot['paper']} fills ${tot['paper_pnl']:+.2f} on ${tot['paper_cost']:.2f} "
      f"({(tot['paper_pnl'] / tot['paper_cost'] if tot['paper_cost'] else 0):+.3f} per $1); both {tot['both']}, same side {tot['same']}")
