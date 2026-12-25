"""Reproduce the three regularized paper regressions from local Dec 3–9 grids."""
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from .archive import CACHE
from .model import inputs, quality
from .phase import BOUNDARIES, FEATURES, design

TRAIN_DAYS = tuple(f"202612{day:02d}" for day in range(3, 10))
PENALTY = 75.


def samples(path: Path):
    with np.load(path) as a:
        f = {k:a[k] for k in a if k not in ("ages", "outcome", "windows") and not k.startswith("fill")}
        ages = np.broadcast_to(a["ages"], f["ua"].shape)
        mid = (f["ua"] + f["ub"]) / 2
        ok = (quality(f) & (ages >= 150) & (ages <= 290) & (ages % 2 == 0)
              & (mid > .01) & (mid < .99))
        y = np.broadcast_to(a["outcome"][:, None], ok.shape)[ok]
        w = np.broadcast_to(a["windows"][:, None], ok.shape)[ok]
        ages = ages[ok]
        f = {k:v[ok] for k,v in f.items()}
        return design(f, inputs(f, ages)), ages, y, w


def fit(X, y):
    # Shrink toward the book midpoint. No intercept so swapping sides flips the forecast.
    prior = np.zeros(X.shape[1])
    prior[0] = 1

    def objective(beta):
        z, delta = X @ beta, beta - prior
        loss = np.logaddexp(0, z).sum() - y @ z + PENALTY * (delta @ delta)
        gradient = X.T @ (expit(z) - y) + 2 * PENALTY * delta
        return loss, gradient

    result = minimize(objective, prior, jac=True, method="L-BFGS-B", tol=1e-10)
    if not result.success:
        raise RuntimeError(result.message)
    return result.x.round(10).tolist()


def train(folder=CACHE/"month20261223"):
    batches = [samples(folder/f"grid-300-{day}.npz") for day in TRAIN_DAYS]
    X, ages, y, w = (np.concatenate(cols) for cols in zip(*batches))
    good = np.isfinite(X).all(axis=1)
    stages = np.searchsorted(BOUNDARIES, ages, side="right")
    weights, counts = [], []
    for stage in range(len(BOUNDARIES)+1):
        keep = good & (stages == stage)
        weights.append(fit(X[keep], y[keep]))
        counts.append(dict(markets=len(np.unique(w[keep])), snapshots=int(keep.sum())))
    return dict(training=TRAIN_DAYS, markets=len(np.unique(w[good])), penalty=PENALTY, samples=counts,
                boundaries=BOUNDARIES, features=FEATURES, coefficients=weights)


if __name__ == "__main__":
    print(json.dumps(train(), indent=2))
