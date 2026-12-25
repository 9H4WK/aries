"""Simulate public BTC markets."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time

import aiohttp
import numpy as np

from . import FILES, LAB_FILES, first_paper_window
from .archive import ROOT
from .blend_v3 import TRIO, candidates, orders
from .config import profile
from . import lab, phase
from .features import snapshots
from .feeds import History, market, snapshot, stream, tokens, winner
from .ledger import Ledger
from .decision_log import Decisions
from .depth_log import collect, manifest
from .feeds import live_book
from aries.polymarket_ws import PolymarketQuoteStore, PolymarketStream
from .model import NAMES, first_orders

ERRORS = (aiohttp.ClientError, OSError, ValueError, TypeError, KeyError, AttributeError)


def current():
    return int(time.time()) // 300 * 300


def decide(tape, window, now, names=NAMES, audit=None, capture=None, technical=None, revised=()):
    """Keep live callers and historical comparisons on their frozen rules."""
    ages = np.array([now - window])
    f = snapshots(tape, np.array([window]), ages)
    for k, v in f.items():
        if v.dtype.kind == "f":
            f[k] = v.astype("f4")
    original = [n for n in names if n not in revised]
    decisions = candidates(f, ages, original) if original else {}
    challengers = [n for n in names if n in lab.LAB]
    if technical is not None:
        f.update(technical)
    if challengers:
        if technical is None:
            raise ValueError("Challengers require a technical snapshot")
        old_lab = [n for n in challengers if n in original]
        if old_lab:
            decisions.update(lab.candidates(f, ages, old_lab))
    changed = [n for n in names if n in revised]
    if changed:
        decisions.update(phase.candidates(f, ages, changed, audit))
    if capture is not None:
        capture.update(f)
    for bot, decision in decisions.items():
        # The old temperature adjustment was fitted to the old selection rules.
        rows, _, down, p, seen, cap = (first_orders(f, decision) if bot in revised
                                       else orders(bot, f, decision))
        if audit is not None:
            prob = float(decision.probability_up[0, 0])
            details = audit[bot] if bot in revised else {}
            audit[bot] = dict(details, result="signal_filtered", p_up=prob if np.isfinite(prob) else None)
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


async def monitor(session, history, ledger, names, first_window=0, revised=()):
    group = "blend_lab" if set(names).intersection(lab.LAB) else ""
    audit = Decisions(group)
    writer = asyncio.create_task(audit.run())
    streams = []
    sampler = asyncio.create_task(collect(streams, history, group))
    worker = asyncio.create_task(evaluate_markets(session, history, ledger, names, first_window, audit, streams, revised))
    try:
        done, _ = await asyncio.wait([writer, worker, sampler], return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        worker.cancel()
        sampler.cancel()
        await asyncio.gather(worker, sampler, return_exceptions=True)
        for ws in streams:
            await ws.stop()
        if not writer.done():
            await audit.queue.put(None)
        await writer


async def evaluate_markets(session, history, ledger, names, first_window, audit, streams, revised=()):
    configs = {n: profile(n) for n in names}
    include_technicals = any(n in lab.LAB for n in names)
    bar_cache = {}
    start = min(c.signal.min_seconds_since_open for c in configs.values())
    end = max(c.signal.max_seconds_since_open for c in configs.values())
    w, ids = None, None
    next_status, next_meta = 0., 0.
    failures = 0
    while True:
        now = time.time()
        if current() != w:
            if streams:
                await streams.pop().stop()
            w, ids = current(), None
            history.feeds["pm"].clear()
            next_meta = 0.
        if now >= next_status:
            expired = ledger.db.execute("SELECT bot,window FROM attempts WHERE status='pending' AND decision+timeout<?", (now,)).fetchall()
            ledger.expire(now)
            for row in expired:
                await audit.put(row["window"], {row["bot"]: "expired"})
            print(json.dumps(dict(utc=int(now), mode="paper", ready=history.warmed(now),
                                  rejected_data=history.dropped, missed_books=failures,
                                  accounts=status(ledger, names))), flush=True)
            next_status = now + 60
        if not ids and now >= next_meta:
            try:
                data = await market(session, w)
                ids, active = compatible(data, names)
                minimum = float(data["orderMinSize"])
                ws = PolymarketStream({"mode":"paper", "polymarket":{
                    "websocket_url":"wss://ws-subscriptions-clob.polymarket.com/ws/market"}},
                    ids, PolymarketQuoteStore())
                ws.paper_window = w
                streams.append(ws)
                await ws.start()
                await audit.put(w, {n: ("watching" if n in active else "incompatible") for n in names},
                                minimum=minimum, paper_signals=phase.manifest(revised) if revised else None,
                                **manifest(ws, names))
            except ERRORS as exc:
                await audit.put(w, dict.fromkeys(names, "market_unavailable"), error=str(exc)[:120])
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
        ready = history.warmed(time.time())
        if not pending and (w < first_window or not start - 6 <= age <= end
                            or not remaining or not ready):
            if start - 6 <= age <= end and remaining:
                ages = {k: round(now - history.feeds[k][-1][0], 3) if history.feeds[k] else None
                        for k in ("bn", "cb")}
                await audit.put(w, dict.fromkeys(remaining, "before_start" if w < first_window
                                else "warming_or_stale"), ages=ages)
            await asyncio.sleep(.5)
            continue
        t0 = time.time()
        due = [r for r in pending if t0 >= r["decision"] + r["delay"]]
        if pending and not due and not remaining:
            await asyncio.sleep(min(r["decision"] + r["delay"] - t0 for r in pending))
            continue
        after = max((r["decision"] + r["delay"] for r in due), default=0.)
        book = live_book(ws, ids, w, minimum, after)
        source = "ws"
        error = None
        if book is None:
            source = "http"
            try:
                request = snapshot(session, ids, w)
                book = await asyncio.wait_for(request, .18) if pending else await request
            except ERRORS as exc:
                failures += 1
                error = str(exc)[:120]
        now = time.time()
        if due and not book:
            book = live_book(ws, ids, w, minimum, after)
            if book:
                source = "ws"
        events, capture = {}, {}
        for r in due:
            deadline = min(w + 300, r["decision"] + r["timeout"])
            if book is None and now + .06 < deadline:
                events[r["bot"]] = "retry_missing_book"
            else:
                events[r["bot"]] = ledger.check(r, book)
        reason = "missing_book" if not book else "window_changed"
        events.update(dict.fromkeys(remaining, reason))
        if book and current() == w:
            history.feeds["pm"].append(book.compact())
            eligible = []
            for n in remaining:
                profile_n = configs[n]
                if profile_n.paper.shares_per_trade < book.min_size:
                    events[n] = "below_min_size"
                elif w < first_window or not profile_n.signal.min_seconds_since_open <= now-w <= profile_n.signal.max_seconds_since_open:
                    events[n] = "outside_entry_window"
                elif not history.warmed(now):
                    events[n] = "warming_or_stale"
                else:
                    eligible.append(n)
            if eligible:
                tape = history.arrays()
                technical = (lab.live_inputs(tape, now, ws, ids, book, source, bar_cache)
                             if include_technicals else None)
                proposals = list(decide(tape, w, now, eligible, events, capture, technical, revised))
                for bot, side, p, price, limit in proposals:
                    decision = time.time()
                    if decision - now > .1:
                        result = "decision_too_slow"
                    elif decision > w + configs[bot].signal.max_seconds_since_open:
                        result = "missed_deadline"
                    elif ledger.attempt(bot, w, side, decision, p, price, limit):
                        result = "pending"
                    else:
                        result = "cash_or_duplicate"
                    events[bot].update(result=result, side=side, probability=p, ask=price,
                                       limit=limit, decision=decision)
        finished = time.time()
        # Copy scalar model inputs after the time-critical order submission.
        features = {k: v.item() if np.isfinite(v.item()) else None for k, v in capture.items()}
        await audit.put(w, events, source=source, error=error, evaluated=now,
                        features=features, age=now-w, read_ms=round((now-t0)*1000, 3),
                        processing_ms=round((finished-now)*1000, 3),
                        asks=book.asks if book else None, bids=book.bids if book else None,
                        exchange=book.timestamps if book else None)
        interval = .05 if "retry_missing_book" in events.values() else .25
        await asyncio.sleep(max(.01, t0 + interval - time.time()))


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
            task = asyncio.create_task(monitor(session, history, ledger, args.bot, first_paper_window(), args.revised))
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
    models.add_argument("--bot", nargs="+", choices=tuple(FILES),
                        help="Default runs all primary competition models")
    models.add_argument("--blend-lab", action="store_true",
                        help="Run the experimental paper group in its own ledger")
    parser.add_argument("--db", type=Path, help="Override the local simulation database")
    parser.add_argument("--seconds", type=int, help="Stop after this many seconds")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--probe", action="store_true", help="Short public feed check without orders")
    group.add_argument("--status", action="store_true", help="Show local paper totals and exit")
    group.add_argument("--check-config", action="store_true",
                       help="Validate selected YAML files offline and exit")
    args = parser.parse_args(argv)
    args.bot = tuple(dict.fromkeys(args.bot or FILES))
    filename = "paper.db"
    if args.blend_lab:
        if args.db is not None:
            parser.error("Blend lab uses an isolated paper ledger")
        args.bot, filename = tuple(LAB_FILES), "blend_lab/paper.db"
    args.revised = args.bot
    if args.db is None:
        args.db = ROOT / "reports_adaptive" / filename
    if args.seconds is not None and args.seconds <= 0:
        parser.error("--seconds must be positive")
    try:
        if args.revised:
            phase.manifest(args.revised)
            if args.check_config:
                print(f"{phase.VERSION}  {phase.SETTINGS.name}  {', '.join(args.revised)}")
        for bot in args.bot:
            cfg = profile(bot)
            if args.check_config:
                print(f"{bot} OK  {(FILES | LAB_FILES)[bot]}  {cfg.balance_usdc:g} USDC  "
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
