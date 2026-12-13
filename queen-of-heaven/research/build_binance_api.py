"""Binance BTCUSDT 1s klines from the REST API into the same npz as build_binance.py (for days whose daily zip
is not published yet). Gaps (seconds without a kline) are forward-filled with zero volume so the series is contiguous.

usage: python research/build_binance_api.py OUT.npz START_UNIX END_UNIX
"""
import json, sys, time, urllib.request
import numpy as np

out, start, end = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
rows, t = {}, start
while t < end:
    url = f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1s&startTime={t * 1000}&limit=1000"
    for attempt in range(5):
        try:
            data = json.load(urllib.request.urlopen(url, timeout=30)); break
        except Exception:
            time.sleep(2 * (attempt + 1))
    else:
        sys.exit(f"failed at {t}")
    if not data: break
    for k in data:
        rows[int(k[0]) // 1000] = (float(k[4]), float(k[5]), float(k[9]))
    t = int(data[-1][0]) // 1000 + 1
    time.sleep(0.1)
secs = np.arange(min(rows), min(max(rows), end - 1) + 1)
close = np.empty(len(secs)); vol = np.zeros(len(secs)); tbv = np.zeros(len(secs)); last = None
for i, s in enumerate(secs):
    r = rows.get(int(s))
    if r: last = r[0]; vol[i], tbv[i] = r[1], r[2]
    close[i] = last
np.savez_compressed(out, sec=secs, close=close, vol=vol, tbv=tbv)
print("total", len(secs), "filled", len(secs) - sum(1 for s in secs if int(s) in rows))
