"""One compact JSON line per evaluation cycle, grouped by market and model."""
import asyncio
import json
import time

from .archive import ROOT


class Decisions:
    def __init__(self, group=""):
        self.group = group
        self.queue = asyncio.Queue(512)

    async def put(self, window, events, **context):
        if events:
            await self.queue.put(dict(ts=time.time(), window=window, models=events, **context))

    def write(self, batch):
        for row in batch:
            margins(row)
        folder = ROOT / "reports_adaptive" / self.group / "decisions"
        folder.mkdir(exist_ok=True, parents=True)
        day = time.strftime("%Y%m%d", time.gmtime(batch[0]["ts"]))
        with (folder / (day + ".jsonl")).open("a") as out:
            out.write("".join(json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n" for r in batch))

    async def run(self):
        while True:
            first = await self.queue.get()
            if first is None:
                return
            batch = [first]
            while len(batch) < 64 and not self.queue.empty():
                row = self.queue.get_nowait()
                if row is None:
                    await asyncio.to_thread(self.write, batch)
                    return
                batch.append(row)
            await asyncio.to_thread(self.write, batch)


def margins(row):
    """Describe every configured route after submission, outside the decision loop."""
    from . import phase
    from .config import profile
    f = row.get("features")
    if not f:
        return
    for bot, event in row["models"].items():
        if not isinstance(event, dict) or event.get("p_up") is None:
            continue
        cfg = profile(bot)
        p = event["p_up"]
        ask = f["ua" if p >= .5 else "da"]
        if ask is None:
            continue
        ask = round(ask, 6)
        prob = max(p, 1-p)
        edge = prob - ask - cfg.execution.taker_fee_rate * ask * (1-ask)
        event.update(edge=round(edge, 7), forecast="UP" if p >= .5 else "DOWN")
        floor = 0.
        if event.get("version") == phase.VERSION and cfg.lab:
            floor = phase.rule_for(bot).min_confidence
        event["headroom"] = {
            label: [round(prob-max(floor, rule.min_confidence), 7), round(edge-rule.min_edge, 7),
                    round(rule.max_ask-ask, 6), round(ask-cfg.signal.min_ask, 6)]
            for label, rule in (("base", cfg.entry), ("high", cfg.high_confidence_entry),
                                ("fast", cfg.fast_entry)) if rule}
