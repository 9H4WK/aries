from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from typing import Any, Optional

import websockets # type: ignore

from .models import Quote
from . import clock


class PolymarketQuoteStore:
    def __init__(self, max_trade_events: int = 2000):
        """Keep live L2 books and recent matched trades for active tokens."""
        self.exchange_ts = {}
        self.books: dict[str, dict[str, dict[float, float]]] = defaultdict(lambda: {"BUY": {}, "SELL": {}})
        self.best_bid: dict[str, float] = {}
        self.best_ask: dict[str, float] = {}
        self.last: dict[str, float] = {}
        self.ts: dict[str, float] = {}
        self.lag: dict[str, float] = {}
        self.min_delay: dict[str, float] = {}
        self.trades: dict[str, deque[dict[str, Any]]] = defaultdict(
            lambda: deque(maxlen=max(100, int(max_trade_events)))
        )

    def quote(self, token_id: str) -> Quote:
        book = self.books[token_id]
        bids = [p for p, size in book["BUY"].items() if size > 0]
        asks = [p for p, size in book["SELL"].items() if size > 0]
        return Quote(
            token_id=token_id,
            bid=self.best_bid.get(token_id, max(bids) if bids else None),
            ask=self.best_ask.get(token_id, min(asks) if asks else None),
            last=self.last.get(token_id),
            ts=self.ts.get(token_id),
            lag=self.lag.get(token_id),
        )

    def book_levels(self, token_id: str, max_levels: int = 5) -> dict[str, Any]:
        """Return nearest real bid/ask levels; sizes are shares, not people."""
        book = self.books[token_id]
        bids = sorted(
            ((price, size) for price, size in book["BUY"].items() if size > 0),
            key=lambda level: level[0],
            reverse=True,
        )[: max(1, int(max_levels))]
        asks = sorted(
            ((price, size) for price, size in book["SELL"].items() if size > 0),
            key=lambda level: level[0],
        )[: max(1, int(max_levels))]
        return {"bids": bids, "asks": asks, "ts": self.ts.get(token_id)}

    def recent_trades(self, token_id: str, since_ts: float) -> list[dict[str, Any]]:
        """Return matched trades received after `since_ts`."""
        return [trade for trade in self.trades.get(token_id, ()) if trade["received_at"] >= since_ts]

    def retain_tokens(self, token_ids: list[str]) -> None:
        """Drop completed-window books/trades so overnight memory stays bounded."""
        keep = set(token_ids)
        for mapping in (self.books, self.best_bid, self.best_ask, self.last, self.ts, self.lag, self.min_delay, self.trades):
            for token_id in list(mapping.keys()):
                if token_id not in keep:
                    mapping.pop(token_id, None)

    def apply_message(self, msg: Any) -> None:
        if isinstance(msg, list):
            for item in msg:
                self.apply_message(item)
            return
        if not isinstance(msg, dict):
            return

        event_type = msg.get("event_type") or msg.get("type")
        now = clock.now()

        if event_type == "book":
            token_id = str(msg.get("asset_id") or msg.get("token_id") or "")
            if not token_id:
                return
            self.books[token_id] = {"BUY": {}, "SELL": {}}
            for side_name, key in (("BUY", "bids"), ("SELL", "asks")):
                for level in msg.get(key, []) or []:
                    price = _level_float(level, "price")
                    size = _level_float(level, "size")
                    if price is not None and size is not None and size > 0:
                        self.books[token_id][side_name][price] = size
            self._refresh_best(token_id)
            self.ts[token_id] = now
            self._note_delay(token_id, msg, now)
            return

        if event_type == "price_change":
            # Official messages use `price_changes`; keep `changes` for older feeds.
            changes = msg.get("price_changes") or msg.get("changes") or [msg]
            changed_tokens: set[str] = set()
            for ch in changes:
                token_id = str(ch.get("asset_id") or ch.get("token_id") or msg.get("asset_id") or "")
                side = str(ch.get("side") or ch.get("change_side") or "").upper()
                price = _first_level_float(ch, "price", "change_price")
                size = _first_level_float(ch, "size", "change_size")
                if token_id and side in ("BUY", "SELL") and price is not None and size is not None:
                    if size <= 0:
                        self.books[token_id][side].pop(price, None)
                    else:
                        self.books[token_id][side][price] = size
                    self.ts[token_id] = now
                    changed_tokens.add(token_id)
            for token_id in changed_tokens:
                self._refresh_best(token_id)
                self._note_delay(token_id, msg, now)
            return

        if event_type == "best_bid_ask":
            token_id = str(msg.get("asset_id") or msg.get("token_id") or "")
            if not token_id:
                return
            bid = _first_level_float(msg, "bid", "best_bid")
            ask = _first_level_float(msg, "ask", "best_ask")
            if bid is not None:
                self.best_bid[token_id] = bid
            if ask is not None:
                self.best_ask[token_id] = ask
            self.ts[token_id] = now
            self._note_delay(token_id, msg, now)
            return

        if event_type == "last_trade_price":
            token_id = str(msg.get("asset_id") or msg.get("token_id") or "")
            price = _level_float(msg, "price")
            if token_id and price is not None:
                self.last[token_id] = price
                self.ts[token_id] = now
                side = str(msg.get("side") or "").upper()
                size = _level_float(msg, "size")
                if side in {"BUY", "SELL"} and size is not None and size > 0:
                    self.trades[token_id].append(
                        {
                            "received_at": now,
                            "exchange_ts": _message_timestamp(msg.get("timestamp"), now),
                            "side": side,
                            "price": price,
                            "size": size,
                        }
                    )

    def _note_delay(self, token_id: str, msg: dict, now: float) -> None:
        """Record how late this book update arrived.

        The delay (receive time minus exchange timestamp) includes the local
        clock offset, so lag is measured against the fastest update seen for
        the token. A backed-up stream keeps updating `ts` while the book shows
        prices from seconds ago; only the lag reveals it.
        """
        sent = _message_timestamp(msg.get("timestamp"), None)
        if sent is None:
            return
        delay = now - sent
        base = min(self.min_delay.get(token_id, delay), delay)
        self.min_delay[token_id] = base
        self.lag[token_id] = delay - base

    def _refresh_best(self, token_id: str) -> None:
        bids = self.books[token_id]["BUY"]
        asks = self.books[token_id]["SELL"]
        if bids:
            self.best_bid[token_id] = max(bids)
        else:
            self.best_bid.pop(token_id, None)
        if asks:
            self.best_ask[token_id] = min(asks)
        else:
            self.best_ask.pop(token_id, None)


def _level_float(obj: Any, key: str) -> Optional[float]:
    if not isinstance(obj, dict) or obj.get(key) is None:
        return None
    try:
        return float(obj[key])
    except (TypeError, ValueError):
        return None


def _first_level_float(obj: Any, *keys: str) -> Optional[float]:
    for key in keys:
        value = _level_float(obj, key)
        if value is not None:
            return value
    return None


def _message_timestamp(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return default
    return timestamp / 1000.0 if timestamp > 10_000_000_000 else timestamp


class PolymarketStream:
    def __init__(self, config: dict, token_ids: list[str], quote_store: PolymarketQuoteStore):
        self.url = config["polymarket"]["websocket_url"]
        self.stall_seconds = float(config["polymarket"].get("stream_stall_seconds", 10))
        self.token_ids = token_ids
        self.quote_store = quote_store
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self.copies = 2 if config.get("mode") == "paper" else 1
        self.latest = {}
        self.owner = {}
        self.depth_at = {}
        self.seen = {}
        self.changed = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run_forever(self) -> None:
        await asyncio.gather(*(self._reader(i) for i in range(self.copies)))

    async def _reader(self, index):
        if index:
            await asyncio.sleep(.2)
        while not self._stop.is_set():
            try:
                async with websockets.connect(self.url, ping_interval=None, open_timeout=5, close_timeout=1) as ws:
                    await ws.send(json.dumps({
                        "assets_ids": self.token_ids,
                        "type": "market",
                        "custom_feature_enabled": self.copies == 1,
                    }))
                    ping_task = asyncio.create_task(self._ping_loop(ws))
                    try:
                        print("PM connected", index, self.token_ids[0][:10], flush=True)
                        await self._read(ws, PolymarketQuoteStore() if self.copies > 1 else None)
                    finally:
                        ping_task.cancel()
            except Exception as exc:
                print(f"POLYMARKET_WS reconnecting after error: {exc}", flush=True)
                await asyncio.sleep(2)

    def merge(self, source, msg):
        # Each socket builds its own depth from a full snapshot. Never mix their deltas.
        if isinstance(msg, list):
            for item in msg:
                self.merge(source, item)
            return
        kind = msg.get("event_type")
        stamp = _message_timestamp(msg.get("timestamp"), None)
        if stamp is None or not -.5 <= clock.now() - stamp <= 3:
            return
        if kind == "last_trade_price":
            key = (stamp, msg.get("asset_id"), msg.get("transaction_hash"), msg.get("price"), msg.get("size"), msg.get("side"))
            if key not in self.seen:
                self.seen[key] = True
                if len(self.seen) > 2048:
                    self.seen.pop(next(iter(self.seen)))
                self.quote_store.apply_message(msg)
            return
        if kind not in ("book", "price_change"):
            return
        changes = msg.get("price_changes") or [msg]
        tokens = {str(c.get("asset_id")) for c in changes}
        if kind != "book" and any(t not in source.books for t in tokens):
            return
        if any(stamp < source.exchange_ts.get(t, 0) for t in tokens):
            return
        source.apply_message(msg)
        for t in tokens:
            source.exchange_ts[t] = stamp
            if t not in self.token_ids or stamp < self.latest.get(t, 0):
                continue
            if stamp == self.latest.get(t) and self.owner[t] is not source:
                continue
            self.owner[t], self.latest[t] = source, stamp
            dest = self.quote_store
            dest.books[t] = {k: v.copy() for k,v in source.books[t].items()}
            for attr in ("best_bid", "best_ask"):
                src, dst = getattr(source, attr), getattr(dest, attr)
                if t in src:
                    dst[t] = src[t]
                else:
                    dst.pop(t, None)
            dest.ts[t] = clock.now()
            dest._note_delay(t, msg, dest.ts[t])
            self.depth_at[t] = time.time()
        if self.changed:
            self.changed()

    async def _read(self, ws, source=None) -> None:
        """Apply book messages until stopped.

        A dead connection can hang without ever closing, so raise when no book
        data (PONGs don't count) arrives for stall_seconds.
        """
        last_data = clock.now()
        while not self._stop.is_set():
            remaining = self.stall_seconds - (clock.now() - last_data)
            if remaining <= 0:
                raise ConnectionError(f"polymarket stream stalled for {self.stall_seconds:.0f}s")
            try:
                raw = await asyncio.wait_for(ws.recv(), remaining)
            except asyncio.TimeoutError:
                continue
            if raw == "PONG":
                continue
            try:
                msg = json.loads(raw)
                if source is None:
                    self.quote_store.apply_message(msg)
                else:
                    before = tuple(source.ts.values())
                    self.merge(source, msg)
                    if before == tuple(source.ts.values()):
                        continue
                last_data = clock.now()
            except json.JSONDecodeError:
                continue

    async def _ping_loop(self, ws) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(10)
            try:
                await ws.send("PING")
            except Exception:
                return
