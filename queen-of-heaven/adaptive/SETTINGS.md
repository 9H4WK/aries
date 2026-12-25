# Adaptive and experimental BTC bots

On the configured server, run commands from `/root/aries/queen-of-heaven`. Each start command creates a background tmux session. Allow at least 15 minutes of fresh Binance and Coinbase history before the first eligible decision.

| Model | Name in commands | Editable file |
| --- | --- | --- |
| BlendV2 | `blend_v2` | `config_5m_blend_v2.yaml` |
| BlendV3 | `blend_v3` | `config_5m_blend_v3.yaml` |
| Relay | `relay` | `config_5m_relay.yaml` |
| BlendTrend | `blend_lab` (paper only) | `config_5m_blend_trend.yaml` |
| BlendPullback | `blend_lab` (paper only) | `config_5m_blend_pullback.yaml` |

## Paper

Run `./run_bots.sh` to start the [nine-bot competition](../competition.json). The watchdog starts missing sessions. All five profiles above use [paper signal settings](../config_5m_paper_signals.yaml). The [revised rules](PAPER_SIGNALS.md) apply to paper trading only.

Use `./run_bots.sh adaptive status` for the primary group or `./run_bots.sh blend_lab status` for the two experimental profiles. Replace `status` with `stop`, `check` or `start` to manage a group. A scheduled watchdog can restart stopped sessions. Run `./run_bots.sh standings` for the full competition.

Each primary account starts with 20 USDC in `reports_adaptive/paper.db`. The lab uses `reports_adaptive/blend_lab/paper.db`. Start an individual primary model with `./run_bots.sh blend_v3` only when its group is stopped. Stop the individual session before starting the group.

## Live

**Real money** is involved when you arm a model. Run only one live model at a time. Review its stake and your shared risk controls before confirming.

| Action | Command |
| --- | --- |
| Check settings locally without keys | `./run_live.sh check blend_v3` |
| Optional account and market checks | `./run_live.sh preflight blend_v3` |
| Watch with account access and no orders | `./run_live.sh monitor blend_v3` |
| Start real trading after confirmation | `./run_live.sh arm blend_v3` |
| View the shared live session and account audit | `./run_live.sh status` |
| Stop the monitor or live worker | `./run_live.sh stop` |

Use the model name every time you arm. In the full workspace, omitting it selects the existing legacy strategy. Stop an existing live or monitor session before switching. The arm command includes preflight, so running it separately is optional. It prompts for missing credentials in the terminal and asks for the existing real-order confirmation. The launcher can set exchange approvals after confirmation. The SDK may set up a deposit wallet on first connection. Keep credentials in the private `.env` file and out of YAML and chat.

The live launcher uses the model's signal and a capped BUY limit through the shared Aries executor. It checks market rules, quote age, depth, account state, exposure and balance. It records the attempt before submission, allows one attempt per five-minute market, and requests cancellation of any unfilled remainder. A partial fill can still occur. Stop waits for an in-progress request to finish. Check open orders and fills on the exchange after an interruption or uncertain cancellation. An exited adaptive live worker requires a fresh arm command.

The shared `config_live.yaml` controls account limits, credentials by environment variable name and optional redemption. The current workspace has a 5 USDC window cap, a 5 USDC minimum equity check and a 75% session drawdown halt. Review these settings carefully. Automatic redemption can act on other resolved wallet positions if enabled and a relayer key is configured. The live audit is in `aries_live.db`. Settled trades appear in `reports_live/live_window_pnl.csv` after the outcome and official open and close prices agree. The report uses matched orders and may differ from actual wallet movements. Launch errors go to `logs/err_live.log`.

## Editing a model

Edit only its YAML, then stop and restart that worker. The program validates each selected profile before connecting. Leave `mode` set to `paper`. The separate launcher applies live settings to a single-use copy.

- `account.balance_usdc` seeds a new paper account. A restart preserves the account and any existing order terms. A separate experiment can use `python -m adaptive.paper --bot BlendV3 --db reports_adaptive/experiment.db`.
- `paper.shares_per_trade`, `execution_delay_ms` and `fill_timeout_ms` control simulation. Replay uses paper size and delay. Historical quotes do not reconstruct account balances, available depth or network timeouts.
- `live.shares_per_trade` sets the real stake independently. `live.max_window_notional_usdc` can tighten shared limits. The defaults are five shares and a 0.95 price ceiling, or 4.75 USDC before fees.
- `execution` contains the common fee assumption and price limits. The paper delay is never applied to a real order.
- `signal` sets the time window, spread, price floor and forecast mix. A structural weight of 1 uses the structural forecast, 0 uses the fitted score, and 0.5 averages them.
- `entry` and `high_confidence_entry` set raw probability, edge, maximum ask and momentum. BlendV3 adds `marginal_veto` and `fast_entry`. V2 and V3 are self-contained. Their calibration switch affects reported probabilities only.
- Trained weights remain in `adaptive/weights.json`, `adaptive/blend_v2_weights.json` and `adaptive/phase_weights.json`. Changes to these shared model files can affect multiple bots.

## Offline verification and new installations

The configured project already has its dependencies. For a fresh copy, extract into a separate directory, install tmux and use Python 3.11 or later. Run the following in the extracted folder if an environment is needed.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r adaptive/requirements.txt
chmod +x run_bots.sh run_live.sh
```

Check the profiles with `./run_bots.sh adaptive check` and `./run_bots.sh blend_lab check`. Run `python -m pytest -q tests` for offline tests. With the local replay data present, `python -m adaptive.blend_check` verifies the original Blend scorecards with the shipped defaults. The compact inputs only cover the original Blend rules. They cannot establish performance under relaxed filters or a new clock.

For experiments using the full recorder workspace, rebuild grids with `python -m adaptive.prepare` after widening the window or changing the delay. Run `python -m adaptive.blend_replay --out reports_adaptive/experiment` for the trio or `python -m adaptive.replay --out reports_adaptive/experiment` for the original three and legacy comparison. Keep the archived results separate. No historical test guarantees live performance.
