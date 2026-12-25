"""Compare both versions on recorded paper evaluations, one settled window at a time."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path

import numpy as np

from . import ROOT, blend_v3, lab, phase
from .config import profile
from .model import cost, first_orders
from .prepare import labels
from .replay import write_csv

NAMES = (*lab.LAB, *blend_v3.PAPER_NAMES)
TECH = (*lab.indicators(np.ones(lab.BARS)), "pressure")
SCENARIOS = {"base": (0., 0.), "delay1s": (1., 0.), "extra_cent": (0., .01)}


def read(path, start, end):
    with path.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            row = json.loads(line)
            if start <= row["window"] < end and "evaluated" in row:
                yield row


def decision_inputs(rows):
    # The paper engine rounds the regular features to float32 before scoring,
    # whereas technical indicators stay at full precision.
    records = [r for r in rows if r.get("features")]
    features = {}
    if records:
        for k in set(records[0]["features"]) | set(TECH):
            dtype = bool if k.endswith("ready") else float if k in TECH else "f4"
            features[k] = np.array([[r["features"].get(k) for r in records]], dtype=dtype)
    return records, features


def arrival(books, start, deadline, down, ask, cap, shares, slip=0.):
    """Match the first book check that could have happened after the minimum delay."""
    i = int(down)
    for book in books:
        t = book["evaluated"]
        if t - book["read_ms"]/1000 < start or not book["asks"]:
            continue
        if t > deadline or t >= book["window"] + 300:
            break
        stamps = book["exchange"]
        if book["source"] == "ws" and min(stamps) < start:
            continue
        if stamps[i] < start or not -.1 <= t - stamps[i] <= .25:
            return "late_or_stale", None
        px, size = book["asks"][i]
        price = max(ask, px) + slip
        if not np.isfinite(price) or price > cap + 1e-9:
            return "above_limit", None
        if not np.isfinite(size) or size < shares:
            return "insufficient_depth", None
        return "filled", price
    return "missing_book", None


def decision_delay(row, name):
    event = row["models"].get(name)
    if isinstance(event, dict) and "decision" in event:
        return event["decision"] - row["evaluated"]
    return row["processing_ms"] / 1000


def replay(path, start, end, outcomes):
    calls, windows = [], set()
    accounts = {(v,n,s):profile(n).balance_usdc for v in ("before","revised")
                for n in NAMES for s in SCENARIOS}
    for w, group in groupby(read(path, start, end), key=lambda r:r["window"]):
        books = sorted(group, key=lambda r:r["evaluated"])
        rows, f = decision_inputs(books)
        if not rows or w not in outcomes:
            continue
        if windows and w <= max(windows):
            raise ValueError("Expected one time-ordered stream per market")
        windows.add(w)
        ages = np.array([r["evaluated"] - w for r in rows])
        old = blend_v3.candidates(f, ages, blend_v3.PAPER_NAMES)
        old.update(lab.candidates(f, ages, lab.LAB))
        new = phase.candidates(f, ages, NAMES)
        for version, decisions in (("before", old), ("revised", new)):
            for name, d in decisions.items():
                cfg = profile(name)
                size = cfg.paper.shares_per_trade
                # The cycle's measured duration can include database commits after the
                # signal. Use the actual decision timestamp when it was recorded.
                elapsed = np.array([decision_delay(r, name) for r in rows])
                ok = d.eligible[0] & (elapsed >= 0) & (elapsed <= .1) & (ages + elapsed <= cfg.signal.max_seconds_since_open)
                if not ok.any():
                    continue
                # One attempt per market, even on a miss. Insufficient cash can
                # defer a proposal until a lower limit becomes affordable.
                for scenario, (delay, slip) in SCENARIOS.items():
                    key = (version, name, scenario)
                    mask = ok.copy()
                    while mask.any():
                        i = mask.argmax()
                        d1 = replace(d, probability_up=d.probability_up[:,i:i+1], eligible=mask[None,i:i+1])
                        _, _, down, p, ask, limit = first_orders({k:f[k][:,i:i+1] for k in ("ua","da")}, d1)
                        if size*cost(limit[0], d.fee_rate) <= accounts[key]:
                            break
                        mask[i] = False
                    else:
                        continue
                    ts = rows[i]["evaluated"] + elapsed[i]
                    status, price = arrival(books, ts+(delay or cfg.paper.delay), ts+cfg.paper.timeout,
                                             down[0], ask[0], limit[0], size, slip)
                    correct = bool(down[0] != outcomes[w])
                    net = 0. if price is None else size*(correct - cost(price, d.fee_rate))
                    accounts[key] += net
                    calls.append(dict(window=w, utc=datetime.fromtimestamp(w, timezone.utc).isoformat(),
                                      bot=name, version=version, scenario=scenario, decision=ts,
                                      side="DOWN" if down[0] else "UP", score=p[0], ask=ask[0],
                                      cap=limit[0], status=status, price=price, correct=int(correct),
                                      net=net, balance=accounts[key]))
    return calls, windows


def metrics(rows):
    fills = [r for r in rows if r["status"] == "filled"]
    wins = sum(r["correct"] for r in fills)
    correct = sum(r["correct"] for r in rows)
    path = np.cumsum([0.] + [r["net"] for r in fills])
    return dict(signals=len(rows), correct=correct, signal_pct=100*correct/len(rows) if rows else None,
                fills=len(fills), wins=wins, losses=len(fills)-wins,
                win_pct=100*wins/len(fills) if fills else None, net=path[-1],
                drawdown=np.max(np.maximum.accumulate(path)-path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default="20261227", help="UTC date YYYYMMDD")
    parser.add_argument("--start", default="00:00")
    parser.add_argument("--end", default="21:35", help="UTC exclusive end time, or 24:00")
    parser.add_argument("--out", type=Path, default=ROOT/"research/data_adaptive/paper_phase")
    args = parser.parse_args()
    day = datetime.strptime(args.date, "%Y%m%d").replace(tzinfo=timezone.utc)

    def stamp(hm):
        if hm == "24:00":
            return int(day.timestamp())+86400
        time = datetime.strptime(hm, "%H:%M")
        return int(day.replace(hour=time.hour, minute=time.minute).timestamp())

    start, end = stamp(args.start), stamp(args.end)
    if start >= end or start%300 or end%300:
        parser.error("Use increasing, five-minute UTC boundaries")
    path = ROOT/"reports_adaptive/blend_lab/decisions"/(args.date+".jsonl")
    calls, windows = replay(path, start, end, labels(300))
    if not calls:
        parser.error("No labeled signals on this interval")
    summary = []
    for scenario in SCENARIOS:
        for bot in NAMES:
            for version in ("before","revised"):
                subset = [r for r in calls if (r["scenario"],r["bot"],r["version"]) == (scenario,bot,version)]
                row = dict(bot=bot, version=version, scenario=scenario, windows=len(windows), **metrics(subset))
                summary.append(row)
                if scenario == "base":
                    print(f"{bot:14s} {version:8s} {row['wins']:3d}W {row['losses']:3d}L {row['net']:+.2f}")
    args.out.mkdir(exist_ok=True, parents=True)
    write_csv(args.out/"orders.csv", calls)
    write_csv(args.out/"summary.csv", summary)


if __name__ == "__main__":
    main()
