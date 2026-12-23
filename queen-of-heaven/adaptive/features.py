"""Common decision inputs for recorder replay and online paper signals.

Rows are indexed by window and decision age. Every lookup is backward on
local receipt time. The settlement file is never an input to this module.
"""
from __future__ import annotations

import numpy as np


def asof(records, times):
    """Last record received by each timestamp. Missing history stays missing."""
    idx = np.searchsorted(records[:, 0], times, side="right") - 1
    if not len(records):
        return np.full(times.shape + (records.shape[1],), np.nan)
    values = records[idx]
    values[idx < 0] = np.nan
    return values


def book(records, windows, times):
    row = asof(records, times)
    # pm rows include heartbeat repeats. Never carry quotes across markets.
    invalid = (row[..., 1] != windows[:, None]) | (times - row[..., 0] > 1.75)
    row[invalid] = np.nan
    return row[..., 2:].transpose(2, 0, 1)


def rolling_sum(values, size):
    cs = np.cumsum(np.pad(values, ((0, 0), (1, 0))), axis=1)
    return cs[:, size:] - cs[:, :-size]


def volatility(prices, index, lookback, horizon):
    changes = prices[:, horizon:] - prices[:, :-horizon]
    count = lookback - horizon + 1
    mean = rolling_sum(changes, count) / count
    var = rolling_sum(changes**2, count) / count - mean**2
    return np.sqrt(np.maximum(var[:, index - lookback], 1e-12) / horizon)


def snapshots(tape, windows, ages, interval=300):
    """Arrays of shape (markets, sample times). No future receipt is used.

    The proxies for the two 60-second averages are computed separately in
    BTC-USDT and BTC-USD, so a fixed exchange basis cancels out.
    """
    t = windows[:, None] + ages
    cutoff = interval - 60
    seconds = np.arange(-1800, int(ages.max()) + 1)
    sec_t = windows[:, None] + seconds
    idx = ages.astype(int) + 1800
    f = {}
    for key in ("bn", "cb"):
        feed = tape[key]
        sec = asof(feed, sec_t)
        now = asof(feed, t)

        def px(x):
            if key == "bn":
                return x[..., 2]
            bid, ask = x[..., 1], x[..., 2]
            return np.where((bid > 0) & (ask >= bid) & (ask - bid < 100), (bid + ask) / 2, np.nan)

        price = px(sec)
        spot = px(now)
        bad = (~np.isfinite(price)) | (sec_t - sec[..., 0] > 12)
        # Missing values cannot poison later cumulative sums. Veto any
        # affected TWAP and any volatility lookback with a gap.
        price = np.nan_to_num(price)
        opening = price[:, 1741:1801].mean(axis=1, keepdims=True)
        ready = ~bad[:, 1741:1801].any(axis=1, keepdims=True)
        locked = np.maximum(0, idx - (1800 + cutoff))
        close = price[:, 1801 + cutoff:]
        accum = np.cumsum(np.pad(close, ((0, 0), (1, 0))), axis=1)
        f[key] = (accum[:, locked] + (60 - locked) * spot) / 60 - opening
        f[key + "_age"] = t - now[..., 0]
        f[key + "_ready"] = ready & (rolling_sum(bad.astype(int), 901)[:, idx - 900] == 0)
        if key == "bn":
            f["long_ready"] = rolling_sum(bad.astype(int), 1801)[:, idx - 1800] == 0
            f["price"] = spot
            f["lag"] = now[..., 0] - now[..., 1]
            for name, length, step in (("slow", 1800, 15), ("medium", 900, 30),
                                       ("fast", 90, 5), ("tick", 900, 1)):
                f[name] = volatility(price, idx, length, step)
        for label, lag in (("half", .5), ("two", 2), ("five", 5), ("ten", 10)):
            f[key + "_" + label] = spot - px(asof(feed, t - lag))

    pm = tape["pm" if interval == 300 else "pm15"]
    f["ub"], f["ua"], f["db"], f["da"] = book(pm, windows, t)
    for lag in (1, 4):
        b, a, _, _ = book(pm, windows, t - lag)
        f[f"mid{lag}"] = (a + b) / 2
    return f
