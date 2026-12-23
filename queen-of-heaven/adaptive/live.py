"""One adaptive BTC strategy using the shared Aries live account and audit."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import math
import re
import signal
import time

import aiohttp

from aries.database import Database
from aries.live_execution import LiveExecutor
from aries.logger import JsonlLogger
from aries.models import MarketInfo
from aries.polymarket_api import PolymarketApi
from aries.reporter import Reporter
from aries.risk import account_equity_floor_passes

from .feeds import History, market, snapshot, stream, tokens, winner
from .launch import validate
from .model import cost
from .paper import ERRORS, current, decide


def contract(data, w, cfg):
    ids = tokens(data, cfg.live.shares_per_trade, cfg.execution.taker_fee_rate)
    if (data["slug"] != f"btc-updown-5m-{w}" or not re.fullmatch(r"0x[0-9a-fA-F]{64}", data["conditionId"])
            or float(data["orderPriceMinTickSize"]) not in (.01, .001)):
        raise ValueError("Unexpected BTC contract, condition ID or tick size")
    return MarketInfo(data["slug"], data["conditionId"], *ids, w, w + 300)


class LiveSession:
    def __init__(self, config, *, client=None):
        self.cfg = validate(config)
        if config["mode"] not in ("live_monitor", "live"):
            raise ValueError("Expected live_monitor or live")
        self.config = config
        self.db = Database(config["database"]["path"])
        self.logger = JsonlLogger(config["logging"]["decisions_log"], config["logging"]["fills_log"],
                                  console=False)
        self.executor = LiveExecutor(config, self.db, self.logger, client=client)
        self.api = PolymarketApi(config)
        self.reporter = Reporter(config, self.db)
        self.history = History()
        self.shutdown = asyncio.Event()
        # Claim before submitting. Even a disconnect after submission cannot
        # cause another attempt in this window on restart or a strategy switch.
        self.db.conn.execute("""CREATE TABLE IF NOT EXISTS adaptive_attempts (
            window_start INTEGER PRIMARY KEY, model TEXT, market_id TEXT, status TEXT)""")

    def claim(self, info):
        with self.db.conn:
            result = self.db.conn.execute("""INSERT OR IGNORE INTO adaptive_attempts
                SELECT ?, ?, ?, 'SUBMITTING' WHERE NOT EXISTS (
                    SELECT 1 FROM live_order_audit WHERE window_start=?
                )""", (info.window_start_ts, self.cfg.name, info.market_id, info.window_start_ts))
        return result.rowcount == 1

    async def consider(self, info, book):
        """Return a terminal status for this window, or None to await another quote."""
        now, w = time.time(), info.window_start_ts
        cfg, executor = self.cfg, self.executor
        if self.shutdown.is_set() or book.window != w or not self.history.warmed(now):
            return None
        self.history.feeds["pm"].append(book.compact())
        if not cfg.signal.min_seconds_since_open <= now - w <= cfg.signal.max_seconds_since_open:
            return None
        proposal = next(decide(self.history.arrays(), w, now, (cfg.name,)), None)
        if proposal is None:
            return None
        _, side, probability, ask, cap = proposal
        i = int(side == "DOWN")
        shares = cfg.live.shares_per_trade
        # Round toward a tighter limit. Both supported tick sizes accept cents.
        price = math.floor(cap * 100 + 1e-8) / 100
        ts = time.time()
        if (ts - now > .1 or ts > w + cfg.signal.max_seconds_since_open
                or not -.1 <= ts - book.timestamps[i] <= .25
                or not -.1 <= ts - book.received <= .25
                or not book.min_size <= shares <= book.asks[i][1]
                or not cfg.signal.min_ask <= ask <= price <= cfg.execution.max_price):
            return None
        print(cfg.name, w, self.config["mode"], side, f"probability={probability:.4f}",
              f"ask={ask:g} limit={price:g} shares={shares}", flush=True)
        if executor.mode == "live_monitor":
            return "MONITOR"
        state = executor.snapshot
        shape = executor.get_position(info.market_id)
        fills = executor.get_fills(info.market_id)
        if (not state.connected or state.market_id != info.market_id or state.open_orders_count
                or state.open_positions_count or shape.up_shares or shape.down_shares or fills):
            return "ACCOUNT_UNAVAILABLE_OR_OCCUPIED"
        worst = shares * cost(price, cfg.execution.taker_fee_rate)
        balances = (state.collateral_balance_usdc, state.equity_usdc, state.session_start_balance_usdc)
        if (not all(x is not None and math.isfinite(x) and x > 0 for x in balances)
                or worst > state.collateral_balance_usdc
                or worst > self.config["risk"]["max_window_loss_usdc"]
                or not account_equity_floor_passes(self.config, state.equity_usdc,
                                                   state.session_start_balance_usdc, -worst)):
            return "INSUFFICIENT_RISK_BUDGET"
        if not self.claim(info):
            return "ALREADY_ATTEMPTED"
        self.db.upsert_market(dict(asdict(info), updated_at=ts))
        ts = time.time()
        if self.shutdown.is_set() or ts - book.timestamps[i] > .25 or ts > w + cfg.signal.max_seconds_since_open:
            self.finish(w, "STALE")
            return "STALE"
        result = await executor.place_order(
            timestamp=ts, window_start=w, window_end=w+300, market_id=info.market_id,
            token_id=(info.up_token_id, info.down_token_id)[i], side=side, action="BUY",
            price=price, notional_usdc=price * shares, shares=shares,
            decision_id=f"adaptive-{cfg.name}-{w}", quote_ts=book.timestamps[i],
            reason="adaptive_entry", shape_before=shape, fills_before=fills,
            metadata=dict(model=cfg.name, reported_probability=probability, seen=ask, cap=cap),
            seen_price=ask)
        self.finish(w, result.status)
        print(cfg.name, w, result.status, result.reason, flush=True)
        if (result.status not in {"REJECTED", "CANCELED", "MATCHED"}
                or result.reason == "canceled_partial_fill_reconciliation_pending"):
            raise RuntimeError("Order state uncertain. Check open orders and fills before restarting.")
        await executor.refresh_account(info, force=True)
        if not executor.snapshot.connected:
            raise RuntimeError("Account refresh failed after submission. Verify the order before restarting.")
        if executor.snapshot.open_orders_count:
            raise RuntimeError("Open order detected. Inspect the account before restarting.")
        return result.status

    def finish(self, w, status):
        with self.db.conn:
            self.db.conn.execute("UPDATE adaptive_attempts SET status=? WHERE window_start=?", (status, w))

    async def settle_once(self, session, now):
        for row in self.db.list_unresolved_markets(now):
            w, mid = row["window_start_ts"], row["market_id"]
            if not self.db.conn.execute("SELECT 1 FROM adaptive_attempts WHERE market_id=?", (mid,)).fetchone():
                continue
            data = await market(session, w)
            side = winner(data)
            if not side or data["conditionId"] != mid:
                continue
            prices = await self.api.fetch_crypto_price(w)
            if not prices or not prices.get("completed"):
                continue
            opening, close = prices.get("open_price"), prices.get("close_price")
            if not all(x is not None and math.isfinite(x) and x > 0 for x in (opening, close)):
                continue
            if ("UP" if close >= opening else "DOWN") != side:
                print(w, "Resolution and TWAP disagree. Settlement pending.", flush=True)
                continue
            result = dict(window_start=w, window_end=w+300, market_id=mid, target_price=opening,
                          final_btc_price=close, winning_side=side, resolved=True, resolved_at=now)
            self.db.upsert_window_result(result)
            self.logger.window_resolved(result)
            self.reporter.write_reports()
            print(w, side, "resolved", flush=True)

    async def settlements(self, session):
        while True:
            try:
                await self.settle_once(session, time.time())
            except ERRORS as exc:
                print("Settlement pending", str(exc)[:100], flush=True)
            await asyncio.sleep(30)

    async def watch(self, session):
        info = None
        done = False
        next_status = 0.
        while not self.shutdown.is_set():
            now, w = time.time(), current()
            if now >= next_status:
                state = self.executor.snapshot
                print(self.cfg.name, self.executor.mode, "window", w,
                      "ready", self.history.warmed(now), "connected", state.connected,
                      "halt", state.halt_reason, "rejected ticks", self.history.dropped, flush=True)
                next_status = now + 60
            if not info or info.window_start_ts != w:
                self.history.feeds["pm"].clear()
                try:
                    info = contract(await market(session, w), w, self.cfg)
                except ERRORS as exc:
                    print("Market unavailable", str(exc)[:100], flush=True)
                    try:
                        await asyncio.wait_for(self.shutdown.wait(), timeout=10)
                    except asyncio.TimeoutError:
                        pass
                    continue
                await self.executor.subscribe_market(info.market_id)
                done = False
            await self.executor.refresh_account(info)
            start = time.time()
            if (done or not self.history.warmed(start) or not
                    self.cfg.signal.min_seconds_since_open - 6 <= start - w <= self.cfg.signal.max_seconds_since_open):
                await asyncio.sleep(.5)
                continue
            try:
                book = await snapshot(session, (info.up_token_id, info.down_token_id), w)
            except ERRORS:
                await asyncio.sleep(.25)
                continue
            status = await self.consider(info, book)
            if status:
                done = True
                print(self.cfg.name, w, status, flush=True)
            await asyncio.sleep(max(.01, start + .25 - time.time()))

    def stop(self):
        # Let any in-flight placement finish its cancellation and audit.
        self.shutdown.set()

    async def run(self):
        tasks = []
        try:
            await self.executor.start()
            if not self.executor.snapshot.connected:
                raise RuntimeError("Initial account refresh failed")
            print(self.executor.mode, self.cfg.name, "connected. Warming public feeds for 15 minutes.", flush=True)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                tasks = [asyncio.create_task(stream(self.history, tag)) for tag in ("bn", "cb")]
                if self.executor.orders_armed:
                    tasks.append(asyncio.create_task(self.settlements(session)))
                tasks.append(asyncio.create_task(self.watch(session)))
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.executor.stop()
            self.db.conn.close()


def main():
    """The launcher passes a single-use snapshot, never a strategy YAML or key."""
    import sys
    from pathlib import Path
    from aries.config import load_config
    from . import ROOT

    path = Path(sys.argv[1]).resolve()
    if path.parent != ROOT / "logs" or not path.match("standby-*.yaml") or path.stat().st_mode & 0o077:
        raise SystemExit("Use ./run_live.sh monitor MODEL or ./run_live.sh arm MODEL")
    config = load_config(path)
    path.unlink()
    async def serve():
        run = LiveSession(config)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, run.stop)
        await run.run()

    asyncio.run(serve())


if __name__ == "__main__":
    main()
