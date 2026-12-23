# Improving Blend without reducing trade count

23 December 2026 · BTC five-minute Up/Down · Paper trading only

**Use BlendV2 for the next paper comparison.** On the main historical replay it retained all 358 of Blend's filled markets, added 19 wins and kept the loss count at 17. Its filled win rate rose by 0.24 percentage points. BlendV3 traded more often and took one more loss. Both versions spent more per trade. Neither improved the accuracy of all attempted directions in the main replay. The evidence is too weak to infer better live returns.

## What changed

**BlendV2** retains the original entry rule and adds an opportunity when both forecasts strongly support the same outcome. The average raw probability must reach 95%. This requires each component to be at least 90%. Two-second momentum and exchange agreement still have to pass. In this case only, the ask may reach 93¢ and the modeled margin after fees must be at least 3¢. Blend ordinarily requires a maximum 90¢ ask and 5¢ margin. All models retain the hard 95¢ limit. Extra entries near the top of the range leave a small payout and can lose nearly the whole purchase price.

The reported probability is calibrated separately. A single fitted coefficient multiplies the raw log odds before converting back to a probability. It was learned on 692 earlier V2 decisions, including canceled orders. This follows the idea of [temperature scaling](https://proceedings.mlr.press/v70/guo17a.html) with regularization toward the original probabilities. I tested more complex corrections as well. The single coefficient kept the number of fitted parameters low. Raw forecasts still set order limits, so the confidence correction cannot increase a bid. No continuous online retraining is assumed.

**BlendV3** adds a check on the weaker exchange forecast. If raw confidence is under 90%, modeled margin is below 6.5¢ and either exchange projects a move smaller than one unit of the model's remaining uncertainty, it waits. It also recognizes faster moves when both exchange forecasts exceed 1.5 units in the same direction. This route needs half-second and two-second momentum above 0.25, at least 92.5% raw confidence, a 3¢ margin and a maximum 90¢ ask. V3 inherits V2's reporting calibration. Market fragmentation can cause prices to move at different times across venues, which motivated checking the two time scales. [Albers et al. studied this behavior in Bitcoin markets](https://arxiv.org/abs/2108.09750). The exact rules here were developed locally.

## Main retrospective test

December 10 through December 19 at 14:00 UTC, covering 2,759 labeled markets. Each version can attempt one entry per market, five shares at a time. Sample quotes every 250 ms, wait 500 ms, then pay the worse of the initial and arrival asks including the fee if the limit permits. No retries or price improvement. Monetary amounts are USDC.

| Metric | Blend | BlendV2 | BlendV3 |
|---|---:|---:|---:|
| All attempted signals | 420 | 449 | 472 |
| Correct, including unfilled calls | 400 | 427 | 448 |
| Signal accuracy | **95.24%** | 95.10% | 94.92% |
| Filled markets | 358 | 377 | **393** |
| Wins / losses | 341 / 17 | 360 / 17 | 375 / 18 |
| Filled win rate | 95.25% | **95.49%** | 95.42% |
| Original filled markets retained | 358 | **358** | 354 |
| Additional filled markets | — | 19 | 39 |
| Modeled net profit | +351.44 | +358.48 | +361.06 |
| Cumulative spend | 1,353.56 | 1,441.52 | 1,513.94 |
| Return on spend | **25.96%** | 24.87% | 23.85% |
| Maximum drawdown | 7.82 | 7.82 | 7.82 |
| Brier score, lower is better | 0.04948 | **0.04730** | 0.04878 |

V2 produced 29 new calls. Of these, 27 predicted the right outcome, including all 19 simulated fills. Both wrong calls were unfilled. V2 entered one original market a second earlier at a slightly worse price. It did not reverse any original direction. V3 kept 354 original fills, missed four and added 39, of which 38 won. Neither version had fewer total fills than the original on any of the 27 replay days. Live quotes, available cash and the one-attempt rule can change those counts in future.

A directional call can be correct even if the purchase never executes. Calibration measures a different quality, how close probabilities are to observed results. Applying the V2 probability correction to the same 420 original calls reduced their mean squared probability error, the Brier score, from 0.04948 to 0.04593, a 7.17% reduction. Log loss fell from 0.21151 to 0.19198. This does not change those 420 directions. See [the calibration survey](https://link.springer.com/article/10.1007/s10994-023-06336-7) for background.

## How much confidence to place in the improvement

* **One extra loss would erase the win-rate gain.** If one of V2's 19 new wins had lost, the result would be 359/377, or 95.23%, just below Blend's 95.25%. Two changed results would erase the modeled net gain. No claim of statistical superiority is warranted.
* **Execution is the largest uncertainty.** The original recorder agreed with the V5 paper fill price within a cent on 156 of 161 checks in December 10–13. That dropped to 31 of 76 matched quotes from December 14 onward, with one additional missing quote. The recorder can repeat a stale quote and lacks available size. The profit totals are particularly vulnerable to this issue.
* **Independent results and prices were checked separately.** All 477 distinct markets attempted by any model in the main replay matched the final result from the public Polymarket Gamma endpoint. Correct settlement does not demonstrate a fill. I also used [public trades](https://docs.polymarket.com/market-data/public-analytics) to check prices. Round simulated arrival up to the next whole second, look at same-outcome buys in the following two seconds and require at least five shares in total. All those prices must fit the limit. Charge the greater of the simulated price and the highest observed buy. Repeat at offsets from zero to four seconds. This test can exclude losing trades too. Other traders' purchases cannot establish queue position or available depth.
* **The earliest check supported only one extra V2 fill.** It left 39, 40 and 44 trades for Blend, V2 and V3. Their net results were +29.14, +29.42 and +30.81. With a two-second shift these fell to +6.16, +6.16 and +0.31. With a three-second shift all were negative. The CSV also shows an extreme adverse case charging every unsupported loss at the limit.
* **Changing the clock matters.** V2 increased both the number of trades and the filled win rate on six polling schedules. V3 increased volume on all six, with a higher filled win rate on four. These are repeated measurements on the same markets. At 1.5 seconds of execution delay, Blend won 95.69% of 255 fills, V2 won 95.82% of 263 and V3 won 95.64% of 275.
* **Costs are intentionally conservative.** The main comparison retained the prior fee coefficient of 0.07. The `fee05` case rescores the same entries at 0.05, the [published Polymarket rate for these BTC markets](https://docs.polymarket.com/trading/fees). Fee per share is rate × price × (1 − price). Return on spend is net divided by cumulative purchase cost including fees. It does not represent growth of the initial balance.

## Timing, data and selection bias

* The original probability regression used Nov 1–12, 2026. Nov 13–22 and Dec 3–9 were used to develop the new rules, with a recorder gap in between. The December 10–19 baseline was known before this work. V2 and V3 rules were fixed separately before their respective replays. The V2 results were known before developing V3. The later comparison remains retrospective. Trying many variations can favor accidental patterns. [Bailey et al. discuss backtest overfitting](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253).
* Across all 27 days including development, Blend, V2 and V3 filled 725, 783 and 832 simulated trades. All three had 43 losses. Those attractive pooled results include the data used to choose the improvements. The main table intentionally separates the later period.
* Once recording resumed on December 23, a separate check used 42 settled markets starting from 08:10 through 11:35 UTC. Despite the short warm-up history, Blend and V2 made three calls, V3 made two, and each version filled the same single winning trade. This is too little independent data to validate any advantage. The age and depth of the displayed liquidity still need forward testing.
* All 1,341 December 10–19 signal decisions were reproduced by recomputing each with only its preceding 940 seconds of input. The original Blend's 1,020 calls over all 27 days matched the earlier export. This checks decision logic and time ordering, not real execution.

## Run the paper comparison

For individual YAML files and one-command launches, see [Settings and launch commands](SETTINGS.md).

From the existing repository use the following command. No signing key, wallet or real order API is used.

```bash
cd /root/aries/queen-of-heaven
../.venv/bin/python -m adaptive.paper --compare-all-blends
```

All versions share one set of public feeds and a decision clock. Each has a separate 20 USDC starting paper balance. Allow at least 15 minutes for the initial history. The runner checks fresh depth for five shares after a delay and rejects stale or undersized quotes. Stop with Ctrl+C. A restart uses the same ledger and checks unfinished settlements. Status includes counts of retained, missed and additional **settled** trades relative to Blend.

```bash
../.venv/bin/python -m adaptive.paper --compare-all-blends --status
```

The dedicated database is `reports_adaptive/blend_trio.db`. Use `--compare-blend` for Blend and V2 only, with `reports_adaptive/blend_pair.db`. Use `--bot BlendV2` or `--bot BlendV3` individually. The original default selection stays unchanged. Use separate database paths for separate experiments. Five shares near the maximum price can cost about 24% of the initial test balance. This is a fixed simulation size.

## Offline verification in the download

Extract the archive. From the directory containing `adaptive`, use Python 3.11 or later. Installation needs access to a package source unless the dependencies are already available.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r adaptive/requirements.txt
.venv/bin/python -m pytest -q tests
.venv/bin/python -m adaptive.blend_check
```

The check recomputes calibration, orders, timing summaries, price checks, settlement comparisons and scorecards without contacting external services. It compares with the exported numbers and leaves them intact. It uses compact grids containing 236,611 observation times that pass necessary BTC momentum and data checks before forecasting. Filtered positions remain missing. This format reproduces these three fixed rules. A new strategy with looser criteria or different sampling times requires the original feeds.

The evidence is under `reports_adaptive/blend_v2/`. Start with `overview.csv`. The `test` rows cover December 10–19. `early` and `late` are subsets split at December 14. `development` combines the earlier selection periods. `combined` joins those periods and the test. `fresh_23` is separate. Use `retention.csv` for missed and added trades, `additional_signals.csv` for new markets, `daily.csv` for daily totals, `timing.csv` for polling changes, and `public_prices.csv` for the public-price tests. The saved prints omit account identifiers.

The historical timing variations and truncated-input check require full archive files to rebuild. With those files present, the relevant modules are `adaptive.archive`, `adaptive.prepare`, `adaptive.blend_replay`, `adaptive.blend_prices`, `adaptive.blend_settlement`, `adaptive.blend_timing`, `adaptive.verify --blend`, `adaptive.blend_sample` and `adaptive.blend_report`, in that order. Checksums and selection notes are in `adaptive/BLEND_V2*` and `adaptive/BLEND_V3*`.
