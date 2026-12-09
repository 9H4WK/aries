# Live trading runbook (owner)

Everything runs from `/root/aries/queen-of-heaven` on the server. The paper bots keep running alongside
and are unaffected. Nothing trades real money until you arm it yourself.

## Go live (nothing to configure)

1. Fund your Polymarket account with **about $200** (see "Size and expectations").
2. Start a shell yourself (`ssh` to the server), then run:

   ```
   cd /root/aries/queen-of-heaven
   ./run_live.sh arm
   ```

   The first time, it asks for your keys and saves them in `.env` (chmod 600, git-ignored). The private
   key is typed hidden. Next it runs the read-only preflight. Then it asks you to type
   `I_UNDERSTAND_REAL_ORDERS`, sets the one-time exchange approvals if your wallet lacks them, and starts
   tmux `live`.

3. Watch: `tmux attach -t live` (detach with Ctrl-b d) or `./run_live.sh status`. Stop: `./run_live.sh stop`.

The strategy, stake and safety limits are already set in `config_live.yaml`; don't edit it to go live.
Arming writes an armed copy, `config_live_armed.yaml`, and the original stays unarmed. A server reboot does
not restart live trading (on purpose); run `./run_live.sh arm` again. The paper bots come back through the
`run_bots.sh` crontab line, if you installed it.

## Keys (`.env`)

Enter or change them any time with `./run_live.sh keys`. Enter keeps a value and `-` clears it. You can
also run `nano .env`; the file explains each line.

| Variable | What |
|---|---|
| `POLYMARKET_PRIVATE_KEY` | **Required.** The key that signs your orders (64 hex, `0x` optional). Email/Google account: polymarket.com -> Settings -> Export Private Key. |
| `POLYMARKET_DEPOSIT_WALLET` | **Recommended.** Your Polymarket wallet address (where your cash is), from your profile / deposit page. If empty, the SDK uses the signer's default deposit wallet. If the preflight shows $0 cash on a funded account, this is missing or wrong. |
| `POLYMARKET_RELAYER_API_KEY` / `_ADDRESS` | Optional but recommended: polymarket.com -> Settings -> API Keys -> Relayer API Keys. It lets the bot redeem resolved winners itself. |
| `POLYMARKET_API_KEY` / `_SECRET` / `_PASSPHRASE` | Leave empty: these are derived from the private key. |

Without the Relayer key, winning shares stay unredeemed until you click Claim on polymarket.com. The bot
counts them in equity, so the drawdown halt is not fooled. It skips any order it cannot pay for in cash,
and it stops at the $10 minimum. Claim at least daily, or add the key.

## Other commands

- `./run_live.sh preflight`: the read-only check that `arm` runs.
  - Without keys it checks the clock, the SDK and the live config, including the strategy's paper twin and
    a sample entry through the live sizing and both gate layers. It also checks the server region (Finland:
    allowed) and the current market's minimum size (5) and tick (0.01).
  - With keys it also authenticates and reads the wallet type, cash (at least $10, or arming is refused),
    allowances, open orders and unredeemed winnings.
  - It places no orders. A WARN on the Relayer key is fine if you claim manually.
- `./run_live.sh monitor`: the authenticated account panel in tmux `live`, with no orders.
- Log files: `logs/err_live.log`, `logs/live_launch.log`, and `aries_live.db` (table `live_order_audit`, one
  row per attempt, with the reason).

## What the live bot does

- **Strategy: V1 Queen of Heaven**, the same rule as the paper bot `v1` (`config_5m_v1.yaml`).
  - It takes one BUY per 5-minute window, at 230-290 s, when the model is at least 90%, the ask is
    0.60-0.90 and the edge is at least 2c after fees.
  - It skips setups that already stood before 230 s, holds to resolution and never sells.
  - A unit test and the preflight check that live trades exactly that paper bot's rule, so `v1` and the
    daily report show what live does.
- **Why V1:** the pre-registered SELECT rule (frozen Oct 24, before the data it uses) picks the model
  with the highest forward total once V1/V4/V5 each have 300 trades. On Oct 24-Nov 2 V1 led every measure
  (capped fills, prints 3 s late = L3, or 4 s = L4):

  | Oct 24 - Nov 2 | per $1, L3 | $ at 5 shares, L3 | $ at 5 shares, L4 | worst drawdown, L3 / L4 |
  |---|---|---|---|---|
  | **V1** (live) | +1.07 (313 trades) | +$5.6 | -$33.4 | $22 / $43 |
  | V5 (paper main) | -4.76 (427) | -$18.9 | -$82.9 | $42 / $99 |
  | V4 | -6.52 (403) | -$25.1 | -$75.6 | $41 / $87 |

  V5 made more on older data (Aug 14-Oct 23), which is why it became the paper main on Oct 24. Since then,
  none of the three is distinguishable from zero. To switch models, set
  `queen_of_heaven.twap_vol_multiplier` in `config_live.yaml` to 1.075 for V5. V4 also needs
  `twap_vol_horizon_seconds: 30` and 0.85. Preflight shows which paper bot it then matches.
- **Order:** a marketable limit for **5 shares** (the CLOB minimum), with the limit at the seen ask + 3c
  or the model limit. It fills at the book price, at most the limit, so the worst case is 5 x 0.99 = $4.95.
  An order that does not match at once is canceled; a partial fill is kept and recorded.
- **Hard limits:**
  - $5 per window, 1 order per window, 3 s between orders, and a 30 s back-off after a rejection.
  - New orders halt after a 50% session drawdown, measured on equity (cash + unredeemed winnings + open
    position).
  - They also halt below $10 of equity, or after any balance/allowance error (restart to clear).
- **Not used live:** sells, merges, and Kelly sizing. Kelly adds no edge on these trades; see
  `research/sizing_study.py` in `queen_of_heaven_v2.md`.

## Size and expectations

The table is a backtest of V1 at 5 shares per trade (`research/live_table.py`). Fills are capped at the
seen ask. Prints are shifted 3 s (L3, about the bot's measured speed) or 4 s (L4, one second slower).

| Period | L3 per day | L3 worst drawdown | L4 per day | L4 worst drawdown |
|---|---|---|---|---|
| Aug 14 - Sep 20 (holdout) | +$7.2 | -$27 | +$4.5 | -$70 |
| Sep 21 - Oct 18 (tuning) | +$7.3 | -$19 | +$4.1 | -$24 |
| Oct 19 - Nov 2 (forward) | +$1.4 | -$22 | -$2.6 | -$59 |
| of which Oct 24 - Nov 2 | +$0.6 | -$22 | -$3.3 | -$43 |

**The edge has mostly gone on the forward days.** Expect roughly break-even to a slow loss until that
changes. A $200 bankroll keeps the 50% halt ($100) beyond every drawdown above; $50 would very likely halt
within days. Losses come in $3-4.65 steps, and wins in $0.50-2. The daily report (`logs/daily/DATE.txt`)
scores V1N every day; the stop rule is in there too.

## Verified (no real orders)

- **Unit tests (180).**
  - Two tests build an entry from `config_live.yaml` in live mode through the real candidate builder and
    both gate layers.
  - One test checks that live trades exactly a paper bot's rule.
  - They also cover a 0.93 limit above the 0.90 ask cap, equity, redemption, the cash-shortfall path, a
    "delayed" order (canceled, then the matched part counted), and a balance rejection returned by the
    exchange (back-off and halt).
- **Preflight (Nov 3).** Without keys: 19 pass, 1 WARN (Relayer), and 1 FAIL (no private key).
  - Against a fake exchange client, a funded wallet passes every check except the Relayer WARN.
  - A wallet with $3.50 is refused, with the hint about the wallet address.
  - The arm-time approval step was exercised against the same fake client. It skips approvals that are
    already set, sets missing ones, and refuses to arm if they stay missing or the call fails.
  - The real credentials have not been tested, because `.env` has no key yet.
- **`./run_live.sh keys`:** tested in a scratch copy with fake values. It rejects malformed input, keeps
  values on Enter, clears with `-`, writes chmod 600, and the result is sourced cleanly.
- **`research/live_rehearsal.py`:** the real bot running armed `mode: live` on real market data, with a
  simulated exchange client in place of Polymarket. It fills when the live ask is at or below the limit,
  and otherwise exercises the cancel path. Report: `python research/live_rehearsal.py --report`.
  - Its first run caught a live-only bug that blocked every entry (fixed).
  - On V5 (Nov 2 19:40 - Nov 3 15:23), it placed 24 orders, all 5 shares, all matched, and refused a second
    order in a window. That run is archived as `aries_rehearsal_run2_v5.db`.
  - It has run on V1 since Nov 3 15:23. First order: 15:34:30 UP, 5 shares, seen ask 0.87, limit 0.90,
    matched, V1 model 0.909. Paper V5 bought the same setup at the same second. Paper V1 sampled that
    one-second BTC spike on its own feed and logged no entry, a feed-timing difference already seen
    between the paper bots.
