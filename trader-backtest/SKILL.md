---
name: trader-backtest
description: >-
  The Backtester. Before you copy anyone with real money, replays the strategy
  on past data with the real disclosure delay: buys what a 13F showed the day
  after it was filed (not the quarter end), buys what a member of Congress
  disclosed the day after the PTR posted (not the trade date), charges a cost
  per trade, and compares the result with simply holding SPY: total return,
  yearly return, volatility, Sharpe, worst drop, trades and costs. Also runs
  the impossible zero-delay version so you see what the delay costs. Use when
  the user says "would copying Buffett have worked", "backtest this",
  "did Pelosi's trades beat the market", "is this strategy any good",
  "test before I buy", "do insider buys work", "how much does the 13F
  delay cost", or before the
  first real copy of any investor.
argument-hint: "[investor or member] [quarters]"
---

# trader-backtest

The Backtester answers the question every other skill skips: would this have
made money, after the delay, compared with an index fund? It replays the past
exactly as a copier would have lived it. A 13F filed on 14 August is bought
on the next trading day's close, not on 30 June. A PTR filed 28 days after
the trade is bought the day after it was filed. Then it holds SPY over the
same days with the same money and puts the two side by side.

It never trades. It reads public filings and price history and prints a
report. Not financial advice: a strategy that beat SPY in the past can lose to
it next year.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
# 1. signals: what you would have bought, and when you could first have known
python3 "${CLAUDE_SKILL_DIR}/backtest.py" signals-13f 1067983 --quarters 8 --top 10
python3 "${CLAUDE_SKILL_DIR}/backtest.py" signals-pelosi trader/state/ptr-*.json --member pelosi
python3 "${CLAUDE_SKILL_DIR}/../trader-copycat/form4.py" signals AAPL MSFT NVDA --cluster   # insider cluster buys

# 2. prices: daily history for every ticker in the signals, plus SPY
python3 "${CLAUDE_SKILL_DIR}/backtest.py" prices --signals trader/backtest/signals.json

# 3. the report (realistic run, plus the zero-delay run for comparison)
python3 "${CLAUDE_SKILL_DIR}/backtest.py" run trader/backtest/signals.json
python3 "${CLAUDE_SKILL_DIR}/backtest.py" run trader/backtest/signals.json --cost-bps 10 --cash-pct 10
python3 "${CLAUDE_SKILL_DIR}/backtest.py" run trader/backtest/signals.json --benchmark QQQ --json
# events only: buy a slice per event and hold it whole, as a real follower would
python3 "${CLAUDE_SKILL_DIR}/backtest.py" run trader/backtest/signals.json --no-rebalance --hold-days 90
python3 "${CLAUDE_SKILL_DIR}/backtest.py" run trader/backtest/signals.json --no-rebalance --slots 50 --cost-bps 25
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | `sec_user_agent` for SEC (or `SEC_USER_AGENT`, or `--user-agent`) |
| `trader/backtest/signals.json` | what `signals-13f` / `signals-pelosi` write: the dated portfolios or buy and sell events |
| `trader/history/<TICKER>.csv` | daily `date,close,adjclose` that `prices` downloads (kept, so a second run is offline) |
| `trader/backtest/result.json` | with `run --out`: the full result, equity curves and every simulated trade |

## How it decides

- **13F (snapshots)**: one target portfolio per quarter, weighted the way
  `/trader-copycat copy` weights it (`--top`, `--min-pct`, share classes
  combined). On the trading day after each filing date the portfolio is
  rebalanced to the new weights, sells before buys.
- **Insiders (events)**: `form4.py signals` writes the same event shape:
  each open-market insider purchase (or, with `--cluster`, each cluster buy)
  is a buy on the day after its Form 4 was filed. There are no sell events,
  so every position leaves after `--hold-days`; try 90, 180 and 365.
- **Congress (events)**: every disclosed stock purchase joins the portfolio,
  equal weight across what is held. A disclosed full sale removes it. A stock
  with no disclosed sale is sold after `--hold-days` (default 365). Options,
  exchanges and partial sales are left out, and said so.
- **`--no-rebalance`** (events only): the default above re-weights every
  holding to equal weight whenever a stock enters or leaves. On a busy event
  file that is hundreds of thousands of small trades, and buying small stocks
  after a down close and trimming them after an up close earns a paper profit
  from closing-price noise that no real follower gets (docs/RESULTS.md,
  section 5). With `--no-rebalance` each buy event spends one slice: the
  portfolio's value that day, less `--cash-pct`, divided by `--slots`. The
  stock is then held untouched until a disclosed sale or `--hold-days`, and
  sold whole. Nothing is trimmed or topped up to make room. If the cash left
  is under half a slice the buy is skipped; a second buy of a stock already
  held is ignored; both are counted in the notes. So the trade count is about
  two per buy taken, and costs stop driving the result.
  `--slots` defaults to the number of stocks the equal-weight run holds on an
  average day (the notes print it). That is picked with hindsight; give a
  number you would really choose up front, and try a few. Too few slots skips
  many buys; too many leaves cash idle when few events come.
  **Use it** for any Form 4 or Congress file before believing a lead over SPY,
  and always when the default run shows thousands of trades a year or a result
  that changes sign between `--cost-bps 5` and `25`. Keep the default for 13F
  snapshots (refused with `--no-rebalance`: a 13F is a whole target portfolio)
  and for small event files where the two runs agree.
- **`--at`**: `both` (default) prints the realistic run and the zero-delay
  run's return; `public` or `actual` runs one of them alone. The difference
  is the price of finding out late.
- **`--lag`**: trading days after the date (default 1: the next day's close,
  because filings often post after the bell).
- **Costs**: `--cost-bps` on every dollar traded (default 5 bps).
- **Prices**: `--source auto` (default) takes Alpaca's daily bars when its
  keys are set (`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`; SIP feed, IEX if the
  plan refuses SIP), then Yahoo, then Stooq for whatever the one before
  missed. Alpaca and Yahoo give closes adjusted for splits and dividends;
  Stooq only for splits. The output says how many came from each. The benchmark gets the same treatment, so the
  comparison is fair.
- **Missing tickers**: a stock with no history is dropped on that date and its
  weight shared out to the rest, listed under "No price history". A stock whose
  history stops while held is valued at its last price.

## Steps

1. Pick the strategy. For an investor: `/trader-copycat` `edgar13f.py find NAME`
   for the CIK, then `signals-13f CIK --quarters 8 --top N` with the same `--top`
   the user would really copy. For insiders: `form4.py signals TICKERS
  --days 730 [--cluster]`. For Congress: `/trader-pelosi` `ptr.py fetch`
   with `--json` saved to files, then `signals-pelosi`.
2. `prices --signals trader/backtest/signals.json`. If tickers are missing,
   say which ones; old 13Fs hold companies that no longer trade.
3. `run` (for events, also `run --no-rebalance` and compare) and explain it in plain words: did it beat SPY, by how much, how
   bad was the worst drop next to SPY's, what did the delay cost, and how many
   trades a year it means.
4. Say the period. Eight quarters is two years: one market regime, not
   proof. Offer `--quarters 20` if the filer has that history.
5. If it lost to SPY, say so plainly. Holding SPY is a real option.

## Read the result honestly

- **Survivorship**: dropped tickers were often the losers that disappeared.
  The real result was probably worse than shown when many are dropped.
- **One path**: the backtest shows one history. Try another `--quarters` or
  `--top` before believing a small edge; if the answer flips, there is no edge.
- **Risk**: a higher return with a much deeper worst drop is not a free win.
  Compare the Sharpe and the worst drop, not just the return.
- **Not advice**: education and tooling, not financial advice. Nothing here
  places an order; real trades still go through `/trader-budget`,
  `/trader-risk` and `/trader-broker`, one yes per order.
