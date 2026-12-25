"""Resolve a short model name and prepare the existing account controls for it."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
import math
from pathlib import Path
import tempfile

import yaml

from . import FILES, ROOT
from .config import profile

# Editing the paper roster alone must never expand the live selection.
LIVE_PROFILES = frozenset({"Relay", "BlendV2", "BlendV3"})


def resolve(value):
    for name, file in FILES.items():
        slug = file.removeprefix("config_5m_").removesuffix(".yaml")
        if value.lower() in (name.lower(), slug, file):
            return name
    raise ValueError("Choose relay, blend_v2 or blend_v3")


def validate(config):
    """Check the same stake and hard limits before confirmation and at startup."""
    name = config["adaptive_profile"]["name"]
    if name not in LIVE_PROFILES or name not in FILES:
        raise ValueError("This profile is paper-only")
    cfg = profile(name)
    if asdict(cfg) != config["adaptive_profile"]:
        raise ValueError("Model settings changed after selection. Run the launcher again.")
    if config["bot"]["interval_seconds"] != 300 or config["bot"]["name"] != cfg.name:
        raise ValueError("Expected this model's BTC five-minute contract")
    live, risk = config["live"], config["risk"]
    if (live["max_orders_per_window"] != 1 or risk["max_orders_per_window"] != 1
            or live["post_only"] is not False or live["cancel_unmatched_orders"] is not True
            or live.get("allow_sell_orders") is not False or config["growth_sizing"]["enabled"]):
        raise ValueError("Live execution requires one fixed buy and cancellation of unmatched orders")
    shares = cfg.live.shares_per_trade
    if shares < max(live["min_order_shares"], config["sizing"]["min_order_shares"]):
        raise ValueError("Live stake below the configured minimum share count")
    worst = shares * cfg.execution.max_price
    for limit in (live["max_window_notional_usdc"], risk["max_window_notional_usdc"],
                  risk["max_window_loss_usdc"], cfg.live.max_window_notional_usdc):
        if not math.isfinite(limit) or worst > limit:
            raise ValueError(f"{cfg.name} worst-case notional {worst:.2f} exceeds cap {limit}")
    if not (0 < live["max_session_drawdown_fraction"] < 1 and
            0 < risk["min_account_equity_fraction"] <= 1 and
            0 < live["minimum_collateral_balance_usdc"] < math.inf):
        raise ValueError("Invalid live drawdown, equity or collateral limit")
    if cfg.calibrate_probability:
        from .blend_v2 import inverse_temperature
        inverse_temperature()
    return cfg


def build(base, name):
    """Start disarmed. Keep the existing wallet, risk controls, logs and database."""
    cfg = profile(name)
    config = deepcopy(base)
    if config["mode"] != "live_monitor" or any(config["live"].get(k)
            for k in ("enabled", "allow_real_orders", "confirm_real_orders")):
        raise ValueError("Use the unarmed config_live.yaml as the live base")
    config["adaptive_profile"] = asdict(cfg)
    config["bot"]["name"] = name
    for section in ("queen_of_heaven", "growth_sizing", "intra_window_sells", "optimization"):
        config[section] = {"enabled": False}
    config["live"]["allow_sell_orders"] = False
    config["live"]["allow_redeem_orders"] = False
    if not math.isfinite(config["live"]["max_window_notional_usdc"]):
        raise ValueError("Invalid shared live cap")
    config["live"]["max_window_notional_usdc"] = min(
        cfg.live.max_window_notional_usdc, config["live"]["max_window_notional_usdc"])
    config["polymarket"]["taker_fee_rate"] = cfg.execution.taker_fee_rate
    validate(config)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("--base", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        name = resolve(args.model)
        if not args.base:
            print(FILES[name])
            return
        cfg = profile(name)
        from aries.config import load_config
        config = build(load_config(args.base), name)
        # Import everything the running process will need before touching keys.
        from .live import LiveSession  # noqa: F401
        from polymarket import AsyncSecureClient  # noqa: F401
        if args.check:
            print(f"{name} OK. Paper {cfg.paper.shares_per_trade} shares, "
                  f"live {cfg.live.shares_per_trade} shares, "
                  f"max live limit {cfg.execution.max_price:g}. Orders disabled.")
            return
        # Both preflight and the launcher read the same private, disarmed snapshot.
        logs = ROOT / "logs"
        logs.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=logs, prefix="standby-",
                                         suffix=".yaml", delete=False) as out:
            yaml.safe_dump(dict(config), out, sort_keys=False)
            print(Path(out.name).relative_to(ROOT))
    except (ValueError, KeyError, TypeError, ImportError, OSError, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
