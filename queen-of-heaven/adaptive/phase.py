"""Revised paper signals. The live path and frozen replay use the original models."""
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
from pathlib import Path

import numpy as np
from scipy.special import expit
import yaml

from . import FILES, LAB_FILES, ROOT, blend_v3, lab
from .config import _keys, _Loader, _section, profile
from .model import Decision, cost, inputs, kinetic, ready

VERSION = "phase-20261227"
SETTINGS = ROOT / "config_5m_paper_signals.yaml"
WEIGHTS = Path(__file__).with_name("phase_weights.json")
FEATURES = ("book", "bn", "cb", "bn_half", "cb_half", "bn_two", "cb_two",
            "bn_five", "cb_five", "bn_ten", "cb_ten", "book1", "book4", "vol_adjusted_gap")
BOUNDARIES = (240, 265)


@dataclass(frozen=True)
class Confirmation:
    min_weaker_venue_z: float
    max_rise: float


@dataclass(frozen=True)
class LabConfirmation(Confirmation):
    structural_weight: float
    min_confidence: float


@lru_cache(maxsize=2)
def settings(historical=False):
    try:
        path = ROOT / "adaptive/historical/paper_signals.yaml" if historical else SETTINGS
        data = yaml.load(path.read_text(), Loader=_Loader)
        expected = ("Surge", "Blend", "BlendDepth") if historical else (*FILES, *LAB_FILES)
        _keys(data, expected, "paper signals")
        result = {}
        for name in data:
            if name in lab.LAB:
                rule = _section(data, name, LabConfirmation)
                if rule.structural_weight > 1 or not .5 <= rule.min_confidence <= 1:
                    raise ValueError(f"{name} invalid blend or score threshold")
            else:
                rule = _section(data, name, Confirmation)
            if not 0 < rule.max_rise <= 1:
                raise ValueError(f"{name} invalid price filter")
            if rule.min_weaker_venue_z > 4:
                raise ValueError(f"{name} exceeds the clipped venue range")
            result[name] = rule
        return result
    except (ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{path} — {exc}") from exc


@lru_cache(maxsize=1)
def coefficients():
    data = json.loads(WEIGHTS.read_text())
    values = np.asarray(data["coefficients"], dtype=float)
    if (tuple(data["features"]) != FEATURES or tuple(data["boundaries"]) != BOUNDARIES
            or values.shape != (len(BOUNDARIES)+1, len(FEATURES)) or not np.isfinite(values).all()):
        raise ValueError(f"Incompatible coefficients in {WEIGHTS}")
    values.setflags(write=False)
    return values


def rule_for(name):
    return settings(name not in FILES and name not in LAB_FILES)[name]


def manifest(names):
    return {"version": VERSION, "rules": {n: asdict(rule_for(n)) for n in names},
            "boundaries": BOUNDARIES, "features": FEATURES, "coefficients": coefficients().tolist()}


def design(f, x):
    # A change in fast vs slow volatility can attenuate or strengthen a projected move.
    gap = np.clip((x["bn"] + x["cb"]) / 2, -2.5, 2.5)
    ratio = np.maximum(f["fast"], .5) / np.maximum(f["medium"], .5)
    interaction = gap * np.clip(np.log(ratio), -1, 1)
    return np.stack([*(x[key] for key in FEATURES[:-1]), interaction], axis=-1).astype(float)


def forecast(f, ages, x):
    stage = np.searchsorted(BOUNDARIES, ages, side="right")
    return expit(np.sum(design(f, x) * coefficients()[stage], axis=-1))


def adaptive_entry(f, ages, cfg, up, sign, p):
    """Confirm sustained displacement instead of requiring a large instantaneous jump."""
    terms = cfg.execution
    ask = np.where(sign > 0, f["ua"], f["da"]).astype(float).round(6)
    edge = p - cost(ask, terms.taker_fee_rate)

    def qualifies(rule):
        return (p >= rule.min_confidence) & (ask <= rule.max_ask) & (edge >= rule.min_edge)

    routes = qualifies(cfg.entry)
    if cfg.high_confidence_entry:
        routes |= qualifies(cfg.high_confidence_entry)
    valid = ready(f, ages, cfg.signal) & (ask >= cfg.signal.min_ask)
    decision = Decision(up, valid & routes, terms.limit_edge_floor, terms.limit_tolerance,
                        terms.max_price, terms.taker_fee_rate)
    if cfg.name == blend_v3.V3:
        decision = blend_v3.revision(f, ages, decision)
    return decision


def candidates(f, ages, names, audit=None):
    """Only price features enter the scores. Each bot retains its own execution limits."""
    x = inputs(f, ages)
    fitted, structural = forecast(f, ages, x), kinetic(f, ages)
    mid = (f["ub"] + f["ua"]) / 2
    result = {}
    for name in names:
        cfg, rule = profile(name), rule_for(name)
        weight = rule.structural_weight if name in lab.LAB else cfg.signal.structural_weight
        up = structural if weight == 1 else fitted if weight == 0 else weight*structural + (1-weight)*fitted
        p = np.maximum(up, 1-up)
        sign = np.where(up >= .5, 1, -1)
        weaker = np.minimum(sign*x["bn"], sign*x["cb"])
        confirmed = weaker >= rule.min_weaker_venue_z
        if name in lab.LAB:
            decision = lab.from_scores(f, ages, name, up)
            confirmed &= p >= rule.min_confidence
        else:
            decision = adaptive_entry(f, ages, cfg, up, sign, p)
            confirmed &= (sign*f["bn_two"] > 0) & (sign*f["cb_two"] > 0)
        # Do not pay for a move the book has just priced in. Both lags must be known.
        rise = np.maximum(sign*(mid - f["mid1"]), sign*(mid - f["mid4"]))
        cooled = np.isfinite(rise) & (rise.astype(float).round(6) < rule.max_rise)
        # A stale/missing input, including a missing midpoint for the chase filter, fails closed.
        # Zero tolerance keeps the price limit inside the configured after-fee edge floor.
        ask = np.where(sign > 0, f["ua"], f["da"]).astype(float).round(6)
        affordable = cost(ask, decision.fee_rate) + decision.floor <= p + 1e-9
        eligible = decision.eligible & confirmed & cooled & np.isfinite(up) & affordable
        result[name] = replace(decision, eligible=eligible, tolerance=0.)
        if audit is not None:
            z = weaker.item()
            audit[name] = dict(version=VERSION, weaker_z=round(z, 5) if np.isfinite(z) else None,
                               confirmed=bool(confirmed.item()), price_ok=bool(cooled.item()),
                               entry_ok=bool(decision.eligible.item()), limit_ok=bool(affordable.item()))
    return result
