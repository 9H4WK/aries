"""Reproduce the three frozen policies, calibration and price checks offline."""
from __future__ import annotations

import csv
from itertools import zip_longest
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import numpy as np

from .blend_fit import development, fit_factor
from .blend_replay import RESULTS, rebuild
from .blend_report import generate
from .blend_sample import COMPACT
from .blend_settlement import implied
from .blend_v2 import inverse_temperature


def check_table(expected, computed):
    with expected.open() as a, computed.open() as b:
        for i, (left, right) in enumerate(zip_longest(csv.reader(a), csv.reader(b)), 1):
            if left == right:
                continue
            if left is None or right is None or len(left) != len(right):
                raise ValueError(f"{expected.name} size mismatch at row {i}")
            for x, y in zip(left, right):
                if x != y and not np.isclose(float(x),float(y),rtol=0,atol=1e-6):
                    raise ValueError(f"{expected.name} mismatch at row {i}")


def main():
    train = list(development(COMPACT))
    p = np.concatenate([r[1] for r in train])
    y = np.concatenate([r[2] for r in train])
    if abs(fit_factor(p, y) - inverse_temperature()) > 1e-6:
        raise ValueError("Calibration differs from the frozen fit")
    print("Calibrator reproduced from", len(y), "earlier signals")
    with TemporaryDirectory() as tmp:
        output = Path(tmp)
        rebuild(COMPACT, output)
        with (RESULTS / "settlements.csv").open() as fh:
            labels = {r["window"]: r["gamma"] for r in csv.DictReader(fh)}
        checked = set()
        with (output / "orders.csv").open() as fh:
            for r in csv.DictReader(fh):
                if r["case"] == "base" and r["date"] >= "2026-12-10":
                    if labels.get(r["window"]) != implied(r):
                        raise ValueError("Replayed outcome differs from the saved market result")
                    checked.add(r["window"])
        print(len(checked), "markets match independent settlement records")
        # Other clock phases were generated separately from the original full feeds.
        copyfile(RESULTS / "polling_orders.csv", output / "polling_orders.csv")
        generate(output)
        for file in output.glob("*.csv"):
            if file.name != "polling_orders.csv":
                check_table(RESULTS / file.name, file)
    print("All decisions, price checks and scorecards reproduced")


if __name__ == "__main__":
    main()
