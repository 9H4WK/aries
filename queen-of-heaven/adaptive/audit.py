"""Diagnose price divergence independently of the frozen replay.

A later taker trade is NOT a fill confirmation. Compare multiple timestamp
offsets and keep a separate stress in which every unconfirmed loss is charged.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
import math

import numpy as np

from .archive import ROOT, CACHE
from .features import asof
from .config import FILES, profile
from .model import FEE, SHARES, cost
from .public_trades import OUT
from .replay import stamp, date, summarize, write_csv

REPLAY = ROOT / "reports_adaptive/replay"
PREFIX_END = stamp("2026-12-14")
START = stamp("2026-12-10")
END = stamp("2026-12-19T14:00")


def read(path):
    with path.open() as fh:
        return list(csv.DictReader(fh))


def quote_errors():
    """Compare recorder asks with the independent V5 paper process by receipt time."""
    grouped = defaultdict(list)
    for row in read(ROOT / "reports/paper_fills.csv"):
        time = float(row["created_at"])
        if START <= time < END:
            grouped[date(time)].append(row)
    for day, rows in sorted(grouped.items()):
        with np.load(CACHE / (day.replace("-", "") + ".npz")) as tape:
            t = np.array([float(r["created_at"]) for r in rows])
            q = asof(tape["pm"], t)
            col = np.array([3 if r["side"] == "UP" else 5 for r in rows])
            seen = q[np.arange(len(t)), col]
            valid = np.isfinite(seen) & (t-q[:, 0] <= 1.75) & (q[:, 1] == t//300*300)
            errors = np.abs(seen - np.array([float(r["price"]) for r in rows]))
            yield dict(day=day, paper=len(t), matched=int(valid.sum()),
                       within_cent=int(((errors <= .010001) & valid).sum()),
                       mean_abs_error=float(np.mean(errors[valid])) if valid.any() else "",
                       p90_bn_delay=float(np.percentile(tape["bn"][:,0]-tape["bn"][:,1],90)))


def terms(r):
    if r.get("bot") in FILES:
        paper = profile(r["bot"]).paper
        return paper.shares_per_trade, profile(r["bot"]).execution.taker_fee_rate, paper.delay
    return SHARES, FEE, .5


def confirm(r, trades, offset):
    """Stress the original attempt at a 2s bucket, pegged to the most expensive BUY.

    No price improvement, no second attempt. Only the same outcome's buys
    count, with enough total shares for the configured order. Status is diagnostic only.
    """
    shares, _, delay = terms(r)
    t = r["window"] + math.ceil(float(r["age"]) + delay) + offset
    buys = [(p, size) for ts, side, action, p, size in trades
            if t <= ts < t + 2 and side == r["side"] and action == "BUY"]
    if sum(size for _,size in buys) < shares:
        return "insufficient_volume", None
    worst = max(p for p, _ in buys)
    if worst > float(r["limit"]) + 1e-6:
        return "above_limit", None
    return "supported", max(float(r["price"]), worst)


def stress(r, price, keep_losses):
    row = r.copy()
    if price is None and (not keep_losses or r["won"]):
        row.update(net=0., spent=0., filled=0)
    else:
        paid = float(r["limit"]) if price is None else price
        shares, fee, _ = terms(r)
        row.update(spent=shares * cost(paid, fee), net=shares * (r["won"] - cost(paid, fee)))
    return row


def main(public_only=False):
    if not public_only:
        write_csv(REPLAY / "quote_check.csv", list(quote_errors()))
    rows = [r for r in read(REPLAY / "attempts.csv") if START <= int(r["window"]) < END]
    if not rows:
        raise ValueError("No holdout attempts. Run adaptive.replay with the holdout period.")
    keys = {(int(r["window"]), 900 if r["bot"] == "15M" else 300) for r in rows}
    prints = {}
    for w, iv in sorted(keys):
        data = json.loads((OUT / f"{w}-{iv}.json").read_text())
        prints[w, iv] = data
    cases = defaultdict(list)
    details = []
    for r in rows:
        bot = r["bot"]
        w = int(r["window"])
        iv = 900 if bot == "15M" else 300
        r.update(window=w, won=int(r["won"] or 0), net=float(r["net"]),
                 filled=int(r["filled"]), spent=float(r["spent"]))
        cases[bot,"base"].append(r)
        for offset in range(5):
            if not r["filled"]:
                cases[bot,f"tape+{offset}"].append(r)
                cases[bot,f"losses+{offset}"].append(r)
                continue
            data = prints[w,iv]
            if data["from"] > w + int(float(r["age"])):
                raise ValueError(f"Incomplete public trade range for {w}")
            status, price = confirm(r, data["prints"], offset)
            cases[bot,f"tape+{offset}"].append(stress(r, price, False))
            cases[bot,f"losses+{offset}"].append(stress(r, price, True))
            details.append(dict(bot=bot,window=w,side=r["side"],age=r["age"],offset=offset,
                                price=r["price"],limit=r["limit"],status=status,
                                checked_price=price if price is not None else "",won=r["won"]))
    output = []
    for part, lo, hi in (("holdout", START, END), ("Dec10-13", START, PREFIX_END),
                         ("Dec14-19", PREFIX_END, END)):
        dates = [date(w) for w in range(lo,hi,86400)]
        for (bot, case), bucket in cases.items():
            selected = [r for r in bucket if lo <= r["window"] < hi]
            m,_ = summarize(selected, dates)
            output.append(dict(period=part, case=case, bot=bot, **m))
    write_csv(REPLAY / "price_checks.csv", details)
    write_csv(REPLAY / "audit.csv", output)
    print(len(keys), "markets checked")
    for case in ("base","tape+2","losses+2"):
        for r in sorted([q for q in output if q["period"] == "holdout" and q["case"] == case],
                        key=lambda r: -r["net"]):
            print(case,r["bot"], r["trades"], r["losses"], round(r["net"],2),
                  round(r["return_pct"] or 0,2), round(r["max_drawdown"],2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-only", action="store_true", help="Use saved prints and attempts only")
    main(parser.parse_args().public_only)
