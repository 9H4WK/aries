"""Offline integration of the model, existing live controls, SDK stub and reports."""
import asyncio
import csv
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from adaptive import FILES, ROOT, live, paper
from adaptive.launch import build, resolve, validate
from adaptive.live import LiveSession, contract
from aries.config import load_config
from aries.live_execution import LIVE_CONFIRMATION
from tests.test_adaptive import W, T, arrival, tape
from tests.test_live_execution import FakeClient

META = dict(slug=f"btc-updown-5m-{W}", conditionId="0x"+"a"*64, orderMinSize=5,
            orderPriceMinTickSize=.01, resolutionSource="btc-usd-twap-60s",
            acceptingOrders=True, feeSchedule=dict(rate=.05, exponent=1),
            outcomes=["Down","Up"], clobTokenIds=["45","32"])


def settings(tmp_path, name="BlendV3", arm=True):
    cfg = build(load_config(ROOT / "config_live.yaml"), name)
    assert cfg["mode"] == "live_monitor" and not cfg["live"]["allow_real_orders"]
    if arm:
        cfg["mode"] = "live"
        cfg["live"].update(enabled=True, allow_real_orders=True, confirm_real_orders=LIVE_CONFIRMATION)
    cfg["logging"] = dict(decisions_log=str(tmp_path/"decisions"), fills_log=str(tmp_path/"fills"))
    cfg["database"]["path"] = str(tmp_path/"live.db")
    cfg["reports"]["output_dir"] = str(tmp_path/"report")
    return cfg


async def setup(cfg, direction=1):
    client = FakeClient()
    client.order_response.update(taking_amount="5", making_amount="3.25")
    run = LiveSession(cfg, client=client)
    info = contract(META, W, run.cfg)
    await run.executor.start()
    await run.executor.refresh_account(info, force=True)
    for k,data in tape(direction).items():
        run.history.feeds[k].extend(map(tuple, data[data[:,0] <= T]))
    book = arrival(delay=0., price=.65)
    if direction == -1:
        book = replace(book, asks=book.asks[::-1], bids=book.bids[::-1])
    return run, info, book


async def close(run):
    await run.executor.stop()
    run.db.conn.close()


@pytest.fixture(autouse=True)
def freeze(monkeypatch):
    monkeypatch.setattr(live, "time", SimpleNamespace(time=lambda:T))
    monkeypatch.setattr("aries.clock.now", lambda:T)
    # No test may construct an authenticated client.
    monkeypatch.setattr("aries.live_execution.LiveExecutor._create_client",
                        AsyncMock(side_effect=AssertionError("unexpected client")))


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("direction", [1,-1])
def test_fill_to_report_and_no_duplicate_on_restart(tmp_path, monkeypatch, name, direction):
    async def check():
        cfg = settings(tmp_path,name)
        run, info, book = await setup(cfg, direction)
        signal = next(paper.decide(tape(direction), W, T, (name,)))
        assert await run.consider(info, book) == "MATCHED"
        order, = run.executor.client.placed
        assert order["token_id"] == ("32" if direction == 1 else "45")
        assert order["price"] <= signal[-1] and order["size"] == 5 and not order["post_only"]
        row, = run.db.list_matched_live_orders(info.market_id)
        assert row["shares"] == 5 and row["notional_usdc"] == 3.25 and row["side"] == signal[1]
        await close(run)
        again, info, book = await setup(cfg, direction)
        assert await again.consider(info, book) != "MATCHED"
        assert not again.executor.client.placed
        monkeypatch.setattr(live, "market", AsyncMock(return_value=dict(META,closed=True,outcomePrices=[0,1])))
        again.api.fetch_crypto_price = AsyncMock(return_value=dict(completed=True,open_price=50000.,close_price=50001.))
        await again.settle_once(None, W+400)
        with (tmp_path/"report"/"live_window_pnl.csv").open() as fh:
            row, = csv.DictReader(fh)
        assert row["winning_side"]=="UP"
        assert float(row["realized_pnl"]) == (1.75 if direction==1 else -3.25)
        await close(again)
    asyncio.run(check())


@pytest.mark.parametrize("scenario", ["monitor","minimum","partial","unmatched","stale","depth","occupied","none"])
def test_account_and_execution_guards(tmp_path,scenario):
    async def check():
        run,info,book = await setup(settings(tmp_path,arm=scenario!="monitor"))
        client = run.executor.client
        if scenario=="minimum":
            run.executor.snapshot.equity_usdc = 2.
        if scenario=="occupied":
            run.executor.snapshot.open_positions_count=1
        if scenario=="stale":
            book = replace(book,timestamps=(T-1,T))
        if scenario=="depth":
            book = replace(book,asks=((.65,4.99),(.36,10)))
        if scenario=="none":
            run.history.feeds["cb"].clear()
        if scenario in ("partial","unmatched"):
            client.order_response["status"]="live"
            if scenario=="partial":
                client.order_details["clob-order-1"]={"size_matched":"2"}
        result = await run.consider(info,book)
        if scenario in ("partial","unmatched"):
            assert client.canceled == ["clob-order-1"]
            assert result == ("MATCHED" if scenario=="partial" else "CANCELED")
            if scenario=="partial":
                assert run.db.list_matched_live_orders(info.market_id)[0]["shares"]==2
            assert not run.claim(info)
        else:
            assert not client.placed
        if scenario == "monitor":
            assert result == "MONITOR" and not run.db.list_live_order_audits()
        await close(run)
    asyncio.run(check())


def test_unarmed_and_profile_change_blocked(tmp_path):
    cfg = settings(tmp_path)
    cfg["live"]["confirm_real_orders"] = ""
    with pytest.raises(RuntimeError,match="not armed"):
        asyncio.run(LiveSession(cfg,client=FakeClient()).run())
    cfg["adaptive_profile"]["live"]["shares_per_trade"] = 20
    with pytest.raises(ValueError,match="changed"):
        validate(cfg)
    cfg = settings(tmp_path)
    cfg["risk"]["max_window_loss_usdc"]=4.
    with pytest.raises(ValueError,match="exceeds cap"):
        validate(cfg)


def test_wrong_markets_and_unknown_names_rejected(tmp_path):
    cfg = validate(settings(tmp_path))
    for changes in (dict(orderPriceMinTickSize=.1),dict(conditionId="bad"),dict(slug="wrong"),
                    dict(orderMinSize=6),dict(feeSchedule={"rate":.08,"exponent":1})):
        with pytest.raises(ValueError):
            contract(dict(META,**changes), W,cfg)
    assert resolve("blend_v3")==resolve("BlendV3")==resolve("config_5m_blend_v3.yaml")
    with pytest.raises(ValueError):
        resolve("blend_v4")


def test_run_uses_live_feeds_and_shuts_down_cleanly(tmp_path, monkeypatch):
    async def check():
        run, info, book = await setup(settings(tmp_path))
        client = run.executor.client
        monkeypatch.setattr(live, "market", AsyncMock(return_value=META))
        monkeypatch.setattr(live, "current", lambda: W)
        run.executor.subscribe_market = AsyncMock()
        async def streams(history, tag):
            await asyncio.Event().wait()
        async def quote(session, ids, w):
            assert ids == ("32", "45") and w == W
            return book
        original = client.place_limit_order
        async def submit(**kwargs):
            run.stop()
            return await original(**kwargs)
        client.place_limit_order = submit
        monkeypatch.setattr(live, "stream", streams)
        monkeypatch.setattr(live, "snapshot", quote)
        await asyncio.wait_for(run.run(), timeout=3)
        assert not run.executor.snapshot.connected and len(client.placed) == 1
        run.executor.subscribe_market.assert_awaited_once_with(info.market_id)
    asyncio.run(check())


def test_unconfirmed_cancel_halts_and_prevents_reentry(tmp_path):
    async def check():
        run, info, book = await setup(settings(tmp_path))
        client = run.executor.client
        client.order_response["status"]="live"
        client.cancel_order=AsyncMock(return_value={"canceled":[]})
        with pytest.raises(RuntimeError, match="uncertain"):
            await run.consider(info,book)
        assert not run.claim(info)
        await close(run)
    asyncio.run(check())


@pytest.mark.parametrize("failure", [None, "region", "market", "clock", "unavailable"])
def test_preflight_validates_public_checks_before_account(tmp_path, monkeypatch, failure):
    import runpy
    import sys
    import yaml

    cfg = settings(tmp_path, arm=False)
    path = tmp_path / "standby.yaml"
    path.write_text(yaml.safe_dump(dict(cfg)))
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").touch(mode=0o600)
    for k, v in cfg["live"].items():
        if k.endswith("_env"):
            monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "0"*64)
    import subprocess
    original_run = subprocess.run

    def fake_clock(args, **kwargs):
        if args[0] == "timedatectl":
            return SimpleNamespace(stdout="no" if failure == "clock" else "yes")
        return original_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_clock)
    monkeypatch.setattr(sys,"argv",["live_preflight.py",str(path)])
    monkeypatch.setattr(sys,"path",list(sys.path))
    client = FakeClient()
    connect = AsyncMock(return_value=client)
    monkeypatch.setattr("aries.live_execution.LiveExecutor._create_client",connect)

    class Public:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def get(self,url):
            self.url = url
            return self

        def raise_for_status(self):
            if failure == "unavailable":
                raise OSError("no public data")

        async def json(self, **kwargs):
            if self.url.endswith("geoblock"):
                return dict(blocked=failure=="region")
            return [dict(META,slug=self.url.split("slug=")[1],acceptingOrders=failure!="market")]

    monkeypatch.setattr("aiohttp.ClientSession",Public)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "live_preflight.py"))
    assert result.value.code == int(failure is not None)
    assert connect.await_count == int(failure is None)
    assert not client.placed and not client.redeemed and not client.canceled


@pytest.mark.parametrize("name", ["Surge", "Blend", "BlendDepth", "BlendTrend", "BlendPullback"])
def test_retired_and_lab_models_cannot_be_armed(name, monkeypatch):
    with pytest.raises(ValueError):
        resolve(name)
    monkeypatch.setitem(FILES, name, "paper-only.yaml")
    with pytest.raises(ValueError, match="paper-only"):
        validate({"adaptive_profile": {"name": name}})
