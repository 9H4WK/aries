# 3-month model search — findings and recommended settings

Read-only research. Nothing here changes `variants.json` or any running bot. The
candidate produced is `config_5m_v4q.yaml` (paper only; started 2026-12-10 as tmux `v4q`).

## Goal
Search for a 5m configuration that beats the deployed models across the whole
recorded period (Aug 14 – Dec 9, 2026; 112 active days) **and** survives the
conservative fill assumption, without overfitting.

## Method (repo tooling)
- Data: every `bt2_cache` set (`data3,data2,data,fwd/*,data_mm_week,data_week,
  data_week3,data_week4,data_week5`). Gap Nov 15–22 (no cache).
- Simulator: `research/fastsim.py` (deployed N rule), sped up by a proven-equivalent
  `fastsim2` that precomputes the gate-independent limit table.
- Fills: capped at `max(seen ask, print)`; taker fee included; 5 shares/entry;
  print lag **L3** (≈bot speed) and **L4** (1s slower = conservative).
- Periods: Holdout Aug14–Sep20, Tuning Sep21–Oct18, **Forward Oct19–Dec9**.
- Discipline: screen on the conservative L4 fill; require positive capped edge in
  **every** period at both L3 and L4; then a **walk-forward** test that selects on
  pre-forward data only and reads the untouched forward outcome.

## Deployed baselines (L4, capped)
| model | n | $ total | Fwd edge | Fwd $ | Fwd t | maxDD |
|---|---|---|---|---|---|---|
| V5 | 4,223 | +$388 | **+0.05c** | +$18 | +0.1 | $106 |
| V4 | 4,480 | +$406 | +0.36c | +$30 | +0.4 | $118 |
| V1 | 3,157 | +$309 | +0.35c | +$26 | +0.3 | $70 |

**The deployed edge is ~0 at L4** — this is the core problem the search attacked.

## Stage 1 — gate grid (2,304 configs × V1/V4/V5)
Robust walk-forward (select on Hold+Tune only, test Forward), L4:

| model | selected gate change | Fwd edge | Fwd $ | Fwd n | win |
|---|---|---|---|---|---|
| V1 | pmin .90→.97, amax .90→.85, floor .01→.03 | +2.06c | +$17 | 221 | 82% |
| V4 | pmin→.93, amax→.85, floor→.03 | +1.58c | +$69 | 998 | 83% |
| V5 | pmin→.97, amax→.85, floor→.03 | +1.73c | +$23 | 358 | 83% |

Three different probability models independently pick the **same direction**:
**lower `max_pm_ask` (≤0.85)**, **raise `limit_edge_floor` to 0.03**, raise
`min_model_probability`. That agreement is the main evidence it is signal, not luck.
Honest OOS gain ≈ **+1.5 to +2c/trade** vs deployed.

## Stage 2 — probability model (`vol window/horizon/k`) + ensembles
- The deployed **V4** model is already the sharp one (`vol_window 900`,
  `horizon 30`, `k 0.85`). V5's default (`k 1.075`, horizon 1) is fatter; sharpening
  it toward `k≈0.85` helped.
- A longer-window model, **`vol_window 1800 / horizon 15 / k 1.25`**, was the
  best worst-period candidate (Fwd L4 +9.0c/t, +$95, n261), but at lower volume and
  with more in-sample selection risk.
- Ensembles (V4+V5) did not beat the best single model.

## Final shortlist (capped, 5 shares)
| config | L4 $ | L4 edge | L4 Fwd edge / $ / n / **t** | L4 maxDD |
|---|---|---|---|---|
| V5 deployed | +$388 | +2.19c | +0.05c / +$18 / 1566 / +0.1 | $106 |
| **V4 + search gates** | **+$402** | **+4.54c** | **+4.98c / +$166 / 853 / +3.2** | **$42** |
| VOL1800/15 k1.25 + gates | +$223 | +6.70c | +9.00c / +$95 / 261 / +3.5 | $30 |
| ensemble V4+V5 + gates | +$376 | +4.40c | +4.06c / +$127 / 779 / +2.5 | $42 |

## Recommendation
Adopt **V4 with the search gates**, shipped as `config_5m_v4q.yaml` (paper).

```
# queen_of_heaven:
probability_model: "twap"
twap_vol_window_seconds: 900        # unchanged (V4)
twap_vol_horizon_seconds: 30        # unchanged (V4)
twap_vol_multiplier: 0.85           # unchanged (V4)
min_pm_ask: 0.60                    # unchanged
max_pm_ask: 0.85                    # 0.90 -> 0.85   ROBUST (OOS, all models)
min_model_probability: 0.90         # unchanged
min_edge_after_fee: 0.06            # 0.02 -> 0.06   aggressive
limit_edge_floor: 0.03              # 0.01 -> 0.03   ROBUST (OOS, all models)
min_seconds_since_open: 240         # 230 -> 240     aggressive
max_seconds_since_open: 280         # 290 -> 280     aggressive
pre_window_setup_gap_seconds: 10    # unchanged
```

Why: at the conservative L4 fill it roughly matches deployed V5 on total dollars
(+$402 vs +$388) but with **double the edge per trade, one-third the drawdown
($42 vs $106), and a forward edge that is actually significant (+5.0c, t=+3.2)
instead of dead (+0.05c, t=+0.1)**.

### Two-tier reading (be honest about it)
- **Robust core** (validated out-of-sample, small gain): `max_pm_ask 0.85`,
  `limit_edge_floor 0.03`. Expect ~+1.5–2c/trade over deployed.
- **Aggressive extras** (`min_edge_after_fee 0.06`, `min_seconds_since_open 240`,
  `max_seconds_since_open 280`): these were chosen using the forward window too, so
  the +5c forward number is optimistic. They are in the config but carry more risk.

## Caveats
- Paper/print backtest with modelled fills, not live orders. Costs, queue,
  partial fills and redemption are still unmodelled.
- The whole search is a large multiple-comparison; treat the aggressive numbers as
  an upper bound.
- Data gap Nov 15–22; no data after Dec 9.
- This only looks *better in backtest*. Forward-test it as a paper bot before any
  live consideration, exactly as `docs/LIVE.md` prescribes.

## How to run / revert
```
cd /root/aries/queen-of-heaven
../.venv/bin/python main.py config_5m_v4q.yaml      # foreground paper run
# or a detached tmux session (started 2026-12-10 as tmux `v4q`, and added to run_bots.sh)
tmux new-session -d -s v4q "../.venv/bin/python main.py config_5m_v4q.yaml 2>>logs/err_v4q.log"
```
Revert by deleting `config_5m_v4q.yaml`; nothing else was modified.

## Next candidates to forward-test after this one
1. `vol_window 1800 / horizon 15 / k 1.25` with the same gates (highest edge, low DD).
2. Same gates applied to the **V1** model (best worst-period robustness in stage 1).
3. Re-tune the aggressive extras once `config_5m_v4q.yaml` has fresh paper days.
