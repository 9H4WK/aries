"""Generate compact scorecards from saved CSVs. No internet or credentials."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations

import numpy as np

from .audit import REPLAY, START, PREFIX_END, END, read
from .baselines import OLD
from .model import NAMES
from .replay import date, summarize, write_csv


def signal_stats(rows):
    if not rows:
        return dict(signals=0, correct=0, accuracy_pct="", mean_probability_pct="", brier="")
    y = np.array([int(r["signal_correct"]) for r in rows])
    p = np.array([float(r["probability"]) for r in rows])
    return dict(signals=len(rows), correct=int(y.sum()), accuracy_pct=100*y.mean(),
                mean_probability_pct=100*p.mean(), brier=((y-p)**2).mean())


def regime(row):
    # Descriptive bands only. They were never signal inputs or filters.
    x = float(row["relative_vol"])
    return "quiet" if x < .75 else "fast" if x >= 1.5 else "normal"


def report():
    records = defaultdict(list)
    for r in read(REPLAY / "attempts.csv"):
        w = int(r["window"])
        if START <= w < END:
            r.update(window=w, net=float(r["net"]), spent=float(r["spent"]),
                     filled=int(r["filled"]), won=int(r["won"] or 0))
            records[r["bot"]].append(r)
    comparison = {(r["bot"], r["case"]): r for r in read(REPLAY / "comparison.csv")
                  if r["period"] == "holdout"}
    checks = {(r["bot"], r["case"]): r for r in read(REPLAY / "audit.csv")
              if r["period"] == "holdout"}
    metrics = []
    summary = []
    overlap = []
    for name in NAMES + OLD:
        rows = records[name]
        base = comparison[name, "base"]
        if len(rows) != int(base["attempts"]):
            raise ValueError(f"Incomplete results for {name}")
        board = dict(bot=name, group="candidate" if name in NAMES else "incumbent",
                     **signal_stats(rows))
        for key in ("trades", "wins", "losses", "win_pct", "net", "spend", "return_pct",
                    "max_drawdown", "gross_losses", "up_days", "down_days", "ex_best_day"):
            board[f"replay_{key}"] = base[key]
        for case in ("fee05", "1s", "1.5s", "1s+1c"):
            board[f"replay_net_{case}"] = comparison[name, case]["net"]
        for offset in range(5):
            row = checks[name, f"tape+{offset}"]
            for key in ("trades", "wins", "losses", "net", "return_pct", "max_drawdown"):
                board[f"print_{offset}s_{key}"] = row[key]
            board[f"keep_losses_{offset}s_net"] = checks[name, f"losses+{offset}"]["net"]
        for case in ("paper_original", "paper_five"):
            board[case + "_net"] = comparison.get((name, case), {}).get("net", "")
        for period, lo, hi in (("holdout", START, END), ("Dec10-13", START, PREFIX_END),
                               ("Dec14-19", PREFIX_END, END)):
            dates = [date(w) for w in range(lo, hi, 86400)]
            sample = [r for r in rows if lo <= r["window"] < hi]
            for label in ("all", "quiet", "normal", "fast"):
                subset = sample if label == "all" else [r for r in sample if regime(r) == label]
                values, _ = summarize(subset, dates)
                metrics.append(dict(period=period, bot=name, activity=label,
                                    **signal_stats(subset), **values))
                if period == "Dec10-13" and label == "all":
                    board["early_net"] = values["net"]
                    board["early_losses"] = values["losses"]
        summary.append(board)
    for a, b in combinations(NAMES, 2):
        for kind in ("signals", "fills"):
            def select(bot):
                return {r["window"]: r for r in records[bot] if kind == "signals" or r["filled"]}
            left, right = select(a), select(b)
            common = left.keys() & right.keys()
            overlap.append(dict(bot_a=a, bot_b=b, metric=kind, a=len(left), b=len(right),
                                common=len(common), union=len(left.keys() | right.keys()),
                                same_side=sum(left[w]["side"] == right[w]["side"] for w in common),
                                both_wrong=sum(int(left[w]["signal_correct"]) == 0 and
                                               int(right[w]["signal_correct"]) == 0 for w in common)))
    summary.sort(key=lambda r: -float(r["replay_net"]))
    columns = ("bot", "group", "signals", "correct", "accuracy_pct", "replay_trades",
               "replay_wins", "replay_losses", "replay_win_pct", "replay_net",
               "replay_return_pct", "replay_max_drawdown", "print_0s_trades", "print_0s_net",
               "print_2s_trades", "print_2s_net", "print_3s_net", "keep_losses_2s_net")
    def rounded(key, value):
        if key in ("bot", "group") or value == "":
            return value
        if key in ("signals", "correct") or key.endswith(("_trades", "_wins", "_losses")):
            return int(value)
        return f"{float(value):.2f}"
    overview = [{k: rounded(k, row[k]) for k in columns} for row in summary]
    write_csv(REPLAY / "overview.csv", overview)
    write_csv(REPLAY / "scorecard.csv", summary)
    write_csv(REPLAY / "conditions.csv", metrics)
    write_csv(REPLAY / "overlap.csv", overlap)


if __name__ == "__main__":
    report()
