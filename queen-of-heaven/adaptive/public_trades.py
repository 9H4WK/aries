"""Optional independent check, via public read-only trades. Save no trader data."""
import asyncio
import csv
import json
import re

import aiohttp

from .archive import ROOT, CACHE

OUT = CACHE / "prints"
API = "https://data-api.polymarket.com/v2/trades"


async def get(session, params):
    for delay in (1, 3, 10, 30):
        try:
            async with session.get(API, params=params) as r:
                if r.status == 200:
                    return await r.json(content_type=None)
                if r.status < 500 and r.status != 429:
                    raise RuntimeError(f"Data API status {r.status}")
        except (aiohttp.ClientError, TimeoutError):
            pass
        await asyncio.sleep(delay)
    raise RuntimeError("Data API timeout")


async def fetch(session, sem, cid, w, interval, oldest, output=OUT):
    path = output / f"{w}-{interval}.json"
    if path.exists() and json.loads(path.read_text())["from"] <= oldest:
        return
    if not re.fullmatch(r"0x[0-9a-f]{64}", cid):
        raise ValueError("Invalid public condition ID")
    async with sem:
        params = dict(condition=cid, limit=1000)
        rows = []
        for _ in range(40):
            page = await get(session, params)
            events = page["data"]
            for t in events:
                if t["condition_id"] != cid or t["outcome"].upper() not in ("UP", "DOWN"):
                    raise ValueError("Unexpected event")
                if t["timestamp"] >= oldest:
                    rows.append((int(t["timestamp"]), t["outcome"].upper(),
                                 t["side"], float(t["price"]), float(t["size"])))
            cursor = page["pagination"].get("next_cursor")
            if not cursor or (events and events[-1]["timestamp"] < oldest):
                break
            params = dict(condition=cid, cursor=cursor)
        else:
            raise RuntimeError("Incomplete trades")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"from": oldest, "prints": sorted(rows)}, separators=(",", ":")))
        tmp.replace(path)


async def main():
    OUT.mkdir(exist_ok=True, parents=True)
    ids = {}
    for folder in ("reports", "reports_15m"):
        with (ROOT / folder / "window_pnl.csv").open() as fh:
            for r in csv.DictReader(fh):
                w = int(r["window_start"])
                ids[w, int(r["window_end"]) - w] = r["market_id"]
    need = {}
    with (ROOT / "reports_adaptive/replay/attempts.csv").open() as fh:
        for r in csv.DictReader(fh):
            if r["date"] < "2026-12-10":
                continue
            w = int(r["window"])
            iv = 900 if r["bot"] == "15M" else 300
            need[w,iv] = min(need.get((w, iv), w+iv), w + int(float(r["age"])) - 8)
    sem = asyncio.Semaphore(3)
    print(len(need), "public markets", flush=True)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        tasks = [fetch(session, sem, ids[w,iv], w, iv, t) for (w,iv),t in sorted(need.items())]
        for i, done in enumerate(asyncio.as_completed(tasks), 1):
            await done
            if i % 100 == 0:
                print(i, "markets checked", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
