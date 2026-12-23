"""Reproduce the three-model comparison from the exported decisions and public prints."""
from __future__ import annotations

import json
from collections import defaultdict

import numpy as np

from .audit import confirm, read, stress
from .blend_prices import PRINTS
from .blend_replay import RESULTS
from .blend_v2 import calibrated, inverse_temperature
from .blend_v3 import TRIO
from .config import profile
from .replay import CASES, summarize, write_csv

TEST = "2026-12-10"
BREAK = "2026-12-14"
PARTS = {
    "test": (TEST, "2026-12-20"),
    "early": (TEST, BREAK),
    "late": (BREAK, "2026-12-20"),
    "development": ("2026-11-13", TEST),
    "november": ("2026-11-13", "2026-11-23"),
    "december_dev": ("2026-12-03", TEST),
    "combined": ("2026-11-13", "2026-12-20"),
}


def reliability(p, y):
    p = np.clip(np.asarray(p, dtype=float), 1e-12, 1 - 1e-12)
    y = np.asarray(y, dtype=float)
    if not len(y):
        return dict(mean_probability_pct="", brier="", log_loss="")
    return dict(mean_probability_pct=100*p.mean(), brier=((p-y)**2).mean(),
                log_loss=-(y*np.log(p)+(1-y)*np.log1p(-p)).mean())


def signal_metrics(rows):
    y = np.array([r["signal_correct"] for r in rows], dtype=int)
    return dict(correct=int(y.sum()), accuracy_pct=100*y.mean() if len(y) else "",
                **reliability([r["probability"] for r in rows], y))


def load_orders(path):
    records = defaultdict(list)
    for r in read(path):
        for k in ("window", "filled", "signal_correct"):
            r[k] = int(r[k])
        for k in ("age", "probability", "net", "spent", "seen", "limit"):
            r[k] = float(r[k])
        r["won"] = int(r["won"]) if r["filled"] else None
        records[r["bot"], r["case"]].append(r)
    for rows in records.values():
        rows.sort(key=lambda r: r["window"])
        if len(set(r["window"] for r in rows)) != len(rows):
            raise ValueError("Duplicate attempt in a market")
    return records


def paired(a, b):
    """Count the markets retained, added or lost. A higher total can hide turnover."""
    left, right = ({r["window"]: r for r in rows} for rows in (a, b))
    old, new = ({w for w, r in book.items() if r["filled"]} for book in (left, right))
    both = left.keys() & right.keys()
    added = new - old
    return dict(old_signals=len(left), candidate_signals=len(right),
                skipped_signals=len(left.keys() - right.keys()),
                earlier=sum(right[w]["age"] < left[w]["age"] for w in both),
                different_side=sum(right[w]["side"] != left[w]["side"] for w in both),
                old_fills=len(old), candidate_fills=len(new), retained=len(old & new),
                lost_fills=len(old - new), new_fills=len(added),
                new_wins=sum(right[w]["won"] for w in added),
                new_net=sum(right[w]["net"] for w in sorted(added)),
                net_delta=sum(r["net"] for r in b) - sum(r["net"] for r in a))


def audit(records, folder):
    summaries, details = [], []
    tape = {}
    for bot in TRIO:
        sample = [r for r in records[bot, "base"] if r["date"] >= TEST]
        days = sorted({r["date"] for r in sample})
        groups = defaultdict(list)
        for r in sample:
            if not r["filled"]:
                continue
            w = r["window"]
            if w not in tape:
                tape[w] = json.loads((folder / f"{w}-300.json").read_text())
            if tape[w]["from"] > w + int(r["age"]):
                raise ValueError(f"Public trade coverage starts too late at {w}")
            for offset in range(5):
                reason, price = confirm(r, tape[w]["prints"], offset)
                details.append(dict(bot=bot,window=w,offset=offset,status=reason,
                                    price=price if price is not None else ""))
                for charge in (False, True):
                    groups[offset, charge].append(stress(r, price, charge))
        for (offset, charge), rows in groups.items():
            summary, _ = summarize(rows, days)
            # This audit starts with base fills. Original attempt count is preserved.
            summary["attempts"] = len(sample)
            summaries.append(dict(bot=bot, offset_s=offset, keep_unsupported_losses=int(charge), **summary))
    return summaries, details


def polling(path):
    bucket = defaultdict(list)
    for row in read(path):
        bucket[float(row["interval_ms"]),float(row["offset_ms"]),row["bot"]].append(row)
    for (step, offset, name), rows in sorted(bucket.items()):
        y = np.array([int(r["correct"]) for r in rows])
        filled = np.array([int(r["filled"]) for r in rows], dtype=bool)
        yield dict(interval_ms=step, offset_ms=offset, bot=name, attempts=len(rows),
                   accuracy_pct=y.mean()*100, trades=int(filled.sum()),
                   losses=int((1-y[filled]).sum()), win_pct=100*y[filled].mean() if filled.any() else "",
                   net=sum(float(r["net"]) for r in rows))


def overview(scores, checked):
    """Concise side-by-side export."""
    for period in ("test", "early", "late", "development", "combined", "fresh_23"):
        rows = [r for r in scores if r["period"] == period and r["case"] == "base"]
        if not rows:
            continue
        a, b, c = rows
        fields = (
            ("attempts", "Signals", "count"), ("accuracy_pct", "Signal accuracy", "%"),
            ("trades", "Fills", "count"), ("wins", "Wins", "count"),
            ("losses", "Losses", "count"), ("win_pct", "Filled win rate", "%"),
            ("net", "Simulated net after fees", "USDC"), ("spend", "Total spend", "USDC"),
            ("return_pct", "Return on spend", "%"), ("max_drawdown", "Drawdown", "USDC"),
            ("brier", "Brier score (lower is better)", "score"),
            ("log_loss", "Log loss (lower is better)", "score"))
        for key, label, unit in fields:
            digits = 6 if unit == "score" else 2
            yield dict(period=period, metric=label, unit=unit,
                       Blend=round(a[key], digits), BlendV2=round(b[key], digits),
                       BlendV3=round(c[key], digits))
    for offset in range(5):
        a, b, c = [r for r in checked if r["offset_s"] == offset and not r["keep_unsupported_losses"]]
        for key, label, unit in (("trades", "Trades passing price check", "count"),
                                 ("net", "Public price check net", "USDC")):
            yield dict(period="test", metric=f"{label} (+{offset}s)", unit=unit,
                       Blend=round(a[key], 2), BlendV2=round(b[key], 2),
                       BlendV3=round(c[key], 2))


def generate(dest=RESULTS, folder=PRINTS):
    data = load_orders(dest / "orders.csv")
    scores, days, turnover, calibration = [], [], [], []
    for period, (lo, hi) in PARTS.items():
        dates = sorted({r["date"] for r in data["Blend","base"] if lo <= r["date"] < hi})
        if not dates:
            raise ValueError(f"No data for {period}")
        for case in CASES:
            pair = []
            for name in TRIO:
                rows = [r for r in data[name,case] if lo <= r["date"] < hi]
                pair.append(rows)
                total, _ = summarize(rows, dates)
                scores.append(dict(period=period, case=case, bot=name, **signal_metrics(rows), **total))
                if case != "base":
                    continue
                p = np.array([r["probability"] for r in rows])
                y = np.array([r["signal_correct"] for r in rows])
                # Source probabilities were rounded to eight decimals in the CSV.
                raw = calibrated(p, 1/inverse_temperature()) if profile(name).calibrate_probability else p
                for method, q in (("raw", raw), ("calibrated", calibrated(raw))):
                    calibration.append(dict(period=period, decisions=name, scoring=method,
                                            signals=len(rows), accuracy_pct=y.mean()*100,
                                            **reliability(q, y)))
                if period == "combined":
                    for day in dates:
                        chosen = [r for r in rows if r["date"] == day]
                        metrics, _ = summarize(chosen, [day])
                        days.append(dict(day=day, bot=name, **signal_metrics(chosen), **metrics))
            for name, challenger in zip(TRIO[1:], pair[1:]):
                turnover.append(dict(period=period, case=case, bot=name, **paired(pair[0], challenger)))
    checked, details = audit(data, folder)
    old = {r["window"]: r for r in data["Blend", "base"]}
    matches = {(r["bot"], r["window"]): r["status"] for r in details if not r["offset"]}
    write_csv(dest / "additional_signals.csv", [
        dict(r, public_check=matches.get((name,r["window"]), "not_filled"))
        for name in TRIO[1:] for r in data[name, "base"]
        if r["window"] not in old and r["date"] >= TEST])
    if (dest / "recent.csv").is_file():
        fresh = load_orders(dest / "recent.csv")
        for name in TRIO:
            rows = fresh[name, "base"]
            values, _ = summarize(rows, ["2026-12-23"])
            scores.append(dict(period="fresh_23", case="base", bot=name, **signal_metrics(rows), **values))
    write_csv(dest / "overview.csv", list(overview(scores, checked)))
    clocks = list(polling(dest / "polling_orders.csv"))
    for name in TRIO:
        exact = next(r for r in scores if r["period"] == "test" and r["case"] == "base"
                     and r["bot"] == name)
        first = next(r for r in clocks if r["bot"] == name and r["interval_ms"] == 250
                     and r["offset_ms"] == 0)
        if not all(np.isclose(exact[k], first[k], atol=1e-5, rtol=0)
                   for k in ("attempts","accuracy_pct","trades","losses","win_pct","net")):
            raise ValueError("Independent timing replay does not match the main run")
    for title, table in (("comparison", scores), ("daily", days), ("retention", turnover),
                         ("calibration", calibration), ("public_prices", checked),
                         ("price_detail", details), ("timing", clocks)):
        write_csv(dest / (title + ".csv"), table)
    for r in scores:
        if r["case"] == "base":
            print(f"{r['period']:15} {r['bot']:7} {r['trades']:4} fills  {r['losses']:2} losses"
                  f"  {r['win_pct']:.2f}% wins  {r['accuracy_pct']:.2f}% signals  {r['net']:+.2f} USDC")


if __name__ == "__main__":
    generate()
