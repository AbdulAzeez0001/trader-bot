---
name: trader-morning
description: >-
  The Morning Brief. Keeps a watchlist of stocks you follow but do not own
  (trader/watchlist.json) and, once a day, runs the other skills on it and
  puts only what is NEW on one page: whether the market is open, delayed
  prices, price alerts that hit, 8-K filings and headlines, open-market
  insider trades from Form 4, Congress trades in those stocks with each
  member's track record, and X buzz when Grok is set up. Saves each brief to
  trader/briefs/<date>.md. Reads only; it never trades. Use when the user
  says "set up a watchlist", "add NVDA to my watchlist", "morning brief",
  "what happened overnight", "brief me on my watchlist", or "every morning
  tell me".
---

# The Morning Brief

One page a day on the stocks you are watching. Each tool underneath keeps
its own memory, so an item shows once: tomorrow's brief only has what is new
since today's.

## The watchlist

```bash
python3 trader-morning/morning.py watch add NVDA AAPL TSLA
python3 trader-morning/morning.py watch list
python3 trader-morning/morning.py watch remove TSLA
```

The list lives in `trader/watchlist.json`. Watching is not owning: stocks
you hold go in `trader/portfolio.json`, which the risk, tax and rebalance
skills read. The brief never touches that file.

## The brief

Run from the working folder (the one holding `trader/`):

```bash
python3 trader-morning/morning.py brief            # prints it, saves trader/briefs/<date>.md
python3 trader-morning/morning.py brief --dry-run  # look without marking anything as seen
```

Sections, each from the skill that owns it:

| Section | From | Shown when |
|---|---|---|
| Market | `trader-alerts` clock | always: open or closed, next open |
| Prices | `trader-alerts` quote | always: delayed, with the move since the last close |
| Price alerts | `trader-alerts` check | only if `trader/alerts.json` has rules |
| Earnings | `trader-analyst` facts `--next-earnings` | always: estimated next report per stock; SOON within 3 days |
| News and filings | `trader-news` | 8-Ks first, then up to 4 headlines per stock |
| Insider trades | `trader-copycat` form4 watch | open-market buys and sells; planned 10b5-1 sales and automatic tax sales marked; cluster buys |
| Congress | `trader-pelosi` ptr new, senate new | trades in your stocks, with the member's track record from `score.py`; plus any purchase, in any stock, by a member graded proven |
| X | `trader-x` ask and scan | only if `XAI_API_KEY` is set: see below |

**Flags.** A stock stands out, in this order, when it has an earnings
report filed yesterday, a new SEC filing, earnings within 3 days, a cluster
of insider buys, an open-market insider buy or a Congress purchase. Company
news comes first because the tests in docs/RESULTS.md found no edge in
copying insider or Congress buys; those lines carry a one-line note saying
so. Up to 3 flagged stocks
get a focused X search ("how is X reacting to this?") in place of the
plain scan; the rest get the scan, which only speaks when something
changed. About $0.10 a search, inside trader-x's $1 daily cap.

**Earnings dates** are estimated from the company's own earnings 8-Ks
(item 2.02): last year's matching report plus 364 days, so the later
year-end report is handled. They are not announced dates; the company
posts the real one a few weeks ahead.

**Before a report.** From 5 days before an estimated report, the brief adds
the last quarter's revenue, diluted EPS and margins from the company's SEC
filings, and the same quarter a year earlier, which the coming report will
be measured against. If the company has released earnings since its last
10-Q or 10-K, a line says the numbers are behind. No analyst forecasts.

A section that cannot reach its source says so in one line and the rest of
the brief goes on.

## Reading it

- The first brief shows a backlog (every Congress filing of the year that
  touches your stocks, recent insider trades). After that it is only new.
- Insider sales are common and mostly planned (10b5-1) or for taxes. Open
  market buys say more about what insiders think, but buying after them did
  not beat SPY in the 2020 to 2026 test.
- Congress trades are disclosed up to 45 days late. The track record line
  says whether that member's past trades beat SPY after the filing date,
  which is the earliest you could have copied them.
- Prices are delayed. Your broker's price is the one that fills.

## The week

```bash
python3 trader-morning/morning.py week     # saves trader/briefs/week-<date>.md
```

One page for Friday: each stock's move over the week against SPY (fresh
prices, kept in trader/cache/week so the backtest's histories are never
touched), then every alert that rang, SEC filing, insider trade, Congress
trade and X catalyst from the week's saved briefs, each once, and the
estimated earnings dates ahead.

## Keeping it between sessions

A cloud container can be reset. To keep the watchlist, alerts, what you
have seen and the briefs, keep them in a **private** git repo (they include
your contact email) cloned next to the working folder:

```bash
python3 trader-morning/morning.py sync pull --repo ../trader-bot-data   # before the brief
python3 trader-morning/morning.py sync push --repo ../trader-bot-data   # after it
```

Only small files that cannot be rebuilt are copied: `watchlist.json`,
`alerts.json`, `config.json`, `portfolio.json`, `metrics.json`,
`state/*.json` and `briefs/`. Downloaded PDFs and price history stay out.
Never point this at the public trader-bot repo.

## Every morning

In a Claude Code cloud session, ask: "run the morning brief every weekday
at 8am" and give your time zone. The scheduled task runs `brief` from the
working folder and replies with the page.

Leads to read, not orders. Nothing here places a trade. Not financial
advice.
