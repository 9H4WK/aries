"""Read each selected trading profile once. Profiles never inherit from another bot."""
from dataclasses import dataclass, fields
from functools import lru_cache
import math
from pathlib import Path

import yaml

from . import FILES as ACTIVE_FILES, LAB_FILES as ACTIVE_LAB_FILES, ROOT

# Offline replays still use the original profiles. Launchers use only the roster.
FILES = {**ACTIVE_FILES, "Surge": "adaptive/historical/config_5m_surge.yaml",
         "Blend": "adaptive/historical/config_5m_blend.yaml"}
LAB_FILES = {**ACTIVE_LAB_FILES, "BlendDepth": "adaptive/historical/config_5m_blend_depth.yaml"}
HORIZONS = {.5: "half", 2: "two", 5: "five", 10: "ten"}


@dataclass(frozen=True)
class Paper:
    shares_per_trade: int
    execution_delay_ms: int
    fill_timeout_ms: int

    @property
    def delay(self):
        return self.execution_delay_ms / 1000

    @property
    def timeout(self):
        return self.fill_timeout_ms / 1000


@dataclass(frozen=True)
class Live:
    shares_per_trade: int
    max_window_notional_usdc: float


@dataclass(frozen=True)
class Execution:
    taker_fee_rate: float
    max_price: float
    limit_tolerance: float
    limit_edge_floor: float


@dataclass(frozen=True)
class Signal:
    min_seconds_since_open: float
    max_seconds_since_open: float
    min_ask: float
    max_spread: float
    structural_weight: float


@dataclass(frozen=True)
class Entry:
    min_confidence: float
    min_edge: float
    max_ask: float
    impulse_seconds: float
    min_impulse: float


@dataclass(frozen=True)
class Veto:
    confidence_below: float
    edge_below: float
    weaker_venue_z_below: float


@dataclass(frozen=True)
class FastEntry:
    min_confidence: float
    min_edge: float
    max_ask: float
    min_weaker_venue_z: float
    min_impulse_2s: float
    min_impulse_500ms: float


@dataclass(frozen=True)
class Trend:
    rsi_distance: float


@dataclass(frozen=True)
class Pullback:
    fib_low: float
    fib_high: float


@dataclass(frozen=True)
class Depth:
    min_pressure: float


@dataclass(frozen=True)
class Profile:
    name: str
    balance_usdc: float
    paper: Paper
    live: Live
    execution: Execution
    signal: Signal
    entry: Entry
    high_confidence_entry: Entry | None = None
    calibrate_probability: bool = False
    marginal_veto: Veto | None = None
    fast_entry: FastEntry | None = None
    lab: Trend | Pullback | Depth | None = None


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError(f"duplicate YAML key in mapping at line {node.start_mark.line + 1}")
        return result


def _keys(data, expected, label):
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a mapping")
    if set(data) != set(expected):
        raise ValueError(f"{label} missing {set(expected) - data.keys()}, "
                         f"unexpected {data.keys() - set(expected)}")


def _number(value, key, integer=False):
    if (type(value) not in ((int,) if integer else (int, float))
            or not math.isfinite(value) or value < 0):
        kind = "integer" if integer else "number"
        raise ValueError(f"{key} must be a finite nonnegative {kind}")
    return value


def _section(data, key, cls):
    values = data[key]
    _keys(values, [f.name for f in fields(cls)], key)
    for f in fields(cls):
        _number(values[f.name], f"{key}.{f.name}", f.type is int)
    return cls(**values)


def _parse(data, name):
    extra = {}
    if name in LAB_FILES:
        extra["lab"] = {"BlendTrend": Trend, "BlendPullback": Pullback, "BlendDepth": Depth}[name]
    if name in ("BlendV2", "BlendV3"):
        extra.update(high_confidence_entry=Entry, calibrate_probability=bool)
    if name == "BlendV3":
        extra.update(marginal_veto=Veto, fast_entry=FastEntry)
    _keys(data, ("mode", "bot", "account", "paper", "live", "execution", "signal", "entry", *extra), "profile")
    if data["mode"] != "paper":
        raise ValueError("mode must be paper")
    if data["bot"] != {"name": name, "interval_seconds": 300}:
        raise ValueError(f"expected bot.name {name} and bot.interval_seconds 300")
    _keys(data["account"], ("balance_usdc",), "account")
    balance = _number(data["account"]["balance_usdc"], "account.balance_usdc")
    if not balance:
        raise ValueError("account.balance_usdc must be positive")
    options = {}
    for key, cls in extra.items():
        if cls is bool:
            if type(data[key]) is not bool:
                raise ValueError(f"{key} must be true or false")
            options[key] = data[key]
        else:
            options[key] = _section(data, key, cls)
    p = _section(data, "paper", Paper)
    s = _section(data, "signal", Signal)
    live = _section(data, "live", Live)
    if live.shares_per_trade < 1 or live.max_window_notional_usdc <= 0:
        raise ValueError("live share count and cap must be positive")
    e = _section(data, "execution", Execution)
    cfg = Profile(name, balance, p, live, e, s, _section(data, "entry", Entry), **options)
    if not 1 <= p.shares_per_trade <= 2**63 - 1 or e.taker_fee_rate > 1:
        raise ValueError("shares_per_trade must be positive and taker_fee_rate at most 1")
    if not 0 < p.execution_delay_ms < p.fill_timeout_ms:
        raise ValueError("execution_delay_ms must be positive and below fill_timeout_ms")
    if not 0 < s.min_ask <= e.max_price < 1 or max(e.limit_edge_floor, e.limit_tolerance) > 1:
        raise ValueError("check min_ask, max_price and price limit settings")
    if not 0 < s.max_spread < 1 or s.structural_weight > 1:
        raise ValueError("max_spread must be between 0 and 1 and structural_weight at most 1")
    if not s.min_seconds_since_open <= s.max_seconds_since_open < 300 - p.delay:
        raise ValueError("invalid entry window or execution_delay_ms reaches market close")
    for route in (cfg.entry, cfg.high_confidence_entry, cfg.fast_entry):
        if route is None:
            continue
        if not .5 <= route.min_confidence <= 1 or route.min_edge > 1:
            raise ValueError("min_confidence must be 0.5 to 1 and min_edge at most 1")
        if not s.min_ask <= route.max_ask <= e.max_price:
            raise ValueError("each max_ask must be between min_ask and max_price")
        if isinstance(route, Entry) and route.impulse_seconds not in HORIZONS:
            raise ValueError(f"impulse_seconds must be one of {tuple(HORIZONS)}")
    if cfg.marginal_veto and max(cfg.marginal_veto.confidence_below, cfg.marginal_veto.edge_below) > 1:
        raise ValueError("marginal_veto probability and edge must be at most 1")
    if isinstance(cfg.lab, Trend) and cfg.lab.rsi_distance > 50:
        raise ValueError("Invalid RSI distance")
    if isinstance(cfg.lab, Pullback) and not 0 < cfg.lab.fib_low < cfg.lab.fib_high < 1:
        raise ValueError("Invalid retracement interval")
    if isinstance(cfg.lab, Depth) and not 0 < cfg.lab.min_pressure <= 1:
        raise ValueError("Invalid order book pressure")
    return cfg


def read_profile(path: Path, name: str) -> Profile:
    try:
        return _parse(yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader), name)
    except (OSError, ValueError, OverflowError, yaml.YAMLError) as exc:
        raise ValueError(f"{path} — {exc}") from exc


@lru_cache(maxsize=None)
def profile(name: str) -> Profile:
    if name in LAB_FILES:
        return read_profile(ROOT / LAB_FILES[name], name)
    if name not in FILES:
        raise ValueError(f"Unknown adaptive bot {name}")
    return read_profile(ROOT / FILES[name], name)
