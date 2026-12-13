#!/usr/bin/env bash
# Build research/fwd/MMDD for each forward day from FIRST (default 2026-10-19) to yesterday UTC (skips built days).
# Needs that day's Binance zip; the next day's zip completes the last window (else it is dropped).
set -uo pipefail
d=${1:-2026-10-19}; today=$(date -u -I)
get() { local z=research/binance_zips/BTCUSDT-1s-$1.zip; [ -s "$z" ] || curl -sf -o "$z" https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1s/BTCUSDT-1s-$1.zip || rm -f "$z"; [ -s "$z" ]; }
while [ "$d" != "$today" ]; do
    n=$(date -I -d "$d + 1 day"); out=research/fwd/$(date -d "$d" +%m%d)
    if [ ! -s "$out/bt2_cache.pkl" ]; then
        get "$n"
        if get "$d"; then bash research/build_dir.sh "$out" "$d" "$d"; else echo "no binance zip for $d yet"; fi
    fi
    d=$n
done
