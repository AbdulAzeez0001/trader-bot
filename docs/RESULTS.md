# Results on real data

What the trader-bot additions found when first run on real filings and
prices. Education and research, not financial advice. Every number here is
one historical path: it does not predict the next one.

Data as of 2026-12-08. Prices: Yahoo daily closes adjusted for splits and
dividends. Costs: 5 bps per trade. Copies trade at the close of the trading
day after each filing became public.

## 1. Copying famous investors' 13Fs (top 10 holdings)

| copy of | period | copy | SPY | per year (copy / SPY) | worst drop (copy / SPY) | Sharpe (copy / SPY) |
| --- | --- | --- | --- | --- | --- | --- |
| Druckenmiller (Duquesne) | 2021-02-17 to now | +269.9% | +99.3% | 25.3% / 12.6% | -37.8% / -24.5% | 0.97 / 0.79 |
| Burry (Scion) | 2020-02-18 to now | +572.0% | +136.5% | 32.3% / 13.5% | -74.6% / -33.7% | 0.72 / 0.73 |
| Burry, after GameStop | 2021-02-17 to now | +133.1% | +99.3% | | -32.0% / -24.5% | |
| Berkshire Hathaway | 2021-02-17 to now | +106.7% | +99.3% | 13.3% / 12.6% | -24.5% / -24.5% | 0.77 / 0.79 |
| Ackman (Pershing Square) | 2020-08-17 to now | +122.6% | +133.3% | 13.5% / 14.4% | -29.3% / -24.5% | 0.76 / 0.88 |
| Berkshire, short run | 2025-02-18 to now | +18.8% | +20.6% | | -21.3% / -18.8% | |

What to take from it:

- **The delay is the cost of copying.** The same Druckenmiller copy with no
  disclosure delay (impossible in practice) would have made +351.5%: finding
  out up to 45 days late cost about 82 points. For Berkshire it cost about 7,
  for Ackman about 10, and in the short Berkshire run 5.5.
- **Burry's number is mostly one event.** Scion held GameStop through 2020;
  the copy bought it near $1.50 (split-adjusted) and rode the January 2021
  squeeze, up 98% in one day for the whole portfolio, then fell 75% from the
  top. Measured after it, the copy still beat SPY but with about twice its
  volatility. Scion stopped filing 13Fs after the quarter ended 2025-09-30;
  the copy has held its last portfolio since. One quarter (2025-03-31) held
  only options and the copy held cash.
- **Druckenmiller** beat SPY in 2023 (+48% vs +27%), 2024 (+82% vs +26%),
  2025 (+42% vs +18%) and 2026 so far, but lagged it in 2021 (+15% vs +23%)
  and 2022 (-29% vs -19%), with a deeper worst drop.
- **Hindsight warning.** These four were chosen because they are famous,
  which is partly because they did well. `backtest.py forward` exists to test
  the fair version: rank on one period, test on the next. Its result goes in
  section 3.

## 2. Congress: Pelosi, 2025 to 2026

From her 8 House PTRs, counting bought calls as bets on the stock (scored on
the stock's move, held 90 days from the day after filing):

- 17 scored trades in 4 reports, 14 of them through call options.
- Average -12.9 points vs SPY per trade; 29% of trades beat SPY;
  t-statistic -1.9 counting reports (one report's trades move together).
- Best: NVDA calls filed 2026-01-23, the stock beat SPY by 8.3 points.
  Worst: INTC calls filed 2026-08-21, the stock fell 41.2% while SPY fell 9.4%.
- Verdict: too little data. Four reports in under two years hint that
  copying her after the filing would have hurt in this period, nothing more.

Left out by design: 8 option exercises (the decision was the original call
purchase), 8 partial sales, 3 sales, 3 rows without a ticker, 1 non-stock, 1
exchange.

The full 2024 to 2026 ranking of every House member goes in section 4.

## 3. Fair test: picking investors by past results

Every bundled 13F filer (23), top 10 holdings, bought on the filing date.
Ranked only on mid-2020 to 2023, then tested on 2024-01-01 to 2026-12-08,
a period the ranking never saw. SPY returned +58.4% in the test.

```
python3 trader-backtest/backtest.py forward "trader/backtest/filers/*.json" --split 2024-01-01 --top 3
```

| Picked by | Top 3 in the test | Bottom 3 | All 23 | Rank correlation |
|---|---|---|---|---|
| Return beyond SPY | +61.2% (+2.8 vs SPY) | +53.9% (-4.5) | +54.5% (-3.9) | +0.14 |
| Sharpe ratio | +67.2% (+8.8 vs SPY) | +51.3% (-7.1) | +54.5% (-3.9) | +0.19 |

What it says:

- Copying all 23 lost to SPY by about 4 points over three years. Copying a
  famous fund is not an edge on its own.
- Picking the top 3 by past results did beat the bottom 3 and SPY, but only
  by a little, and the rank correlation (0.14 to 0.19) means past order
  barely carried over. Ranking on Sharpe (steady returns) worked better than
  ranking on raw return, which picked Scion (Burry) on its GME year and then
  lost 29 points to SPY.
- The test winner, Duquesne (Druckenmiller, +156 points vs SPY), ranked
  10th of 23 on raw return before 2024. Nobody would have picked it.
- Elliott was the only filer that was top 3 by both rankings and then beat
  SPY (+48 points).
- Icahn lost 41% while SPY gained 58%: mostly Icahn Enterprises itself.

Caveats: three years, 23 filers, one split date. Tickers with no price
history (one here) are dropped. 13Fs show long US stocks only, 45 days late.

## 4. Congress ranking, House and Senate

Data: 1,909 reports filed from January 2024 to December 2026 (1,461 House, 448 Senate), 11,644 trades. Each disclosed purchase is held 90 days from the day after its report was filed and compared with SPY. A trade repeated in an amendment counts once.

6,471 trades were scored. Of the members with at least 5 reports, the `proven` grade (t of 2 or more) went to one: Sen. Markwayne Mullin, +2.6 points per trade over 171 trades in 22 reports. Ten more were `promising`. Nancy Pelosi scored -10.0 points per trade over 22 trades, `no edge`.

Fair test: members are ranked only on trades filed up to a cutoff, then followed on trades filed at least three months later, so that no training trade's 90 days overlap the test.

| ranked on trades filed up to | followed from | every member | proven or promising | top 5 | rank correlation |
| --- | --- | --- | --- | --- | --- |
| 2025-03-31 | 2025-07-01 | -0.2 pts (3,702 trades) | +3.9 pts (3 members, 154 trades) | +2.3 pts | -0.03 (14 members) |
| 2025-09-30 | 2026-01-01 | -1.0 pts (1,734 trades) | +1.3 pts (5 members, 108 trades) | +1.3 pts | 0.30 (20 members) |

Points are per trade vs SPY. Mullin stayed positive in both tests (+1.3 and +1.5). The members picked beat the average member in both splits, but by small amounts on few trades, and the rank correlation is weak, so this is a hint, not an edge. Following every member's purchases lost to SPY.

## 5. Insider cluster buying (Form 4)

Data: SEC Form 4 bulk files, 2020q4 to 2026q1. Open-market purchases (code P) by officers and directors, at least $10,000 and $1 a share, in stocks where two or more insiders bought, with 4/A repeats dropped. Each buy is held 90 days from the day after the filing, equal weight, 5 bps per trade.

| period | strategy | IWM (small caps) | SPY |
| --- | --- | --- | --- |
| 2020-10 to 2026-12, 90-day hold | +110.9% (Sharpe 0.65) | +90.1% (0.58) | +135.3% (0.91) |
| 2020-10 to 2026-12, 180-day hold | +96.8% (0.61) | | +135.3% (0.91) |
| 2020-10 to 2023-09 | +22.0% (0.39) | +20.1% (0.38) | +33.9% (0.64) |
| 2023-10 to 2026-12 | +74.5% (0.95) | +60.7% (0.81) | +75.8% (1.20) |

The stocks are mostly small companies, so IWM is the fair yardstick. Against it the strategy came out ahead in both halves, by 1.8 and 13.9 points, but it never beat SPY. 350 of the 1,504 tickers had no price history (mostly delisted, merged or bankrupt) and were dropped, which flatters the result, so most or all of the lead over IWM may be that bias. Officers only, each buy $100,000 or more (5,727 buys; 24% of them have no prices): the portfolio returned +169.8% against +135.3% for SPY and +90.1% for IWM, ahead in both halves. Per trade it is the same story as the cluster buys: -1.2 points vs SPY and -0.7 vs IWM, beating SPY 42% of the time, and the missing stocks would need to average +6.5% each to break even with SPY.

Why the portfolio and the per-trade numbers disagree: the backtest brings every holding back to equal weight whenever a stock enters or leaves, which came to 102,729 trades for the cluster file and 174,249 for the officers file, at 5 bps each. Buying small stocks after a down close and trimming them after an up close earns a paper profit from closing-price noise that a real follower would pay away in spreads. At a more realistic 25 bps a trade the officers' lead over SPY becomes -12.0 points (cluster: -61.6); at 50 bps, -58.9 (cluster: -98.9). The per-trade numbers are the honest ones: no edge.

Per trade, the lead disappears. Of 2,703 cluster buys held 63 trading days, 1,983 have prices: they averaged -0.3 points vs IWM (46% beat it) and -0.7 vs SPY. The other 720 (27%) have no prices, mostly delisted, merged or bankrupt companies. If they returned 0%, the average falls to -0.8 points vs IWM; at -30% it falls to -8.8. They would need to average +3% each just to break even with IWM. Some were takeovers at a premium, so that is possible, but nothing here shows an edge. The portfolio's lead over IWM comes from how the equal-weight portfolio compounded over time, not from the average trade.

### Rerun without rebalancing (`run --no-rebalance`)

The same two files, rebuilt from SEC's bulk data on 2026-12-09 (the default runs reproduce the numbers above), replayed the way a follower would really trade them: each buy takes one slice of the portfolio (its value that day divided by `--slots`), is held untouched for 90 days, and is sold whole. Nothing is trimmed or topped up. `--slots` auto is the number of stocks the equal-weight version holds on an average day (103 for the cluster file, 161 for the officers file). 2020-10 to 2026-12; SPY returned +135.0% and IWM +90.8%.

| file, cost | rebalanced: trades, return | no rebalance: trades, return, Sharpe, worst drop |
| --- | --- | --- |
| cluster, 5 bps | 102,729, +110.9% | 3,340, +50.5%, 0.46, -36.3% |
| cluster, 25 bps | 102,692, +73.7% | 3,338, +40.8%, 0.40, -36.8% |
| cluster, 50 bps | 102,683, +36.4% | 3,336, +31.2%, 0.34, -37.4% |
| officers, 5 bps | 174,247, +169.8% | 5,362, +65.0%, 0.56, -27.8% |
| officers, 25 bps | 174,206, +123.3% | 5,356, +54.7%, 0.50, -28.7% |
| officers, 50 bps | 174,198, +76.4% | 5,354, +42.1%, 0.42, -29.9% |

Without rebalancing the trade count falls to about two per buy taken, cost stops driving the result, and the lead over SPY is gone at every cost: -84.5 points (cluster) and -70.0 (officers) at 5 bps. Part of that gap is cash: with these slots the portfolio was on average 66% (cluster) and 67% (officers) invested, because buys come in bursts. Against SPY or IWM held at the same fraction each day, at 25 bps the cluster file returned +40.8% against +84.3% (SPY) and +64.1% (IWM), and the officers file +54.7% against +85.9% and +64.9%. So it lags small caps even after allowing for the idle cash.

The answer does not depend on the slot count: 25, 50, 100 and 200 slots at 25 bps gave +31.2% to +54.0% (cluster) and +47.9% to +58.1% (officers), all behind SPY and IWM. A 180-day hold did worse (+30.4% and +36.0%). By halves at 25 bps, the cluster file returned -2.6% in 2020-10 to 2023-09 (SPY +32.6%, IWM +20.6%) and +45.8% from 2023-10 (SPY +75.6%, IWM +61.2%); the officers file +8.4% and +38.6%. Both lag IWM in both halves. Buys skipped for want of a price (720 cluster, 1,386 officers, mostly delisted stocks) still flatter these numbers.

The paper lead in the first table was the rebalancing, not the insiders. A follower who buys each signal and holds it would have done clearly worse than an index fund, which agrees with the per-trade numbers.

## Bugs real data exposed (all fixed)

| found | fix |
| --- | --- |
| Backtest header showed the value after the first day's costs | shows the starting cash |
| Form 4 rows listed in filing order | listed by trade date |
| Pelosi trades are mostly call options; stock-only scoring saw 3 of 30 rows | bought calls and puts count, exercises do not |
| Trades in one report were treated as independent bets | statistics count reports |
| Scanned paper PTRs saved without a member name | name filled from the index, scans flagged |
| Price files from a shorter earlier download were reused, so long backtests started late | history refetched when it does not cover the range |
| A quarter of only options aborted the whole 13F signal build | that quarter holds cash |
| Collecting PTRs had no pause between downloads | 1 second by default |
