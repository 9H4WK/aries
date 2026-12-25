"""Reconstruct the original signal rules from their named strategy profiles.

Equal sizes, snapshot clock, maximum attempts and delay apply to all bots.
The recorded paper fills are scored separately by replay.py.
"""
from functools import lru_cache

import numpy as np
from scipy.special import ndtr
import yaml

from .archive import ROOT
from .model import Decision, cost, horizon

OLD = ("V5", "V4", "V1", "V5H", "S4X", "V4Q", "L18R", "S4T", "ENSX", "15M")


@lru_cache(maxsize=None)
def profile(name):
    if name in OLD and name not in ("V5", "V4", "V1", "15M"):
        return yaml.safe_load((ROOT / "adaptive/historical/baselines.yaml").read_text())[name]
    config = "config_15m.yaml" if name == "15M" else f"config_5m_{name.lower()}.yaml"
    return yaml.safe_load((ROOT / config).read_text())


def fresh_setup(eligible, down, ages, start, gap):
    """Bridge <= gap intervening blank whole seconds as in queen_of_heaven."""
    result = np.zeros_like(eligible)
    for i in np.flatnonzero(eligible.any(axis=1)):
        prior, last, began = None, -100, -100
        for j in np.flatnonzero(eligible[i]):
            t = int(ages[j])
            if prior != down[i, j] or t - last > gap + 1:
                began = t
            prior, last = down[i, j], t
            if began >= start:
                result[i, j] = True
                break
    return result


def baseline(name, f, ages):
    cfg = profile(name)
    q = cfg["queen_of_heaven"]
    part, h = horizon(np.floor(ages), cfg["bot"]["interval_seconds"])
    a, b, c = q["twap_momentum"]
    drift = (a * f["bn_two"] + b * (f["bn_five"] - f["bn_two"])
             + c * (f["bn_ten"] - f["bn_five"]))
    distance = f["bn"] + part * drift
    components = q.get("twap_ensemble") or [{
        "vol_window_seconds": q["twap_vol_window_seconds"],
        "vol_horizon_seconds": q.get("twap_vol_horizon_seconds", 1),
        "vol_multiplier": q["twap_vol_multiplier"],
    }]
    parts = []
    eps = q["twap_flip_rate"]
    for comp in components:
        spec = comp["vol_window_seconds"], comp["vol_horizon_seconds"]
        series = {(900, 1): "tick", (900, 30): "medium", (1800, 15): "slow"}[spec]
        z = distance / (f[series] * h * comp["vol_multiplier"])
        parts.append(eps + (1 - 2 * eps) * ndtr(z))
    p = sum(parts) / len(parts)
    down = p < .5
    ask = np.where(down, f["da"], f["ua"]).astype(float).round(6)
    confidence = np.maximum(p, 1 - p)
    ready = f["long_ready"] if q["twap_vol_window_seconds"] == 1800 else f["bn_ready"]
    candidate = (ready & (f["bn_age"] <= 3) & (f["lag"] <= 2)
                 & (ask >= q["min_pm_ask"]) & (ask <= q["max_pm_ask"])
                 & (confidence >= q["min_model_probability"])
                 & (confidence - cost(ask) >= q["min_edge_after_fee"])
                 & (np.floor(ages) <= q["max_seconds_since_open"]))
    if cfg["bot"]["interval_seconds"] == 300:
        candidate &= (ages >= 150) & (ages < 296)
    fresh = fresh_setup(candidate, down, ages, q["min_seconds_since_open"],
                        q["pre_window_setup_gap_seconds"])
    return Decision(p, fresh, floor=q["limit_edge_floor"],
                    tolerance=cfg["paper"]["limit_tolerance"], ceiling=.99)
