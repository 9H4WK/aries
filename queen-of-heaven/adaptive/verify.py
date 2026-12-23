"""Recompute historical signals one at a time after cutting off all later inputs."""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .archive import CACHE
from .audit import REPLAY, START, END, read, stamp
from .config import profile
from .model import NAMES
from .paper import decide
from .replay import date, write_csv


def run(folder=REPLAY, filename="attempts.csv", names=NAMES):
    start_age = min(profile(n).signal.min_seconds_since_open for n in names)
    grouped = defaultdict(list)
    for row in read(folder / filename):
        if row["case"] == "base" and row["bot"] in names and START <= int(row["window"]) < END:
            grouped[row["date"]].append(row)
    if not grouped:
        raise ValueError("Missing candidate decisions for Dec 10–19")
    daily = []
    tail = {}
    for day, rows in sorted(grouped.items()):
        start = stamp(day)
        if not tail:
            with np.load(CACHE / (date(start - 86400).replace("-", "") + ".npz")) as previous:
                for key in ("bn", "cb", "pm"):
                    feed = previous[key]
                    tail[key] = feed[feed[:, 0] >= start - 940].copy()
        with np.load(CACHE / (day.replace("-", "") + ".npz")) as arrays:
            full = {k: np.concatenate([tail[k], arrays[k]]) for k in tail}
        tail = {k: a[a[:, 0] >= start + 86400 - 940].copy() for k, a in full.items()}
        for name in names:
            attempts = [r for r in rows if r["bot"] == name]
            matched = 0
            for r in attempts:
                w = int(r["window"])
                t = w + float(r["age"])
                tape = {}
                for k, feed in full.items():
                    lo = w + 144 if k == "pm" else t - 940
                    a = np.searchsorted(feed[:, 0], lo)
                    b = np.searchsorted(feed[:, 0], t, side="right")
                    tape[k] = feed[a:b]
                for bot, side, p, seen, cap in decide(tape, w, t, names):
                    if bot == name and side == r["side"] and np.allclose(
                            [p, seen, cap], [float(r[k]) for k in ("probability", "seen", "limit")],
                            atol=1e-6, rtol=0):
                        matched += 1
            daily.append(dict(day=day, bot=name, attempts=len(attempts), matched=matched))
    write_csv(folder / "prefix_check.csv", daily)
    n = sum(r["attempts"] for r in daily)
    correct = sum(r["matched"] for r in daily)
    print(correct, "of", n, "signal decisions reproduced using the prior 940 seconds only")
    if n != correct:
        raise RuntimeError("Review unmatched decisions in prefix_check.csv")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blend", action="store_true", help="Check all Blend models")
    if parser.parse_args().blend:
        from .blend_replay import TRIO, RESULTS
        run(RESULTS, "orders.csv", TRIO)
    else:
        run()
