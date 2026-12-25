# Blend paper comparison

The lab runs BlendTrend and BlendPullback with the [updated paper rules](PAPER_SIGNALS.md). BlendDepth and the separate BlendV3 control retired on December 28. The primary BlendV3 remains in the adaptive group. Run `./run_bots.sh blend_lab status` to check the two experimental accounts. Both are paper only.

## Original comparison on December 27

The comparison uses a fresh BlendV3 control alongside three alternatives. Each has $20 in simulated funds and at most one attempt per market. Five shares can cost up to $4.63 including modeled fees for a challenger. The strategies use the same incoming market snapshots and separate balances. Startup requires about 15 minutes of fresh history. The group has its own `reports_adaptive/blend_lab/` folder for paper.db, decisions and depth archives. Current standings include the two surviving lab accounts. The logging layout follows [COLLECTION.md](COLLECTION.md).

## Rules frozen December 27, 2026

All three score UP by combining an estimate of the final 60-second BTC average from Binance and Coinbase with the existing logistic model incorporating market prices and spot changes. Each chooses the side with the higher score. Scores are uncalibrated. They measure a model forecast, not an observed win frequency. The order limit, fee, data freshness, paired book checks, maximum spread, stake, 500 ms delay and 1.5 s timeout remain active. Each rule requires a positive modeled edge after fees. The new confirmation replaces both the simultaneous two-second momentum gate and the minimum impulse gate. The legacy impulse fields in the three YAML files serve only the shared schema.

| Profile | TWAP weight | Entry seconds | Ask range | Minimum score | Minimum edge | Extra condition |
|---|---:|---:|---:|---:|---:|---|
| BlendTrend | 80% | 180–290 | 35–90¢ | 66% | 2¢ | Both venue estimates point the same way. MACD and its histogram agree. RSI ≥53 for UP or ≤47 for DOWN. |
| BlendPullback | 70% | 150–290 | 35–70¢ | 54% | 2¢ | The last three-minute price swing agrees, price has retraced 23.6–78.6% and StochRSI turns back in the forecast direction. |
| BlendDepth | 60% | 230–290 | 35–90¢ | 60% | 1.5¢ | Signed pressure at least 0.15 on the WebSocket book. No HTTP-only decisions. |

Technicals use 120 completed five-second Binance closes. Missing history or a stale close disables the relevant confirmation. Wilder RSI uses 14 periods, StochRSI uses the last 14 RSI values, and MACD uses exponential averages of 12 and 26 periods with a 9-period signal line. The pullback range uses 36 closes. The relative timestamps of the high and low determine swing direction. The retracement band is a hypothesis, not a proven support level. Depth pressure averages (bid shares minus ask shares) divided by their sum on UP and the reverse measure on DOWN. Each uses the best three levels. Mirrored books are correlated.

## Replay and limitations

Run `python -m adaptive.lab_replay` with the project environment and original local data. The study reads the December 24–25 decision and depth archives and the original five-minute window_pnl.csv settlements. It stores a local depth cache and CSV results under research/data_adaptive/lab27/. Prices for the technical indicators come from snapshots available at or before completed bar boundaries. The depth signal requires a paired book matching the decision. Missing executions are skipped. The fill model takes the first fresh paired book after the configured delay and before timeout, checks the top size, and pays the worse of the starting and arrival asks within the cap. The paper process checks on its own cadence and may also use HTTP for execution. The computed latency uses the historical processing times, not measurements of the new code. Capital is credited at settlement before the next simulated entry. Live delays, liquidity and unavailable books can all change results.

The 115 markets are a development sample. Initial settings lost money. Multiple entry times and pullback bands were explored on the same data. The time split is descriptive. The three trials are sensitive to fill selection and share overlapping opportunities. The earlier partial check uses saved Surge and Relay scores to recover the two components, separate recorder data for technicals and subsequent logged top quotes for fill checks. It cannot validate the depth strategy.

Compare future paper decisions on identical windows. Record qualified attempts, fills, misses by reason, returns after fees, drawdown and daily concentration. Preserve settings across the comparison. Look for agreement across days and stress tests before considering a live version.

## Research references

- [Bitcoin price formation across exchanges, Albers et al.](https://arxiv.org/abs/2108.09750)
- [MACD](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/macd-moving-average-convergence-divergence-oscillator), [RSI](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/relative-strength-index-rsi), [StochRSI](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/stochrsi) and [retracement levels](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-annotation-tools/fibonacci-retracements)
- [Gould and Bonart on queue imbalance](https://arxiv.org/abs/1512.03492) and [Cont et al. on order flow](https://arxiv.org/abs/1011.6402). These are equity studies. Their results do not establish an edge on Polymarket.
- [Polymarket order book](https://docs.polymarket.com/concepts/prices-orderbook)
