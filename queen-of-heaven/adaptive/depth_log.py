"""Passive 10 Hz BTC paper tape, independent of entry gates. No network calls."""
import asyncio
import gzip
import json
import time
from dataclasses import asdict

from .archive import ROOT
from .config import profile


def append(rows, group=""):
    folder = ROOT / "reports_adaptive" / group / "depth"
    folder.mkdir(exist_ok=True, parents=True)
    name = time.strftime("%Y%m%d_%H", time.gmtime(rows[0]["ts"]))
    # Independent gzip members limit the damage from an unclean shutdown.
    with gzip.open(folder / (name + ".jsonl.gz"), "at", compresslevel=1) as out:
        out.write("".join(json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n" for r in rows))


def delta(current, previous):
    return [[p, q] for p, q in current.items() if previous.get(p) != q] + [
        [p, 0] for p in previous if p not in current]


class Depth:
    def __init__(self):
        self.last = {}
        self.last_trade = {}
        self.next_full = 0

    def sample(self, ws, now, history):
        full = now >= self.next_full
        if full:
            self.next_full = (int(now) // 5 + 1) * 5
        row = dict(ts=now, window=ws.paper_window, full=full,
                   bn=history.feeds["bn"][-1] if history.feeds["bn"] else None,
                   cb=history.feeds["cb"][-1] if history.feeds["cb"] else None)
        store = ws.quote_store
        for label, token in zip(("up", "down"), ws.token_ids):
            item = row[label] = dict(exchange=ws.latest.get(token), received=ws.depth_at.get(token))
            for side, field in (("BUY", "bids"), ("SELL", "asks")):
                levels = store.books[token][side]
                key = token, side
                old = self.last.get(key, {})
                # The dual reader replaces published dictionaries on every update.
                item[field] = [] if not full and old is levels else delta(levels, {} if full else old)
                self.last[key] = levels
            trades = []
            for trade in reversed(store.trades.get(token, ())):
                if trade is self.last_trade.get(token):
                    break
                trades.append(trade)
            if trades:
                self.last_trade[token] = trades[0]
                item["trades"] = trades[::-1]
        return row


async def collect(streams, history, group=""):
    rows, prev = [], None
    try:
        while True:
            start = time.time()
            if streams:
                ws = streams[-1]
                if ws is not prev:
                    prev, depth = ws, Depth()
                if ws.paper_window <= start < ws.paper_window + 300:
                    rows.append(depth.sample(ws, start, history))
            if len(rows) >= 20 or (rows and int(rows[0]["ts"] // 3600) != int(start // 3600)):
                batch, rows = rows, []
                await asyncio.to_thread(append, batch, group)
            await asyncio.sleep(max(.01, start + .1 - time.time()))
    finally:
        if rows:
            await asyncio.to_thread(append, rows, group)


def manifest(ws, names):
    return dict(tokens=ws.token_ids, profiles={n: asdict(profile(n)) for n in names})


def replay(path):
    """Expand a closed hourly file. Quantities are absolute shares at each price."""
    books = {}
    with gzip.open(path, "rt") as source:
        for line in source:
            row = json.loads(line)
            if row["full"]:
                books.clear()
            for label in ("up", "down"):
                for side in ("bids", "asks"):
                    levels = books.setdefault((label, side), {})
                    for price, qty in row[label][side]:
                        if qty:
                            levels[price] = qty
                        else:
                            levels.pop(price, None)
                    row[label][side] = sorted(levels.items(), reverse=side == "bids")
            yield row
