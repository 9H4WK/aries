"""Fetch all Polymarket trades for each BTC 5m window (resumable). One compact line per window.

usage: fetch_trades.py EVENTS.jsonl OUT.jsonl [CONCURRENCY=4]

Source: Data API v2 `GET /v2/trades?condition=...` (v1 `/trades` was retired with HTTP 410 on Nov 2-3 2026).
Same defaults as v1: taker side only, so each fill appears once. Pages are newest first and cursor-paginated,
with no offset cap (v1 capped at offset 10000). Plain aiohttp, the HTTP client the bot uses. Output rows:
{"window_start", "n", "t": sorted [t - window_start, outcome_index, +1 BUY / -1 SELL, price, size]}.
"""
import asyncio, json, sys

import aiohttp

URL = "https://data-api.polymarket.com/v2/trades"
MAX_PAGES = 200  # 200k prints; the busiest windows so far had ~10k


async def get(session, params):
    for attempt in range(8):
        try:
            async with session.get(URL, params=params) as r:
                if r.status == 200:
                    return await r.json(content_type=None)
                if r.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(3 * (attempt + 1)); continue
                print("http", r.status, (await r.text())[:200], flush=True)
                return None
        except Exception:
            await asyncio.sleep(3)
    return None


async def window_trades(session, condition_id):
    """All taker prints of one market, or None if any page failed."""
    trades, params = [], {"condition": condition_id, "limit": 1000}
    for _ in range(MAX_PAGES):
        page = await get(session, params)
        if page is None:
            return None
        trades += page.get("data") or []
        cursor = (page.get("pagination") or {}).get("next_cursor")
        if not cursor:
            return trades
        params = {"condition": condition_id, "cursor": cursor}  # same filters on every page
    print("page cap hit", condition_id, flush=True)
    return None


async def main(events_path, out_path, concurrency):
    done = set()
    try:
        for line in open(out_path):
            done.add(json.loads(line)["window_start"])
    except FileNotFoundError:
        pass
    events = [json.loads(l) for l in open(events_path)]
    todo = [e for e in events if e["window_start"] not in done]
    print(f"{len(done)} done, {len(todo)} to fetch", flush=True)
    sem, n_ok, n_fail = asyncio.Semaphore(concurrency), 0, 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        with open(out_path, "a") as out:
            async def one(e):
                nonlocal n_ok, n_fail
                async with sem:
                    trades = await window_trades(session, e["condition_id"])
                if trades is None:
                    n_fail += 1; print("failed", e["window_start"], flush=True); return
                w = e["window_start"]
                compact = sorted((t["timestamp"] - w, t["outcome_index"], 1 if t["side"] == "BUY" else -1, t["price"], round(t["size"], 4))
                                 for t in trades)
                out.write(json.dumps({"window_start": w, "n": len(compact), "t": compact}) + "\n"); out.flush()
                n_ok += 1
                if n_ok % 50 == 0: print(f"{n_ok}/{len(todo)}", flush=True)
            await asyncio.gather(*(one(e) for e in todo))
    print(f"done ({n_ok} fetched, {n_fail} failed)", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 4))
