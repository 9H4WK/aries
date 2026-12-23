"""Signal generation only. No fills, account data or outcomes here."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.special import expit, logit, ndtr

from .config import HORIZONS, profile

# Fixed comparison assumptions for legacy strategies and historical ledgers.
FEE = 0.07
SHARES = 5
NAMES = ("Surge", "Relay", "Blend")
WEIGHTS = json.loads(Path(__file__).with_name("weights.json").read_text())


@dataclass(frozen=True)
class Decision:
    probability_up: np.ndarray
    eligible: np.ndarray
    floor: float
    tolerance: float = .01
    ceiling: float = .95
    fee_rate: float = FEE


def cost(p, rate=FEE):
    return p + rate * p * (1 - p)


def quality(f, max_spread=.05):
    ua, ub, da, db = (f[k] for k in ("ua", "ub", "da", "db"))
    return (f["bn_ready"] & f["cb_ready"] & (f["bn_age"] <= 3) & (f["cb_age"] <= 3)
            & (f["lag"] < .75) & (f["lag"] >= -.1) & (ub > 0) & (db > 0)
            & (ub < ua) & (db < da) & (ua < 1) & (da < 1)
            & (np.abs(ua + db - 1) < .011) & (np.abs(da + ub - 1) < .011)
            & (ua - ub <= max_spread + .00001) & (da - db <= max_spread + .00001))


def horizon(ages, interval=300):
    """Fraction of the average still floating and SD for a unit random walk."""
    remaining = interval - ages
    part = np.minimum(1, remaining / 60)
    return part, np.sqrt(np.where(remaining > 60, remaining - 40, remaining**3 / 10800))


def scale(f, ages):
    """Mix 90s and 900s noise. Retain uncertainty about the oracle basis at expiry."""
    _, h = horizon(ages)
    vol = np.maximum(f["price"] * .000012,
                     np.sqrt(.4 * f["medium"]**2 + .35 * f["fast"]**2 + .25 * f["tick"]**2))
    return np.hypot(vol * h, f["price"] * .000045)


def inputs(f, ages):
    """Past movement and variance at multiple time scales, on comparable units."""
    part, _ = horizon(ages)
    denom = scale(f, ages)
    mid = (f["ub"] + f["ua"]) / 2
    x = {"book": logit(np.clip(mid, .005, .995)),
         "bn": np.clip(f["bn"] / denom, -4, 4), "cb": np.clip(f["cb"] / denom, -4, 4)}
    for key in ("bn", "cb"):
        for lag in ("half", "two", "five", "ten"):
            x[key + "_" + lag] = np.clip(part * f[key + "_" + lag] / denom, -3, 3)
    for lag in (1, 4):
        x[f"book{lag}"] = np.nan_to_num(mid - f[f"mid{lag}"]) * 5
    return x


def kinetic(f, ages):
    """Structural forecast from two proxies for the final 60-second TWAP."""
    part, _ = horizon(ages)

    def drift(key):
        return (.18 * f[key + "_half"] + .18 * f[key + "_two"]
                + .08 * f[key + "_five"] + .04 * f[key + "_ten"])

    gap = (.70 * (f["bn"] + part * drift("bn"))
           + .30 * (f["cb"] + part * drift("cb")))
    return .01 + .98 * ndtr(gap / scale(f, ages))


def ready(f, ages, signal):
    return (quality(f, signal.max_spread) & (ages >= signal.min_seconds_since_open)
            & (ages <= signal.max_seconds_since_open))


def entry_mask(f, ages, x, p_up, cfg, rule, *, round_ask=False):
    direction = np.where(p_up >= .5, 1, -1)
    p = np.maximum(p_up, 1 - p_up)
    ask = np.where(p_up >= .5, f["ua"], f["da"])
    if round_ask:
        ask = ask.astype(float).round(6)
    lag = HORIZONS[rule.impulse_seconds]
    strength = direction * (x["bn_" + lag] + x["cb_" + lag]) / 2
    return (ready(f, ages, cfg.signal)
            & (direction * f["bn_two"] > 0) & (direction * f["cb_two"] > 0)
            & (ask >= cfg.signal.min_ask) & (ask <= rule.max_ask)
            & (p >= rule.min_confidence) & (p - cost(ask, cfg.execution.taker_fee_rate) >= rule.min_edge)
            & (strength > rule.min_impulse))


def signals(f, ages, names=NAMES):
    """Share forecasts across the selected profiles, then apply their own entry rules."""
    x = inputs(f, ages)
    structural = kinetic(f, ages)
    logistic = expit(sum(x[k] * v for k, v in WEIGHTS.items()))
    decisions = {}
    for name in names:
        cfg = profile(name)
        weight = cfg.signal.structural_weight
        if weight == 1:
            up = structural
        elif weight == 0:
            up = logistic
        else:
            up = weight * structural + (1 - weight) * logistic
        ok = entry_mask(f, ages, x, up, cfg, cfg.entry)
        if cfg.high_confidence_entry:
            ok |= entry_mask(f, ages, x, up, cfg, cfg.high_confidence_entry, round_ask=True)
        execution = cfg.execution
        decisions[name] = Decision(up, ok, execution.limit_edge_floor, execution.limit_tolerance,
                                   execution.max_price, execution.taker_fee_rate)
    return decisions


def first_orders(f, decision):
    """At most one attempt per market, chosen before looking at any fill."""
    rows = np.flatnonzero(decision.eligible.any(axis=1))
    cols = decision.eligible[rows].argmax(axis=1)
    prob = decision.probability_up[rows, cols]
    down = prob < .5
    p = np.maximum(prob, 1. - prob)
    seen = np.where(down, f["da"][rows, cols], f["ua"][rows, cols]).astype(float).round(6)
    cents = np.searchsorted(cost(np.arange(1, 100) / 100, decision.fee_rate), p - decision.floor + 1e-9, side="right")
    limit = np.minimum(decision.ceiling, np.maximum(seen + decision.tolerance, cents / 100))
    return rows, cols, down, p, seen, limit


def execution(seen, limit, arrival, slip=0.):
    """Conservative paper price, NaN if quote missing or above limit."""
    price = np.maximum(seen, np.round(arrival, 6)) + slip
    return np.where((arrival > 0) & (price <= limit + 1e-9), price, np.nan)
