#!/usr/bin/env bash
# Daily research job (cron, from queen-of-heaven/): build new forward days, score them, check paper and books.
# Output: logs/daily/YYYY-MM-DD.txt. Monitoring only; nothing here changes a config.
set -uo pipefail
cd "$(dirname "$0")/.."
PY="../.venv/bin/python -W ignore"
mkdir -p logs/daily; out=logs/daily/$(date -u -I).txt
y=$(date -u -d yesterday +%m%d)
{
echo "== build $(date -u)"; bash research/build_forward.sh 2>&1 | grep -E "built|no binance|windows"
F=$(ls -d research/fwd/1* research/fwd/0* 2>/dev/null | sort)
echo "== forward2 (frozen variants, all forward days)"; $PY research/forward2.py $F 2>&1 | grep -v "frozen site"
echo "== stop rule (C1 1c, from Oct 19)"; $PY research/stop_rule.py 2>&1 | grep -v "frozen site" | tail -n 1
echo "== V5H (frozen Nov 2) vs V5N, capped"; $PY research/forward_h.py $F 2>&1 | grep -v "frozen site" | tail -n 12
echo "== weekly deployed rules (capped)"; $PY research/weekly_deployed.py research/data3 research/data2 research/data $F 2>&1 | grep -v "frozen site\|^done"
if [ -s research/fwd/$y/bt2_cache.pkl ]; then
  for x in "aries.db V5" "aries_v1.db V1" "aries_v4.db V4"; do set -- $x
    echo "== paper vs backtest $y $1 ($2)"; $PY research/session_vs_bt.py $1 $2 research/fwd/$y 2>&1 | grep -v "frozen site" | tail -n 40
  done
  RECD=$(ls -d research/fwd/1101 research/fwd/11[0-3][0-9] research/fwd/12* 2>/dev/null | sort | tr '\n' ' ')
  if [ -n "$RECD" ]; then
    echo "== recorded books (server recorder from Nov 1), deployed rules, bot speed"; $PY research/rec_pre.py rec $RECD --speed 1.05 0.15 2>&1 | grep -v "frozen site" | tail -n 25
  fi
fi
} > "$out" 2>&1
