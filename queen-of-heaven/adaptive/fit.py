"""Fit ridge logistic coefficients on chronological development data only."""
import json
from pathlib import Path
import numpy as np
from scipy.special import expit
from scipy.optimize import minimize

from .archive import CACHE
from .model import inputs, quality


def fit(last="20261112"):
    design, targets = [], []
    for path in sorted(CACHE.glob("grid-300-*.npz")):
        if path.stem[-8:] > last:
            break
        with np.load(path) as data:
            ages = data["ages"]
            train = (ages >= 150) & (ages < 296) & (ages % 1 == 0)
            f = {k: data[k][:, train] for k in data if k not in ("ages", "outcome", "windows") and not k.startswith("fill")}
            x = inputs(f, ages[train])
            ok = quality(f)
            X = np.column_stack([v[ok] for v in x.values()])
            y = np.broadcast_to(data["outcome"][:, None], ok.shape)[ok]
            valid = np.isfinite(X).all(axis=1)
            design.append(X[valid])
            targets.append(y[valid])
    X = np.concatenate(design).astype(float)
    y = np.concatenate(targets).astype(float)

    def loss(b):
        z = X @ b
        return np.logaddexp(0, z).sum() - y @ z + 100 * (b @ b), X.T @ (expit(z) - y) + 200 * b

    result = minimize(loss, np.zeros(X.shape[1]), jac=True, method="L-BFGS-B", tol=1e-12)
    if not result.success:
        raise RuntimeError(result.message)
    return dict(zip(x, result.x.round(8).tolist()))


if __name__ == "__main__":
    print(json.dumps(fit(), indent=2))
