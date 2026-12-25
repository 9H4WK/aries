#!/usr/bin/env bash
# Start any paper bot / recorder tmux session that is not running (idempotent; safe to run from cron every 5 min).
# Paper only. The live standby config (config_live.yaml) is never started here.
cd "$(dirname "$0")"
PY="$(cd .. && pwd)/.venv/bin/python"
[[ -x "$PY" ]] || PY="$PWD/.venv/bin/python"
[[ -x "$PY" ]] || { echo "Install the project Python environment first."; exit 1; }
mkdir -p logs
btc_socket="$PWD/logs/btc-feed.sock"
start_btc_hub() {
    if ! tmux has-session -t =aries_btc_hub 2>/dev/null; then
        printf -v hub_cmd '%q ' "$PY" -u -m aries.binance_hub "$btc_socket"
        tmux new-session -d -s aries_btc_hub "while true; do $hub_cmd 2>>logs/err_btc_hub.log; sleep 3; done" || return 1
        for ((i=0; i<30; i++)); do
            [[ -S "$btc_socket" ]] && break
            sleep .1
        done
    fi
}
# With a model argument, manage just that paper bot. No credentials are loaded.
# The no-argument watchdog below continues to manage the whole paper roster.
if (( $# > 2 )); then echo "Use ./run_bots.sh MODEL [start|check|status|stop]"; exit 1; fi
if (( $# )); then
    if [[ "$1" == standings ]]; then exec "$PY" -m adaptive.standings; fi
    if [[ "$1" == blend_lab ]]; then
        slug=blend_lab
        runner=(-m adaptive.paper --blend-lab)
    elif [[ "$1" == adaptive ]]; then
        slug=adaptive
        runner=(-m adaptive.paper)
    else
        file=$("$PY" -m adaptive.launch "$1") || exit 1
        slug=${file#config_5m_}
        slug=${slug%.yaml}
        runner=(main.py "$file")
    fi
    session="paper_$slug"
    if [[ "$slug" != adaptive && "$slug" != blend_lab ]] && tmux has-session -t =paper_adaptive 2>/dev/null; then
        case "${2:-start}" in
        start) echo "$slug already running in paper_adaptive"; exit 0 ;;
        status) session=paper_adaptive ;;
        stop) echo "This model shares a session. Use ./run_bots.sh adaptive stop to stop the group."; exit 1 ;;
        esac
    fi
    case "${2:-start}" in
    start)
        "$PY" "${runner[@]}" --check-config || exit 1
        if tmux has-session -t "=$session" 2>/dev/null; then
            echo "$session already running"
            exit 0
        fi
        if [[ "$slug" == adaptive ]]; then
            for other in relay blend_v2 blend_v3; do
                if tmux has-session -t "=paper_$other" 2>/dev/null; then
                    echo "Stop paper_$other before launching the group."; exit 1
                fi
            done
        fi
        start_btc_hub || exit 1
        printf -v command '%q ' "$PY" -u "${runner[@]}"
        if [[ "$slug" == blend_lab || "$slug" == adaptive ]]; then
            # Recover a failed paper worker without creating another ledger or session.
            tmux new-session -d -e "ARIES_BTC_SOCKET=$btc_socket" -s "$session" "export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1; while true; do $command 2>>logs/err_$session.log; sleep 10; done" || exit 1
        else
            tmux new-session -d -e "ARIES_BTC_SOCKET=$btc_socket" -s "$session" "export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1; exec $command 2>>logs/err_$session.log" || exit 1
        fi
        sleep 1
        tmux has-session -t "=$session" 2>/dev/null || { echo "Launch failed. See logs/err_$session.log"; exit 1; }
        echo "Paper session $session started. Check with ./run_bots.sh $slug status" ;;
    status)
        tmux has-session -t "=$session" 2>/dev/null && echo "$session running" || echo "$session stopped"
        if [[ "$slug" == blend_lab || -f reports_adaptive/paper.db ]]; then "$PY" "${runner[@]}" --status || exit 1; fi ;;
    stop)
        if tmux has-session -t "=$session" 2>/dev/null; then tmux kill-session -t "=$session" || exit 1; fi
        echo "$session stopped" ;;
    check) exec "$PY" "${runner[@]}" --check-config ;;
    *) echo "Use ./run_bots.sh MODEL [start|check|status|stop]"; exit 1 ;;
    esac
    exit 0
fi
[[ -f config.yaml ]] || { echo "Choose a paper model, e.g. ./run_bots.sh blend_v3"; exit 1; }
start_btc_hub || exit 1
start() {
    tmux has-session -t "=$1" 2>/dev/null && return 0
    tmux new-session -d -e "ARIES_BTC_SOCKET=$btc_socket" -s "$1" "$2" || exit 1
    echo "$(date -u -Is) started $1" >> logs/watchdog.log
}
start v5  "$PY main.py config.yaml 2>>logs/err_v5.log"
start v1  "$PY main.py config_5m_v1.yaml 2>>logs/err_v1.log"
start v4  "$PY main.py config_5m_v4.yaml 2>>logs/err_v4.log"
start m15 "$PY main.py config_15m.yaml 2>>logs/err_15m.log"
start rec "while true; do $PY research/record_feeds.py rec 24 2>>logs/err_rec.log; sleep 5; done"
# Both groups own a shared ledger. Never duplicate a running worker.
for group in adaptive blend_lab; do
    if ! tmux has-session -t "=paper_$group" 2>/dev/null; then
        ./run_bots.sh "$group" start || exit 1
    fi
done
