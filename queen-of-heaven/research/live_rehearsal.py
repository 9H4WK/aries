"""Live-path rehearsal: run the real bot with config_live.yaml ARMED, but with a simulated CLOB client.

No credentials are read and nothing is sent to Polymarket's order API. Market data (Binance, Polymarket
books, market resolution) is real. The simulated client fills a BUY when the live best ask (from the
bot's own quote store at submit time) is at or below the limit, at that ask; otherwise the order rests
and the executor's cancel path runs. This exercises sizing, the live limit, every live safety check,
the order audit, cancel/partial-fill handling and account refresh exactly as `mode: live` would.

usage: python research/live_rehearsal.py [CONFIG] [BALANCE]   (default config_live.yaml, 200)
Writes aries_rehearsal.db, logs/*_rehearsal.jsonl. Summarize with: python research/live_rehearsal.py --report
"""
import asyncio, json, os, sqlite3, sys, time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB = "aries_rehearsal.db"

if "--report" in sys.argv:
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
    rows = c.execute("select * from live_order_audit order by id").fetchall()
    from collections import Counter
    print(f"{len(rows)} live order audits")
    print(Counter((r["status"], r["reason"]) for r in rows).most_common())
    for r in rows:
        if r["status"] != "ATTEMPT":
            print(time.strftime("%m-%d %H:%M:%S", time.gmtime(r["created_at"])), r["side"], r["status"], r["reason"],
                  f"limit={r['price']:.2f} shares={r['shares']:.2f} notional={r['notional_usdc']:.2f}")
    sys.exit()

from aries.config import load_config
from aries.live_execution import LIVE_CONFIRMATION, LiveExecutor
from aries.strategy import AriesBot


class Paginator:
    def __init__(self, items=()): self.items = list(items)
    async def first_page(self): return SimpleNamespace(items=self.items)


class SimClient:
    """Stands in for polymarket.AsyncSecureClient. Never touches the network."""
    def __init__(self, balance):
        self.balance = balance; self.store = None; self.orders = {}; self.n = 0

    def list_open_orders(self, **k): return Paginator()
    def list_account_trades(self, **k): return Paginator()
    def list_positions(self, **k): return Paginator()
    def list_closed_positions(self, **k): return Paginator()

    async def get_balance_allowance(self, **k):
        return SimpleNamespace(balance=int(self.balance * 1e6), allowances={})

    async def place_limit_order(self, *, token_id, price, size, side, post_only=False, **k):
        self.n += 1; oid = f"sim-{self.n}"
        q = self.store.quote(token_id) if self.store else None
        ask = getattr(q, "ask", None)
        if side == "BUY" and ask is not None and ask <= float(price) + 1e-9:
            cost = float(size) * float(ask); self.balance -= cost
            self.orders[oid] = {"size_matched": str(size)}
            return {"ok": True, "order_id": oid, "status": "matched", "making_amount": f"{cost:.6f}",
                    "taking_amount": f"{float(size):.6f}", "sim_ask": ask}
        self.orders[oid] = {"size_matched": "0"}
        return {"ok": True, "order_id": oid, "status": "live", "sim_ask": ask}

    async def cancel_order(self, *, order_id):
        return {"canceled": [order_id], "not_canceled": {}}

    async def get_order(self, *, order_id):
        return self.orders.get(order_id, {"size_matched": "0"})

    async def subscribe(self, spec):
        class Handle:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            def __aiter__(self): return self
            async def __anext__(self): await asyncio.sleep(3600); raise StopAsyncIteration
        return Handle()

    async def close(self): return None


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "config_live.yaml"
    balance = float(sys.argv[2]) if len(sys.argv) > 2 else 200.0
    config = load_config(path)
    config["mode"] = "live"
    config["live"].update(enabled=True, allow_real_orders=True, confirm_real_orders=LIVE_CONFIRMATION)
    config["database"]["path"] = DB
    config["logging"].update(decisions_log="logs/decisions_rehearsal.jsonl", fills_log="logs/fills_rehearsal.jsonl")
    for sec, key in (("live_html", "output_path"), ("live_html", "data_path"), ("reports", "output_dir")):
        if isinstance(config.get(sec), dict) and key in config[sec]:
            config[sec][key] = str(config[sec][key]).replace("reports_live", "reports_rehearsal")
    sim = SimClient(balance)

    async def fake_create(self):
        return sim
    LiveExecutor._create_client = fake_create
    bot = AriesBot(config)
    sim.store = bot.quote_store
    print(f"REHEARSAL: {path} armed against a simulated client, balance ${balance:.0f}. No real orders.", flush=True)
    bot.run()


if __name__ == "__main__":
    main()
