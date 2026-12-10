#!/usr/bin/env bash
# Start any paper bot / recorder tmux session that is not running (idempotent; safe to run from cron every 5 min).
# Paper only. The live standby config (config_live.yaml) is never started here.
cd "$(dirname "$0")"
PY=/root/aries/.venv/bin/python
start() { tmux has-session -t "$1" 2>/dev/null || { tmux new-session -d -s "$1" "$2"; echo "$(date -u -Is) started $1" >> logs/watchdog.log; }; }
start v5  "$PY main.py config.yaml 2>>logs/err_v5.log"
start v1  "$PY main.py config_5m_v1.yaml 2>>logs/err_v1.log"
start v4  "$PY main.py config_5m_v4.yaml 2>>logs/err_v4.log"
start v4q "$PY main.py config_5m_v4q.yaml 2>>logs/err_v4q.log"
start v5h "$PY main.py config_5m_v5h.yaml 2>>logs/err_v5h.log"
start m15 "$PY main.py config_15m.yaml 2>>logs/err_15m.log"
start rec "while true; do $PY research/record_feeds.py rec 24 2>>logs/err_rec.log; sleep 5; done"
