"""Rebuild paired simulated entries using the frozen signal rules."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from .archive import ROOT, CACHE
from .blend_v3 import TRIO
from .replay import evaluate, write_csv

RESULTS = ROOT / "reports_adaptive/blend_v2"


def rebuild(cache=CACHE, dest=RESULTS, *, verify_original=True):
    dest.mkdir(exist_ok=True, parents=True)
    records, days = [], []
    for path in sorted(cache.glob("grid-300-*.npz")):
        day = path.stem[-8:]
        if "20261113" <= day <= "20261122" or "20261203" <= day <= "20261219":
            days.append(day)
            records.extend(evaluate(path, TRIO))
    if len(days) != 27:
        raise ValueError(f"Expected 27 daily grids, found {len(days)}. Rebuild the archive and prepare grids first.")
    # Verify the original benchmark, including unfilled opportunities.
    original = ROOT / "reports_adaptive/replay/attempts.csv"
    if verify_original and original.is_file():
        with original.open() as file:
            prior = {int(r["window"]): r for r in csv.DictReader(file) if r["bot"] == "Blend"}
        fresh = [r for r in records if r["bot"] == "Blend" and r["case"] == "base"]
        if len(fresh) != len(prior):
            raise ValueError("Original Blend attempt count changed")
        for r in fresh:
            old = prior[r["window"]]
            for key, value in r.items():
                if str(value) != old[key] and abs(float(value) - float(old[key])) > 1e-7:
                    raise ValueError(f"Benchmark changed at {r['window']} in {key}")
        print(len(fresh), "original Blend signals reproduced")
    write_csv(dest / "orders.csv", records)
    extra = cache / "grid-300-20261223.npz"
    if extra.exists():
        from .replay import stamp
        recent = [r for r in evaluate(extra, TRIO) if r["window"] < stamp("2026-12-23T11:40")]
        if recent:
            write_csv(dest / "recent.csv", recent)
        for bot in TRIO:
            rows = [r for r in recent if r["bot"] == bot and r["case"] == "base"]
            print("Dec 23", bot, len(rows), "calls,", sum(r["filled"] for r in rows),
                  "fills,", sum(r["net"] < 0 for r in rows), "losses")
    for name in TRIO:
        r = [x for x in records if x["bot"] == name and x["case"] == "base" and x["date"] >= "2026-12-10"]
        print(name, len(r), "calls,", sum(x["signal_correct"] for x in r), "correct,",
              sum(x["filled"] for x in r), "fills,", sum(x["net"] < 0 for x in r), "losses,",
              round(sum(x["net"] for x in r), 2), "net")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=RESULTS,
                        help="Use a separate directory for experiments with edited profiles")
    output = parser.parse_args().out
    rebuild(dest=output, verify_original=output.resolve() == RESULTS.resolve())
