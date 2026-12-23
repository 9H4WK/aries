"""Compact the recorder files into daily, receipt-time-ordered arrays on disk."""
from __future__ import annotations

import gzip
import json
import zlib
from array import array
from itertools import groupby

import numpy as np

from . import ROOT

CACHE = ROOT / "research/data_adaptive"
FIELDS = {"bn": 3, "cb": 3, "pm": 6, "pm15": 6}


def compact(row):
    """Keep local receive time first. Both replay and streaming call this."""
    if row[0] == "bn":
        return row[1], row[2] / 1000, row[3]
    if row[0] == "cb":
        return row[1], row[4], row[5]
    return tuple(np.nan if x is None else x for x in row[1:])


def build(day, paths):
    data = {k: array("d") for k in FIELDS}
    last_cb = None
    for path in paths:
        try:
            with gzip.open(path, "rt", encoding="ascii") as f:
                for line in f:
                    if line.startswith('["cl"'):
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        print("bad row", path.name, flush=True)
                        continue
                    tag = row[0]
                    if tag not in FIELDS:
                        continue
                    values = compact(row)
                    if tag == "cb":
                        # Unchanged BBOs have no new information. Keep heartbeats.
                        if last_cb and values[1:] == last_cb[1:] and values[0] - last_cb[0] < .25:
                            continue
                        last_cb = values
                    data[tag].extend(values)
        except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
            print("truncated", path.name, exc, flush=True)
    daily = {}
    for key, width in FIELDS.items():
        a = np.frombuffer(data[key], dtype="d").reshape(-1, width)
        daily[key] = a[np.argsort(a[:, 0], kind="stable")]
    print(day, {k: len(v) for k, v in daily.items()}, flush=True)
    tmp = CACHE / f"tmp-{day}.npz"
    np.savez(tmp, **daily)
    tmp.replace(CACHE / f"{day}.npz")


def main():
    CACHE.mkdir(exist_ok=True)
    for day, files in groupby(sorted((ROOT / "rec").glob("feeds_*.jsonl.gz")), lambda p: p.name.split("_")[1]):
        paths = list(files)
        dest = CACHE / f"{day}.npz"
        if not dest.exists() or dest.stat().st_mtime < max(f.stat().st_mtime for f in paths):
            build(day, paths)


if __name__ == "__main__":
    main()
