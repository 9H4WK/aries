"""Evaluate frozen contenders and old profiles under a single execution rule."""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .archive import CACHE, ROOT
from .baselines import OLD, baseline
from .blend_v3 import PAPER_NAMES, candidates, orders as selected_orders
from .config import profile
from .model import FEE, NAMES, SHARES, cost, execution
from .prepare import LATENCIES, fill_key

# arrival index, adverse slippage per share, settlement fee coefficient
CASES = {"base": (0, 0, FEE), "fee05": (0, 0, .05), "1s": (1, 0, FEE),
         "1.5s": (2, 0, FEE), "1s+1c": (1, .01, FEE)}
PERIODS = {
    "development": ("2026-11-13", "2026-11-23"),
    "validation": ("2026-12-03", "2026-12-10"),
    "holdout": ("2026-12-10", "2026-12-20"),
    "shared": ("2026-12-14T01:00", "2026-12-19T14:00"),
}


def stamp(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def date(w):
    return datetime.fromtimestamp(w, timezone.utc).date().isoformat()


def evaluate(dayfile, names):
    """Produce one row per attempted order for all cost scenarios."""
    with np.load(dayfile) as data:
        ages = data["ages"]
        f = {key: data[key] for key in data.files
             if key not in ("windows", "outcome", "ages") and not key.startswith("fill")}
        models = candidates(f, ages, names) if set(names).intersection(PAPER_NAMES) else {}
        for name in names:
            if name in OLD:
                models[name] = baseline(name, f, ages)
        orders = {name: selected_orders(name, f, model) for name, model in models.items()}
        delays = set(LATENCIES)
        for name in orders:
            if name in PAPER_NAMES:
                cfg = profile(name)
                delays.add(cfg.paper.delay)
                if (cfg.signal.min_seconds_since_open < ages[0]
                        or cfg.signal.max_seconds_since_open >= ages[-1] + .25):
                    raise ValueError(f"{name} entry window outside stored grid. Rerun adaptive.prepare.")
        fills = {}
        for delay in delays:
            key = fill_key(delay)
            if key not in data.files:
                raise ValueError(f"Missing {delay:g}s fills. Rerun adaptive.prepare on full data.")
            fills[delay] = data[key]
        windows, y = data["windows"], data["outcome"]
    for name, (rows, cols, down, prob, seen, limit) in orders.items():
        paper = profile(name).paper if name in PAPER_NAMES else None
        shares = paper.shares_per_trade if paper else SHARES
        prices = {d: v[down.astype(int), rows, cols].astype(float) for d, v in fills.items()}
        for case, (i, slip, fee) in CASES.items():
            delay = LATENCIES[i]
            if paper:
                if case in ("base", "fee05"):
                    delay = paper.delay
                if case != "fee05":
                    fee = profile(name).execution.taker_fee_rate
            charged = execution(seen, limit, prices[delay], slip)
            for k, (r, c) in enumerate(zip(rows, cols)):
                filled = np.isfinite(charged[k])
                w = int(windows[r])
                won = int(y[r] != down[k])
                amount = float(shares * cost(charged[k], fee)) if filled else 0.
                # Descriptive only. No regime or settlement data enters first_orders.
                typical = np.hypot(float(f["medium"][r, c]), float(f["tick"][r, c])) / np.sqrt(2.)
                relative_vol = float(f["fast"][r, c]) / max(typical, 1e-6)
                yield dict(bot=name, case=case, date=date(w), window=w, age=float(ages[c]),
                           side="DOWN" if down[k] else "UP", probability=float(prob[k]),
                           seen=seen[k], limit=limit[k], filled=int(filled),
                           price=charged[k] if filled else "", won=won if filled else "",
                           spent=amount, net=won * shares - amount if filled else 0.,
                           signal_correct=won, relative_vol=relative_vol)


def paper(name):
    """Second comparator, the earlier bots' actual recorded simulation entries."""
    suffix = "" if name == "V5" else "_" + name.lower()
    folder = ROOT / ("reports" + suffix)
    with (folder / "window_pnl.csv").open() as fh:
        y = {int(r["window_start"]): r["winning_side"] for r in csv.DictReader(fh)
             if r["notes"] == "settled_from_polymarket_chainlink_twap"}
    with (folder / "paper_fills.csv").open() as fh:
        for r in csv.DictReader(fh):
            w = int(r["window_start"])
            if w not in y:
                continue
            paid = float(r["notional_usdc"])
            shares = float(r["shares"])
            won = int(y[w] == r["side"])
            for case, size in (("paper_original", shares), ("paper_five", SHARES)):
                amount = paid * size / shares
                yield dict(bot=name, case=case, date=date(w), window=w, filled=1,
                           won=won, spent=amount, net=won * size - amount)


def summarize(rows, dates):
    closed = [r for r in rows if r["filled"]]
    n = len(closed)
    wins = sum(r["won"] for r in closed)
    net = sum(r["net"] for r in closed)
    spend = sum(r["spent"] for r in closed)
    pnl = np.array([r["net"] for r in closed])
    equity = np.cumsum(np.r_[0., pnl])
    daily = dict.fromkeys(dates, 0.)
    for r in closed:
        daily[r["date"]] += r["net"]
    losses = -pnl[pnl < 0].sum()
    return dict(attempts=len(rows), trades=n, wins=wins, losses=n - wins,
                win_pct=100 * wins / n if n else "", net=net, spend=spend,
                return_pct=100 * net / spend if spend else "", avg=net / n if n else "",
                max_drawdown=float(np.max(np.maximum.accumulate(equity) - equity)),
                worst_trade=min(pnl, default=0.), gross_losses=losses,
                profit_factor=pnl[pnl > 0].sum() / losses if losses else "",
                up_days=sum(x > 0 for x in daily.values()), down_days=sum(x < 0 for x in daily.values()),
                worst_day=min(daily.values()), ex_best_day=net - max(daily.values())), daily


def write_csv(path, rows):
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 8) if isinstance(v, (float, np.floating)) else v
                             for k, v in row.items()})


def run(output, periods, cache=CACHE):
    output.mkdir(parents=True, exist_ok=True)
    records, used = defaultdict(list), defaultdict(dict)
    bounds = {k: tuple(map(stamp, PERIODS[k])) for k in periods}
    for path in sorted(cache.glob("grid-*.npz")):
        _, interval, day = path.stem.split("-")
        base = stamp(day[:4] + "-" + day[4:6] + "-" + day[6:])
        if not any(t0 < base + 86400 and t1 > base for t0, t1 in bounds.values()):
            continue
        with np.load(path) as grid:
            windows = grid["windows"]
        used[interval][date(base)] = windows
        names = NAMES + OLD[:-1] if interval == "300" else ("15M",)
        for row in evaluate(path, names):
            records[row["bot"], row["case"]].append(row)
    for name in OLD:
        for row in paper(name):
            records[name, row["case"]].append(row)
    summary, daily, attempts, coverage = [], [], [], []
    for period, (start, end) in bounds.items():
        dates = [d for d in used["300"] if start < stamp(d) + 86400 and end > stamp(d)]
        if not dates or set(dates) - used["900"].keys():
            raise ValueError(f"Missing grids for {period}. Run adaptive.archive and adaptive.prepare first.")
        for d in dates:
            counts = {iv: sum(start <= w < end for w in used[iv][d]) for iv in used}
            coverage.append(dict(period=period, day=d, markets_5m=counts["300"], markets_15m=counts["900"]))
        for case in (*CASES, "paper_original", "paper_five"):
            for name in (NAMES + OLD if case in CASES else OLD):
                rows = [r for r in records[name, case] if start <= r["window"] < end]
                result, days = summarize(rows, dates)
                if case.startswith("paper"):
                    result["attempts"] = ""
                summary.append(dict(period=period, case=case, bot=name, **result))
                daily.extend(dict(period=period, case=case, bot=name, day=d, net=p) for d,p in days.items())
                if case == "base" and (period != "shared" or "holdout" not in bounds):
                    attempts.extend(rows)
        print(period, " | Markets", sum(r["markets_5m"] for r in coverage if r["period"] == period))
        print("bot       n    losses    net     return    drawdown   ex_best_day")
        board = [r for r in summary if r["case"] == "base" and r["period"] == period]
        for r in sorted(board, key=lambda x: -x["net"]):
            print(f"{r['bot']:7} {r['trades']:4}   {r['losses']:4}   {r['net']:7.2f}"
                  f"   {r['return_pct'] or 0:6.2f}%  {r['max_drawdown']:6.2f}      {r['ex_best_day']:6.2f}")
    for title, table in (("comparison", summary), ("daily", daily),
                         ("attempts", attempts), ("coverage", coverage)):
        if table:
            write_csv(output / (title + ".csv"), table)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "reports_adaptive/replay")
    parser.add_argument("--periods", choices=PERIODS, nargs="+", default=list(PERIODS))
    args = parser.parse_args()
    run(args.out, args.periods)
