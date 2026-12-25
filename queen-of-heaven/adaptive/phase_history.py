"""Price-only cross-check on daily recorder grids. There is no depth or cash simulation."""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import numpy as np

from . import lab, phase, blend_v3
from .config import profile
from .features import asof
from .model import cost, execution, first_orders, quality
from .phase_replay import metrics
from .prepare import fill_key
from .replay import write_csv


def technical_grid(feed, windows, ages):
    """Reuse completed 5s indicators across polls. Never recover missing startup bars."""
    first = int(ages[0]//lab.STEP)*lab.STEP
    last = int(ages[-1]//lab.STEP)*lab.STEP
    ends = windows[:, None] + np.arange(first-(lab.BARS-1)*lab.STEP, last+1, lab.STEP)
    points = asof(feed, ends)
    closes = np.where(ends-points[:,:,0] <= 12, points[:,:,2], np.nan)
    bars = np.lib.stride_tricks.sliding_window_view(closes, lab.BARS, axis=1)
    tech = {}
    blank = {k:np.nan for k in lab.indicators(np.ones(lab.BARS))}
    for bar in bars.reshape(-1, lab.BARS):
        values = lab.indicators(bar) if np.isfinite(bar).all() else blank
        for k,v in values.items():
            tech.setdefault(k, []).append(v)
    index = (ages.astype(int)-first)//lab.STEP
    return {k:np.asarray(v).reshape(bars.shape[:2])[:,index] for k,v in tech.items()}


def quote_orders(f, decision, y, arrival, slip, shares):
    row, col, down, _, ask, cap = first_orders(f, decision)
    prices = execution(ask, cap, arrival[down.astype(int), row, col].astype(float), slip)
    for correct, paid in zip(y[row] != down, prices):
        filled = np.isfinite(paid)
        net = shares * (correct-cost(paid, decision.fee_rate)) if filled else 0.
        yield dict(correct=int(correct), status="filled" if filled else "missing_or_above", net=net)


def study(paths):
    results = {}
    count = paired = 0
    for path in sorted(paths):
        with np.load(path) as a:
            f = {k:a[k] for k in a if not k.startswith("fill")}
            w, age, y = (f.pop(k) for k in ("windows", "ages", "outcome"))
            quotes = {d:a[fill_key(d)] for d in (.5, 1.)}
        count += len(w)
        paired += int(quality(f).any(axis=1).sum())
        with np.load(path.with_name(path.stem[-8:]+".npz")) as a:
            f.update(technical_grid(a["bn"], w, age))
        old = blend_v3.candidates(f, age, blend_v3.PAPER_NAMES)
        old.update(lab.candidates(f, age, [lab.TREND, lab.PULLBACK]))
        for version, decisions in (("before", old), ("revised", phase.candidates(f, age, old))):
            for name, decision in decisions.items():
                for delay, slip in ((.5, 0), (1., 0), (.5, .01)):
                    key = (name, version, delay, slip)
                    rows = quote_orders(f, decision, y, quotes[delay], slip, profile(name).paper.shares_per_trade)
                    results.setdefault(key, []).extend(rows)
    return [dict(windows=count, paired=paired, bot=n, version=v, delay=d, slip=s, **metrics(rows))
            for (n,v,d,s),rows in results.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("start", help="YYYYMMDD, inclusive")
    parser.add_argument("end", help="YYYYMMDD, inclusive")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for day in (args.start, args.end):
        datetime.strptime(day, "%Y%m%d")
    paths = [p for p in args.folder.glob("grid-300-????????.npz") if args.start <= p.stem[-8:] <= args.end]
    if not paths:
        parser.error("No daily recorder grids in this interval")
    write_csv(args.out, study(paths))


if __name__ == "__main__":
    main()
