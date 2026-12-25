"""Resilient public Binance Spot feed shared by the recorder and trading clients."""
import asyncio
import json
import math
import os
import random
import time
from urllib.parse import urlsplit

import websockets

BTC_TRADES = "wss://stream.binance.com:443/ws/btcusdt@aggTrade"


def routes(url):
    """Preserve subscriptions and custom URLs. Prefer HTTPS ports over legacy 9443."""
    parsed = urlsplit(url)
    if (parsed.scheme != "wss" or parsed.netloc not in
            {"stream.binance.com", "stream.binance.com:443", "stream.binance.com:9443"}
            or not any(tag in url for tag in ("@aggTrade", "@trade"))):
        return (url,)
    return tuple(parsed._replace(netloc=host).geturl() for host in (
        "stream.binance.com:443", "data-stream.binance.vision", "stream.binance.com:9443"))


async def consume(url, receive, *, now=time.time, heartbeat=None, reset=None, idle=12.0,
                  on_pong=None):
    """The paper launcher opts in to the local BTC feed. Custom streams stay direct."""
    endpoints = routes(url)
    path = os.environ.get("ARIES_BTC_SOCKET")
    parsed = urlsplit(url)
    if path and len(endpoints) > 1 and (parsed.path, parsed.query) in {
            ("/ws/btcusdt@aggTrade", ""), ("/stream", "streams=btcusdt@aggTrade")}:
        from .binance_hub import subscribe
        await subscribe(path, receive, now, on_pong, reset, idle)
        return
    await direct(endpoints, receive, now=now, heartbeat=heartbeat, reset=reset, idle=idle)


async def direct(endpoints, receive, *, now=time.time, heartbeat=None, reset=None, idle=12.0):
    """Rotate on handshake failure, silence or stale traffic. Cancellation stops all retries."""
    loop = asyncio.get_running_loop()
    index = failures = 0
    last_trade = None
    while True:
        target = endpoints[index]
        host = urlsplit(target).netloc.split("@")[-1]
        try:
            async with websockets.connect(target, open_timeout=5, close_timeout=1,
                                          ping_interval=20, ping_timeout=10, compression=None) as ws:
                task = None
                deadline = loop.time() + idle
                connected = False
                try:
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), deadline - loop.time())
                        msg = json.loads(raw)
                        data = msg.get("data", msg)
                        stamp = now()
                        if data.get("e") == "serverShutdown":
                            raise ConnectionError("scheduled server shutdown")
                        if data.get("e") in ("trade", "aggTrade"):
                            ts = int(data["T"]) / 1000
                            price = float(data["p"])
                            if not math.isfinite(price) or price <= 0 or not -.5 <= stamp - ts <= 2:
                                raise ConnectionError("stale or invalid trade")
                            key = (ts, int(data.get("a", data.get("t", -1))))
                            if last_trade is not None and key <= last_trade:
                                continue
                            last_trade = key
                        elif len(endpoints) > 1:
                            if "a" in data and "b" in data:
                                receive(data, stamp)
                            continue  # book traffic cannot keep a stalled trade stream alive
                        receive(data, stamp)
                        deadline = loop.time() + idle
                        failures = 0
                        if not connected:
                            connected = True
                            print(f"BINANCE ready {host} at {stamp:.3f}", flush=True)
                            if heartbeat:
                                task = asyncio.create_task(heartbeat(ws))
                finally:
                    if task:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    if reset:
                        reset()
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException,
                ValueError, KeyError, TypeError, AttributeError) as exc:
            failures += 1
            index = (index + 1) % len(endpoints)
            next_host = urlsplit(endpoints[index]).netloc.split("@")[-1]
            print(f"BINANCE {host} {type(exc).__name__}, switching to "
                  f"{next_host}", flush=True)
            # Fast failover, then stagger clients during a widespread outage.
            delay = min(30, 2 ** min(5, failures - len(endpoints) + 1)) if failures >= len(endpoints) else 0
            await asyncio.sleep(delay + random.uniform(.1, .6))
