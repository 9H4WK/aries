"""Forward scoring of V5H (variants.json, frozen Nov 2) next to the deployed V5N, capped fills, L=3 and L=4.
Only days from V5H forward_from count; earlier days are printed as 'pre-freeze' for reference.
usage: python -I research/forward_h.py DIR [DIR ...]
"""
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastsim as FS
V = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "variants.json")))["V5H"]
FROM = int(np.datetime64(V["forward_from"]).astype("datetime64[s]").astype(int))
lines = {("V5H", L): {"pre": [], "fwd": []} for L in (3, 4)} | {("V5N", L): {"pre": [], "fwd": []} for L in (3, 4)}
for d in sys.argv[1:]:
    row = []
    for name, cfg in (("V5H", V["gates"]), ("V5N", {})):
        for L in (3, 4):
            tr = FS.sim(FS.load(d, "V5", L), **cfg)
            lines[(name, L)]["fwd" if int(FS.load(d, "V5", L)["W"].min()) >= FROM else "pre"].append(tr)
            row.append(f"{name} L{L} n={len(tr)} {tr[:, 7].sum():+.2f} w={tr[:, 5].mean() if len(tr) else 0:.2f}")
    print(d.split("/")[-1], " | ".join(row), flush=True)
for k in ("fwd", "pre"):
    print("\nforward (counts)" if k == "fwd" else "\npre-freeze (reference only)")
    for (name, L), v in lines.items():
        if v[k]: print(f"  {name} L{L}: {FS.summary(np.concatenate(v[k]))}")
