"""Independently verify final market labels via Polymarket's public Gamma endpoint."""
from __future__ import annotations

import asyncio

import aiohttp

from .audit import read, START, END
from .blend_replay import RESULTS
from .feeds import market, winner
from .replay import write_csv


def implied(row):
    if int(row["signal_correct"]):
        return row["side"]
    return "DOWN" if row["side"] == "UP" else "UP"


async def resolve(session, sem, w):
    async with sem:
        for pause in (1, 2, 4):
            try:
                await asyncio.sleep(.2)
                result = winner(await market(session, w))
                if result:
                    return result
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                pass
            await asyncio.sleep(pause)
    return ""


async def main():
    labels = {}
    for r in read(RESULTS / "orders.csv"):
        w = int(r["window"])
        if r["case"] != "base" or not START <= w < END:
            continue
        if labels.setdefault(w, implied(r)) != implied(r):
            raise ValueError(f"Inconsistent labels in {w}")
    dest = RESULTS / "settlements.csv"
    prior = {int(r["window"]): r["gamma"] for r in read(dest)
             if r["gamma"] in ("UP", "DOWN") and r["matched"] == "1"} if dest.exists() else {}
    windows = sorted(labels.keys() - prior.keys())
    sem = asyncio.Semaphore(3)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        settled = await asyncio.gather(*(resolve(session, sem, w) for w in windows))
    prior.update(zip(windows, settled))
    checks = [dict(window=w, local=labels[w], gamma=prior[w], matched=int(labels[w] == prior[w]))
              for w in sorted(labels)]
    write_csv(dest, checks)
    matched = sum(r["matched"] for r in checks)
    print(matched, "of", len(checks), "resolved outcomes matched")
    if matched != len(checks):
        raise ValueError("Check missing or disputed labels in settlements.csv")


if __name__ == "__main__":
    asyncio.run(main())
