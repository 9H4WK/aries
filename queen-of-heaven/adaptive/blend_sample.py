"""Small offline replay grids for the three fixed Blend policies.

Exclude ticks that fail a common necessary condition using only the BTC feeds.
No probability, later quote or settlement is used in this mask. Keep original
matrix shapes so the exact same strategy and execution code can be rerun.
"""
import numpy as np

from .archive import CACHE
from .blend_replay import RESULTS
from .model import inputs

COMPACT = RESULTS / "compact"


def qualifying(f, ages):
    x = inputs(f, ages)
    impulse = np.abs((x["bn_two"] + x["cb_two"]) / 2)
    same_sign = ((f["bn_two"] > 0) & (f["cb_two"] > 0)) | (
        (f["bn_two"] < 0) & (f["cb_two"] < 0))
    half = np.abs((x["bn_half"] + x["cb_half"]) / 2)
    necessary = (impulse > .55) | ((impulse > .25) & (half > .25))
    return (same_sign & necessary & f["bn_ready"] & f["cb_ready"]
            & (ages >= 150) & (ages <= 290))


def main():
    COMPACT.mkdir(exist_ok=True, parents=True)
    total = 0
    for path in sorted(CACHE.glob("grid-300-*.npz")):
        day = path.stem[-8:]
        if not ("20261113" <= day <= "20261122" or "20261203" <= day <= "20261219"
                or day == "20261223"):
            continue
        with np.load(path) as data:
            f = {k: data[k] for k in data.files
                 if k not in ("windows", "outcome", "ages") and not k.startswith("fill")}
            ages = data["ages"]
            keep = qualifying(f, ages)
            total += int(keep.sum())
            for values in f.values():
                values[~keep] = np.nan if values.dtype.kind == "f" else False
            payload = dict(f, ages=ages, windows=data["windows"], outcome=data["outcome"])
            for key in ("fill0", "fill1", "fill2"):
                values = data[key]
                values[:, ~keep] = np.nan
                payload[key] = values
        np.savez_compressed(COMPACT / path.name, **payload)
    print(total, "time points retained before scoring")


if __name__ == "__main__":
    main()
