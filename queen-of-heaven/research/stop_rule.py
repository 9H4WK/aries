"""Pre-registered stop rule: the original C1 (230-280s, ask 0.60-0.90, edge 2c, p 0.90, L=3, 1c limit) on every
forward day from Oct 19. After at least 100 forward trades, a mean below -3c per trade means the edge is not there."""
import sys, importlib, glob, math, numpy as np
sys.path.insert(0, "research"); sys.argv = ["cv", "3", "x", "x"]
cv = importlib.import_module("cv_search")
C1 = (230, 280, 0.60, 0.90, 0.02, 0.90, 1.0)
allp = []
for d in sorted(glob.glob("research/fwd/1*")):
    W, t, fl, won, pnl = cv.run(C1, cv.load(d), detail=True); allp.append(pnl)
    print(d[-4:], len(pnl), f"{pnl.sum():+.2f}")
p = np.concatenate(allp); print(f"C1 1c Oct19-: n={len(p)} pnl={p.sum():+.2f} mean={p.mean()*100:+.2f}c t={p.mean()/(p.std()/math.sqrt(len(p))):+.2f}  stop if mean < -3c")
