"""Public prices only. No account, private credentials, or order endpoints."""
from __future__ import annotations

import asyncio
import json
import math
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

import aiohttp
import numpy as np
import websockets

from aries.binance_feed import BTC_TRADES, consume
from .archive import FIELDS
from .model import SHARES, FEE

GAMMA = "https://gamma-api.polymarket.com/markets/slug/btc-updown-5m-"
BOOKS = "https://clob.polymarket.com/books"
BN = BTC_TRADES
CB = "wss://ws-feed.exchange.coinbase.com"


def decoded(obj):
    return json.loads(obj) if isinstance(obj, str) else obj


async def market(session, w):
    async with session.get(GAMMA + str(w)) as response:
        response.raise_for_status()
        data = await response.json()
    if data["slug"] != f"btc-updown-5m-{w}":
        raise ValueError("Wrong BTC market")
    return data


def tokens(data, shares=SHARES, fee_rate=FEE):
    """Refuse an unexpected contract, fee change or minimum order size."""
    spec = data.get("feeSchedule") or {}
    if (data.get("closed") or not data.get("acceptingOrders")
            or "btc-usd-twap-60s" not in str(data.get("resolutionSource")).lower()
            or not 0 < float(data["orderMinSize"]) <= shares
            or not 0 <= float(spec["rate"]) <= fee_rate or float(spec.get("exponent", 0)) != 1):
        raise ValueError("Market unavailable or rules differ from simulation")
    ids = dict(zip(decoded(data["outcomes"]), decoded(data["clobTokenIds"]), strict=True))
    if (set(ids) != {"Up", "Down"} or ids["Up"] == ids["Down"]
            or not all(str(token).isdigit() for token in ids.values())):
        raise ValueError("Unsupported tokens")
    return str(ids["Up"]), str(ids["Down"])


def winner(data):
    """No price or local prediction fallback when final resolution is missing."""
    if data.get("closed") is not True:
        return None
    outcome = decoded(data["outcomes"])
    prices = [float(p) for p in decoded(data["outcomePrices"])]
    if sorted(outcome) == ["Down", "Up"] and sorted(prices) == [0., 1.]:
        return outcome[prices.index(1.)].upper()
    return None


@dataclass(frozen=True)
class Book:
    window: int
    received: float
    # UP then DOWN. Level tuples contain price, number of shares.
    timestamps: tuple
    bids: tuple
    asks: tuple
    min_size: float = 0.

    def compact(self):
        return (self.received, self.window, self.bids[0], self.asks[0][0],
                self.bids[1], self.asks[1][0])


def parse_books(rows, ids, w, now, shares=SHARES):
    by_id = {str(r["asset_id"]): r for r in rows}
    timestamps, bids, asks = [], [], []
    min_size = 0.
    for token in ids:
        book = by_id[token]
        stamp = float(book["timestamp"]) / 1000
        size = float(book["min_order_size"])
        if not -.1 <= now - stamp <= .25 or not 0 < size <= shares or not math.isfinite(size):
            raise ValueError("Stale book or size change")
        min_size = max(size, min_size)
        bid = max((float(x["price"]) for x in book["bids"] if float(x["size"]) > 0), default=0.)
        best = min(((float(x["price"]), float(x["size"])) for x in book["asks"]
                    if float(x["size"]) > 0), default=(1., 0.))
        if not 0 <= bid < best[0] <= 1 or not math.isfinite(best[1]):
            raise ValueError("Crossed or malformed book")
        timestamps.append(stamp)
        bids.append(bid)
        asks.append(best)
    if max(timestamps) - min(timestamps) > .1:
        raise ValueError("Outcomes out of sync")
    return Book(w, now, tuple(timestamps), tuple(bids), tuple(asks), min_size)


async def snapshot(session, ids, w):
    # The public batch read endpoint takes a JSON array in the request body.
    async with session.post(BOOKS, json=[{"token_id": i} for i in ids], timeout=1.5) as r:
        r.raise_for_status()
        rows = await r.json()
    # The monitor checks each selected bot against this book’s minimum.
    return parse_books(rows, ids, w, time.time(), shares=math.inf)


class History:
    """Bounded rolling buffers. Match the recorder's Binance sampling cadence."""
    def __init__(self):
        self.feeds = {"bn": deque(maxlen=13000), "cb": deque(maxlen=90000),
                      "pm": deque(maxlen=100)}
        self.dropped = {"bn": 0, "cb": 0}
        self._arrays = {}

    def update(self, tag, msg, now):
        data = self.feeds[tag]
        if tag == "bn":
            stamp = int(msg["T"]) / 1000
            row = (now, stamp, float(msg["p"]))
            if data and now - data[-1][0] < .1:
                return
        else:
            if msg.get("type") != "ticker":
                return
            stamp = datetime.fromisoformat(msg["time"].replace("Z", "+00:00")).timestamp()
            row = (now, float(msg["best_bid"]), float(msg["best_ask"]))
            if data and row[1:] == data[-1][1:] and now - data[-1][0] < .25:
                return
        if not -.1 <= now - stamp <= .75 or not all(math.isfinite(v) and v > 0 for v in row):
            self.dropped[tag] += 1
            return
        data.append(row)
        while data[0][0] < now - 940:
            data.popleft()

    def warmed(self, now):
        return all(self.feeds[k] and self.feeds[k][0][0] <= now - 900
                   and now - self.feeds[k][-1][0] <= 3 for k in ("bn", "cb"))

    def arrays(self):
        # Only convert new exchange ticks. Preserve immutable prior snapshots and
        # rebuild after a clear or when the deque has evicted the cached tail.
        result = {}
        for tag, rows in self.feeds.items():
            previous = self._arrays.get(tag)
            if tag != "pm" and previous and rows:
                tail, old = previous
                added = []
                for row in reversed(rows):
                    if row is tail:
                        break
                    added.append(row)
                retained = len(rows) - len(added)
                if 0 < retained <= len(old):
                    data = old[-retained:]
                    if added:
                        data = np.concatenate((data, np.asarray(added[::-1], dtype=float)))
                    result[tag] = data
            if tag not in result:
                result[tag] = np.asarray(rows, dtype=float).reshape(-1, FIELDS[tag])
            if rows and tag != "pm":
                self._arrays[tag] = (rows[-1], result[tag])
            else:
                self._arrays.pop(tag, None)
        return result


async def stream(history, tag):
    if tag == "bn":
        return await consume(BN, lambda msg, stamp: history.update(tag, msg, stamp))
    while True:
        try:
            async with websockets.connect(CB,
                                          open_timeout=10, close_timeout=1) as socket:
                if tag == "cb":
                    await socket.send(json.dumps(dict(type="subscribe", product_ids=["BTC-USD"],
                                                      channels=["ticker"])))
                while True:
                    raw = await asyncio.wait_for(socket.recv(), timeout=12)
                    history.update(tag, json.loads(raw), time.time())
        except (OSError, websockets.WebSocketException, KeyError, TypeError, ValueError, AttributeError) as exc:
            print("Reconnecting", tag, str(exc)[:150], flush=True)
            await asyncio.sleep(2)


def live_book(stream, ids, w, minimum, after=0):
    """Require fresh paired depth, including post-delay exchange time for fills."""
    now = time.time()
    store = stream.quote_store
    stamps = tuple(stream.latest.get(t, 0) for t in ids)
    if (min(stamps) < after or max(stamps) - min(stamps) > .1
            or any(not -.1 <= now - t <= .25 for t in stamps)):
        return None
    bids = tuple(store.best_bid.get(t, 0.) for t in ids)
    asks = tuple((store.best_ask.get(t, 1.), store.books[t]["SELL"].get(store.best_ask.get(t), 0.))
                 for t in ids)
    if any(not (0 <= bid < ask <= 1 and depth > 0 and math.isfinite(depth))
           for bid, (ask, depth) in zip(bids, asks)):
        return None
    return Book(w, now, stamps, bids, asks, minimum)
