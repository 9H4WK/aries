#!/usr/bin/env bash
# Build one 5m research data directory end to end (resumable).
#   bash research/build_dir.sh DIR START_DAY END_DAY
# Run from queen-of-heaven/. Needs research/binance_zips/BTCUSDT-1s-YYYY-MM-DD.zip for START-2 .. END+1
# (the day after END supplies the last window's close; if missing, that window is dropped).
# DIR ends up with events.jsonl, trades.jsonl, binance_1s.npz and bt2_cache.pkl, the layout the
# research scripts read (tolerance.arrays, momentum, volfit_lib, rec_*).
set -euo pipefail
DIR=$1; START=$2; END=$3
PY=${PY:-../.venv/bin/python}
mkdir -p "$DIR/binance"
[ -s "$DIR/events.jsonl" ] || $PY research/fetch_events.py "$DIR/events.jsonl" "$START" "$END" | tail -1
$PY research/fetch_trades.py "$DIR/events.jsonl" "$DIR/trades.jsonl" | tail -2
# Never write a cache from missing trades: build_forward.sh treats an existing cache as "day done".
ne=$(wc -l < "$DIR/events.jsonl"); nt=$(wc -l < "$DIR/trades.jsonl")
if [ "$nt" -lt "$ne" ]; then
    $PY research/fetch_trades.py "$DIR/events.jsonl" "$DIR/trades.jsonl" | tail -1   # resumable retry
    nt=$(wc -l < "$DIR/trades.jsonl")
fi
if [ "$nt" -lt "$ne" ]; then
    rm -f "$DIR/bt2_cache.pkl"; echo "windows 0: trades for $nt of $ne windows, not building $DIR (rerun later)"; exit 1
fi
rm -f "$DIR"/binance/*.zip
d=$(date -I -d "$START - 2 day"); stop=$(date -I -d "$END + 2 day")
while [ "$d" != "$stop" ]; do
    z=research/binance_zips/BTCUSDT-1s-$d.zip
    [ -s "$z" ] && ln -s "$(realpath "$z")" "$DIR/binance/"
    d=$(date -I -d "$d + 1 day")
done
$PY research/build_binance.py "$DIR/binance" "$DIR/binance_1s.npz" | tail -1
$PY research/build_cache.py "$DIR/binance_1s.npz" "$DIR/events.jsonl" "$DIR/trades.jsonl" research \
    research/calibration.json "$DIR/bt2_cache.pkl" | grep -E "windows|saved"
echo "built $DIR $START..$END"
