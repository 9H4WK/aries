"""Stake sizing for the deployed 5m rule (N: C1, 230-290s, model limit, no pre-window setups), capped fills.

1. Calibration on the trades actually taken: realized win rate vs model probability and vs the seen ask.
2. Shrinkage: p_adj = a + lam * (p - a) (a = seen ask), lam fit by log loss on the TUNE dirs.
3. Sizing schemes scored per trade sequence (stake as a fraction of a compounding bankroll):
   flat fraction, deployed-style Kelly on p (0.10x, clipped like the bot's $1-5 ladder on $50), Kelly on p_adj at
   several multipliers. Reported: log growth per trade, final multiple, max drawdown, t of stake-weighted PnL.
Selection on TUNE dirs only; HOLD dirs reported once with the chosen settings.
usage: python -I research/sizing_study.py MODEL L TUNE_DIR,TUNE_DIR HOLD_DIR[,HOLD_DIR]
"""
import math, sys, os
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastsim as FS
from tolerance import FEE

model, L = sys.argv[1], int(sys.argv[2])
tune, hold = sys.argv[3].split(","), sys.argv[4].split(",")
get = lambda ds: np.concatenate([FS.sim(FS.load(d, model, L)) for d in ds])
TR, HO = get(tune), get(hold)
TR = TR[np.argsort(TR[:, 0])]; HO = HO[np.argsort(HO[:, 0])]


def calib(tr, label):
    p, a, y = tr[:, 2], tr[:, 3], tr[:, 5]
    print(f"\n{label}: n={len(tr)} win={y.mean():.3f} mean p={p.mean():.3f} mean seen ask={a.mean():.3f}")
    for lo, hi in ((0.90, 0.93), (0.93, 0.96), (0.96, 0.98), (0.98, 1.01)):
        m = (p >= lo) & (p < hi)
        if m.sum() > 5:
            print(f"  p {lo:.2f}-{hi:.2f}: n={m.sum():4d} win={y[m].mean():.3f} mean p={p[m].mean():.3f} ask={a[m].mean():.3f} "
                  f"capped {100 * tr[m, 7].mean():+.2f}c")
    for lo, hi in ((0.60, 0.70), (0.70, 0.80), (0.80, 0.85), (0.85, 0.91)):
        m = (a >= lo) & (a < hi)
        if m.sum() > 5:
            print(f"  ask {lo:.2f}-{hi:.2f}: n={m.sum():4d} win={y[m].mean():.3f} mean p={p[m].mean():.3f} ask={a[m].mean():.3f} "
                  f"capped {100 * tr[m, 7].mean():+.2f}c")


def ll(q, y):
    q = np.clip(q, 1e-4, 1 - 1e-4); return float(-np.mean(y * np.log(q) + (1 - y) * np.log(1 - q)))


calib(TR, "TUNE"); calib(HO, "HOLD")
lams = np.arange(0.0, 1.51, 0.05)
padj = lambda tr, lam: np.clip(tr[:, 3] + lam * (tr[:, 2] - tr[:, 3]), 0.01, 0.995)
lls = [ll(padj(TR, l), TR[:, 5]) for l in lams]
LAM = float(lams[int(np.argmin(lls))])
print(f"\nshrink lam (TUNE log loss): {LAM:.2f}  ll={min(lls):.4f}  (lam=1 model: {ll(padj(TR, 1), TR[:, 5]):.4f}, lam=0 market: {ll(padj(TR, 0), TR[:, 5]):.4f})")
print(f"  HOLD log loss: lam={LAM:.2f} {ll(padj(HO, LAM), HO[:, 5]):.4f} | model {ll(padj(HO, 1), HO[:, 5]):.4f} | market {ll(padj(HO, 0), HO[:, 5]):.4f}")


def kelly(q, a):
    c = a + FEE * a * (1 - a)  # cost per share incl. fee, at the seen ask
    return np.maximum(0, (q - c) / (1 - c))


def run(tr, frac):
    """frac: stake fraction of current bankroll per trade. Returns growth stats."""
    r = tr[:, 7]; B, peak, dd, logs, sr = 1.0, 1.0, 0.0, [], []
    for f, x in zip(frac, r):
        f = min(f, 0.5); logs.append(math.log(max(1e-9, 1 + f * x))); sr.append(f * x)
        B *= 1 + f * x; peak = max(peak, B); dd = min(dd, B / peak - 1)
    sr = np.array(sr); act = frac > 0
    t = sr.mean() / (sr.std() / math.sqrt(len(sr))) if sr.std() > 0 else 0
    return dict(g=1e4 * np.mean(logs), mult=B, dd=dd, t=t, n=int(act.sum()), avg=float(frac[act].mean()) if act.any() else 0)


def schemes(tr, lam):
    p, a = tr[:, 2], tr[:, 3]
    out = {}
    for f in (0.01, 0.02, 0.04, 0.06):
        out[f"flat {f:.2f}"] = np.full(len(tr), f)
    # deployed: 0.10 x Kelly(p, ask+0.002) x time mult (~1.0-1.35 late) on $50, clipped to the $1/2/3/5 ladder, as a fraction
    k = 0.10 * np.maximum(0, (p - (a + 0.002)) / (1 - (a + 0.002))) * 50
    lad = np.array([1, 2, 3, 5.0]); stake = np.array([lad[lad <= max(x, 1)].max() for x in k])
    out["deployed $1-5/50"] = stake / 50
    for mult in (0.10, 0.25, 0.50, 1.0):
        out[f"kelly(p) x{mult:.2f}"] = mult * kelly(p, a)
        out[f"kelly(p_adj) x{mult:.2f}"] = mult * kelly(padj(tr, lam), a)
    return out


print(f"\n{'scheme':22s} | TUNE: growth/trade(bp) mult  maxDD   t   avg-frac | HOLD: growth mult maxDD t")
res_t = {k: run(TR, v) for k, v in schemes(TR, LAM).items()}
res_h = {k: run(HO, v) for k, v in schemes(HO, LAM).items()}
for k in res_t:
    a, b = res_t[k], res_h[k]
    print(f"{k:22s} | {a['g']:+7.2f} {a['mult']:7.2f} {100 * a['dd']:6.1f}% {a['t']:+5.2f} {a['avg']:.3f} (n={a['n']}) | "
          f"{b['g']:+7.2f} {b['mult']:7.2f} {100 * b['dd']:6.1f}% {b['t']:+5.2f}")
