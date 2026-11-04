"""Week-by-week capped PnL of the deployed 5m rules (V1N/V4N/V5N: C1, 230-290s, model limit floor 1c, skip setups
standing before 230s), on any data dirs (tuning, holdout and forward alike). Monitoring only: nothing here is tuned.

Same simulation as forward2.limit_sim with NOPRE (variants.json), at print shifts L=3 and L=4.
Capped = fill at max(seen ask, print), the realistic print score.
usage: python -I research/weekly_deployed.py DIR [DIR ...]
"""
import json, math, os, sys
from collections import defaultdict
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tolerance
from tolerance import arrays, FEE
from momentum import model as momentum_model
import momentum
import volfit_lib

momentum.T0, momentum.T1 = 200, 291
volfit_lib.T = np.arange(200, 291)
HERE = os.path.dirname(os.path.abspath(__file__))
MAPS = json.load(open(os.path.join(HERE, "variants.json")))
BETA = np.array(MAPS["beta"])
LIM, GAP = MAPS["LIMIT"], MAPS["NOPRE"]["gap"]
WEEK0 = 1786579200  # Thu 2026-08-13 00:00 UTC; weeks run Thu-Wed like weekly_capped.py


def models(d, arr):
    W, PM, WONUP, SIDEM, ASK = arr
    out = {"V1": momentum_model(d, W, BETA, (1.0,))[1.0]}
    for name in ("V4", "V5"):
        cfg = MAPS[name]
        Z = volfit_lib.zgrid(d, W, cfg["vol_window"], cfg["vol_horizon"])
        P = np.full_like(out["V1"], np.nan); P[:, 200:291] = volfit_lib.prob(Z, cfg["k"]); out[name] = P
    return out


def nopre_sim(W, PM, WONUP, ASK, L, nopre=True):
    """Returns rows (window, entry second, pnl at print fill, pnl capped at max(seen, fill))."""
    q = np.arange(0.99, 0.0, -0.01); t0, t1 = LIM["seconds"]

    def cond(i, t):
        pu = PM[i, t]
        if np.isnan(pu): return -1, None
        sd = 0 if pu >= 0.5 else 1; pf = pu if sd == 0 else 1 - pu
        if pf < 0.90: return sd, None
        seen = ASK[i, sd, t - 2 + L: t + 1 + L]; seen = seen[~np.isnan(seen)]
        if not len(seen): return sd, None
        a = float(seen[-1])
        return sd, (a if 0.60 <= a <= 0.90 and pf - a - FEE * a * (1 - a) >= 0.02 else None)

    out = []
    for i in range(len(W)):
        for t in range(t0, t1 + 1):
            sd, a = cond(i, t)
            if a is None: continue
            if nopre:
                s, last = t, t
                while s - 1 >= 200:
                    sd2, a2 = cond(i, s - 1)
                    if a2 is not None and sd2 == sd: last = s - 1
                    elif a2 is not None or last - (s - 1) > GAP: break
                    s -= 1
                if last < t0: continue
            pu = PM[i, t]; pf = pu if sd == 0 else 1 - pu
            ok = pf - q - FEE * q * (1 - q) >= LIM["floor"] - 1e-9
            lim = min(0.99, max(a + LIM["base_tol"], float(q[ok][0]) if ok.any() else 0.0))
            nx = ASK[i, sd, t + 1 + L: t + 3 + L]; nx = nx[~np.isnan(nx) & (nx <= lim + 1e-9)]
            if not len(nx): continue
            f = float(nx[0]); won = (sd == 0) == WONUP[i]
            out.append([W[i], t] + [(1 / x) * won - 1 - FEE * (1 - x) for x in (f, max(a, f))]); break
    return np.array(out).reshape(-1, 4)


if __name__ == "__main__":
    rows = defaultdict(list)  # (model, L) -> arrays
    for d in sys.argv[1:]:
        arr = arrays(d); W, PM, WONUP, SIDEM, ASK = arr
        for m, P in models(d, arr).items():
            for L in (3, 4):
                rows[(m, L)].append(nopre_sim(W, P, WONUP, ASK, L))
        print("done", d, file=sys.stderr, flush=True)
    for (m, L), rs in sorted(rows.items()):
        r = np.concatenate(rs); wk = ((r[:, 0] - WEEK0) // 604800).astype(int)
        cells = []
        for k in sorted(set(wk)):
            x = r[wk == k, 3]
            day = np.datetime64(int(WEEK0 + k * 604800), "s").astype(str)[5:10]
            cells.append(f"{day}:{x.sum():+5.1f}({len(x)})")
        c = r[:, 3]
        print(f"{m}N L={L} capped n={len(c)} {c.sum():+.1f} {100 * c.mean():+.2f}c t={c.mean() / (c.std() / math.sqrt(len(c))):+.2f} | " + " ".join(cells))
