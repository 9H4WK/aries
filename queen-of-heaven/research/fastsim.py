"""Vectorized 5m print backtest of the C1/N family with arbitrary gates, returning one row per trade.

Matches weekly_deployed.nopre_sim (and forward2's xN lines) at the deployed settings; checked by `--selftest`.
Per window: the first second t in [tmin, tmax] where the gate holds (side = model favourite, seen ask = last buy
print in t-2+L..t+L), the setup run started at or after tmin (if nopre), and a print at or below the limit
appears in t+1+L..t+2+L. The limit is max(seen + base_tol, highest cent where p - q - fee >= floor), at most 0.99.

load(d, model, L) -> dict of arrays; sim(D, **gates) -> trades array with columns
  0 window, 1 t, 2 p_fav, 3 seen ask, 4 fill, 5 won, 6 pnl@fill, 7 pnl@capped (max(seen, fill)), 8 vol(bp/s)
"""
import math, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tolerance import arrays, FEE
import weekly_deployed as WD

T0, T1 = 200, 291
_cache = {}


def load(d, model, L=3):
    key = (d, model, L)
    if key in _cache: return _cache[key]
    if (d, "arr") not in _cache: _cache[(d, "arr")] = arrays(d)
    arr = _cache[(d, "arr")]; W, PM, WONUP, SIDEM, ASK = arr
    if (d, "models") not in _cache: _cache[(d, "models")] = WD.models(d, arr)
    P = _cache[(d, "models")][model][:, T0:T1]
    n, T = P.shape
    SD = np.where(P >= 0.5, 0, 1); PF = np.where(SD == 0, P, 1 - P)
    tt = np.arange(T0, T1)
    # seen ask for each side: last non-nan of ASK[:, s, t-2+L .. t+L]
    seen = np.full((n, 2, T), np.nan, dtype=np.float32)
    for k in (-2, -1, 0):  # later columns overwrite
        v = ASK[:, :, tt + k + L]; seen = np.where(np.isnan(v), seen, v)
    n1 = ASK[:, :, tt + 1 + L]; n2 = ASK[:, :, tt + 2 + L]
    take = lambda X: np.take_along_axis(X, SD[:, None, :], 1)[:, 0, :]
    A, N1, N2 = take(seen), take(n1), take(n2)
    WON = (SD == 0) == WONUP[:, None]
    # realized 1s vol over the last 900s at 230s (bp/s), for diagnostics/sizing
    b = np.load(os.path.join(d, "binance_1s.npz")); sec, c = b["sec"].astype(np.int64), b["close"].astype(float)
    wi = np.clip(W.astype(np.int64) - sec[0] + 230, 901, len(c) - 1)
    lr = np.diff(np.log(c)) * 1e4; cs = np.concatenate([[0], np.cumsum(lr)]); cs2 = np.concatenate([[0], np.cumsum(lr * lr)])
    m1 = (cs[wi] - cs[wi - 900]) / 900; VOL = np.sqrt(np.maximum((cs2[wi] - cs2[wi - 900]) / 900 - m1 ** 2, 0))
    D = dict(W=W, PF=PF, SD=SD, A=A, N1=N1, N2=N2, WON=WON, VOL=VOL)
    _cache[key] = D
    return D


def _qstar(PF, floor):
    """Highest cent q <= 0.99 with p - q - fee(q) >= floor (0 if none)."""
    out = np.zeros_like(PF)
    for q in np.arange(0.01, 0.995, 0.01):  # ascending; keep overwriting while ok
        ok = PF - q - FEE * q * (1 - q) >= floor - 1e-9
        out = np.where(ok, q, out)
    return out


def sim(D, tmin=230, tmax=290, amin=0.60, amax=0.90, pmin=0.90, margin=0.02, gap=10, floor=0.01, base_tol=0.03,
        maxprob=1.01, vol_max=None, vol_min=None):
    PF, SD, A, N1, N2 = D["PF"], D["SD"], D["A"], D["N1"], D["N2"]
    n, T = PF.shape; tt = np.arange(T0, T1)
    with np.errstate(invalid="ignore"):
        C = (PF >= pmin) & (PF < maxprob) & (A >= amin) & (A <= amax) & (PF - A - FEE * A * (1 - A) >= margin)
    C &= ~np.isnan(PF)
    if vol_max is not None: C &= (D["VOL"] <= vol_max)[:, None]
    if vol_min is not None: C &= (D["VOL"] >= vol_min)[:, None]
    # setup-run start (forward pass, mirrors the walk-back in forward2.limit_sim)
    if gap is not None:
        start = np.full((n, T), 10 ** 6); last_t = np.full(n, -10 ** 6); last_s = np.full(n, -1); cur = np.full(n, 10 ** 6)
        for j in range(T):
            c = C[:, j]; s = SD[:, j]
            cont = c & (last_s == s) & (tt[j] - last_t <= gap + 1)
            cur = np.where(c, np.where(cont, cur, tt[j]), cur)
            start[:, j] = cur
            last_t = np.where(c, tt[j], last_t); last_s = np.where(c, s, last_s)
        C = C & (start >= tmin)
    C &= ((tt >= tmin) & (tt <= tmax))[None, :]
    lim = np.minimum(0.99, np.maximum(A.astype(float) + base_tol, _qstar(PF, floor)))
    lim32 = (lim + 1e-9).astype(np.float32)  # the reference compares float32 prints with a float32 limit
    with np.errstate(invalid="ignore"):
        f1 = np.where(N1 <= lim32, N1, np.nan); f2 = np.where(N2 <= lim32, N2, np.nan)
    F = np.where(~np.isnan(f1), f1, f2)
    C &= ~np.isnan(F)
    has = C.any(1); j = np.argmax(C, 1); r = np.nonzero(has)[0]; j = j[r]
    p, a, f, won = PF[r, j], A[r, j].astype(float), F[r, j].astype(float), D["WON"][r, j]
    cap = np.maximum(a, f)
    pnl = lambda x: (1 / x) * won - 1 - FEE * (1 - x)
    return np.column_stack([D["W"][r], tt[j], p, a, f, won, pnl(f), pnl(cap), D["VOL"][r]])


def summary(tr, col=7):
    x = tr[:, col]
    if len(x) < 2: return f"n={len(x)}"
    return f"n={len(x):4d} pnl={x.sum():+7.2f} {100 * x.mean():+5.2f}c win={tr[:, 5].mean():.3f} t={x.mean() / (x.std() / math.sqrt(len(x))):+.2f}"


if __name__ == "__main__" and sys.argv[1] == "--selftest":
    for d in sys.argv[2:]:
        for m in ("V1", "V4", "V5"):
            arr = arrays(d); ref = WD.nopre_sim(arr[0], WD.models(d, arr)[m], arr[2], arr[4], 3)
            tr = sim(load(d, m, 3))
            ok = len(ref) == len(tr) and np.allclose(ref[:, 3], tr[:, 7]) and np.allclose(ref[:, 1], tr[:, 1])
            print(d, m, "ref", len(ref), f"{ref[:, 3].sum():+.3f}", "fast", len(tr), f"{tr[:, 7].sum():+.3f}", "OK" if ok else "MISMATCH")
