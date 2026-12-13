# Live trading runbook (owner)

Everything runs from `/root/aries/queen-of-heaven` on the server. The paper bots keep running alongside
and are unaffected. Nothing trades real money until you arm it yourself.

## Go live (nothing to configure)

1. Fund your Polymarket account. **The exchange minimum is 5 shares, so each order costs $3.00-$4.95.**
   $20 is a short live **smoke test**: a run may draw down to a **$5 floor** (at most about $15 lost).
   Fund **about $200** if you want to evaluate the edge rather than just the plumbing. See "Size and
   expectations".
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
and it stops at the $5 floor. Claim at least daily, or add the key.

## Other commands

- `./run_live.sh preflight`: the read-only check that `arm` runs.
  - Without keys it checks the clock, the SDK and the live config, including the strategy's paper twin and
    a sample entry through the live sizing and both gate layers. It also checks the server region (Finland:
    allowed) and the current market's minimum size (5) and tick (0.01).
  - With keys it also authenticates and reads the wallet type, cash (at least $5, or arming is refused),
    allowances, open orders and unredeemed winnings.
  - It places no orders. A WARN on the Relayer key is fine if you claim manually.
- `./run_live.sh monitor`: the authenticated account panel in tmux `live`, with no orders.
- Log files: `logs/err_live.log`, `logs/live_launch.log`, and `aries_live.db` (table `live_order_audit`, one
  row per attempt, with the reason).

## What the live bot does

- **Strategy: V4 Queen of Heaven**, the same rule as the paper bot `v4` (`config_5m_v4.yaml`).
  - It takes one BUY per 5-minute window, at 230-290 s, when the model is at least 90%, the ask is
    0.60-0.90 and the edge is at least 2c after fees.
  - It skips setups that already stood before 230 s, holds to resolution and never sells.
  - A unit test and the preflight check that live trades exactly that paper bot's rule, so `v4` and the
    daily report show what live does.
- **Why V4:** V4 is the most robust config in the 14-week multi-week test. It was the best under slower
  fills (L4 `+74.04` per $1), the best worst-case stress total (`+30.75` across L3/L4/+1c/+2c), and the
  best mean/std and mean/maxDD. V5 had a higher base total (`+179.11` vs `+160.79`) but was less resilient
  to fill delays, and V4 was the strongest config in the most recent live week. It is not a free lunch:
  Oct 19-Nov 3 was only +$1.7/day at L3 and negative at L4, so keep the stake at 5 shares and expect
  flat-to-negative stretches. To switch models, set `queen_of_heaven.twap_vol_multiplier` in
  `config_live.yaml` to 1.075 for V5 (drop `twap_vol_horizon_seconds`), or 1.25 for V1. Preflight shows
  which paper bot it then matches.
- **Order:** a marketable limit for **5 shares** (the CLOB minimum), with the limit at the seen ask + 3c
  or the model limit. It fills at the book price, at most the limit, so the worst case is 5 x 0.99 = $4.95.
  An order that does not match at once is canceled; a partial fill is kept and recorded.
- **Hard limits:**
  - $5 per window, 1 order per window, 3 s between orders, and a 30 s back-off after a rejection.
  - A run may draw down to **25% of its starting equity**: new orders halt after a 75% session drawdown,
    and every order is also checked so its own worst case cannot take equity below 25% of the session
    start. On $20 that is a **$5 floor** (at most about $15 lost); on $200 it is $50.
  - They also halt below $5 of equity (the absolute floor), or after any balance/allowance error (restart
    to clear).
- **Not used live:** sells, merges, and Kelly sizing. Kelly adds no edge on these trades; see
  `research/sizing_study.py` in `queen_of_heaven_v2.md`.

## Size and expectations

### A $20 first live test (smoke test, not a bankroll)

The bot cannot trade below **5 shares** (the exchange minimum), so one order costs $3.00-$4.95. On a $20
account that is **15-25% per trade**, which makes $20 a *plumbing test*, not a strategy evaluation:

- A run may lose up to **75%**: on $20 the floor is **$5**, so the most it can lose is about **$15**. Every
  order is also checked so its own worst case cannot breach that floor, so the bot skips the last order
  once another 5-share loss would take it below $5 (usually leaving about $6-9, depending on the ask).
- Expect **3-4 losing orders** before the floor stops new orders. That is enough to confirm keys,
  approvals, a real fill, settlement, redemption and `status`. It is not enough to judge the edge.
- If a winner is unredeemed, **cash** (not equity) limits the next order. Without the Relayer key, Claim on
  polymarket.com to let the bot reuse the money.
- With **$200**, 5 shares is 2.5% per order and the 25% floor is $50, which spans several losses. That is the
  smallest sensible bankroll for judging the strategy; the table below is at that stake.

### Backtest at 5 shares

The table is a backtest of V4 at 5 shares per trade (`research/live_table.py`). Fills are capped at the
seen ask. Prints are shifted 3 s (L3, about the bot's measured speed) or 4 s (L4, one second slower).

| Period | L3 per day | L3 worst drawdown | L4 per day | L4 worst drawdown |
|---|---|---|---|---|
| Aug 14 - Sep 20 (holdout) | +$8.7 | -$27 | +$5.8 | -$63 |
| Sep 21 - Oct 18 (tuning) | +$9.2 | -$18 | +$5.5 | -$24 |
| Oct 19 - Nov 3 (forward) | +$1.7 | -$41 | -$3.3 | -$103 |

**The edge has mostly gone on the forward days.** Expect roughly break-even to a slow loss until that
changes. The 25% floor therefore matters: on $200 new orders stop at a $50 drawdown, which is above V4's
L3 forward drawdown ($41) but below the L4 one ($103), so slow fills can still trigger it; on $20 the floor
is only $5, so treat the deposit as spent test money. Losses come in $3-4.65 steps, and wins in $0.50-2. The
daily report (`logs/daily/DATE.txt`) scores V4N every day; the stop rule is in there too.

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
  - Historical: on V5 (Nov 2 19:40 - Nov 3 15:23) it placed 24 orders, all 5 shares, all matched, and
    refused a second order in a window (`aries_rehearsal_run2_v5.db`); it also ran on V1 from Nov 3.
  - On V4 (Dec 9), it placed one matched 5-share BUY at limit 0.90 ($4.00), model 0.921, 235 s into the
    window, and refused a second order in the same window.
