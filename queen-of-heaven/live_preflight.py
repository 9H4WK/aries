"""Read-only live readiness check. Places no orders, cancels nothing, moves no funds.

usage: set -a; . ./.env; set +a; ../.venv/bin/python live_preflight.py [config_live.yaml]
       (./run_live.sh preflight does exactly this)

Checks: clock sync, secrets present and well-formed (never printed), SDK installed, the live config's
switches and stake vs. the market's minimum order size / tick / caps, Polymarket region access, and,
when the credentials look real, an authenticated read of wallet type, collateral, allowances, open
orders and unredeemed winnings. Note: on the first-ever connection of a key, the SDK deploys the
default Polymarket deposit wallet (gasless); an existing Polymarket account already has one.
"""
import asyncio, os, re, subprocess, sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aries.config import load_config  # noqa: E402

CFG = sys.argv[1] if len(sys.argv) > 1 else "config_live.yaml"
results = []


def check(name, ok, detail="", warn=False):
    tag = "PASS" if ok else ("WARN" if warn else "FAIL")
    results.append((tag, name))
    print(f"[{tag}] {name}" + (f": {detail}" if detail else ""), flush=True)
    return ok


def get_json(url):
    """Public GET with aiohttp, the HTTP client the bot itself uses."""
    import aiohttp

    async def fetch():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.json(content_type=None)
    return asyncio.run(fetch())


config = load_config(CFG)
live = config.get("live", {})
q = config.get("queen_of_heaven", {})

# 1. clock
try:
    out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True).stdout.strip()
    check("clock NTP-synchronized", out == "yes", out)
except Exception as error:
    check("clock NTP-synchronized", False, str(error), warn=True)

# 2. secrets (values never printed)
env = {k: os.environ.get(live.get(f"{k}_env", ""), "") for k in
       ("private_key", "wallet", "api_key", "api_secret", "api_passphrase", "relayer_api_key", "relayer_api_key_address")}
pk_ok = bool(re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", env["private_key"]))
check("POLYMARKET_PRIVATE_KEY set and well-formed (64 hex)", pk_ok,
      "missing or placeholder" if not pk_ok else "")
addr = lambda v: bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", v))
if env["wallet"]:
    check("POLYMARKET_DEPOSIT_WALLET is an address", addr(env["wallet"]), "" if addr(env["wallet"]) else "placeholder or malformed")
else:
    check("POLYMARKET_DEPOSIT_WALLET", True, "unset: the SDK uses the signer's default deposit wallet")
trio = [env["api_key"], env["api_secret"], env["api_passphrase"]]
check("CLOB API key/secret/passphrase all set or all empty", all(trio) or not any(trio),
      "all empty: credentials are derived from the private key" if not any(trio) else "")
relay = [env["relayer_api_key"], env["relayer_api_key_address"]]
if all(relay):
    check("Relayer API key (auto-redeem)", addr(env["relayer_api_key_address"]), "set")
else:
    check("Relayer API key (auto-redeem)", False,
          "not set: winnings must be redeemed on polymarket.com (Portfolio -> Claim); the bot skips orders "
          "it cannot pay for and halts at the minimum balance" if not any(relay) else "set both or neither",
          warn=not any(relay))
try:
    st = os.stat(".env")
    check(".env permissions 600", (st.st_mode & 0o077) == 0, oct(st.st_mode & 0o777))
except FileNotFoundError:
    check(".env present", False, "copy .env.example to .env and fill it")

# 3. SDK
try:
    import polymarket  # noqa: F401
    from polymarket import AsyncSecureClient  # noqa: F401
    check("polymarket SDK installed", True, getattr(polymarket, "__version__", "?"))
except Exception as error:
    check("polymarket SDK installed", False, str(error))

# 4. config
adaptive = config.get("adaptive_profile")
if adaptive:
    from adaptive.launch import validate
    from adaptive.live import contract
    try:
        model = validate(config)
        shares = model.live.shares_per_trade
        check("adaptive model and live limits", config["mode"] == "live_monitor",
              f"{model.name}, {shares} shares, max price {model.execution.max_price:g}")
        check("same strategy settings as paper", True, model.name)
    except (ValueError, KeyError, TypeError) as error:
        check("adaptive model and live limits", False, str(error))
        sys.exit(1)
else:
    check("queen profile enabled for live", "live" in q.get("modes", []) and bool(q.get("enabled")), str(q.get("modes")))
    shares = float(q.get("fixed_order_shares") or 0)
    check("fixed stake (shares per entry)", shares >= float(live.get("min_order_shares", 5)), f"{shares:g} shares")
    worst = shares * 0.99
    caps = {"live.max_window_notional_usdc": live.get("max_window_notional_usdc"),
            "queen_of_heaven.max_window_notional_usdc": q.get("max_window_notional_usdc"),
            "queen_of_heaven.max_stake_usdc": q.get("max_stake_usdc")}
    for k, v in caps.items():
        check(f"{k} >= worst-case order ${worst:.2f}", v is not None and float(v) >= worst, str(v))
    check("live.max_orders_per_window == 1", int(live.get("max_orders_per_window", 0)) == 1, str(live.get("max_orders_per_window")))
    check("live.post_only false (marketable orders)", not live.get("post_only", False))
    check("live.cancel_unmatched_orders true", bool(live.get("cancel_unmatched_orders", True)))
    # Which paper bot trades the same rule (the daily report scores it), ignoring the live-only stake keys.
    LIVE_ONLY = ("fixed_order_shares", "kelly_probability_shrink")
    twin = next((f"{name} (paper twin {path}, tmux {name.lower()})" for path, name in
                 (("config_5m_v1.yaml", "V1"), ("config_5m_v4.yaml", "V4"),
                  ("config_5m_s4x.yaml", "S4X"), ("config.yaml", "V5"))
                 if os.path.exists(path) and yaml.safe_load(open(path)).get("queen_of_heaven")
                 == {k: v for k, v in q.items() if k not in LIVE_ONLY}), None)
    check("live strategy matches a paper bot", twin is not None, twin or "custom rule: no paper bot shows what live does",
          warn=True)
    try:
        # A textbook setup (UP ask 0.85, model 0.94, 250 s in) through the live candidate builder and both gate
        # layers (strategy and executor). On Nov 2 a sizing bug made every live entry fail here, unseen by paper.
        from dataclasses import asdict
        from types import SimpleNamespace
        from aries.models import PositionShape
        from aries.queen_of_heaven import ENTRY_REASON, order_reject_reason, strategy_reject_reason
        from aries.strategy import AriesBot
        bot = SimpleNamespace(config=config, mode="live", live_executor=SimpleNamespace(
            snapshot=SimpleNamespace(collateral_balance_usdc=20.0, session_start_balance_usdc=20.0)))
        bot._sizing_bankroll = lambda: AriesBot._sizing_bankroll(bot)
        cand = AriesBot._build_candidate(bot, "UP", None, 0.85, 0.94, PositionShape(), [], seconds_since_open=250, seconds_remaining=50)
        why = (cand.reason if not cand.valid else
               strategy_reject_reason(config, mode="live", candidate=cand, prob=SimpleNamespace(p_up=0.94, p_down=0.06, confidence=0.88),
                                      indicators=object(), binance_state=object(), market=object(), seconds_since_open=250, seconds_remaining=50)
               or order_reject_reason(config, mode="live", action="BUY", price=0.85, notional_usdc=cand.notional_usdc, reason=ENTRY_REASON,
                                      metadata={"candidate": asdict(cand), "seconds_since_open": 250, "seconds_remaining": 50}))
        check("sample entry (UP ask 0.85, model 0.94) passes the live sizing and gates", why is None,
              f"{cand.shares:g} shares, ${cand.notional_usdc:.2f}" if why is None else str(why))
    except Exception as error:
        check("sample entry (UP ask 0.85, model 0.94) passes the live sizing and gates", False, f"{type(error).__name__}: {error}")
armed = (config.get("mode") == "live" and live.get("enabled") and live.get("allow_real_orders")
         and live.get("confirm_real_orders") == "I_UNDERSTAND_REAL_ORDERS")
print(f"[INFO] {CFG}: mode={config.get('mode')} armed={bool(armed)}; drawdown halt "
      f"{float(live.get('max_session_drawdown_fraction', 0)) * 100:.0f}%, minimum balance ${live.get('minimum_collateral_balance_usdc')}")

# 5. Polymarket public data: region and current market rules
try:
    g = get_json("https://polymarket.com/api/geoblock")
    check("Polymarket allows trading from this server", g.get("blocked") is False, f"country {g.get('country')}")
except Exception as error:
    check("Polymarket geoblock check", False, str(error), warn=not adaptive)
try:
    import time
    w = int(time.time()) // 300 * 300
    m = get_json(f"https://gamma-api.polymarket.com/markets?slug=btc-updown-5m-{w}")[0]
    if adaptive:
        contract(m, w, model)
    min_size, tick = float(m.get("orderMinSize", 0)), float(m.get("orderPriceMinTickSize", 0))
    check("current BTC 5m market accepting orders", bool(m.get("acceptingOrders")), m.get("slug", ""))
    check(f"stake >= market minimum order size", shares >= min_size, f"min {min_size:g} shares")
    check("tick size allows 2-decimal limits", tick in (0.01, 0.001), f"tick {tick}")
except Exception as error:
    check("current BTC 5m market rules", False, str(error), warn=not adaptive)


# 6. authenticated, read-only
async def account():
    from aries.database import Database
    from aries.live_execution import LiveExecutor

    class Quiet:
        def __getattr__(self, name):
            return lambda *a, **k: None

    executor = EXECUTOR[0] = LiveExecutor(config, Database(":memory:"), Quiet())
    client = await executor._create_client()
    try:
        check("authenticated with Polymarket CLOB", True,
              f"wallet type {getattr(client, 'wallet_type', '?')}, wallet {str(getattr(client, 'wallet', '?'))[:10]}...")
        bal = await client.get_balance_allowance(asset_type="COLLATERAL")
        cash = float(bal.balance) / 10 ** int(live.get("collateral_decimals", 6))
        floor = float(live.get("minimum_collateral_balance_usdc", 10))
        check(f"collateral (pUSD/USDC) cash >= ${floor:g}", cash >= floor, f"${cash:.2f}" + (
            "" if cash >= floor else ": fund the wallet or Claim winnings on polymarket.com; if the "
            "account is funded, POLYMARKET_DEPOSIT_WALLET in .env is probably empty or not your Polymarket address"))
        allowances = dict(getattr(bal, "allowances", {}) or {})
        check("exchange allowances present", bool(allowances) and all(int(v) > 0 for v in allowances.values()),
              f"{len(allowances)} spenders" if allowances else "none yet: ./run_live.sh arm sets them up (or trade once on polymarket.com)",
              warn=True)
        orders = (await client.list_open_orders().first_page()).items
        check("no open orders", len(orders) == 0, f"{len(orders)} open")
        red = (await client.list_positions(redeemable=True, size_threshold=0.0, sort_by="CURRENT", sort_direction="DESC", page_size=100).first_page()).items
        value = sum(float(getattr(p, "current_value", 0) or 0) for p in red)
        check("unredeemed winnings", True, f"${value:.2f} in {len(red)} resolved positions")
    finally:
        await client.close()


EXECUTOR = [None]
if adaptive and any(tag == "FAIL" for tag, _ in results):
    print("[SKIP] Account connection skipped because an earlier check failed.")
elif pk_ok:
    try:
        asyncio.run(account())
    except Exception as error:
        safe = EXECUTOR[0]._safe_error(error) if EXECUTOR[0] else type(error).__name__
        check("authenticated with Polymarket CLOB", False, safe)
else:
    print("[SKIP] authenticated checks: no private key yet (./run_live.sh keys)")

fails = [n for t, n in results if t == "FAIL"]
print(f"\n{len(results)} checks: {sum(t == 'PASS' for t, _ in results)} pass, "
      f"{sum(t == 'WARN' for t, _ in results)} warn, {len(fails)} fail")
sys.exit(1 if fails else 0)
