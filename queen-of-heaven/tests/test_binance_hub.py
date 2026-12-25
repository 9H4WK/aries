import asyncio

import pytest

from aries import binance_hub as hub


def tick(seq, **kwargs):
    return dict(dict(s="BTCUSDT", e="aggTrade", a=seq, T=10000, p="100", q=".5"), **kwargs)


def test_same_millisecond_race_and_backlog():
    rows = []
    merger = hub.Trades(lambda msg, now: rows.append(msg["a"]))
    assert merger.push(tick(8), 10, "alternate")
    assert not merger.push(tick(8), 10.1, "primary")
    assert merger.push(tick(9), 10.2, "primary")
    assert not merger.push(tick(7), 10.25, "alternate")
    assert not merger.push(tick(9, T=10100), 10.3, "alternate")
    for bad in [tick(10, T=6000), tick(10, q="nan"), tick(10, s="ETHUSDT")]:
        with pytest.raises(ValueError):
            merger.push(bad, 10.3, "alternate")
    assert merger.push(tick(11), 10.4, "primary")
    assert merger.counts["skipped_ids"] == 1
    assert rows == [8, 9, 11]


def test_two_consumers_receive_identical_trades_and_recover(tmp_path, monkeypatch):
    async def run():
        path = str(tmp_path / "hub.sock")
        h = hub.Hub()
        rows = [[], []]
        backups = []

        async def fallback(targets, receive, **kwargs):
            backups.append(True)
            receive(tick(1), 10)
            receive(tick(2), 10)
            await asyncio.Event().wait()

        monkeypatch.setattr(hub, "direct", fallback)

        async def until(predicate):
            for _ in range(100):
                if predicate():
                    return
                await asyncio.sleep(.005)
            raise AssertionError(rows)

        async with await asyncio.start_unix_server(h.client, path=path):
            tasks = [asyncio.create_task(hub.subscribe(path,
                lambda m, t, r=r: r.append(m["a"]), lambda: 10, None, None, 2)) for r in rows]
            try:
                await until(lambda: len(h.clients) == 2)
                h.publish(tick(1))
                h.publish(tick(1))
                await until(lambda: rows == [[1], [1]])
                for w in tuple(h.clients):
                    w.close()
                await until(lambda: rows == [[1, 2], [1, 2]])
                assert len(backups) == 2
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(run())
