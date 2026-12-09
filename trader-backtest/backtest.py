#!/usr/bin/env python3
"""Backtester for trader-backtest. Standard library only.

Replays a copy strategy on past data with the real disclosure delay, and
compares it with simply holding a benchmark (SPY by default).

    python3 backtest.py signals-13f 1067983 --quarters 8 --top 10   # Berkshire's last 8 13Fs
    python3 backtest.py signals-pelosi trader/state/ptr-*.json      # PTR reports (ptr.py --json)
    python3 backtest.py prices --signals trader/backtest/signals.json --start 2024-01-01
    python3 backtest.py run trader/backtest/signals.json             # the report
    python3 backtest.py run trader/backtest/signals.json --at actual # with zero delay (hindsight)
    python3 backtest.py run trader/backtest/signals.json --no-rebalance --slots 50  # events: buy and hold

Two kinds of signal file:
  - snapshots: dated target portfolios (from 13F filings). Each has the date
    the investor actually held it ("actual": the quarter end) and the date
    the public could first see it ("public": the filing date).
  - events: dated buys and sells (from Congress PTRs). "actual" is the trade
    date, "public" the date the report was filed.

"--at public" (the default) trades on the day after the public date: what
you could really have done. "--at actual" trades on the day after the actual
date: impossible in real life, but the gap between the two runs is what the
disclosure delay costs.

Prices: daily closes, adjusted for splits and dividends when the source gives
them (Alpaca's adjustment=all and Yahoo's adjclose; Stooq's daily CSV is
split-adjusted only). The default source "auto" uses Alpaca when its keys are
set (ALPACA_API_KEY and ALPACA_SECRET_KEY), then Yahoo, then Stooq for any
ticker the one before did not have. They are
cached in trader/history/<TICKER>.csv as date,close,adjclose.

Honest limits, printed with every report:
  - A ticker with no price history (delisted, renamed, merged) is dropped and
    its weight shared out to the rest. That flatters the result (survivorship).
  - Closing prices only: no spreads, no slippage beyond --cost-bps.
  - Past results do not predict future ones. Not financial advice.

Offline: --offline DIR reads price files from DIR (yahoo-hist-<SYM>.json or
stooq-hist-<SYM>.csv) and SEC files the way edgar13f.py --offline does. The
tests use it.
"""

import argparse
import csv
import datetime as _dt
import glob
import http.client
import importlib.util
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
COPYCAT = os.path.join(os.path.dirname(HERE), "trader-copycat", "edgar13f.py")
ALPACA = os.path.join(os.path.dirname(HERE), "trader-alerts", "alpaca.py")
UA = "Mozilla/5.0 (compatible; trader-skill/1.0; +https://github.com/Jakeschincariol/trader-skill)"
PAUSE = 1.0
HOLD_DAYS = 365

CAVEATS = [
    "Tickers with no price history (delisted, renamed, merged) are dropped and their weight "
    "shared out to the rest. That makes the result look better than it was.",
    "Trades are filled at the daily close with --cost-bps of cost. Real fills differ.",
    "Past results do not predict future ones. Education and tooling, not financial advice. "
    "Nothing here places an order.",
]


class BacktestError(Exception):
    pass


def d(text):
    try:
        return _dt.date.fromisoformat(str(text)[:10])
    except ValueError:
        raise BacktestError("not a date (YYYY-MM-DD): %r" % text)


# ---------------------------------------------------------------- price history

def yahoo_hist_url(sym, start, end):
    p1 = int(_dt.datetime(start.year, start.month, start.day, tzinfo=_dt.timezone.utc).timestamp())
    p2 = int(_dt.datetime(end.year, end.month, end.day, tzinfo=_dt.timezone.utc).timestamp()) + 86400
    return ("https://query1.finance.yahoo.com/v8/finance/chart/%s?period1=%d&period2=%d"
            "&interval=1d&events=div%%2Csplit" % (sym.upper().replace(".", "-"), p1, p2))


def stooq_hist_url(sym, start, end):
    return "https://stooq.com/q/d/l/?s=%s.us&d1=%s&d2=%s&i=d" % (
        sym.lower().replace(".", "-"), start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))


def parse_yahoo_hist(text, sym):
    """Yahoo chart JSON -> [(date, close, adjclose)], oldest first."""
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise BacktestError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        raise BacktestError("Yahoo has no history for %s" % sym)
    r = res[0]
    stamps = r.get("timestamp") or []
    ind = r.get("indicators", {})
    closes = ((ind.get("quote") or [{}])[0]).get("close") or []
    adj = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or [None] * len(stamps)
    gmt = (r.get("meta") or {}).get("gmtoffset", 0) or 0
    out = {}
    for t, c, a in zip(stamps, closes, adj):
        if c is None:
            continue
        day = _dt.datetime.fromtimestamp(t + gmt, _dt.timezone.utc).date()
        out[day] = (float(c), float(a) if a is not None else float(c))
    if not out:
        raise BacktestError("Yahoo has no closes for %s" % sym)
    return [(k, v[0], v[1]) for k, v in sorted(out.items())]


def parse_stooq_hist(text, sym):
    """Stooq daily CSV (Date,Open,High,Low,Close,Volume) -> [(date, close, close)]."""
    rows = list(csv.DictReader(io.StringIO(text.strip())))
    out = []
    for r in rows:
        # a row with more cells than the header puts the extras in a list under None: skip those
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(k, str) and not isinstance(v, list)}
        try:
            c = float(r.get("close", ""))
            out.append((d(r["date"]), c, c))
        except (ValueError, KeyError, BacktestError):
            continue
    if not out:
        raise BacktestError("Stooq has no history for %s (check the ticker)" % sym)
    return sorted(out)


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise BacktestError("%s answered HTTP %d" % (url.split("?")[0], e.code))
    except urllib.error.URLError as e:
        raise BacktestError("could not reach %s: %s" % (url.split("/")[2], e.reason))
    except (OSError, http.client.HTTPException) as e:
        # A reset or timeout mid-read is one missing ticker, not the end of the run.
        raise BacktestError("lost the connection to %s: %s" % (url.split("/")[2], e))


def download_history(sym, start, end, source="yahoo", offline=None):
    sym = sym.upper()
    if offline:
        name = "yahoo-hist-%s.json" % sym if source == "yahoo" else "stooq-hist-%s.csv" % sym
        path = os.path.join(offline, name)
        if not os.path.exists(path):
            raise BacktestError("no offline history file %s" % path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    else:
        text = fetch(yahoo_hist_url(sym, start, end) if source == "yahoo"
                     else stooq_hist_url(sym, start, end))
    rows = parse_yahoo_hist(text, sym) if source == "yahoo" else parse_stooq_hist(text, sym)
    return [r for r in rows if start <= r[0] <= end]


def write_history(folder, sym, rows):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "%s.csv" % sym.upper())
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "close", "adjclose"])
        for day, c, a in rows:
            w.writerow([day.isoformat(), "%.6f" % c, "%.6f" % a])
    return path


def covers(folder, sym, start, end, slack=7):
    """Does the saved history reach from start to end (within a week)?

    A file from an earlier, shorter download is fetched again rather than
    letting a backtest quietly start late. A ticker whose history begins later
    than start (a newer listing) is refetched once each time, which is cheap."""
    series = read_history(folder, sym)
    if not series:
        return False
    first, last = min(series), max(series)
    return first <= start + _dt.timedelta(days=slack) and last >= min(end, _dt.date.today()) - \
        _dt.timedelta(days=slack)


def read_history(folder, sym, adjusted=True):
    """{date: price} from trader/history/<SYM>.csv, or None if there is no file."""
    path = os.path.join(folder, "%s.csv" % sym.upper())
    if not os.path.exists(path):
        return None
    out = {}
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            v = r.get("adjclose") if adjusted and r.get("adjclose") else r.get("close")
            try:
                out[d(r["date"])] = float(v)
            except (TypeError, ValueError):
                continue
    return out


def load_alpaca():
    if not os.path.exists(ALPACA):
        raise BacktestError("trader-alerts is not installed next to trader-backtest (%s)" % ALPACA)
    spec = importlib.util.spec_from_file_location("trader_alpaca", ALPACA)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def source_order(source, offline=None):
    """auto: Alpaca when its keys are set (or its offline files exist), then Yahoo, then Stooq."""
    if source != "auto":
        return [source]
    has = False
    try:
        al = load_alpaca()
        has = bool(al.keys()) or bool(offline and glob.glob(os.path.join(offline, "alpaca-bars-*.json")))
    except BacktestError:
        pass
    return (["alpaca"] if has else []) + ["yahoo", "stooq"]


def fetch_histories(tickers, start, end, source="auto", offline=None, feed="sip", pause=PAUSE,
                    on_got=None, log=None, every=50):
    """{SYM: rows} for every ticker some source has, {SYM: [why]} for the rest, and notes.

    on_got(ticker, rows, source) runs as each ticker arrives, so a long download
    can save as it goes; log(message) gets a progress line every `every` tickers."""
    got, why, notes = {}, {}, []
    left = [t.upper() for t in tickers]

    def keep(t, rows, src):
        got[t] = (rows, src)
        if on_got:
            on_got(t, rows, src)
    for src in source_order(source, offline):
        if not left:
            break
        if src == "alpaca":
            al = load_alpaca()
            try:
                hist = al.history(left, start, end, al.Client(offline=offline), feed, notes)
            except al.AlpacaError as exc:
                hist = {}
                for t in left:
                    why.setdefault(t, []).append("alpaca: %s" % exc)
            for t, rows in hist.items():
                rows = [r for r in rows if start <= r[0] <= end]
                if rows:
                    keep(t, rows, "alpaca")
            for t in left:
                if t not in got and not why.get(t):
                    why.setdefault(t, []).append("alpaca: no bars")
        else:
            for i, t in enumerate(left):
                if i and pause and not offline:
                    time.sleep(pause)
                try:
                    keep(t, download_history(t, start, end, src, offline), src)
                except BacktestError as exc:
                    why.setdefault(t, []).append("%s: %s" % (src, exc))
                except (ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
                    # one odd reply must not end a download of thousands
                    why.setdefault(t, []).append("%s: could not read the reply (%s)" % (src, exc))
                if log and every and (i + 1) % every == 0:
                    log("%s: %d of %d tried, %d saved so far" % (src, i + 1, len(left), len(got)))
        left = [t for t in left if t not in got]
    return got, {t: why.get(t, []) for t in left}, notes


# ---------------------------------------------------------------- signals

def load_edgar13f():
    if not os.path.exists(COPYCAT):
        raise BacktestError("trader-copycat is not installed next to trader-backtest (%s)" % COPYCAT)
    spec = importlib.util.spec_from_file_location("trader_edgar13f", COPYCAT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def signals_13f(cik, quarters=8, top=None, min_pct=0.0, combine=True, user_agent=None,
                config="trader/config.json", offline=None, tickers=None,
                map_path="trader/tickers.json"):
    """One snapshot per 13F-HR quarter, oldest first."""
    e = load_edgar13f()
    ua = e.user_agent(user_agent, config)
    if not ua and not offline:
        raise BacktestError(e.UA_HELP)
    fetcher = e.Fetcher(ua, offline=offline)
    try:
        sub = fetcher.get_json(e.SUBMISSIONS % e.cik10(cik))
        filings = e.list_filings(sub)
        periods = sorted({f["period"] for f in filings if f["form"] == "13F-HR"}, reverse=True)
        if not periods:
            raise BacktestError("CIK %s has no 13F-HR filings" % cik)
        index = e.ticker_index(fetcher, tickers)
        overrides = e.load_overrides([e.CLASSES, map_path])
        snaps, notes = [], []
        for period in periods[:quarters]:
            try:
                meta, rows, _ = e.load_quarter(fetcher, cik, period=period)
            except e.EdgarError as exc:
                notes.append("%s skipped: %s" % (period, exc))
                continue
            positions, _total = e.build(meta, rows, index, overrides, combine=combine)
            try:
                weights, skipped = e.copy_weights(positions, top=top, min_pct=min_pct)
            except e.EdgarError:
                # e.g. a quarter of only puts and calls: a long-only copier holds cash
                weights, skipped = [], positions
                notes.append("%s: no stock to copy (only options or unmatched tickers); "
                             "the copy holds cash this quarter." % period)
            snaps.append({"actual": meta["period"], "public": meta["filed"],
                          "accession": meta["accession"],
                          "targets": {w["ticker"].upper(): w["weight"] for w in weights},
                          "skipped": len(skipped)})
            notes.extend("%s: %s" % (period, n) for n in meta.get("notes", []))
    except e.EdgarError as exc:
        raise BacktestError(str(exc))
    snaps.sort(key=lambda s: s["public"])
    return {"kind": "snapshots", "source": "13f", "filer": sub.get("name"), "cik": e.cik10(cik),
            "top": top, "signals": snaps, "notes": notes}


def signals_pelosi(reports, members=None, stocks_only=True):
    """Buy and sell events from ptr.py --json reports (one report or a list)."""
    flat = []
    for rep in reports:
        flat.extend(rep if isinstance(rep, list) else [rep])
    members = [m.lower() for m in (members or [])]
    events, skipped = [], 0
    # an amendment restates its original report: a trade counts once, at its first public date
    seen = {}
    for rep in sorted(flat, key=lambda x: (x.get("filed") or "", str(x.get("doc_id")))):
        who = rep.get("name") or rep.get("member") or "?"
        if members and not any(m in who.lower() for m in members):
            continue
        filed = rep.get("filed")
        rows = []
        for r in rep.get("rows", []):
            opt = r.get("option") or {}
            k = (re.sub(r"[^a-z]", "", who.lower().replace("hon.", "").replace("sen.", "")),
                 (r.get("ticker") or "").upper(), r.get("date"), r.get("type"), r.get("amount"),
                 r.get("owner"), opt.get("kind"), opt.get("strike"), opt.get("expires"))
            if k in seen and seen[k] != rep.get("doc_id"):
                skipped += 1
                continue
            seen[k] = rep.get("doc_id")
            rows.append(r)
        for r in rows:
            kind = {"P": "buy", "S": "sell"}.get(r.get("type"))  # partial sales: kept
            opt = r.get("option")
            is_opt = bool(opt) or r.get("asset_type") == "OP"
            if is_opt and not stocks_only:
                # a bought call joins the portfolio like the stock; puts, exercises and
                # option sales cannot be copied by a long-only portfolio
                if not (r.get("type") == "P" and opt and opt.get("kind") == "call"
                        and not opt.get("exercised")):
                    skipped += 1
                    continue
            elif is_opt or r.get("asset_type") not in (None, "ST"):
                skipped += 1
                continue
            if not kind or not r.get("ticker") or not r.get("date") or not filed:
                skipped += 1
                continue
            events.append({"actual": r["date"], "public": filed, "ticker": r["ticker"].upper(),
                           "side": kind, "member": who, "amount_low": r.get("amount_low"),
                           "doc_id": rep.get("doc_id")})
    events.sort(key=lambda ev: (ev["public"], ev["actual"], ev["ticker"]))
    return {"kind": "events", "source": "pelosi", "signals": events,
            "notes": ["%d rows skipped (repeats in amendments, partial sales, exchanges, options, "
                      "non-stock assets or no ticker)" % skipped]
            if skipped else []}


def signal_tickers(sig):
    if sig["kind"] == "snapshots":
        return sorted({t for s in sig["signals"] for t in s["targets"]})
    return sorted({ev["ticker"] for ev in sig["signals"]})


def events_to_snapshots(events, at="public", hold_days=HOLD_DAYS):
    """Equal weight across every stock bought and not yet sold.

    A stock with no disclosed sale is sold hold_days after it was bought."""
    evs = sorted(events, key=lambda ev: (ev[at], ev["ticker"]))
    by_day = {}
    for ev in evs:
        by_day.setdefault(d(ev[at]), []).append(ev)
    pending = sorted(by_day)
    out, held = [], {}
    while pending or held:
        expiry = min((since + _dt.timedelta(days=hold_days + 1) for since in held.values()),
                     default=None)
        if pending and (expiry is None or pending[0] <= expiry):
            today = pending.pop(0)
        else:
            today = expiry
        for t, since in list(held.items()):
            if (today - since).days > hold_days:
                del held[t]
        for ev in by_day.get(today, []):
            if ev["side"] == "buy":
                held.setdefault(ev["ticker"], today)
            else:
                held.pop(ev["ticker"], None)
        w = 100.0 / len(held) if held else 0.0
        out.append({at: today.isoformat(), "targets": {t: w for t in sorted(held)}})
    return out


# ---------------------------------------------------------------- the engine

def trading_index(calendar, day, lag):
    """Index of the first trading day strictly after `day`, plus lag-1 more days.

    lag 1 = the next trading day after the date (a filing can post after the close)."""
    lo, hi = 0, len(calendar)
    while lo < hi:
        mid = (lo + hi) // 2
        if calendar[mid] <= day:
            lo = mid + 1
        else:
            hi = mid
    i = lo + max(lag, 1) - 1
    return i if i < len(calendar) else None


def price_on(series, day):
    """Close on `day`, else the last close before it (None if there is none)."""
    if series is None:
        return None
    if day in series:
        return series[day]
    best = None
    for k in series:
        if k <= day and (best is None or k > best):
            best = k
    return series[best] if best is not None else None


def simulate(snapshots, history, calendar, at="public", cash=10000.0, cost_bps=5.0,
             lag=1, cash_pct=0.0, start=None, end=None):
    """Run the strategy. Returns (curve [(date, value)], trades, notes)."""
    notes, trades = [], []
    plan = {}
    for s in snapshots:
        i = trading_index(calendar, d(s[at]), lag)
        if i is None:
            notes.append("Signal on %s is after the last price; not traded." % s[at])
            continue
        plan[calendar[i]] = s  # a later signal on the same day wins
    if not plan:
        raise BacktestError("no signal falls inside the price history")
    first = min(plan)
    if start:
        # begin at start, holding whatever the latest signal before it said
        sday = calendar[trading_index(calendar, d(start), 0) or 0] if d(start) not in calendar \
            else d(start)
        before = [k for k in plan if k <= sday]
        if before:
            plan[sday] = plan[max(before)]
            for k in before:
                if k != sday:
                    del plan[k]
        first = min(plan)
    last = d(end) if end else calendar[-1]
    days = [c for c in calendar if first <= c <= last]
    if not days:
        raise BacktestError("no trading days between %s and %s" % (first, last))
    ends = {t: max(h) for t, h in history.items() if h}
    shares, money, curve = {}, float(cash), []
    missing_warned = set()
    for day in days:
        if day in plan:
            s = plan[day]
            targets = {}
            for t, w in s["targets"].items():
                if price_on(history.get(t), day) is None or (day > ends[t] and t not in shares):
                    if (t, s[at]) not in missing_warned:
                        missing_warned.add((t, s[at]))
                        notes.append("%s: no price for %s, its weight was shared out." % (day, t))
                    continue
                targets[t] = float(w)
            total_w = sum(targets.values())
            value = money + sum(n * price_on(history[t], day) for t, n in shares.items())
            invest = value * (1 - cash_pct / 100.0) / (1 + cost_bps / 10000.0)  # leave room for costs
            want = {t: invest * w / total_w for t, w in targets.items()} if total_w > 0 else {}
            # sells first, then buys
            for t in sorted(set(shares) | set(want), key=lambda t: (t in want, t)):
                p = price_on(history[t], day)
                have = shares.get(t, 0.0) * p
                delta = want.get(t, 0.0) - have
                if abs(delta) < 0.01:
                    continue
                cost = abs(delta) * cost_bps / 10000.0
                money -= delta + cost
                shares[t] = shares.get(t, 0.0) + delta / p
                if shares[t] * p < 0.01:
                    shares.pop(t)
                trades.append({"date": day.isoformat(), "ticker": t,
                               "side": "buy" if delta > 0 else "sell",
                               "usd": round(abs(delta), 2), "price": round(p, 4),
                               "cost": round(cost, 2)})
        value = money + sum(n * price_on(history[t], day) for t, n in shares.items())
        curve.append((day, value))
    for t in shares:
        if ends.get(t) and ends[t] < last:
            notes.append("%s price history ends on %s; held at that price after." % (t, ends[t]))
    return curve, trades, notes


def typical_open(events, at="public", hold_days=HOLD_DAYS):
    """How many stocks the equal-weight version holds on an average day (at least 1).

    The default --slots for --no-rebalance. It looks at the whole period, so it
    is a sizing choice made with hindsight; give --slots N to fix it up front."""
    snaps = events_to_snapshots(events, at=at, hold_days=hold_days)
    total = days = 0
    for s, nxt in zip(snaps, snaps[1:]):
        span = (d(nxt[at]) - d(s[at])).days
        total += len(s["targets"]) * span
        days += span
    return max(1, int(math.ceil(total / float(days)))) if days else 1


def simulate_events(events, history, calendar, at="public", cash=10000.0, cost_bps=5.0, lag=1,
                    cash_pct=0.0, start=None, end=None, hold_days=HOLD_DAYS, slots=20):
    """Buy and hold each event without rebalancing. Returns (curve, trades, notes).

    Each buy spends one slice: (value of the portfolio that morning) x
    (1 - cash_pct) / slots, or the cash left if that is less. A buy that would
    get under half a slice is skipped. A stock already held is not added to. A
    position is never trimmed: it is sold whole on a disclosed sale or on the
    trading day after hold_days, at that day's close."""
    notes, trades = [], []
    buys, sells = {}, {}
    late = 0
    for ev in sorted(events, key=lambda e: (e[at], e["ticker"])):
        i = trading_index(calendar, d(ev[at]), lag)
        if i is None:
            late += 1
            continue
        (buys if ev["side"] == "buy" else sells).setdefault(calendar[i], []).append(ev)
    if late:
        notes.append("%d event(s) fall after the last price; not traded." % late)
    if not buys:
        raise BacktestError("no buy falls inside the price history")
    first = min(buys)
    if start:
        sday = d(start)
        early = sum(len(v) for k, v in buys.items() if k < sday)
        if early:
            notes.append("%d buy(s) before %s not traded: this mode starts with cash." % (early, start))
        first = sday
    last = d(end) if end else calendar[-1]
    days = [c for c in calendar if first <= c <= last]
    if not days:
        raise BacktestError("no trading days between %s and %s" % (first, last))
    ends = {t: max(h) for t, h in history.items() if h}
    rate = cost_bps / 10000.0
    shares, money, curve = {}, float(cash), []
    expiry = {}  # ticker -> trading day it is sold if no sale is disclosed
    skipped_cash, skipped_price, repeats = [], 0, 0

    def value_on(day):
        return money + sum(n * price_on(history[t], day) for t, n in shares.items())

    def sell(t, day):
        nonlocal money
        p = price_on(history[t], day)
        usd = shares.pop(t) * p
        cost = usd * rate
        money += usd - cost
        expiry.pop(t, None)
        trades.append({"date": day.isoformat(), "ticker": t, "side": "sell", "usd": round(usd, 2),
                       "price": round(p, 4), "cost": round(cost, 2)})

    for day in days:
        # sells first: disclosed sales, then positions past their hold
        for ev in sells.get(day, []):
            if ev["ticker"] in shares:
                sell(ev["ticker"], day)
        for t in sorted(t for t, e in expiry.items() if e <= day):
            sell(t, day)
        todays = buys.get(day, [])
        if todays:
            slice_usd = value_on(day) * (1 - cash_pct / 100.0) / slots
            for ev in todays:
                t = ev["ticker"]
                if t in shares:
                    repeats += 1
                    continue
                p = price_on(history.get(t), day)
                if p is None or day > ends[t]:
                    skipped_price += 1
                    continue
                usd = min(slice_usd, money / (1 + rate))
                if usd < slice_usd / 2:
                    skipped_cash.append((day, t))
                    continue
                cost = usd * rate
                money -= usd + cost
                shares[t] = usd / p
                gone = d(ev[at]) + _dt.timedelta(days=hold_days + 1)
                j = trading_index(calendar, gone, lag)
                expiry[t] = calendar[j] if j is not None else _dt.date.max
                trades.append({"date": day.isoformat(), "ticker": t, "side": "buy",
                               "usd": round(usd, 2), "price": round(p, 4), "cost": round(cost, 2)})
        curve.append((day, value_on(day)))
    nbuys = sum(1 for t in trades if t["side"] == "buy")
    notes.append("No rebalancing: %d buys of 1/%d of the portfolio each, %d sells; %d still held "
                 "at the end." % (nbuys, slots, len(trades) - nbuys, len(shares)))
    if skipped_cash:
        notes.append("%d buy(s) skipped for want of cash (all %d slots full), first %s %s, "
                     "last %s %s. Raise --slots to take more of them." % (
                         len(skipped_cash), slots, skipped_cash[0][0], skipped_cash[0][1],
                         skipped_cash[-1][0], skipped_cash[-1][1]))
    if skipped_price:
        notes.append("%d buy(s) skipped: no price for the stock that day." % skipped_price)
    if repeats:
        notes.append("%d buy(s) of a stock already held were ignored (no adding)." % repeats)
    for t in shares:
        if ends.get(t) and ends[t] < last:
            notes.append("%s price history ends on %s; held at that price after." % (t, ends[t]))
    return curve, trades, notes


def hold(series, calendar_days, cash):
    """Buy and hold one ticker over the same days."""
    p0 = price_on(series, calendar_days[0])
    if not p0:
        raise BacktestError("benchmark has no price on %s" % calendar_days[0])
    n = cash / p0
    return [(day, n * price_on(series, day)) for day in calendar_days]


def stats(curve):
    v0, v1 = curve[0][1], curve[-1][1]
    years = max((curve[-1][0] - curve[0][0]).days / 365.25, 1e-9)
    rets = [curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve)) if curve[i - 1][1]]
    mean = sum(rets) / len(rets) if rets else 0.0
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
    vol = math.sqrt(var) * math.sqrt(252)
    peak, mdd, mdd_day = v0, 0.0, curve[0][0]
    for day, v in curve:
        peak = max(peak, v)
        dd = v / peak - 1 if peak else 0.0
        if dd < mdd:
            mdd, mdd_day = dd, day
    total = v1 / v0 - 1
    cagr = (v1 / v0) ** (1 / years) - 1 if v0 > 0 and v1 > 0 and years >= 0.25 else None
    return {"start": curve[0][0].isoformat(), "end": curve[-1][0].isoformat(),
            "start_value": round(v0, 2), "end_value": round(v1, 2),
            "total_return_pct": round(100 * total, 2),
            "cagr_pct": round(100 * cagr, 2) if cagr is not None else None,
            "volatility_pct": round(100 * vol, 2),
            "sharpe": round(mean / math.sqrt(var) * math.sqrt(252), 2) if var > 0 else None,
            "max_drawdown_pct": round(100 * mdd, 2), "max_drawdown_on": mdd_day.isoformat()}


def run(sig, history_dir, at="public", cash=10000.0, cost_bps=5.0, lag=1, cash_pct=0.0,
        benchmark="SPY", start=None, end=None, hold_days=HOLD_DAYS, adjusted=True,
        rebalance=True, slots=None):
    bench = read_history(history_dir, benchmark, adjusted)
    if not bench:
        raise BacktestError("no price history for the benchmark %s in %s. Run: backtest.py "
                            "prices --signals FILE" % (benchmark, history_dir))
    calendar = sorted(bench)
    tickers = signal_tickers(sig)
    history = {t: read_history(history_dir, t, adjusted) for t in tickers}
    no_hist = sorted(t for t, h in history.items() if not h)
    if not rebalance:
        if sig["kind"] != "events":
            raise BacktestError("--no-rebalance is for event signals (Form 4, Congress); a 13F "
                                "snapshot is a whole portfolio and is always rebalanced to it")
        auto = not slots
        slots = slots or typical_open(sig["signals"], at=at, hold_days=hold_days)
        curve, trades, notes = simulate_events(sig["signals"], history, calendar, at=at, cash=cash,
                                               cost_bps=cost_bps, lag=lag, cash_pct=cash_pct,
                                               start=start, end=end, hold_days=hold_days,
                                               slots=slots)
        if auto:
            notes.insert(0, "--slots auto: %d, the number of stocks the equal-weight version holds "
                            "on an average day (chosen with hindsight)." % slots)
    else:
        snaps = (sig["signals"] if sig["kind"] == "snapshots"
                 else events_to_snapshots(sig["signals"], at=at, hold_days=hold_days))
        curve, trades, notes = simulate(snaps, history, calendar, at=at, cash=cash,
                                        cost_bps=cost_bps, lag=lag, cash_pct=cash_pct,
                                        start=start, end=end)
    days = [c for c, _ in curve]
    bcurve = hold(bench, days, cash)
    s, b = stats(curve), stats(bcurve)
    out = {"source": sig.get("source"), "filer": sig.get("filer"), "at": at, "lag_days": lag,
           "cost_bps": cost_bps, "cash_pct": cash_pct, "benchmark": benchmark, "start_cash": cash,
           "rebalance": rebalance, "slots": None if rebalance else slots,
           "strategy": s, "benchmark_stats": b,
           "excess_return_pct": round(s["total_return_pct"] - b["total_return_pct"], 2),
           "beat_benchmark": s["end_value"] > b["end_value"],
           "trades": len(trades), "costs_usd": round(sum(t["cost"] for t in trades), 2),
           "turnover_usd": round(sum(t["usd"] for t in trades), 2),
           "no_history": no_hist, "notes": sig.get("notes", []) + notes, "caveats": CAVEATS,
           "trade_log": trades,
           "curve": [(c.isoformat(), round(v, 2)) for c, v in curve],
           "benchmark_curve": [(c.isoformat(), round(v, 2)) for c, v in bcurve]}
    return out


def compare(sig, history_dir, **kw):
    """The realistic run and the hindsight run side by side."""
    kw.pop("at", None)
    real = run(sig, history_dir, at="public", **kw)
    ideal = run(sig, history_dir, at="actual", **kw)
    real["hindsight"] = {"total_return_pct": ideal["strategy"]["total_return_pct"],
                         "start": ideal["strategy"]["start"],
                         "delay_cost_pct": round(ideal["strategy"]["total_return_pct"]
                                                 - real["strategy"]["total_return_pct"], 2)}
    return real


def _rank(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2.0 + 1
        i = j + 1
    return ranks


def spearman(a, b):
    """Rank correlation: +1 the same order, 0 unrelated, -1 reversed."""
    if len(a) < 3:
        return None
    ra, rb = _rank(a), _rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return round(cov / (va * vb), 2) if va and vb else None


def blend(curves):
    """Equal money in each curve at the start, each left to run: one combined curve."""
    days = sorted(set.intersection(*[set(d for d, _ in c) for c in curves]))
    if not days:
        raise BacktestError("the picks share no trading days")
    normed = []
    for c in curves:
        m = dict(c)
        normed.append({d: m[d] / m[days[0]] for d in days})
    return [(d, sum(n[d] for n in normed) / len(normed)) for d in days]


METRICS = {"excess": lambda r: r["excess_return_pct"],
           "sharpe": lambda r: r["strategy"]["sharpe"] if r["strategy"]["sharpe"] is not None else -9,
           "return": lambda r: r["strategy"]["total_return_pct"]}


def forward(named, history_dir, split, start=None, end=None, top=3, metric="excess", **kw):
    """Rank every strategy on [start, split), pick the best `top`, test them on [split, end].

    The test period is never used to choose, so the result is what a person
    choosing at `split` could really have had."""
    split_d = d(split)
    before = (split_d - _dt.timedelta(days=1)).isoformat()
    rows, notes = [], []
    for name, sig in named:
        try:
            form = run(sig, history_dir, start=start, end=before, **kw)
            test = run(sig, history_dir, start=split, end=end, **kw)
        except BacktestError as exc:
            notes.append("%s left out: %s" % (name, exc))
            continue
        if d(test["strategy"]["start"]) > split_d + _dt.timedelta(days=10):
            notes.append("%s left out: no signal before %s to hold from the split" % (name, split))
            continue
        rows.append({"name": name, "form": form, "test": test,
                     "form_metric": METRICS[metric](form), "test_excess": test["excess_return_pct"]})
    if len(rows) < 2:
        raise BacktestError("fewer than two strategies have data on both sides of %s" % split)
    rows.sort(key=lambda r: -r["form_metric"])
    k = min(top, len(rows) // 2) or 1

    def group(rs):
        curve = blend([[(d(x), v) for x, v in r["test"]["curve"]] for r in rs])
        bench = blend([[(d(x), v) for x, v in rs[0]["test"]["benchmark_curve"]]])
        s, b = stats(curve), stats(bench)
        return {"names": [r["name"] for r in rs], "test": s, "benchmark": b,
                "excess_return_pct": round(s["total_return_pct"] - b["total_return_pct"], 2)}
    return {"split": split, "metric": metric, "top": k,
            "table": [{"name": r["name"], "form_metric": round(r["form_metric"], 2),
                       "form_excess_pct": r["form"]["excess_return_pct"],
                       "form_start": r["form"]["strategy"]["start"],
                       "test_excess_pct": r["test_excess"],
                       "test_return_pct": r["test"]["strategy"]["total_return_pct"],
                       "test_worst_drop_pct": r["test"]["strategy"]["max_drawdown_pct"]}
                      for r in rows],
            "picked": group(rows[:k]), "bottom": group(rows[-k:]), "everyone": group(rows),
            "rank_correlation": spearman([r["form_metric"] for r in rows],
                                         [r["test_excess"] for r in rows]),
            "notes": notes}


def render_forward(f):
    out = ["Ranked on %s before %s, then tested on %s onward (never used to choose)." % (
        {"excess": "return beyond SPY", "sharpe": "Sharpe", "return": "return"}[f["metric"]],
        f["split"], f["split"]), "",
        "%-42s %12s %12s %10s %9s" % ("strategy (best first, by the ranking period)", "rank period",
                                      "test vs SPY", "test", "test drop")]
    for i, r in enumerate(f["table"]):
        mark = "*" if i < f["top"] else " "
        out.append("%s %-40s %+11.2f %+11.2f%% %+9.1f%% %8.1f%%" % (
            mark, r["name"][:40], r["form_metric"], r["test_excess_pct"], r["test_return_pct"],
            r["test_worst_drop_pct"]))
    out.append("")
    for label, g in (("Top %d picked" % f["top"], f["picked"]), ("Bottom %d" % f["top"], f["bottom"]),
                     ("All %d together" % len(f["table"]), f["everyone"])):
        out.append("%-16s %+8.2f%% vs SPY %+8.2f%% (%s points), worst drop %.1f%%" % (
            label + ":", g["test"]["total_return_pct"], g["benchmark"]["total_return_pct"],
            "%+.2f" % g["excess_return_pct"], g["test"]["max_drawdown_pct"]))
    rc = f["rank_correlation"]
    out.append("")
    if rc is None:
        out.append("Too few strategies to say whether the ranking carried over.")
    else:
        out.append("Did the ranking carry over? Rank correlation %+.2f (+1 same order, 0 none, "
                   "-1 reversed). %s" % (rc, "Some persistence." if rc >= 0.3 else
                                         "Little or none: past winners were not reliably future "
                                         "winners." if rc > -0.3 else "Reversed: past winners lagged."))
    if f["notes"]:
        out += ["", "Notes:"] + ["  - " + n for n in f["notes"]]
    out += ["", "Read this first:"] + ["  - " + c for c in CAVEATS]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- output

def _pct(v):
    return "n/a" if v is None else "%+.2f%%" % v


def render(r):
    s, b = r["strategy"], r["benchmark_stats"]
    who = r.get("filer") or r.get("source") or "strategy"
    out = ["Backtest: copy %s, trading %s the %s date, vs holding %s" % (
        who, "%d trading day(s) after" % r["lag_days"], r["at"], r["benchmark"]),
        "%s to %s, $%s start, %.0f bps per trade, %.0f%% kept in cash" % (
            s["start"], s["end"], "{:,.0f}".format(r.get("start_cash", s["start_value"])),
            r["cost_bps"], r["cash_pct"])] + (
        ["No rebalancing: each buy is 1/%d of the portfolio, held whole until sold" % r["slots"]]
        if r.get("rebalance") is False else []) + [
        "",
        "%-22s %14s %14s" % ("", "strategy", r["benchmark"]),
        "%-22s %14s %14s" % ("end value", "${:,.0f}".format(s["end_value"]),
                             "${:,.0f}".format(b["end_value"])),
        "%-22s %14s %14s" % ("total return", _pct(s["total_return_pct"]), _pct(b["total_return_pct"])),
        "%-22s %14s %14s" % ("per year (CAGR)", _pct(s["cagr_pct"]), _pct(b["cagr_pct"])),
        "%-22s %14s %14s" % ("volatility (yearly)", "%.2f%%" % s["volatility_pct"],
                             "%.2f%%" % b["volatility_pct"]),
        "%-22s %14s %14s" % ("Sharpe (no risk-free)", s["sharpe"] if s["sharpe"] is not None else "n/a",
                             b["sharpe"] if b["sharpe"] is not None else "n/a"),
        "%-22s %14s %14s" % ("worst drop", "%.2f%%" % s["max_drawdown_pct"],
                             "%.2f%%" % b["max_drawdown_pct"]),
        "",
        "%s %s by %.2f points. %d trades, $%s traded, $%s in costs." % (
            "Beat" if r["beat_benchmark"] else "Lagged", r["benchmark"], abs(r["excess_return_pct"]),
            r["trades"], "{:,.0f}".format(r["turnover_usd"]), "{:,.2f}".format(r["costs_usd"]))]
    if r.get("hindsight"):
        h = r["hindsight"]
        out.append("With no disclosure delay (impossible in practice) it would have returned %s: "
                   "the delay cost %.2f points." % (_pct(h["total_return_pct"]), h["delay_cost_pct"]))
    if r["no_history"]:
        out.append("No price history, dropped: %s." % ", ".join(r["no_history"]))
    if r["notes"]:
        out += ["", "Notes:"] + ["  - " + n for n in r["notes"][:20]]
        if len(r["notes"]) > 20:
            out.append("  ... %d more (see --json)" % (len(r["notes"]) - 20))
    out += ["", "Read this first:"] + ["  - " + c for c in r["caveats"]]
    return "\n".join(out) + "\n"


def _write_json(path, doc):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- CLI

def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("signals-13f", help="dated target portfolios from a filer's past 13Fs")
    p.add_argument("cik")
    p.add_argument("--quarters", type=int, default=8)
    p.add_argument("--top", type=int, help="copy only the N biggest positions each quarter")
    p.add_argument("--min-pct", type=float, default=0.0)
    p.add_argument("--separate", action="store_true", help="keep share classes apart")
    p.add_argument("--user-agent")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--tickers", metavar="FILE", help="company_tickers.json to use")
    p.add_argument("--map", default="trader/tickers.json")
    p.add_argument("--offline", metavar="DIR")
    p.add_argument("--out", default="trader/backtest/signals.json")

    p = sub.add_parser("signals-pelosi", help="buy and sell events from PTR reports")
    p.add_argument("reports", nargs="+", help="ptr.py --json output files (globs are fine)")
    p.add_argument("--member", action="append", help="only this member (repeatable)")
    p.add_argument("--with-options", action="store_true",
                   help="bought calls join as the stock (puts and exercises stay out)")
    p.add_argument("--out", default="trader/backtest/signals.json")

    p = sub.add_parser("prices", help="download daily price history into trader/history/")
    p.add_argument("tickers", nargs="*")
    p.add_argument("--signals", help="every ticker in this signals file")
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--start", help="YYYY-MM-DD (default: 30 days before the first signal)")
    p.add_argument("--end", help="YYYY-MM-DD (default: today)")
    p.add_argument("--source", choices=["auto", "alpaca", "yahoo", "stooq"], default="auto",
                   help="auto (default): Alpaca if its keys are set, then Yahoo, then Stooq")
    p.add_argument("--feed", choices=["sip", "iex"], default="sip", help="Alpaca feed (default sip)")
    p.add_argument("--history", default="trader/history")
    p.add_argument("--refresh", action="store_true", help="download even if a file exists")
    p.add_argument("--missing-only", action="store_true",
                   help="download only tickers with no file yet, so a long job resumed in rounds "
                        "does not refetch stocks that listed late or were delisted")
    p.add_argument("--offline", metavar="DIR")

    p = sub.add_parser("forward", help="rank strategies on one period, test the best on the next")
    p.add_argument("signals", nargs="+", help="signals files (globs are fine)")
    p.add_argument("--split", required=True, help="YYYY-MM-DD: rank before it, test from it")
    p.add_argument("--start", help="start of the ranking period (default: each one's first signal)")
    p.add_argument("--end")
    p.add_argument("--top", type=int, default=3)
    p.add_argument("--metric", choices=sorted(METRICS), default="excess")
    p.add_argument("--cost-bps", type=float, default=5.0)
    p.add_argument("--lag", type=int, default=1)
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--history", default="trader/history")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("run", help="replay the signals and compare with the benchmark")
    p.add_argument("signals")
    p.add_argument("--at", choices=["public", "actual", "both"], default="both",
                   help="trade after the public date, the actual date, or show both (default)")
    p.add_argument("--cash", type=float, default=10000.0, help="starting money (default 10000)")
    p.add_argument("--cost-bps", type=float, default=5.0, help="cost per trade in bps (default 5)")
    p.add_argument("--lag", type=int, default=1, help="trading days after the date (default 1)")
    p.add_argument("--cash-pct", type=float, default=0.0, help="percent kept in cash")
    p.add_argument("--hold-days", type=int, default=HOLD_DAYS,
                   help="events only: sell after this many days if no sale is disclosed")
    p.add_argument("--no-rebalance", action="store_true",
                   help="events only: each buy takes one slice of the portfolio and is held "
                        "untouched until sold; nothing is trimmed or topped up")
    p.add_argument("--slots", type=int,
                   help="with --no-rebalance: each buy is 1/SLOTS of the portfolio's value "
                        "(default: the average number of stocks the equal-weight run holds)")
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--unadjusted", action="store_true", help="use raw closes, not adjusted")
    p.add_argument("--history", default="trader/history")
    p.add_argument("--out", help="also write the full result (curves, trades) to this file")
    p.add_argument("--json", action="store_true")
    return ap


def main(argv=None):
    ap = _parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return _run(a)
    except BacktestError as exc:
        print("backtest: %s" % exc, file=sys.stderr)
        return 2


def _run(a):
    if a.cmd == "signals-13f":
        sig = signals_13f(a.cik, a.quarters, a.top, a.min_pct, not a.separate, a.user_agent,
                          a.config, a.offline, a.tickers, a.map)
        _write_json(a.out, sig)
        print("%d quarters of %s written to %s" % (len(sig["signals"]), sig["filer"], a.out))
        for s in sig["signals"]:
            print("  quarter %s, public %s: %d stocks" % (s["actual"], s["public"], len(s["targets"])))
        return 0
    if a.cmd == "signals-pelosi":
        paths = sorted({p for pat in a.reports for p in (glob.glob(pat) or [pat])})
        reports = [_read_json(p) for p in paths]
        sig = signals_pelosi(reports, a.member, stocks_only=not a.with_options)
        _write_json(a.out, sig)
        buys = sum(1 for e in sig["signals"] if e["side"] == "buy")
        print("%d events (%d buys, %d sells) from %d report file(s) written to %s" % (
            len(sig["signals"]), buys, len(sig["signals"]) - buys, len(paths), a.out))
        return 0
    if a.cmd == "prices":
        tickers = [t.upper() for t in a.tickers]
        first = None
        if a.signals:
            sig = _read_json(a.signals)
            tickers += signal_tickers(sig)
            dates = [s[k] for s in sig["signals"] for k in ("actual", "public") if s.get(k)]
            first = min(dates) if dates else None
        tickers = sorted(set(tickers + [a.benchmark.upper()]))
        start = d(a.start) if a.start else (d(first) - _dt.timedelta(days=30) if first else None)
        if not start:
            raise BacktestError("give --start or --signals")
        end = d(a.end) if a.end else _dt.date.today()
        if a.missing_only:
            need = [t for t in tickers if a.refresh or not read_history(a.history, t)]
        else:
            need = [t for t in tickers if a.refresh or not covers(a.history, t, start, end)]
        if len(need) < len(tickers):
            print("%d of %d tickers already have history; downloading %d" % (
                len(tickers) - len(need), len(tickers), len(need)), flush=True)
        used = {}

        def save(t, rows, src):  # each one as it arrives: a stopped run keeps what it got
            write_history(a.history, t, rows)
            used[src] = used.get(src, 0) + 1
        got, missing, notes = fetch_histories(need, start, end, a.source, a.offline, a.feed,
                                              on_got=save, log=lambda m: print(m, flush=True))
        ok = len(tickers) - len(missing)
        print("%d of %d tickers have history in %s (%s to %s)%s" % (
            ok, len(tickers), a.history, start, end,
            "; downloaded " + ", ".join("%d from %s" % (n, s) for s, n in sorted(used.items()))
            if used else ""))
        for n in notes:
            print("note: " + n)
        if missing:
            print("Missing (they will be dropped from the backtest): " + "; ".join(
                "%s (%s)" % (t, " / ".join(w) or "no data") for t, w in sorted(missing.items())))
        return 0 if ok else 1
    if a.cmd == "forward":
        paths = sorted({p for pat in a.signals for p in (glob.glob(pat) or [pat])})
        named = []
        for p in paths:
            sig = _read_json(p)
            named.append((sig.get("filer") or os.path.basename(p), sig))
        f = forward(named, a.history, a.split, a.start, a.end, a.top, a.metric,
                    cost_bps=a.cost_bps, lag=a.lag, benchmark=a.benchmark.upper())
        if a.json:
            print(json.dumps(f, indent=2))
        else:
            sys.stdout.write(render_forward(f))
        return 0
    if a.cmd == "run":
        sig = _read_json(a.signals)
        kw = dict(cash=a.cash, cost_bps=a.cost_bps, lag=a.lag, cash_pct=a.cash_pct,
                  benchmark=a.benchmark.upper(), start=a.start, end=a.end,
                  hold_days=a.hold_days, adjusted=not a.unadjusted,
                  rebalance=not a.no_rebalance, slots=a.slots)
        if a.slots is not None and a.slots < 1:
            raise BacktestError("--slots must be 1 or more")
        if a.slots is not None and not a.no_rebalance:
            raise BacktestError("--slots goes with --no-rebalance")
        r = compare(sig, a.history, **kw) if a.at == "both" else run(sig, a.history, at=a.at, **kw)
        if a.out:
            _write_json(a.out, r)
        if a.json:
            slim = {k: v for k, v in r.items() if k not in ("curve", "benchmark_curve", "trade_log")}
            print(json.dumps(slim, indent=2))
        else:
            sys.stdout.write(render(r))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
