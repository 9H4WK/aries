"""Generate decision matrices. Keep execution and outcome arrays separate."""
from __future__ import annotations

import csv
from datetime import datetime, timezone

import numpy as np

from .archive import CACHE, ROOT
from .config import FILES, profile
from .features import snapshots, book

LATENCIES = (.5, 1., 1.5)


def labels(interval):
    directory = "reports" if interval == 300 else "reports_15m"
    with (ROOT / directory / "window_pnl.csv").open() as fh:
        return {int(r["window_start"]): r["winning_side"] == "UP"
                for r in csv.DictReader(fh)
                if r["notes"] == "settled_from_polymarket_chainlink_twap"
                and r["winning_side"] in ("UP", "DOWN")}


def grid(iv, profiles=()):
    if iv != 300:
        return np.arange(810, iv - 4, .25)
    first = min([150] + [int(c.signal.min_seconds_since_open) for c in profiles])
    last = max([295] + [int(c.signal.max_seconds_since_open) for c in profiles])
    return np.arange(first, last + 1, .25)


def fill_key(delay):
    if delay in LATENCIES:
        return f"fill{LATENCIES.index(delay)}"
    return f"fill_ms_{round(delay * 1000)}"


def covers(path, ages, delays):
    with np.load(path) as data:
        stored = data["ages"]
        return (stored[0] <= ages[0] and stored[-1] >= ages[-1]
                and all(fill_key(d) in data.files for d in delays))


def prepare():
    configs = [profile(n) for n in FILES]
    outcomes = {iv: labels(iv) for iv in (300, 900)}
    tail = {}
    for path in sorted(CACHE.glob("20??????.npz")):
        day = path.stem
        start = int(datetime.strptime(day, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
        with np.load(path) as arrays:
            tape = {k: np.concatenate([tail[k], v]) if k in tail else v for k, v in arrays.items()}
        tail = {k: v[v[:, 0] >= start + 86400 - 1815].copy() for k, v in tape.items()}
        for iv, y in outcomes.items():
            dest = CACHE / f"grid-{iv}-{day}.npz"
            ages = grid(iv, configs)
            delays = set(LATENCIES)
            if iv == 300:
                delays.update(c.paper.delay for c in configs)
            if (dest.exists() and dest.stat().st_mtime > path.stat().st_mtime
                    and covers(dest, ages, delays)):
                continue
            windows = np.array(sorted(w for w in y if start <= w < start + 86400))
            if not len(windows):
                continue
            quotes = tape["pm" if iv == 300 else "pm15"]
            features = snapshots(tape, windows, ages, iv)
            payload = {k: v.astype('f4') if v.dtype.kind=='f' else v for k,v in features.items()}
            for lag in sorted(delays):
                bid, ask, dbid, dask = book(quotes, windows, windows[:, None] + ages + lag)
                payload[fill_key(lag)] = np.stack((ask, dask)).astype("f4")
            payload.update(windows=windows, ages=ages, outcome=np.array([y[w] for w in windows]))
            tmp = dest.with_suffix(".tmp.npz")
            np.savez(tmp, **payload)
            tmp.replace(dest)
            print(day, iv, len(windows), round(features["bn_ready"].mean(), 3),
                  round(features["cb_ready"].mean(), 3), flush=True)


if __name__ == "__main__":
    prepare()
