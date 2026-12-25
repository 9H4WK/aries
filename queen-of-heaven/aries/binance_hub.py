"""Two independent Binance readers, one ordered BTCUSDT feed for local paper sessions."""
import asyncio
import json
import math
import os
import sys
import time
import websockets
from collections import Counter

from .binance_feed import BTC_TRADES, direct, routes


class Trades:
    """Only synchronous callbacks touch this high-water mark, on one event loop."""
    def __init__(self, receive):
        self.receive = receive
        self.last = None
        self.counts = Counter()

    def push(self, msg, now, source):
        if msg.get("s") != "BTCUSDT" or msg.get("e") != "aggTrade":
            raise ValueError("unexpected Binance stream")
        seq, ts = int(msg["a"]), int(msg["T"])
        if not -.5 <= now - ts / 1000 <= 2 or not all(
                0 < float(msg[k]) < math.inf for k in ("p", "q")):
            raise ValueError("stale or invalid trade")
        if self.last is not None:
            if seq <= self.last[0] or ts < self.last[1]:
                self.counts["duplicates_or_late"] += 1
                return False
            if seq > self.last[0] + 1:
                self.counts["skipped_ids"] += seq - self.last[0] - 1
        self.receive(msg, now)
        self.last = seq, ts
        self.counts[source] += 1
        return True


class Hub:
    def __init__(self):
        self.clients = set()
        self.trades = Trades(lambda msg, _: self.publish(msg))

    async def client(self, reader, writer):
        self.clients.add(writer)
        try:
            await reader.read(1)  # clients are read-only
        except ConnectionError:
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    def publish(self, msg):
        line = json.dumps(msg, separators=(",", ":")).encode() + b"\n"
        for writer in tuple(self.clients):
            # A paused strategy cannot block the other consumers or accumulate stale ticks.
            if writer.is_closing() or writer.transport.get_write_buffer_size() > 65536:
                self.clients.discard(writer)
                writer.transport.abort()
            else:
                writer.write(line)

    async def upstream(self, name, targets):
        last = None

        def accept(msg, now):
            nonlocal last
            self.trades.push(msg, now, name)
            last = int(msg["a"])

        async def ping(ws):
            while True:
                seq, sent = last, time.time()
                try:
                    await asyncio.wait_for(await ws.ping(), 4)
                except (asyncio.TimeoutError, OSError, websockets.WebSocketException):
                    await ws.close()
                    return
                # A lagging socket cannot make an older quote look current.
                if self.trades.last and seq == self.trades.last[0]:
                    self.publish({"pong": sent, "a": seq})
                await asyncio.sleep(1)

        await direct(targets, accept, heartbeat=ping, idle=15)

    async def report(self):
        while True:
            await asyncio.sleep(30)
            print("BTC hub", len(self.clients), "clients", dict(self.trades.counts), flush=True)

    async def run(self, path):
        primary, alternate, legacy = routes(BTC_TRADES)
        os.umask(0o077)
        async with await asyncio.start_unix_server(self.client, path=path) as server:
            print("BTC hub listening", path, flush=True)
            await asyncio.gather(server.serve_forever(), self.report(),
                                 self.upstream("primary", (primary, legacy)),
                                 self.upstream("alternate", (alternate,)))


async def subscribe(path, receive, now, on_pong, reset, idle):
    """Use a direct connection during a local outage. Keep dedup state across handover."""
    merged = Trades(receive)
    backup = None
    try:
        while True:
            writer = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path), 1)
                first = True
                deadline = time.monotonic() + idle
                while True:
                    line = await asyncio.wait_for(reader.readline(), deadline - time.monotonic())
                    if not line:
                        raise ConnectionError("hub disconnected")
                    msg = json.loads(line)
                    stamp = now()
                    if "pong" in msg:
                        if (on_pong and not first and merged.last and msg["a"] == merged.last[0]
                                and 0 <= time.time() - msg["pong"] < 2):
                            on_pong(stamp - (time.time() - msg["pong"]))
                        continue
                    if not merged.push(msg, stamp, "hub"):
                        continue
                    deadline = time.monotonic() + idle
                    if first:
                        first = False
                        if backup:
                            backup.cancel()
                            await asyncio.gather(backup, return_exceptions=True)
                            backup = None
                        print("BINANCE shared BTC feed ready", stamp, flush=True)
            except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError) as exc:
                if backup is None or backup.done():
                    if reset:
                        reset()
                    print("BINANCE local feed", type(exc).__name__, "using direct backup", flush=True)
                    backup = asyncio.create_task(direct(routes(BTC_TRADES),
                        lambda m, t: merged.push(m, t, "backup"), now=now))
                await asyncio.sleep(2)
            finally:
                if writer:
                    writer.close()
    finally:
        if backup:
            backup.cancel()
            await asyncio.gather(backup, return_exceptions=True)
        if reset:
            reset()


if __name__ == "__main__":
    try:
        asyncio.run(Hub().run(sys.argv[1]))
    except KeyboardInterrupt:
        pass
