"""Reproduce the BlendV2 calibration from development decisions only."""
from __future__ import annotations

import json

import numpy as np
from scipy.optimize import brentq
from scipy.special import expit, logit

from .archive import CACHE
from .blend_v2 import V2, candidates
from .model import first_orders

PERIODS = (("20261113", "20261122"), ("20261203", "20261209"))


def fit_factor(p, y):
    """Regularized logistic calibration with no intercept, centered at identity."""
    p = np.asarray(p, dtype=float)
    y = np.asarray(y, dtype=float)
    if (p.ndim != 1 or p.shape != y.shape or not len(p)
            or not np.all((p > .5) & (p < 1)) or not np.isin(y, [0, 1]).all()):
        raise ValueError("Expected finite side probabilities and binary outcomes")
    x = logit(p)

    def gradient(factor):
        return x @ (expit(x * factor) - y) + 10 * (factor - 1)

    return float(brentq(gradient, .01, 10.))


def development(cache=CACHE):
    for lo, hi in PERIODS:
        for day in range(int(lo), int(hi) + 1):
            with np.load(cache / f"grid-300-{day}.npz") as data:
                f = {k: data[k] for k in data.files
                     if k not in ("windows", "outcome", "ages") and not k.startswith("fill")}
                decision = candidates(f, data["ages"], (V2,))[V2]
                rows, _, down, p, _, _ = first_orders(f, decision)
                yield day, p, (data["outcome"][rows] != down).astype(int)


def fit():
    train = list(development())
    p = np.concatenate([r[1] for r in train])
    y = np.concatenate([r[2] for r in train])
    return dict(periods=PERIODS, signals=len(y), correct=int(y.sum()),
                inverse_temperature=round(fit_factor(p, y), 10))


if __name__ == "__main__":
    print(json.dumps(fit(), indent=2))
