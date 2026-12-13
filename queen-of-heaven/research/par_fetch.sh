#!/usr/bin/env bash
# Parallel fetch_trades for one data dir: N workers on interleaved event chunks, merged into DIR/trades.jsonl.
# Old windows are latency-bound (~0.5-0.8s per data-api page), so workers help. Resumable.
#   bash research/par_fetch.sh DIR N        (run from queen-of-heaven/)
set -uo pipefail
DIR=$1; N=$2; PY=${PY:-../.venv/bin/python}
merge() {
python3 - "$DIR" <<'PY'
import json, sys, os
d = sys.argv[1]; rows = {}
for name in sorted(os.listdir(d)):
    if name.startswith("trades") and name.endswith(".jsonl"):
        for l in open(os.path.join(d, name)):
            try: r = json.loads(l)
            except Exception: continue  # a partial last line from a killed worker
            rows[r["window_start"]] = l if l.endswith("\n") else l + "\n"
tmp = os.path.join(d, "trades.jsonl.tmp")
open(tmp, "w").writelines(rows[w] for w in sorted(rows))
for name in os.listdir(d):
    if name.startswith("trades_part"): os.remove(os.path.join(d, name))
os.replace(tmp, os.path.join(d, "trades.jsonl"))
print(d, "merged", len(rows), flush=True)
PY
}
merge
python3 - "$DIR" "$N" <<'PY'
import json, sys, os
d, n = sys.argv[1], int(sys.argv[2])
done = {json.loads(l)["window_start"] for l in open(os.path.join(d, "trades.jsonl"))}
ev = [l for l in open(os.path.join(d, "events.jsonl")) if json.loads(l)["window_start"] not in done]
for k in range(n):
    open(os.path.join(d, f"ev_part{k}.jsonl"), "w").writelines(ev[k::n])
print(d, "todo", len(ev), flush=True)
PY
for k in $(seq 0 $((N-1))); do
    $PY research/fetch_trades.py "$DIR/ev_part$k.jsonl" "$DIR/trades_part$k.jsonl" > "$DIR/fetch_part$k.log" 2>&1 &
done
wait
merge
rm -f "$DIR"/ev_part*.jsonl "$DIR"/fetch_part*.log
