"""One row per paper bot, comparing settled market results since the reset."""
from __future__ import annotations

import csv
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import COMPETITION, ROOT


def outcomes(db, first_window, model=None):
    """Count a filled market once, even if a bot placed multiple orders."""
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if model:
            rows = conn.execute("""SELECT pnl FROM attempts
                WHERE bot=? AND window>=? AND status IN ('closed','filled')
                ORDER BY window""", (model, first_window))
        else:
            rows = conn.execute("""SELECT p.realized_pnl FROM (
                    SELECT DISTINCT market_id, window_start FROM paper_fills
                    WHERE window_start>=?
                ) AS f LEFT JOIN window_pnl AS p USING(market_id,window_start)
                ORDER BY f.window_start""", (first_window,))
        return [r[0] for r in rows]


def score(name, initial, results):
    settled = [value for value in results if value is not None]
    wins = sum(value > 0 for value in settled)
    losses = sum(value < 0 for value in settled)
    peak = net = drawdown = 0.
    for value in settled:
        net += value
        peak = max(peak, net)
        drawdown = max(drawdown, peak - net)
    return dict(model=name, start_usdc=initial, settled_balance_usdc=round(initial+net, 6),
                net_usdc=round(net, 6), return_pct=round(100*net/initial, 3),
                settled=len(settled), wins=wins, losses=losses,
                win_pct=round(100*wins/len(settled), 2) if settled else None,
                open_markets=len(results)-len(settled), max_drawdown_usdc=round(drawdown, 6))


def standings(info, root=ROOT):
    rows = []
    primary, lab = info["adaptive"], info["blend_lab"]
    models = info["legacy"] | primary | lab
    if len(models) != len(info["legacy"]) + len(primary) + len(lab):
        raise ValueError("Duplicate competition account")
    for name, file in models.items():
        cfg = yaml.safe_load((root / file).read_text())
        if cfg["mode"] != "paper":
            raise ValueError(f"{name} must be a paper profile")
        if name in primary or name in lab:
            db = "blend_lab/paper.db" if name in lab else "paper.db"
            results = outcomes(root / "reports_adaptive" / db, info["first_window"], name)
        else:
            results = outcomes(root / cfg["database"]["path"], info["first_window"])
        rows.append(score(name, info["starting_balance"], results))
    return sorted(rows, key=lambda row: -row["net_usdc"])


def main():
    info = COMPETITION
    try:
        rows = standings(info)
    except sqlite3.OperationalError as exc:
        raise SystemExit(f"Cannot read the paper ledgers ({exc}). Check ./run_bots.sh and the database paths.") from exc
    now = datetime.now(timezone.utc)
    first = datetime.fromtimestamp(info["first_window"], timezone.utc)
    print(f"Paper standings at {now:%Y-%m-%d %H:%M:%S} UTC   |   First window {first:%Y-%m-%d %H:%M} UTC")
    print("Model       Balance      Net   Return   Settled   Wins  Losses    Win %  Open   Max DD")
    for r in rows:
        win = f"{r['win_pct']:.1f}%" if r["settled"] else "—"
        print(f"{r['model']:<10} {r['settled_balance_usdc']:8.2f} {r['net_usdc']:+8.2f}"
              f" {r['return_pct']:+7.2f}% {r['settled']:8} {r['wins']:6} {r['losses']:7}"
              f" {win:>8} {r['open_markets']:5} {r['max_drawdown_usdc']:8.2f}")
    print("USDC balances include settled P&L only. Each filled market counts once.")
    dest = ROOT / "reports_adaptive/standings.csv"
    dest.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False, newline="") as out:
        writer = csv.DictWriter(out, fieldnames=["as_of_utc", "first_window_utc", *rows[0]])
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(as_of_utc=now.isoformat(timespec="seconds"),
                                 first_window_utc=first.isoformat(), **row))
    Path(out.name).replace(dest)


if __name__ == "__main__":
    main()
