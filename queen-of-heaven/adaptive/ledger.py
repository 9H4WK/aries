"""Independent, restart-safe paper ledgers. No wallet access."""
from __future__ import annotations

import sqlite3

import numpy as np

from .blend_v2 import V2
from .config import profile
from .model import FEE, SHARES, cost, execution

LEGACY_STARTING_CASH = 50.  # Only for databases predating per-account settings.
DELAY = .5


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS attempts (
            bot TEXT, window INTEGER, side TEXT, decision REAL, probability REAL,
            seen REAL, cap REAL, status TEXT, checked REAL, ask REAL, depth REAL,
            price REAL, spend REAL, winner TEXT, pnl REAL, PRIMARY KEY(bot, window)
        )""")

        # Existing ledgers were created with fixed 5-share orders and $50 accounts.
        # Store the terms at submission so restarting with new settings is safe.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {r["name"] for r in self.db.execute("PRAGMA table_info(attempts)")}
            for key, kind, default in (("shares", "INTEGER", SHARES), ("fee_rate", "REAL", FEE),
                                       ("delay", "REAL", DELAY), ("timeout", "REAL", 1.5)):
                if key not in columns:
                    self.db.execute(f"ALTER TABLE attempts ADD COLUMN {key} {kind} NOT NULL DEFAULT {default}")
            self.db.execute("CREATE TABLE IF NOT EXISTS accounts (bot TEXT PRIMARY KEY, balance REAL NOT NULL)")
            self.db.execute("""INSERT OR IGNORE INTO accounts
                            SELECT DISTINCT bot, ? FROM attempts""", (LEGACY_STARTING_CASH,))

    def totals(self, name):
        row = self.db.execute("""SELECT count(*) attempts, count(price) fills,
            count(pnl) closed, coalesce(sum(pnl>0),0) wins, coalesce(sum(pnl<0),0) losses,
            count(winner) scored_signals, coalesce(sum(side=winner),0) correct_signals,
            avg((probability - (side=winner)) * (probability - (side=winner))) brier,
            coalesce(sum(CASE WHEN status='closed' THEN spend END),0) settled_spend,
            coalesce(sum(pnl),0) net,
            coalesce(sum(CASE WHEN status='pending' THEN cap * shares * (1 + fee_rate*(1-cap))
                              WHEN status='filled' THEN spend ELSE 0 END), 0) reserved
            FROM attempts WHERE bot=?""", (name,)).fetchone()
        def percent(n, d):
            return round(100 * n / d, 2) if d else None
        peak = net = drawdown = 0.
        for result in self.db.execute("""SELECT pnl FROM attempts
                WHERE bot=? AND status='closed' ORDER BY window""", (name,)):
            net += result["pnl"]
            peak = max(peak, net)
            drawdown = max(drawdown, peak - net)
        account = self.db.execute("SELECT balance FROM accounts WHERE bot=?", (name,)).fetchone()
        balance = account["balance"] if account else profile(name).balance_usdc
        return dict(row, starting_balance=balance, available=balance + row["net"] - row["reserved"],
                    max_drawdown=round(drawdown, 6),
                    accuracy_pct=percent(row["correct_signals"], row["scored_signals"]),
                    win_pct=percent(row["wins"], row["closed"]),
                    return_on_spend_pct=percent(row["net"], row["settled_spend"]))

    def blend_comparison(self, challenger=V2):
        """Track retention as well as total fills. Include only settled markets."""
        left, right = ({r["window"]: r for r in self.db.execute(
            """SELECT window, pnl FROM attempts WHERE bot=? AND status='closed'""",
            (name,))} for name in ("Blend", challenger))
        added = right.keys() - left.keys()
        return dict(retained=len(left.keys() & right.keys()),
                    missed=len(left.keys() - right.keys()),
                    added=len(added), added_wins=sum(right[w]["pnl"] > 0 for w in added),
                    added_net=round(sum(right[w]["pnl"] for w in added), 6),
                    net_change=round(sum(r["pnl"] for r in right.values())
                                     - sum(r["pnl"] for r in left.values()), 6))

    def attempt(self, bot, w, side, decision, p, seen, cap):
        cfg = profile(bot)
        signal, paper = cfg.signal, cfg.paper
        if not (w + signal.min_seconds_since_open <= decision <= w + signal.max_seconds_since_open
                and signal.min_ask <= seen <= cap <= cfg.execution.max_price
                and side in ("UP", "DOWN") and .5 <= p <= 1):
            raise ValueError("Invalid signal")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO accounts VALUES (?,?)", (bot, cfg.balance_usdc))
            if self.totals(bot)["available"] < paper.shares_per_trade * cost(cap, cfg.execution.taker_fee_rate):
                return False
            result = self.db.execute("""INSERT OR IGNORE INTO attempts
                (bot,window,side,decision,probability,seen,cap,status,shares,fee_rate,delay,timeout)
                VALUES (?,?,?,?,?,?,?,'pending',?,?,?,?)""",
                (bot, w, side, decision, p, seen, cap, paper.shares_per_trade,
                 cfg.execution.taker_fee_rate, paper.delay, paper.timeout))
        return result.rowcount == 1

    def check(self, row, book):
        ask = depth = price = spent = checked = None
        status = "missing_book"
        if book is not None and book.window == row["window"]:
            i = int(row["side"] == "DOWN")
            ask, depth = book.asks[i]
            checked = book.received
            px = execution(row["seen"], row["cap"], ask)
            if (min(book.timestamps[i], checked) < row["decision"] + row["delay"]
                    or not -.1 <= checked - book.timestamps[i] <= .25
                    or checked > row["decision"] + row["timeout"] or checked >= row["window"] + 300):
                status = "late_or_stale"
            elif not np.isfinite(px):
                status = "above_limit"
            elif not np.isfinite(depth) or depth < row["shares"] or book.min_size > row["shares"]:
                status = "insufficient_depth"
            else:
                status, price = "filled", float(px)
                spent = row["shares"] * cost(price, row["fee_rate"])
        with self.db:
            self.db.execute("""UPDATE attempts SET status=?,checked=?,ask=?,depth=?,price=?,spend=?
                              WHERE bot=? AND window=? AND status='pending'""",
                            (status,checked,ask,depth,price,spent,row["bot"],row["window"]))
        return status

    def for_window(self, w):
        return self.db.execute("SELECT * FROM attempts WHERE window=?", (w,)).fetchall()

    def expire(self, now):
        with self.db:
            self.db.execute("UPDATE attempts SET status='expired' WHERE status='pending' AND decision+timeout<?",
                            (now,))

    def unresolved(self, now):
        return [r[0] for r in self.db.execute("""SELECT DISTINCT window FROM attempts
                        WHERE winner IS NULL AND status!='pending' AND window<=?
                        ORDER BY window""", (now-300,))]

    def settle(self, w, winner):
        if winner not in ("UP", "DOWN"):
            return
        with self.db:
            # Canceled attempts still count for signal accuracy. They carry no P&L.
            self.db.execute("""UPDATE attempts SET winner=?,
                            status=CASE WHEN status='filled' THEN 'closed' ELSE status END,
                            pnl=CASE WHEN status='filled' THEN (side=?) * shares - spend END
                            WHERE window=? AND winner IS NULL AND status!='pending'""",
                            (winner, winner, w))
