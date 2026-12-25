# December 27 paper signals

As of December 28, Relay, BlendV2, BlendV3, BlendTrend and BlendPullback use `phase-20261227`. Surge, Blend and BlendDepth remain in historical replay. The lab copy of BlendV3 has retired. The legacy models and live launcher retain their original selection logic.

## Running and reviewing a session

Use `./run_bots.sh adaptive status` and `./run_bots.sh blend_lab status` from the project directory. To resume a stopped group, replace `status` with `start`. The shared process for each group restarts after ten seconds if it exits while its tmux session survives. A fresh worker needs 15 minutes of Binance and Coinbase history. The primary ledger is `reports_adaptive/paper.db`. The separate lab ledger is `reports_adaptive/blend_lab/paper.db`. Their balances and lifetime totals include prior strategies.

The per-bot YAML files still control stake, account balance at creation, price range, fees, time bounds, minimum edge, spread, timeout and delay. The additional paper restrictions are in [config_5m_paper_signals.yaml](../config_5m_paper_signals.yaml). Run `./run_bots.sh adaptive check` or `./run_bots.sh blend_lab check` after edits. Restart the affected group to load them.

The market opening event in each decisions log now stores the version, selected models, thresholds, features and weights in `paper_signals`. Each revised evaluation records `version`, `weaker_z`, `confirmed`, `entry_ok`, `price_ok` and `limit_ok`. The first two flags for entry and confirmation separate the model's ordinary conditions from the new direction and confidence checks. The price check tests book movement. The limit check enforces a positive modeled margin at the configured floor. Historical lab control entries have no version field.

## How the December 27 entries worked

The [market terms](https://polymarket.com/event/btc-updown-5m-1797864900) compare two 60-second Chainlink averages. Binance and Coinbase are estimates. As the last minute progresses, the fraction of the final average that can still change gets smaller. The fitted forecast uses one set of coefficients before 240 seconds, another from 240 to just before 265, and a third from 265 onward. Each uses the current midpoint, two projected gaps, changes over 0.5, 2, 5 and 10 seconds, one- and four-second book movement, and a volatility adjustment. The regression shrinks toward the current book price. A higher score is a stronger forecast, without a guarantee about its observed win frequency.

| Model | Paper decision rule |
|---|---|
| BlendTrend | Average the fitted and momentum-adjusted TWAP estimates. Require a score of at least 80%, agreement on direction, MACD, histogram and RSI confirmation. |
| BlendPullback | Use the same mix with at least 70% confidence and both projected moves at least 0.25 units of remaining uncertainty in the chosen direction. Keep the swing, retracement and StochRSI checks. |
| BlendDepth | Require a full unit of projected movement on both venues, plus aligned pressure on the first three levels of a matching WebSocket book. The score uses the fitted forecast. |
| Surge and Relay | Use the structural TWAP and fitted forecast respectively. Both venues must support the direction by at least 1.25 units. |
| Blend and BlendV2 | Average the two forecasts with the same 1.25-unit condition. V2 keeps its higher-confidence price route. |
| BlendV3 in the primary group | Allow 0.75 units with V3's marginal veto and its additional fast entry checks. |

The five primary profiles require both two-second changes to agree. The sustained-move check replaces their original minimum impulse for base and high-confidence entries. The old V2 temperature adjustment was fitted to a different selection rule and is disabled for these revised scores.

All eight original profiles wait when the chosen midpoint has risen at least 10 cents against either the one- or four-second reference. Missing either reference blocks entry. This avoids buying immediately after a large repricing. The normal fill rules require at least five shares in the top quote at the current settings. The price limit stays within both the configured ceiling and the modeled edge after fees. The revised path removes the extra one-cent tolerance if it would spend that margin. There is still a single attempt per market, with the original 500 ms minimum delay and 1.5 s timeout.

## Research and reproduction

Run `python -m adaptive.fit_phase` to print the coefficients from the local Dec 3–9 grids in `research/data_adaptive/month20261223`. Training used 68,040 observations from 1,681 markets at two-second intervals, with a penalty of 75 on squared distance from the book-only coefficient vector. Observations from the same market share a label. The weights are fixed in [phase_weights.json](phase_weights.json). There is no fitting inside either trading process.

Run `python -m adaptive.phase_replay` to compare original and revised rules for the 156 settled five-minute markets with logged evaluations before 21:35 UTC on Dec 27. Use `--date YYYYMMDD --start 00:00 --end 24:00` for another full day. This replay uses the lab's paired books and technicals, the public settlements from `reports/window_pnl.csv`, and the documented [fee formula](https://docs.polymarket.com/trading/fees) with the original conservative 0.07 coefficient. Results go to `research/data_adaptive/paper_phase`. Each model and scenario starts at the configured paper balance. An actual recorded decision timestamp is used when available. Other hypothetical decisions use the measured processing duration of the original cycle. The first valid subsequent check pays the worse of the decision and arrival asks. Settlement credit is assumed available before the next entry.

All 89 original lab attempts, their fill outcomes, prices and P&L reproduced on this interval. That does not determine the fills that different decisions would have received. The tape contains observations at the original polling cadence. Substituting other entries could change request timing, available depth, and when the process stopped polling. Missing technical data does not trigger an indicator signal. A one-second delay and an additional cent in purchase price are separate stress cases.

The first candidate lost money across all eight accounts on the final 67 markets. The price filter was revised after inspecting those failures. Treat the entire Dec 27 replay as development evidence. Several alternative thresholds were tried. Nov 13–22 is a separate historical check that predates the fit. It uses top prices without size, and cannot test BlendDepth. The revised Trend and Pullback recorded higher win rates there, while all five older adaptive profiles lost accuracy. Pullback still lost money over that older period. The last November recorder file was truncated. Only readable records and settled labels were used. Dec 14–19 is reported separately because the old recorder sometimes repeated stale quotes.

The distinction between predicting the next price change and predicting a final settlement is important for Depth. [Gould and Bonart](https://arxiv.org/abs/1512.03492) studied one-tick moves on equities. [Albers et al.](https://arxiv.org/abs/2108.09750) studied short-term price formation across Bitcoin venues and trading costs. Neither study validates these local thresholds. Compare fresh forward results, distinct markets, losses, drawdowns and execution costs before drawing conclusions about profitability.

For a separate price-only check, run `python -m adaptive.phase_history research/data_adaptive/month20261223 20261210 20261213 /tmp/phase-history.csv` with the original daily grids and Binance files. This command uses all available days between the two inclusive dates. It reconstructs technical indicators on complete bars from each day's tape. It assumes adequate liquidity and capital on every qualified order, so its net and drawdown describe a fixed five-share sequence. They do not model a $20 account's ability to survive that sequence. The Dec 23–24 grids were stored under `research/data_adaptive/round27` and the November rebuild under `research/data_adaptive/review27/nov`.
