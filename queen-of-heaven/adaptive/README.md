# Adaptive BTC bots

**[Settings and launch commands for all five models](SETTINGS.md)** cover paper, account monitoring and the guarded live launcher. The historical results below are simulations.

**Blend update.** See [BlendV2 and BlendV3](BLEND_RESULTS.md) for the latest comparison, reproducible offline replay and three-way paper mode. The study below describes the original versions.

Research snapshot dated 23 December 2026. All dates and times are UTC. The final complete five-minute market in the local test starts at 13:55 on December 19.

**Test Blend first in paper mode.** It led the ten existing profiles by simulated net profit with fewer losing trades and a smaller drawdown than S4X, the highest-profit incumbent in the common replay. The existing L18R still made fewer mistakes. The evidence does not establish that all three will outperform, or that any of them can make money with real orders. Execution prices are the largest uncertainty.

## What to run

The three bots live together under `adaptive/`. They use a single set of public data feeds. Each keeps its own positions, attempts and simulated cash. No wallet, signing keys, funded account or original bot launcher is involved.

From the existing repository run these commands to check the feeds and then start the simulations.

```bash
cd /root/aries/queen-of-heaven
../.venv/bin/python -m adaptive.paper --probe
../.venv/bin/python -m adaptive.paper
```

For a standalone installation, extract the archive and open its top-level folder. Use Python 3.11 or later with a virtual environment. The tested host used Python 3.14.4.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r adaptive/requirements.txt
.venv/bin/python -m pytest -q tests/test_adaptive.py
.venv/bin/python -m adaptive.paper --probe
.venv/bin/python -m adaptive.paper
```

* Pass `--bot Blend`, `--bot Surge` or `--bot Relay` to select one. The default runs all three. Use one process per ledger. The public endpoints need internet access and an accurate system clock.
* The runner warms up for at least 15 minutes. A gap can extend the wait. It prints a status record each minute. Use `--seconds 7200` for a bounded two-hour session or Ctrl+C to stop.
* From the same folder and Python environment use `python -m adaptive.paper --status` for balances, attempts, fills, settlements, signal accuracy, win rate, net profit, return on settled spend and maximum drawdown. The SQLite file defaults to `reports_adaptive/paper.db`. Use `--db path/to/session.db` for a separate experiment, including when checking its status.
* One simulated account starts at 20 USDC per bot. Five shares at a 95¢ cap plus modeled fees can cost up to 4.77 USDC, about 24% of initial paper cash. This is a fixed test size for comparison. No leverage, averaging down, retries or compounding. The runner reserves funds for each pending or unresolved position.
* The read-only runner uses fresh [order books](https://docs.polymarket.com/api-reference/market-data/get-order-book), rejects incompatible market rules, and rechecks the price after at least 500 ms. The two books must be within 100 ms of each other and at most 250 ms old at receipt. A missing quote, check later than 1.5 seconds, price above limit or fewer than five offered shares at the best price cancels the entry. A qualifying simulation pays the worse of the initial and rechecked prices, plus fees. The forward checks are stricter than the archives allow.
* Only a closed market with a definitive 1/0 outcome from Polymarket settles a trade. A failed data request leaves the result pending. The next run resumes checking the same ledger. Failed entries still receive an accuracy score once resolved and earn zero profit. A market under dispute or with a nonbinary payout may remain unresolved.

## What the bots measure

The [contract's resolution source](https://polymarket.com/event/btc-updown-5m-1790148000?outcomeIndex=0) is a 60-second Chainlink BTC/USD time-weighted average price, or TWAP. A rapid move near expiry affects only part of that average. We estimate the change from the opening average separately with Binance BTC/USDT trades and Coinbase BTC/USD bid and ask midpoints. This reduces sensitivity to a fixed price difference between exchanges. Both are proxies for the oracle.

| Bot | Forecast and entry trigger | Minimum modeled probability | Required margin over ask and fee |
|---|---|---:|---:|
| **Blend** | Equal average of the two models below, with a two-second move above 0.55 on the model's normalized scale | 82% | 5¢ |
| **Surge** | TWAP projection with 70% Binance and 30% Coinbase weighting, a momentum adjustment and a two-second move above 0.80 | 90% | 4¢ |
| **Relay** | Ridge logistic regression on the book, both exchange moves and their recent changes, with a half-second move above 0.22 | 82% | 3¢ |

Each one requires both venues to move in the selected direction over the last two seconds. Each can signal once from 150 to 290 seconds into a five-minute market. Eligible asks are 40–90¢. Both spreads must be at most 5¢ and the paired books must be consistent. The margin applies at the signal. The price limit permits some deterioration, subject to a 95¢ cap.

Volatility reacts continuously to a recent 90-second sample and two 15-minute estimates. The same dollar move has less weight when recent noise rises. A floor retains uncertainty about the difference between the exchanges and Chainlink. The regression weights are fixed. There is no daily refit on recent winners. [Albers et al.](https://arxiv.org/abs/2108.09750) motivated checking the timing of moves across Bitcoin venues. [Corsi's work on multiple volatility horizons](https://academic.oup.com/jfec/article-abstract/7/2/174/856522) motivated using more than one horizon. These papers do not validate this implementation.

## How the historical test was run

The local archive contains 925 compressed feed files. Inputs use local receipt time. The order book comes from the recorder, with a maximum age of 1.75 seconds including repeated quotes. The recorder lacks depth and a repeated stale quote can look fresh. Only market results recorded as settled through Polymarket's Chainlink TWAP are labels. A fallback result was excluded. Two truncated files at the end of recording segments were read through the last decodable row. No data was fabricated for missing days.

| Period in 2026 | Five-minute markets with labels | Use |
|---|---:|---|
| Nov 1–12 | 3,294 | Fit the regression using eligible snapshots once a second |
| Nov 13–22 | 2,780 | Compare designs and entry rules |
| Nov 23–Dec 2 | 0 | Recording gap |
| Dec 3–9 | 1,804 | Further selection, labeled `validation` in the CSV |
| Dec 10–19 through 14:00 | 2,759 | Frozen candidate comparison, plus 920 fifteen-minute markets for 15M |

Many combinations were tried during development. The original bots' paper results were already known. The candidate rules and weights were frozen before evaluating their Dec 10–19 performance. This is still retrospective and covers fewer than ten full days. The more reliable early-period split and public price checks below were added after seeing problems with the replay. The shared Dec 14 01:00–Dec 19 14:00 comparison overlaps the test period.

The ten benchmarks use their named YAML profiles, including `config_5m_v5.yaml` for V5, with a common clock, one attempt, limits, setup filters and five shares. The older 15M keeps its own duration. Reconstructed baselines are approximate because the deployed processes differ in timing, data checks, retries, sizing and active dates. The original fills are shown separately in `comparison.csv`, both at recorded sizes and normalized to five shares with the recorded costs.

The base replay samples every 250 ms, waits 500 ms and charges the more expensive of the signal and arrival asks if within limit. A wrong five-share trade loses the spend. A correct one pays 5 USDC before deducting the spend. Fees per share are `rate × price × (1 − price)`. The primary rate of 0.07 matches the conservative test assumption used for the old strategies. [Polymarket lists 0.05 for these BTC markets](https://docs.polymarket.com/trading/fees). The `fee05` case rescores unchanged orders at that rate. There are also one-second, 1.5-second and one-second plus 1¢ adverse price cases. No rebates, partial fills or order queue model were assumed.

## Results and limitations

**These profits depend on recorded quotes that became unreliable.** Treat the table as a comparison of signal rules under the same assumptions. Signal accuracy includes every attempted entry. Win rate counts only simulated fills. Return on spend divides net profit by cumulative cost including fees. It does not measure account growth. Drawdown measures the largest drop from a previous peak in cumulative closed profit, including zero as the starting peak. Monetary values are in USDC.

| Bot | Signals correct | Wins / losses | Win rate | Net | Return on spend | Drawdown |
|---|---:|---:|---:|---:|---:|---:|
| **Blend** | 400/420 | 341 / 17 | 95.25% | +351.44 | 25.96% | 7.82 |
| S4X | 329/363 | 308 / 32 | 90.59% | +281.04 | 22.32% | 17.00 |
| V5 | 459/493 | 411 / 31 | 92.99% | +266.16 | 14.88% | 21.76 |
| V1 | 376/394 | 342 / 16 | 95.53% | +260.04 | 17.93% | 13.28 |
| V4 | 519/567 | 477 / 47 | 91.03% | +254.06 | 11.92% | 25.81 |
| **Surge** | 245/258 | 217 / 13 | 94.35% | +235.46 | 27.72% | 6.05 |
| V4Q | 294/324 | 274 / 26 | 91.33% | +206.72 | 17.77% | 17.55 |
| L18R | 242/247 | 217 / 3 | 98.64% | +203.02 | 23.02% | 4.68 |
| S4T | 229/255 | 217 / 24 | 90.04% | +180.81 | 20.00% | 18.91 |
| **Relay** | 334/352 | 229 / 13 | 94.63% | +167.96 | 17.19% | 6.28 |
| ENSX | 206/228 | 192 / 20 | 90.57% | +165.98 | 20.90% | 15.50 |
| V5H | 274/285 | 254 / 8 | 96.95% | +126.62 | 11.07% | 13.41 |
| 15M | 48/54 | 47 / 6 | 88.68% | +20.27 | 9.44% | 8.01 |

Blend ranked first by simulated net under all five execution assumptions using the same recording. At a 1.5 second delay Blend earned +260.62, Surge +161.75 and Relay +77.78. Removing each bot's best day in the base replay left +276.64, +187.62 and +139.60 respectively. These checks all share the same source of quote error.

The gap between a correct prediction and a profitable purchase is material. V5's normalized, originally recorded paper fills produced +48.83 on 238 trades, far below its +266.16 replay on 442. Of V5's 161 paper fills on Dec 10–13, the recorder ask was within 1¢ of the paper entry on 156. On Dec 14–19 that fell to 31 of 76 matched quotes, with one additional fill missing a quote. This flags a break in agreement. The precise cause is unknown.

On Dec 10–13 alone, Blend earned +71.39 with 8 losses in 100 trades, Surge +64.88 with 6 losses in 86 and Relay +47.56 with 5 losses in 79. The best existing profit in that slice was V1 at +7.67. L18R had only 2 losses on 25 trades. The dates were selected after the data-quality check, so these four days cannot establish repeatability.

## What happens at prices seen in public trades

I downloaded 404,942 time, side, price and size records from the [Polymarket public trades API](https://docs.polymarket.com/market-data/public-analytics) covering the relevant portions of 937 markets where any bot attempted entry. The saved files omit wallet and transaction identifiers. These are historical transactions by others. They cannot establish queue position or whether a specific new order would have executed.

For every replay fill, round its modeled arrival up to a whole second. For the next two seconds, require at least five shares in public buys of the same outcome, and require every such buy to be within the bot's limit. Pay the more expensive of the recorded fill and the highest matching public price. Repeat with the start shifted one, two, three and four seconds later. Each column uses a different subset of trades. These are time alignment checks and can be biased by the trades they exclude.

| Bot | Earliest check, count | Earliest net | +1s net | +2s net (count) | +3s net | +4s net | Keep all losses at +2s |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Blend** | 39 | +29.14 | +11.47 | +6.16 (14) | −1.13 | +2.01 | −56.87 |
| **Surge** | 81 | +10.98 | −11.97 | −8.42 (57) | −7.32 | −5.57 | −21.96 |
| **Relay** | 24 | +16.43 | −5.47 | −4.49 (7) | −8.25 | −6.97 | −49.91 |
| L18R | 17 | +10.97 | +4.00 | +2.76 (12) | +3.95 | +3.03 | −6.20 |
| S4X | 92 | −32.90 | −45.43 | −42.53 (77) | −48.40 | −53.99 | −91.48 |

At the earliest check, Surge was ahead of L18R by less than one cent before rounding. Each new bot’s earliest check used fewer than half its original replay fills. Blend was the only candidate with positive net at the two-second offset. It fell behind L18R at three and four seconds. The last column also charges every unsupported base loss at its limit and discards unsupported wins. This deliberately unfavorable scenario made all 13 negative. Neither the favorable selection nor that extreme loss assumption provides a reliable forecast.

## Market conditions and independence

The following diagnostic compares the latest 90-second volatility estimate with the root mean square of the two 15-minute estimates. Quiet means below 0.75 times that reference, typical means 0.75 to below 1.5, and fast means 1.5 or greater. These post-test groups describe the sample. The bots use the underlying volatility estimates continuously.

| Bot | Quiet, correct / signals | Typical | Fast |
|---|---:|---:|---:|
| Blend | 120 / 126 | 271 / 285 | 9 / 9 |
| Surge | 70 / 73 | 163 / 173 | 12 / 12 |
| Relay | 96 / 103 | 230 / 241 | 8 / 8 |
| L18R | 61 / 63 | 172 / 174 | 9 / 10 |

Fast markets are rare in the sample. Do not extrapolate a perfect win rate. Blend's average model estimate was 89.0% versus 95.2% observed correct. Relay estimated 87.3% versus 94.9%. Forecasts are imperfectly calibrated, especially when book data lags. The analytics report also gives Brier scores, the mean squared error of the probability forecast against the binary result. Different bots choose different subsets of markets.

Blend and Surge signaled on 222 of the same markets and chose the same side in 216. Blend and Relay overlapped on 257 markets and agreed in 254. Adding their P&Ls together would disguise concentrated exposure. My preferred next comparison is fixed-size parallel paper testing against L18R for signal quality and S4X and V5 for profit, using concurrent timestamps, fresh books, filled volume and identical fees. Compare drawdown, loss frequency, net after removing the best day and outcomes in fast markets before considering a replacement. No new bot has prospective profit data yet.

## Reproducing the evidence

Use the Python interpreter in your installed environment from the directory containing `adaptive`. The archive contains the report, scripts, model weights, tests, sanitized public trades and CSV exports. To recompute the transaction checks and summary without internet, run the following.

```bash
python -m adaptive.audit --public-only
python -m adaptive.report
```

All CSVs are in `reports_adaptive/replay/`.

* `overview.csv` presents the key comparisons. `scorecard.csv` compares the 13 bots across cost and timing assumptions. The `print_Ns` columns count just the fills passing that offset's public price check. The `keep_losses_Ns` columns give the additional adverse scenario.
* `conditions.csv` gives accuracy, calibration, losses and P&L by activity. `overlap.csv` shows shared decisions. `daily.csv`, `coverage.csv` and `comparison.csv` contain dates, counts and execution scenarios.
* `attempts.csv` includes the modeled decisions and the eventual outcome flags, including canceled entries. `quote_check.csv` compares the V5 paper process to the recorder. `price_checks.csv` and `audit.csv` give the support test for each trade and the resulting totals.
* `prefix_check.csv` shows all 1,030 candidate decision times reproduced with only the preceding 940 seconds of recorded input. This checks direction, probability, ask and limit. It does not validate recorded timestamps, prove a fill or imply that a fresh public feed would generate every archived signal.

A full rebuild also requires the original workspace's `rec/`, strategy YAML files, settlement and paper reports. The large raw recordings, account databases and original configurations are excluded from the download. The first two commands below can generate about 3.8 GB of intermediate arrays. The fit command prints coefficients for comparison and leaves the shipped weights unchanged. The optional public trades command needs internet for uncached markets.

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python -m adaptive.archive
python -m adaptive.prepare
python -m adaptive.fit
python -m adaptive.replay
python -m adaptive.public_trades
python -m adaptive.audit
python -m adaptive.verify
python -m adaptive.report
sha256sum -c adaptive/DEFAULTS.sha256
```

The original protocol and Blend checksum records refer to the earlier research releases. DEFAULTS.sha256 checks the YAML-based runtime shipped here. The regression refit on the original environment reproduced all 13 stored coefficients. If the underlying raw files change, use a fresh working copy for a new study so derivative data and historical results remain distinguishable.
