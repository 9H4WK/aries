import asyncio
import json
from contextlib import asynccontextmanager

from aries import binance_feed as feed
from aries.binance_ws import BinanceStream


def test_routes_keep_stream_and_custom_hosts():
    sub = "/stream?streams=btcusdt@aggTrade"
    assert feed.routes("wss://stream.binance.com:9443" + sub) == (
        "wss://stream.binance.com:443" + sub, "wss://data-stream.binance.vision" + sub,
        "wss://stream.binance.com:9443" + sub)
    custom = "wss://example.org" + sub
    assert feed.routes(custom) == (custom,)


def test_rotates_on_timeout_stale_and_silence_without_replaying_trades(monkeypatch):
    monkeypatch.delenv("ARIES_BTC_SOCKET", raising=False)
    attempted, received = [], []
    trade = dict(e="aggTrade", T=10000, a=1, p="42")

    class Socket:
        async def recv(self):
            if len(attempted) == 2:
                return json.dumps(dict(trade, T=1000))
            if len(attempted) == 3:
                await asyncio.sleep(10)
            return json.dumps({"data": trade})

    @asynccontextmanager
    async def connect(url, **kwargs):
        attempted.append(url)
        if len(attempted) == 1:
            raise TimeoutError
        yield Socket()

    monkeypatch.setattr(feed.websockets, "connect", connect)
    monkeypatch.setattr(feed.random, "uniform", lambda *_: 0)
    original_sleep = asyncio.sleep

    async def quick_sleep(delay):
        await original_sleep(10 if delay == 10 else 0)

    monkeypatch.setattr(feed.asyncio, "sleep", quick_sleep)

    async def run():
        done = asyncio.Event()

        def accept(msg, now):
            received.append(msg)
            done.set()

        task = asyncio.create_task(feed.consume(feed.BTC_TRADES, accept, now=lambda: 10, idle=.02))
        await asyncio.wait_for(done.wait(), 1)
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert attempted == [*feed.routes(feed.BTC_TRADES), feed.BTC_TRADES]
    assert received == [trade]


def test_disconnect_removes_ping_freshness():
    stream = BinanceStream({"binance": {"websocket_url": feed.BTC_TRADES}})
    stream.latest_ts, stream._alive_ts = 5, 90
    assert stream.snapshot().ts <= 15
    stream._disconnected()
    assert stream.snapshot().ts == 5
