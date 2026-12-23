#!/usr/bin/env bash
# Add surge, relay, blend, blend_v2 or blend_v3 after check, preflight, monitor or arm.
# Example   ./run_live.sh arm blend_v3     Without a model, use the existing live strategy.
#
#   ./run_live.sh arm         GO LIVE. Asks for any missing key (saved in .env), runs the read-only preflight,
#                             asks you to type I_UNDERSTAND_REAL_ORDERS, sets the one-time exchange approvals
#                             if missing, then starts tmux "live" (adaptive runs require rearming after an exit)
#   ./run_live.sh stop        stop the live process and check the exchange for outstanding orders
#   ./run_live.sh status      session state, recent live orders, spend and redeems
#   ./run_live.sh keys        enter or change the keys in .env (input of the private key is hidden)
#   ./run_live.sh preflight   read-only readiness check (no orders)
#   ./run_live.sh monitor     authenticated read-only monitor in tmux "live" (no orders)
#
# Keys live only in ./.env (chmod 600, git-ignored). config_live.yaml stays unarmed.
# Each adaptive worker consumes a single-use snapshot on startup.
set -uo pipefail
cd "$(dirname "$0")"
PY="$(cd .. && pwd)/.venv/bin/python"
[[ -x "$PY" ]] || PY="$PWD/.venv/bin/python"
mkdir -p logs
SESSION=live
CFG=${LIVE_CONFIG:-config_live.yaml}
running() { tmux has-session -t "=$SESSION" 2>/dev/null; }
ADAPTIVE=0
if (( $# > 2 )); then echo "Use ./run_live.sh ACTION [MODEL]"; exit 1; fi
if (( $# == 1 )) && [[ "$1" =~ ^(arm|preflight|monitor)$ && ! -f config.yaml && -z "${LIVE_CONFIG:-}" ]]; then
    echo "Choose a model, e.g. ./run_live.sh $1 blend_v3"
    exit 1
fi
if (( $# == 2 )); then
    case "$1" in
    check) exec "$PY" -m adaptive.launch "$2" --base "$CFG" --check ;;
    preflight|arm|monitor)
        CFG=$("$PY" -m adaptive.launch "$2" --base "$CFG") || exit 1
        [[ "$CFG" =~ ^logs/standby-[a-zA-Z0-9_-]+\.yaml$ ]] || exit 1
        ADAPTIVE=1
        # The worker consumes its private snapshot on launch. Clean up if canceled.
        trap 'if [[ "$ADAPTIVE" == 1 ]]; then unlink "$CFG"; fi' EXIT ;;
    *) echo "Use ./run_live.sh check|preflight|monitor|arm MODEL, or status|stop"; exit 1 ;;
    esac
fi

start_adaptive() {
    # Never restart an interrupted real order without a new account preflight.
    tmux new-session -d -s "$SESSION" "set -a; . ./.env; set +a; exec $PY -u -W ignore -m adaptive.live $CFG 2>>logs/err_live.log" || exit 1
    ADAPTIVE=0
    tmux set-option -t "$SESSION" @adaptive "$1 $2" || exit 1
    echo "$(date -u -Is) $1 $2 started" >> logs/live_launch.log
    sleep 2
    running || { echo "Launch failed. See logs/err_live.log"; exit 1; }
    echo "$1 $2 launched. Check ./run_live.sh status or tmux attach -t live"
}

# Current value of a key in .env (never printed by this script).
env_value() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -n 1 | tr -d '"'"'"' \r'; }
key_ok() { [[ "$(env_value POLYMARKET_PRIVATE_KEY)" =~ ^(0x)?[0-9a-fA-F]{64}$ ]]; }

write_env() {  # write_env PK WALLET RELAYER_KEY RELAYER_ADDRESS API_KEY API_SECRET API_PASSPHRASE
    local tmp; tmp=$(mktemp --suffix=.env .keys.XXXXXX); chmod 600 "$tmp"  # *.env: git-ignored
    cat > "$tmp" <<EOF
# Queen of Heaven live trading keys: the only file to fill in before going live.
#   Fill it:  ./run_live.sh keys   (asks for each value, private key input hidden), or edit: nano .env
#   Go live:  ./run_live.sh arm
# Private: chmod 600 (run_live.sh enforces it), git-ignored. Never commit, paste or share it.

# REQUIRED. Private key that signs your Polymarket orders: 64 hex characters, 0x optional.
#   Email/Google account: polymarket.com -> Settings -> Export Private Key. Browser wallet: export it there.
POLYMARKET_PRIVATE_KEY=$1

# RECOMMENDED. Your Polymarket wallet address, where your cash is (0x + 40 hex), as shown on your
#   polymarket.com profile / deposit page. Empty = the SDK uses the signer's default deposit wallet.
#   The preflight shows the cash it finds: \$0 on a funded account means this address is missing or wrong.
POLYMARKET_DEPOSIT_WALLET=$2

# OPTIONAL, recommended: lets the bot redeem resolved winners to cash itself (otherwise click Claim on
#   polymarket.com daily). polymarket.com -> Settings -> API Keys -> Relayer API Keys; the address is the
#   one shown with that key.
POLYMARKET_RELAYER_API_KEY=$3
POLYMARKET_RELAYER_API_KEY_ADDRESS=$4

# LEAVE EMPTY: CLOB API credentials are derived from the private key. (All three or none.)
POLYMARKET_API_KEY=$5
POLYMARKET_API_SECRET=$6
POLYMARKET_API_PASSPHRASE=$7
EOF
    mv "$tmp" .env
}

ask() {  # ask VAR "prompt" regex [hidden]; Enter keeps the current value, "-" clears it
    local cur new; cur=$(env_value "$1"); [[ "$cur" =~ $3 ]] || cur=""  # placeholders count as empty
    while true; do
        if [ "${4:-}" = hidden ]; then
            read -r -s -p "$2 [$([ -n "$cur" ] && echo 'set, Enter keeps it' || echo 'empty')]: " new; echo
        else
            read -r -p "$2 [$([ -n "$cur" ] && echo "set, Enter keeps it, - clears" || echo 'Enter skips')]: " new
        fi
        new=$(printf %s "$new" | tr -d '"'"'"' \r\t')
        [ -z "$new" ] && { REPLY_VALUE=$cur; return; }
        [ "$new" = "-" ] && { REPLY_VALUE=""; return; }
        [[ "$new" =~ $3 ]] && { REPLY_VALUE=$new; return; }
        echo "  not valid, try again"
    done
}

keys() {
    echo "Keys are saved only in $(pwd)/.env (chmod 600). Values are never printed."
    ask POLYMARKET_PRIVATE_KEY "Polymarket private key (64 hex)" '^(0x)?[0-9a-fA-F]{64}$' hidden; local pk=$REPLY_VALUE
    ask POLYMARKET_DEPOSIT_WALLET "Polymarket wallet address (0x...)" '^0x[0-9a-fA-F]{40}$'; local wallet=$REPLY_VALUE
    ask POLYMARKET_RELAYER_API_KEY "Relayer API key (optional, auto-redeem)" '^[A-Za-z0-9_.:-]{8,200}$' hidden; local rk=$REPLY_VALUE
    local ra=""
    [ -n "$rk" ] && { ask POLYMARKET_RELAYER_API_KEY_ADDRESS "Relayer API key address (0x...)" '^0x[0-9a-fA-F]{40}$'; ra=$REPLY_VALUE; }
    [ -n "$rk" ] && [ -z "$ra" ] && { echo "  a Relayer key needs its address: Relayer key not saved"; rk=""; }
    write_env "$pk" "$wallet" "$rk" "$ra" "$(env_value POLYMARKET_API_KEY)" "$(env_value POLYMARKET_API_SECRET)" \
        "$(env_value POLYMARKET_API_PASSPHRASE)"
    echo "saved .env (private key $(key_ok && echo set || echo 'NOT set'), wallet $([ -n "$wallet" ] && echo set || echo empty), relayer $([ -n "$rk" ] && echo set || echo empty))"
}

load_env() {  # load_env [soft]: soft = no key prompt (preflight reports a missing key itself)
    if [ "${1:-}" != soft ] && ! key_ok; then
        [ -t 0 ] || { echo "no valid POLYMARKET_PRIVATE_KEY in .env: run ./run_live.sh keys"; exit 1; }
        echo "No valid private key in .env yet. Enter your keys (saved in .env for next time):"
        keys
        key_ok || { echo "no private key: stopped"; exit 1; }
    fi
    [ -f .env ] || write_env "" "" "" "" "" "" ""
    chmod 600 .env
    set -a; . ./.env; set +a
}

case "${1:-}" in
keys)
    keys ;;
preflight)
    load_env soft; "$PY" -W ignore live_preflight.py "$CFG"; exit $? ;;
monitor)
    running && { echo "tmux session '$SESSION' already running (./run_live.sh stop first)"; exit 1; }
    load_env
    if (( ADAPTIVE )); then start_adaptive MONITOR "$2"; exit $?; fi
    tmux new-session -d -s "$SESSION" "set -a; . ./.env; set +a; $PY -W ignore main.py $CFG 2>>logs/err_live.log; echo 'monitor exited'; sleep 3600"
    echo "$(date -u -Is) monitor started ($CFG)" >> logs/live_launch.log
    echo "monitor started: tmux attach -t $SESSION   (detach: Ctrl-b d)" ;;
arm)
    running && { echo "tmux session '$SESSION' already running (./run_live.sh stop first)"; exit 1; }
    [ -t 0 ] || { echo "arm needs an interactive terminal (you type the confirmation)"; exit 1; }
    load_env
    $PY -W ignore live_preflight.py "$CFG" || { echo; echo "preflight failed (FAIL lines above): not armed"; exit 1; }
    echo
    "$PY" - "$CFG" <<'EOF' || exit 1
import sys, yaml
c = yaml.safe_load(open(sys.argv[1]))
a, live = c.get("adaptive_profile"), c["live"]
name = a["name"] if a else sys.argv[1]
stake = a["live"]["shares_per_trade"] if a else c["queen_of_heaven"]["fixed_order_shares"]
print(f"REAL MONEY   {name}   {stake} shares   up to {live['max_orders_per_window']} order per window")
if a:
    price = a["execution"]["max_price"]
    print(f"Maximum limit {price:g}, maximum order {price*stake:.2f} USDC before fees")
print(f"Session drawdown halt {live['max_session_drawdown_fraction']:.1%}, minimum equity {live['minimum_collateral_balance_usdc']} USDC")
print("Automatic redemption if configured and a relayer key is present", bool(live.get("auto_redeem_resolved", True)))
EOF
    read -r -p "Type I_UNDERSTAND_REAL_ORDERS to continue: " answer
    [ "$answer" = "I_UNDERSTAND_REAL_ORDERS" ] || { echo "not armed"; exit 1; }
    # One-time exchange approvals (skipped when already set, e.g. after any trade on polymarket.com).
    $PY -W ignore - "$CFG" <<'EOF' || { echo "not armed"; exit 1; }
import asyncio, sys
sys.path.insert(0, ".")
from aries.config import load_config
from aries.database import Database
from aries.live_execution import LiveExecutor


class Quiet:
    def __getattr__(self, name):
        return lambda *a, **k: None


async def main():
    executor = LiveExecutor(load_config(sys.argv[1]), Database(":memory:"), Quiet())
    try:
        client = await executor._create_client()
    except Exception as error:
        print("could not connect to Polymarket:", executor._safe_error(error)); return 1
    try:
        async def missing():
            allowances = dict(getattr(await client.get_balance_allowance(asset_type="COLLATERAL"), "allowances", {}) or {})
            return not allowances or any(int(v) <= 0 for v in allowances.values())
        if not await missing():
            print("exchange approvals: already set"); return 0
        print("exchange approvals: missing, setting them up once (Polymarket wallets: gasless) ...", flush=True)
        await client.setup_trading_approvals()
        if await missing():
            print("exchange approvals still missing: make one small trade on polymarket.com, then arm again"); return 1
        print("exchange approvals: set"); return 0
    except Exception as error:
        print("exchange approvals failed:", executor._safe_error(error),
              "- make one small trade on polymarket.com (or add the Relayer key to .env), then arm again"); return 1
    finally:
        await client.close()

sys.exit(asyncio.run(main()))
EOF
    $PY -W ignore - "$CFG" <<'EOF' || exit 1
import sys, yaml
src = sys.argv[1]
c = yaml.safe_load(open(src))
c["mode"] = "live"
c["live"].update(enabled=True, allow_real_orders=True, confirm_real_orders="I_UNDERSTAND_REAL_ORDERS",
                 allow_sell_orders=False)
c.setdefault("intra_window_sells", {})["enabled"] = False
dest = src if "adaptive_profile" in c else "config_live_armed.yaml"
open(dest, "w").write(f"# GENERATED by run_live.sh arm from {src}; edit {src} instead.\n"
                                          + yaml.safe_dump(c, sort_keys=False))
print("Prepared live settings")
EOF
    if (( ADAPTIVE )); then start_adaptive ARMED "$2"; exit $?; fi
    # restart after a crash (network etc.), 60 s apart; ./run_live.sh stop ends it
    tmux new-session -d -s "$SESSION" "set -a; . ./.env; set +a; while true; do $PY -W ignore main.py config_live_armed.yaml 2>>logs/err_live.log; echo \"\$(date -u -Is) live bot exited, restart in 60s\" | tee -a logs/live_launch.log; sleep 60; done"
    echo "$(date -u -Is) ARMED live started ($CFG)" >> logs/live_launch.log
    echo "LIVE TRADING STARTED: tmux attach -t $SESSION   (detach: Ctrl-b d; stop: ./run_live.sh stop)" ;;
stop)
    if ! running; then echo "no live session"; exit 0; fi
    if [[ -n "$(tmux show-options -qv -t "$SESSION" @adaptive)" ]]; then
        tmux send-keys -t "$SESSION" C-c || exit 1
        for ((i=0; i<60; i++)); do
            running || break
            sleep .25
        done
        if running; then echo "Shutdown pending. Check tmux and outstanding orders."; exit 1; fi
    else
        tmux kill-session -t "=$SESSION" || exit 1
    fi
    echo "$(date -u -Is) live session stopped" >> logs/live_launch.log
    echo "stopped" ;;
status)
    running && echo "tmux '$SESSION': running" || echo "tmux '$SESSION': not running"
    if running; then tmux show-options -qv -t "$SESSION" @adaptive; fi
    tail -n 5 logs/live_launch.log 2>/dev/null
    [ -f aries_live.db ] && $PY -W ignore - <<'EOF' || true
import sqlite3, time
c = sqlite3.connect("aries_live.db"); c.row_factory = sqlite3.Row
rows = c.execute("select * from live_order_audit where status != 'ATTEMPT' order by id desc limit 15").fetchall()
for r in reversed(rows):
    print(time.strftime("%m-%d %H:%M:%S", time.gmtime(r["created_at"])), r["side"], r["status"], r["reason"],
          f"limit {r['price']:.2f} x {r['shares']:.2f} = ${r['notional_usdc']:.2f}")
m = c.execute("select count(*) n, sum(notional_usdc) cost from live_order_audit where status = 'MATCHED'").fetchone()
print(f"matched orders: {m['n']}, spent ${m['cost'] or 0:.2f}")
ev = c.execute("select event_type, count(*) n from live_account_events where event_type like 'redeem%' group by 1").fetchall()
print("redeems:", {r["event_type"]: r["n"] for r in ev} or "none")
EOF
    ;;
*)
    sed -n 2,15p "$0"; exit 1 ;;
esac
