"""Measure sensitivity to the polling clock without changing model settings."""
from __future__ import annotations

import numpy as np

from .archive import CACHE
from .blend_replay import RESULTS
from .blend_v3 import TRIO, candidates, orders
from .features import snapshots, book
from .config import profile
from .model import cost, execution
from .replay import date, stamp, write_csv

# Offsets cover four phases of a 250 ms poll and two of a 500 ms poll.
CLOCKS = ((.25, 0.), (.25, .0625), (.25, .125), (.25, .1875), (.50, 0.), (.50, .25))


def sample(tape, windows, y, step, offset):
    start = min(profile(n).signal.min_seconds_since_open for n in TRIO)
    end = max(profile(n).signal.max_seconds_since_open for n in TRIO)
    ages = np.arange(np.floor(start) + offset, end + step, step)
    f = snapshots(tape, windows, ages)
    f = {k: v.astype('f4') if v.dtype.kind == "f" else v for k,v in f.items()}
    models = candidates(f, ages, TRIO)
    quotes = {}
    for bot, decision in models.items():
        paper = profile(bot).paper
        if paper.delay not in quotes:
            _, up, _, down = book(tape["pm"], windows, windows[:, None] + ages + paper.delay)
            quotes[paper.delay] = np.stack((up, down)).astype("f4")
        rows, cols, side, p, seen, cap = orders(bot, f, decision)
        arrival = quotes[paper.delay][side.astype(int), rows, cols].astype(float)
        px = execution(seen, cap, arrival)
        filled = np.isfinite(px)
        won = y[rows] != side
        for i, index in enumerate(rows):
            yield dict(bot=bot, interval_ms=step*1000, offset_ms=offset*1000,
                       window=int(windows[index]), age=ages[cols[i]], side="DOWN" if side[i] else "UP",
                       probability=p[i], correct=int(won[i]), filled=int(filled[i]),
                       net=paper.shares_per_trade*(won[i]-cost(px[i], profile(bot).execution.taker_fee_rate)) if filled[i] else 0.)


def main():
    tail, records = {}, []
    # The first day provides history only. No ticks after a decision are read by the model.
    for day in range(9, 20):
        d = f"202612{day:02d}"
        t = stamp(f"2026-12-{day:02d}")
        with np.load(CACHE / (d + ".npz")) as arrays:
            tape = {k: np.concatenate([tail[k], arrays[k]]) if k in tail else arrays[k]
                    for k in ("bn", "cb", "pm")}
        tail = {k: a[a[:,0] >= t + 86400 - 1815].copy() for k,a in tape.items()}
        if day == 9:
            continue
        with np.load(CACHE / ("grid-300-" + d + ".npz")) as grid:
            windows, y = grid["windows"], grid["outcome"]
        for step, offset in CLOCKS:
            records.extend(sample(tape, windows, y, step, offset))
        print(date(t), len(windows), "markets checked", flush=True)
    RESULTS.mkdir(exist_ok=True, parents=True)
    write_csv(RESULTS / "polling_orders.csv", records)


if __name__ == "__main__":
    main()
