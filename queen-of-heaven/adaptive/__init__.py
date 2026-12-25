"""BTC up/down research, paper simulation and guarded Aries live execution."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUND = ROOT / "competition.json"
COMPETITION = json.loads(ROUND.read_text())
FILES = COMPETITION["adaptive"]
LAB_FILES = COMPETITION["blend_lab"]


def first_paper_window():
    """A shared start time for the current paper round, including restarts."""
    return int(COMPETITION["first_window"])
