"""Third Blend candidate using the size of each venue's projected TWAP move."""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from . import blend_v2
from .config import profile
from .model import cost, inputs, ready, signals

V3 = "BlendV3"
TRIO = (*blend_v2.PAIR, V3)
PAPER_NAMES = (*blend_v2.PAPER_NAMES, V3)


def revision(f, ages, previous):
    """Apply a cross-venue check to marginal opportunities and catch fast moves."""
    cfg = profile(V3)
    veto, route = cfg.marginal_veto, cfg.fast_entry
    up = previous.probability_up
    sign = np.where(up >= .5, 1, -1)
    p = np.maximum(up, 1. - up)
    ask = np.where(sign > 0, f["ua"], f["da"]).astype(float).round(6)
    margin = p - cost(ask, cfg.execution.taker_fee_rate)
    x = inputs(f, ages)
    # Both projected changes are expressed in units of remaining uncertainty.
    weaker = np.minimum(sign * x["bn"], sign * x["cb"])
    marginal = ((p < veto.confidence_below) & (margin < veto.edge_below)
                & (weaker < veto.weaker_venue_z_below))
    half = sign * (x["bn_half"] + x["cb_half"]) / 2
    two = sign * (x["bn_two"] + x["cb_two"]) / 2
    fast = (ready(f, ages, cfg.signal)
            & (sign * f["bn_two"] > 0) & (sign * f["cb_two"] > 0)
            & (ask >= cfg.signal.min_ask) & (ask <= route.max_ask) & (margin >= route.min_edge)
            & (p >= route.min_confidence) & (weaker >= route.min_weaker_venue_z)
            & (two > route.min_impulse_2s) & (half > route.min_impulse_500ms))
    return replace(previous, eligible=(previous.eligible & ~marginal) | fast)


def candidates(f, ages, names):
    decisions = signals(f, ages, (name for name in names if name in PAPER_NAMES))
    if V3 in decisions:
        decisions[V3] = revision(f, ages, decisions[V3])
    return decisions


orders = blend_v2.orders
