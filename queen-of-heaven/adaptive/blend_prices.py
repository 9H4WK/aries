"""Create an independent, wallet-free price sample for the paired Blend check."""
from __future__ import annotations

import asyncio
import json
from shutil import copyfile

import aiohttp

from .archive import ROOT, CACHE
from .audit import START, END, read
from .blend_replay import RESULTS
from .public_trades import OUT, fetch

PRINTS = CACHE / "blend_v2_prints"


async def main():
    PRINTS.mkdir(parents=True, exist_ok=True)
    ids = {int(r["window_start"]): r["market_id"] for r in read(ROOT / "reports/window_pnl.csv")}
    need = {}
    for r in read(RESULTS / "orders.csv"):
        w = int(r["window"])
        if r["case"] == "base" and START <= w < END:
            need[w] = min(need.get(w, w + 300), w + int(float(r["age"])))
    sem = asyncio.Semaphore(3)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        jobs = []
        for w, earliest in sorted(need.items()):
            name = f"{w}-300.json"
            if (PRINTS / name).is_file() and json.loads((PRINTS / name).read_text())["from"] <= earliest:
                continue
            if (OUT / name).is_file() and json.loads((OUT / name).read_text())["from"] <= earliest:
                copyfile(OUT / name, PRINTS / name)
            else:
                jobs.append(fetch(session, sem, ids[w], w, 300, earliest - 8, PRINTS))
        print(len(need), "markets,", len(jobs), "uncached")
        await asyncio.gather(*jobs)


if __name__ == "__main__":
    asyncio.run(main())
