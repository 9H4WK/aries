"""BlendV2 adds a high-confidence entry while retaining Blend's eligible set.

Selection and price limits use raw scores. Calibration affects the probability
shown to the user only. No account data, executions or labels enter here.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

import numpy as np
from scipy.special import expit, logit

from .config import FILES, profile
from .model import NAMES, entry_mask, first_orders, inputs, signals

V2 = "BlendV2"
PAPER_NAMES = (*NAMES, V2)
PAIR = ("Blend", V2)


def extension(f, ages, probability_up):
    """The additional route in BlendV2, evaluated independently for diagnostics."""
    cfg = profile(V2)
    return entry_mask(f, ages, inputs(f, ages), probability_up, cfg,
                      cfg.high_confidence_entry, round_ask=True)


def candidates(f, ages, names):
    return signals(f, ages, (name for name in names if name in PAPER_NAMES))


@lru_cache(maxsize=1)
def inverse_temperature():
    path = Path(__file__).with_name("blend_v2_weights.json")
    value = float(json.loads(path.read_text())["inverse_temperature"])
    if not np.isfinite(value) or value <= 0:
        raise ValueError("Invalid BlendV2 calibration")
    return value


def calibrated(probability, factor=None):
    """Map probabilities to the observed reliability of selected signals."""
    if factor is None:
        factor = inverse_temperature()
    return expit(factor * logit(probability))


def orders(name, f, decision):
    rows, cols, down, raw, ask, cap = first_orders(f, decision)
    reported = calibrated(raw) if name in FILES and profile(name).calibrate_probability else raw
    return rows, cols, down, reported, ask, cap
