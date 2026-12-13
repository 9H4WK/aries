"""Search for higher-accuracy 5m variants of the deployed N rule (tuning periods only), then one holdout check.

Selection rule, fixed before the search was run (Nov 2 2026):
  - tune on research/data (Oct 5-18) and research/data2 (Sep 21-Oct 4) only, capped fills, print shifts L=3 and L=4
  - eligible: >= 150 trades in each tuning period at L=4, and win rate at least 3 points above the deployed rule
    in every (period, L) cell (the "higher accuracy" requirement)
  - score = the lowest t-stat of capped PnL over the four (period, L) cells; ties/neighbours: report the top 10
  - the single top config is then run once on the holdout research/data3 (Aug 14-Sep 20); forward days are only
    reported, never used to choose. A chosen config is frozen in variants.json and scored from the next day on.
usage: python -I research/hiacc_search.py MODEL [--holdout] [--forward DIR ...]
"""
import itertools, json, math, os, pickle, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastsim as FS

MODEL = sys.argv[1]
TUNE = ["research/data", "research/data2"]
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, f"hiacc_{MODEL}.pkl")
BASE = dict(tmin=230, tmax=290, amin=0.60, amax=0.90, pmin=0.90, margin=0.02, floor=0.01)
GRID = dict(pmin=(0.90, 0.93, 0.95, 0.97, 0.98), margin=(0.02, 0.04, 0.06, 0.08, 0.10),
            amin=(0.60, 0.70, 0.75, 0.80), amax=(0.85, 0.90, 0.93), tmin=(230, 240, 250, 260),
            tmax=(280, 290), floor=(0.01, 0.03))


def stats(tr):
    x = tr[:, 7]
    if len(x) < 2: return dict(n=len(x), pnl=float(x.sum()), mean=0.0, win=0.0, t=-9.0)
    return dict(n=len(x), pnl=float(x.sum()), mean=float(x.mean()), win=float(tr[:, 5].mean()),
                t=float(x.mean() / (x.std() / math.sqrt(len(x)))))


def cells(cfg, dirs):
    return {(d, L): stats(FS.sim(FS.load(d, MODEL, L), **cfg)) for d in dirs for L in (3, 4)}


def fmt(c):
    return " | ".join(f"{d.split('/')[-1]} L{L} n={s['n']} {s['pnl']:+.1f} {100 * s['mean']:+.1f}c w={s['win']:.3f} t={s['t']:+.2f}"
                      for (d, L), s in c.items())


if "--holdout" not in sys.argv and "--forward" not in sys.argv:
    base = cells(BASE, TUNE)
    print("deployed:", fmt(base), flush=True)
    keys = list(GRID); res = []
    combos = [dict(zip(keys, v)) for v in itertools.product(*GRID.values())]
    combos = [c for c in combos if c["amin"] < c["amax"] and c["tmin"] < c["tmax"]]
    for k, cfg in enumerate(combos):
        res.append((cfg, cells(cfg, TUNE)))
        if k % 500 == 0: print("grid", k, len(combos), flush=True)
    pickle.dump((base, res), open(OUT, "wb"))

base, res = pickle.load(open(OUT, "rb"))
elig = []
for cfg, c in res:
    if any(c[(d, 4)]["n"] < 150 for d in TUNE): continue
    if any(c[k]["win"] < base[k]["win"] + 0.03 for k in c): continue
    elig.append((min(s["t"] for s in c.values()), cfg, c))
elig.sort(key=lambda x: -x[0])
print(f"\n{len(res)} configs, {len(elig)} eligible. deployed min t = {min(s['t'] for s in base.values()):+.2f}")
print("deployed:", fmt(base))
for score, cfg, c in elig[:10]:
    print(f"min t {score:+.2f} {cfg}\n    {fmt(c)}")
if elig and "--holdout" in sys.argv:
    top = elig[0][1]
    print("\nHOLDOUT (run once) data3, top config", top)
    print("  top     :", fmt(cells(top, ["research/data3"])))
    print("  deployed:", fmt(cells(BASE, ["research/data3"])))
if elig and "--forward" in sys.argv:
    dirs = sys.argv[sys.argv.index("--forward") + 1:]; top = elig[0][1]
    for name, cfg in (("top", top), ("deployed", BASE)):
        tr = {L: np.concatenate([FS.sim(FS.load(d, MODEL, L), **cfg) for d in dirs]) for L in (3, 4)}
        print(f"forward (report only) {name}: " + " | ".join(f"L{L} {FS.summary(t)}" for L, t in tr.items()))
