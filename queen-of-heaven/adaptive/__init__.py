"""BTC up/down research, paper simulation and guarded Aries live execution."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {"Surge": "config_5m_surge.yaml", "Relay": "config_5m_relay.yaml",
         "Blend": "config_5m_blend.yaml", "BlendV2": "config_5m_blend_v2.yaml",
         "BlendV3": "config_5m_blend_v3.yaml"}

ROUND = ROOT / "reports_adaptive" / "competition.json"


def first_paper_window():
    """A shared start time for the current paper round, including restarts."""
    return int(json.loads(ROUND.read_text())["first_window"]) if ROUND.exists() else 0
