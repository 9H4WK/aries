"""Simulate public BTC markets. Use --compare-blend for a paired paper test."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time

import aiohttp
import numpy as np

from . import first_paper_window
from .archive import ROOT
from .blend_v2 import PAIR, inverse_temperature
from .blend_v3 import TRIO, PAPER_NAMES, candidates, orders
from .config import FILES, profile
from .features import snapshots
from .feeds import History, market, snapshot, stream, tokens, winner
from .ledger import Ledger
from .model import NAMES

ERRORS = (aiohttp.ClientError, OSError, ValueError, TypeError, KeyError, AttributeError)


def current():
    return int(time.time()) // 300 * 300


def decide(tape, window, now, names=NAMES):
    """The same feature and order functions as the historical replay."""
    ages = np.array([now - window])
    f = snapshots(tape, np.array([window]), ages)
    for k, v in f.items():
        if v.dtype.kind == "f":
            f[k] = v.astype("f4")
    for bot, decision in candidates(f, ages, names).items():
        rows, _, down, p, seen, cap = orders(bot, f, decision)
        if len(rows):
            yield bot, "DOWN" if down[0] else "UP", float(p[0]), float(seen[0]), float(cap[0])


def status(ledger, names):
    report = {name: ledger.totals(name) for name in names}
    for challenger in TRIO[1:]:
        if "Blend" in names and challenger in names:
            report[f"{challenger}_vs_Blend_closed"] = ledger.blend_comparison(challenger)
    return report


async def settle(session, ledger):
    while True:
        for w in ledger.unresolved(time.time()):
            try:
                result = winner(await market(session, w))
                if result:
                    ledger.settle(w, result)
                    print(w, result, "closed", flush=True)
            except ERRORS as exc:
                print("Settlement pending", w, str(exc)[:120], flush=True)
            await asyncio.sleep(.2)
        await asyncio.sleep(30)


def compatible(data, names):
    """Keep a single market feed, enforcing size and fee checks per account."""
    active = []
    for name in names:
        cfg = profile(name)
        try:
            ids = tokens(data, cfg.paper.shares_per_trade, cfg.execution.taker_fee_rate)
        except ValueError as exc:
            print(name, str(exc), flush=True)
        else:
            active.append(name)
    if not active:
        raise ValueError("No compatible paper profiles")
    return ids, tuple(active)


async def probe(session, history, names=NAMES):
    w = current()
    ids, active = compatible(await market(session, w), names)
    prior = winner(await market(session, w - 900))
    good = 0
    for _ in range(24):
        try:
            book = await snapshot(session, ids, w)
            if all(profile(n).paper.shares_per_trade < book.min_size for n in active):
                raise ValueError("Book minimum above configured size")
            good += 1
        except ERRORS as exc:
            print("Probe skipped quote", str(exc)[:100])
        await asyncio.sleep(.25)
    print("Fresh paired books", good, "of 24. Prior resolution", prior)
    for tag in ("bn", "cb"):
        print(tag, len(history.feeds[tag]), "samples accepted,", history.dropped[tag], "rejected")
    if good == 0 or any(not history.feeds[tag] for tag in ("bn", "cb")):
        raise RuntimeError("Missing or stale public feeds")
    print("Paper inputs OK. No orders created.")


async def monitor(session, history, ledger, names, first_window=0):
    configs = {n: profile(n) for n in names}
    start = min(c.signal.min_seconds_since_open for c in configs.values())
    end = max(c.signal.max_seconds_since_open for c in configs.values())
    w, ids = None, None
    next_status, next_meta = 0., 0.
    failures = 0
    while True:
        now = time.time()
        if current() != w:
            w, ids = current(), None
            history.feeds["pm"].clear()
            next_meta = 0.
        if now >= next_status:
            ledger.expire(now)
            print(json.dumps(dict(utc=int(now), mode="paper", ready=history.warmed(now),
                                  rejected_data=history.dropped, missed_books=failures,
                                  accounts=status(ledger, names))), flush=True)
            next_status = now + 60
        if not ids and now >= next_meta:
            try:
                ids, active = compatible(await market(session, w), names)
            except ERRORS as exc:
                print("Market unavailable", str(exc)[:120], flush=True)
                next_meta = now + 15
        age = time.time() - w
        if not ids:
            await asyncio.sleep(.5)
            continue
        rows = [r for r in ledger.for_window(w) if r["bot"] in names]
        pending = [r for r in rows if r["status"] == "pending"]
        attempted = {r["bot"] for r in rows}
        remaining = [n for n in active if n not in attempted]
        if not pending and (w < first_window or not start - 6 <= age <= end
                            or not remaining or not history.warmed(time.time())):
            await asyncio.sleep(.5)
            continue
        t0 = time.time()
        try:
            book = await snapshot(session, ids, w)
        except ERRORS:
            failures += 1
            book = None
        now = time.time()
        for r in pending:
            if t0 >= r["decision"] + r["delay"]:
                print(r["bot"], w, ledger.check(r, book), flush=True)
        if book and current() == w:
            history.feeds["pm"].append(book.compact())
            eligible = [n for n in remaining if configs[n].paper.shares_per_trade >= book.min_size]
            if w >= first_window and start <= now - w <= end and eligible and history.warmed(now):
                proposals = list(decide(history.arrays(), w, now, eligible))
                # Both models see the same decision time before writing the ledger.
                decision = time.time()
                for bot, side, p, price, limit in proposals:
                    if decision - now > .1:
                        break
                    if decision > w + configs[bot].signal.max_seconds_since_open:
                        continue
                    if ledger.attempt(bot, w, side, decision, p, price, limit):
                        print(bot, w, side, f"model={p:.3f} ask={price:.3f} limit={limit:.3f}", flush=True)
        await asyncio.sleep(max(.01, t0 + .25 - time.time()))


async def run(args):
    history = History()
    ledger = None
    if not args.probe:
        args.db.parent.mkdir(exist_ok=True, parents=True)
        ledger = Ledger(args.db)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        tasks = [asyncio.create_task(stream(history, tag)) for tag in ("bn","cb")]
        try:
            if args.probe:
                await probe(session, history, args.bot)
                return
            tasks.append(asyncio.create_task(settle(session, ledger)))
            task = asyncio.create_task(monitor(session, history, ledger, args.bot, first_paper_window()))
            tasks.append(task)
            done, _ = await asyncio.wait(tasks, timeout=args.seconds,
                                         return_when=asyncio.FIRST_COMPLETED)
            for item in done:
                item.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if ledger:
                print(json.dumps(status(ledger, args.bot), indent=2))
                ledger.db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    models = parser.add_mutually_exclusive_group()
    models.add_argument("--bot", nargs="+", choices=PAPER_NAMES,
                        help="Default runs Surge, Relay and Blend. Select BlendV2 to include the upgrade.")
    models.add_argument("--compare-blend", action="store_true",
                        help="Run Blend and BlendV2 together in a separate paper ledger")
    models.add_argument("--compare-all-blends", action="store_true",
                        help="Run Blend, BlendV2 and BlendV3 in a separate paper ledger")
    parser.add_argument("--db", type=Path, help="Override the local simulation database")
    parser.add_argument("--seconds", type=int, help="Stop after this many seconds")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--probe", action="store_true", help="Short public feed check without orders")
    group.add_argument("--status", action="store_true", help="Show local paper totals and exit")
    group.add_argument("--check-config", action="store_true",
                       help="Validate selected YAML files offline and exit (default checks all five)")
    args = parser.parse_args(argv)
    args.bot = tuple(dict.fromkeys(args.bot or (PAPER_NAMES if args.check_config else NAMES)))
    filename = "paper.db"
    if args.compare_all_blends:
        args.bot, filename = TRIO, "blend_trio.db"
    elif args.compare_blend:
        args.bot, filename = PAIR, "blend_pair.db"
    if args.db is None:
        args.db = ROOT / "reports_adaptive" / filename
    if args.seconds is not None and args.seconds <= 0:
        parser.error("--seconds must be positive")
    try:
        for bot in args.bot:
            cfg = profile(bot)
            if cfg.calibrate_probability:
                inverse_temperature()
            if args.check_config:
                print(f"{bot} OK  {FILES[bot]}  {cfg.balance_usdc:g} USDC  "
                      f"{cfg.paper.shares_per_trade} shares  {cfg.paper.execution_delay_ms} ms  "
                      f"{cfg.signal.min_seconds_since_open:g}–{cfg.signal.max_seconds_since_open:g} s")
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    if args.check_config:
        return
    if args.status:
        if not args.db.is_file():
            parser.error("No paper run at this path yet")
        ledger = Ledger(args.db)
        print(json.dumps(status(ledger, args.bot), indent=2))
        ledger.db.close()
        return
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
