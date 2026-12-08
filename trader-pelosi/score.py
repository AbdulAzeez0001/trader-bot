#!/usr/bin/env python3
"""Track records for members of Congress, for trader-pelosi. Standard library only.

Scores each member by what their disclosed stock trades did AFTER the report
was public (the only part a copier can get), against SPY over the same days.

    python3 score.py collect --year 2025 --year 2026        # save every PTR as JSON (needs pdftotext)
    python3 ../trader-backtest/backtest.py signals-pelosi "trader/pelosi/reports/*.json"
    python3 ../trader-backtest/backtest.py prices --signals trader/backtest/signals.json
    python3 score.py score                                  # the table, best first
    python3 score.py score --horizon 180 --until 2025-12-31 # score on the past only
    python3 score.py top --n 5                              # names for --member

How a trade is scored:
  - Bought at the close of the trading day after the report was filed
    (--lag), held --horizon calendar days (default 90).
  - Excess = the stock's return minus SPY's over exactly those days. For a
    sale (with --sales), the sign flips: a sale scores well if the stock then
    lagged SPY.
  - Options, exchanges, partial sales and rows without a ticker or a price
    history are left out, and counted.
  - A trade whose horizon runs past the price history is still open and
    not scored.

How a member is scored:
  - mean excess, median, hit rate (share of trades that beat SPY), and a
    t-statistic (mean / (sd / sqrt(n))).
  - score = mean excess * n / (n + 10): a few lucky trades cannot top the
    table. Grade "proven" needs at least --min-trades trades, a positive score
    and a t-statistic of 2 or more; "promising" is positive with t >= 1;
    "no edge" is the rest; "too few" is under --min-trades.

Honest limits:
  - Past trades do not predict future ones, and a ranked list of many members
    always has some lucky ones at the top. That is why the t-statistic and the
    shrinkage are there, and why --until exists: score on one period, then
    backtest the chosen members on the period after it.
  - Amounts are ranges; every trade counts the same here.
  - Not financial advice. Nothing here places an order.
"""

import argparse
import datetime as _dt
import glob
import importlib.util
import json
import math
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _load(path, name):
    if not os.path.exists(path):
        raise ScoreError("%s is not installed next to trader-pelosi" % os.path.basename(os.path.dirname(path)))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ScoreError(Exception):
    pass


SHRINK = 10
HORIZON = 90
MIN_TRADES = 5
SCORES = "trader/state/pelosi-scores.json"
REPORTS = "trader/pelosi/reports"
HONORIFICS = {"hon", "honorable", "mr", "mrs", "ms", "dr", "rep", "representative", "sen",
              "senator", "jr", "sr", "ii", "iii", "iv"}


def member_key(name):
    """'Hon. Nancy Pelosi', 'Nancy Pelosi', 'Pelosi, Nancy' -> 'pelosi nancy'."""
    name = (name or "").strip()
    if "," in name:
        last, first = [x.strip() for x in name.split(",", 1)]
        name = "%s %s" % (first, last)
    words = [w for w in re.sub(r"[^a-z\s'-]", " ", name.lower()).split()
             if w.strip(".'") not in HONORIFICS]
    if not words:
        return ""
    return "%s %s" % (words[-1], words[0]) if len(words) > 1 else words[0]


# ---------------------------------------------------------------- trades

def trades_from_reports(reports, sales=False):
    """Scorable rows (stock buys, and full sales if asked) plus a count of the rest."""
    out, skipped = [], 0
    for rep in reports:
        who, filed = rep.get("name"), rep.get("filed")
        for r in rep.get("rows", []):
            side = {"P": "buy", "S": "sell"}.get(r.get("type"))
            if (side is None or (side == "sell" and not sales) or not r.get("ticker")
                    or r.get("option") or r.get("asset_type") not in (None, "ST")
                    or not filed or not who):
                skipped += 1
                continue
            out.append({"member": who, "key": member_key(who), "ticker": r["ticker"].upper(),
                        "side": side, "traded": r.get("date"), "filed": filed,
                        "amount_low": r.get("amount_low"), "doc_id": rep.get("doc_id")})
    return out, skipped


def score_trade(t, history, bench, calendar, bt, horizon=HORIZON, lag=1):
    """Excess return after the filing, or (None, why)."""
    i = bt.trading_index(calendar, bt.d(t["filed"]), lag)
    series = history.get(t["ticker"])
    if i is None:
        return None, "open"
    entry = calendar[i]
    target = entry + _dt.timedelta(days=horizon)
    if target > calendar[-1]:
        return None, "open"
    exit_day = max(c for c in calendar if c <= target)
    if not series:
        return None, "no price"
    p0, p1 = series.get(entry), bt.price_on(series, exit_day)
    if not p0 or not p1 or max(series) < exit_day - _dt.timedelta(days=10):
        return None, "no price"
    b0, b1 = bench[entry], bt.price_on(bench, exit_day)
    stock, spy = p1 / p0 - 1, b1 / b0 - 1
    excess = stock - spy if t["side"] == "buy" else spy - stock
    return {"entry": entry.isoformat(), "exit": exit_day.isoformat(),
            "stock_pct": round(100 * stock, 2), "spy_pct": round(100 * spy, 2),
            "excess_pct": round(100 * excess, 2)}, None


def grade(n, score, t, min_trades=MIN_TRADES):
    if n < min_trades:
        return "too few"
    if score > 0 and t is not None and t >= 2:
        return "proven"
    if score > 0 and t is not None and t >= 1:
        return "promising"
    return "no edge"


def score_members(trades, history_dir, horizon=HORIZON, lag=1, until=None, benchmark="SPY",
                  min_trades=MIN_TRADES, shrink=SHRINK):
    bt = _load(os.path.join(ROOT, "trader-backtest", "backtest.py"), "trader_backtest")
    bench = bt.read_history(history_dir, benchmark)
    if not bench:
        raise ScoreError("no %s history in %s. Run backtest.py prices first." % (benchmark, history_dir))
    calendar = sorted(bench)
    history = {t: bt.read_history(history_dir, t) for t in {x["ticker"] for x in trades}}
    counts = {"open": 0, "no price": 0, "after --until": 0}
    by = {}
    for t in trades:
        if until and t["filed"] > until:
            counts["after --until"] += 1
            continue
        res, why = score_trade(t, history, bench, calendar, bt, horizon, lag)
        if res is None:
            counts[why] += 1
            continue
        m = by.setdefault(t["key"], {"member": t["member"], "trades": []})
        m["trades"].append(dict(t, **res))
    members = []
    for key, m in by.items():
        xs = [x["excess_pct"] for x in m["trades"]]
        n = len(xs)
        mean = sum(xs) / n
        sd = statistics.stdev(xs) if n > 1 else None
        t_stat = round(mean / (sd / math.sqrt(n)), 2) if sd else None
        score = round(mean * n / (n + shrink), 2)
        members.append({"key": key, "member": m["member"], "trades": n,
                        "buys": sum(1 for x in m["trades"] if x["side"] == "buy"),
                        "mean_excess_pct": round(mean, 2),
                        "median_excess_pct": round(statistics.median(xs), 2),
                        "hit_rate_pct": round(100.0 * sum(1 for x in xs if x > 0) / n, 1),
                        "t_stat": t_stat, "score": score,
                        "grade": grade(n, score, t_stat, min_trades),
                        "best": max(m["trades"], key=lambda x: x["excess_pct"]),
                        "worst": min(m["trades"], key=lambda x: x["excess_pct"]),
                        "last_filed": max(x["filed"] for x in m["trades"])})
    order = {"proven": 0, "promising": 1, "no edge": 2, "too few": 3}
    members.sort(key=lambda m: (order[m["grade"]], -m["score"]))
    return {"horizon_days": horizon, "lag_days": lag, "until": until, "benchmark": benchmark,
            "min_trades": min_trades, "scored_trades": sum(m["trades"] for m in members),
            "unscored": counts, "members": members,
            "as_of": calendar[-1].isoformat()}


# ---------------------------------------------------------------- use by ptr.py

def load_scores(path=SCORES):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return {m["key"]: m for m in doc.get("members", [])}


def track_record(scores, name):
    """One line for a member, or None if there are no scores."""
    if scores is None:
        return None
    m = scores.get(member_key(name))
    if not m:
        return "Track record: not scored yet (no past trades with prices)."
    return ("Track record: %s. %d scored trade(s), %+.2f points vs SPY on average after the filing, "
            "beat SPY %.0f%% of the time%s." % (
                m["grade"].upper(), m["trades"], m["mean_excess_pct"], m["hit_rate_pct"],
                ", t %.1f" % m["t_stat"] if m["t_stat"] is not None else ""))


# ---------------------------------------------------------------- collect

def collect(years, members=None, since=None, out_dir=REPORTS, offline_index=None,
            text_dir=None, pdf_dir="trader/state/ptr-pdfs", limit=None):
    ptr = _load(os.path.join(HERE, "ptr.py"), "trader_ptr")
    os.makedirs(out_dir, exist_ok=True)
    saved, have, unread = [], 0, []
    for year in years:
        rows = ptr.select(ptr.load_index(year, offline_index), members, "P", since)
        for r in rows[:limit] if limit else rows:
            path = os.path.join(out_dir, "%s.json" % r["doc_id"])
            if os.path.exists(path):
                have += 1
                continue
            try:
                if text_dir:
                    txt = os.path.join(text_dir, "%s.txt" % r["doc_id"])
                    if not os.path.exists(txt):
                        unread.append(r["doc_id"])
                        continue
                    with open(txt, encoding="utf-8", errors="replace") as fh:
                        report = ptr.parse_ptr_text(fh.read(), filed=r["filed"])
                else:
                    _pdf, report = ptr._fetch_and_read(r["doc_id"], r["year"], pdf_dir, r["filed"])
                    if report is None:
                        unread.append(r["doc_id"])
                        continue
            except ptr.PtrError as exc:
                unread.append("%s (%s)" % (r["doc_id"], exc))
                continue
            report.setdefault("name", r["name"])
            report["doc_id"] = r["doc_id"]
            report["filed"] = report.get("filed") or r["filed"]
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2)
                fh.write("\n")
            saved.append(r["doc_id"])
    return saved, have, unread


# ---------------------------------------------------------------- output

def render(res):
    out = ["Congress track records: stock trades held %d days from the day after each report "
           "was filed, vs %s (prices to %s)%s" % (
               res["horizon_days"], res["benchmark"], res["as_of"],
               ", trades filed on or before %s" % res["until"] if res["until"] else ""), "",
           "%-28s %-9s %6s %8s %8s %6s %6s %7s" % ("member", "grade", "trades", "mean", "median",
                                                  "hits", "t", "score")]
    for m in res["members"]:
        out.append("%-28s %-9s %6d %+7.2f%% %+7.2f%% %5.0f%% %6s %+7.2f" % (
            m["member"][:28], m["grade"], m["trades"], m["mean_excess_pct"],
            m["median_excess_pct"], m["hit_rate_pct"],
            "%.1f" % m["t_stat"] if m["t_stat"] is not None else "n/a", m["score"]))
    if not res["members"]:
        out.append("(no scorable trades: collect reports and download prices first)")
    u = res["unscored"]
    out += ["", "%d trades scored. Not scored: %d still open, %d without prices, %d after --until." % (
        res["scored_trades"], u["open"], u["no price"], u["after --until"]),
        "mean / median: points vs SPY per trade. hits: share that beat SPY. score: mean shrunk "
        "toward 0 for few trades. proven: t >= 2 with %d+ trades." % res["min_trades"],
        "", "Read this first:",
        "  - Rank enough members and some will look good by luck. Score on one period "
        "(--until), then backtest the chosen ones on the period after it.",
        "  - Amounts are ranges, so every trade counts the same here.",
        "  - Past trades do not predict future ones. Not financial advice. Nothing here "
        "places an order."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("collect", help="save PTRs as JSON reports for scoring")
    p.add_argument("--year", type=int, action="append", required=True)
    p.add_argument("--member", action="append")
    p.add_argument("--since")
    p.add_argument("--limit", type=int, help="at most this many new filings per year")
    p.add_argument("--out", default=REPORTS)
    p.add_argument("--pdf-dir", default="trader/state/ptr-pdfs")
    p.add_argument("--offline", metavar="FILE", help="a saved <YEAR>FD.zip or .xml")
    p.add_argument("--text-dir", metavar="DIR", help="read <DocID>.txt (pdftotext output) here")

    p = sub.add_parser("score", help="the track-record table")
    p.add_argument("reports", nargs="*", default=[os.path.join(REPORTS, "*.json")])
    p.add_argument("--history", default="trader/history")
    p.add_argument("--horizon", type=int, default=HORIZON, help="days held (default 90)")
    p.add_argument("--lag", type=int, default=1)
    p.add_argument("--until", help="only trades filed on or before this date")
    p.add_argument("--sales", action="store_true", help="also score full sales (sign flipped)")
    p.add_argument("--min-trades", type=int, default=MIN_TRADES)
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--out", default=SCORES, help="where ptr.py reads the scores (default %s)" % SCORES)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("top", help="member names, best first, for --member")
    p.add_argument("--n", type=int, default=5)
    p.add_argument("--scores", default=SCORES)
    p.add_argument("--grade", choices=["proven", "promising"], default="promising",
                   help="lowest grade to list (default promising)")
    return ap


def _read_reports(patterns):
    paths = sorted({p for pat in patterns for p in (glob.glob(pat) or ([pat] if os.path.exists(pat) else []))})
    reports = []
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
        reports.extend(doc if isinstance(doc, list) else [doc])
    return paths, reports


def main(argv=None):
    ap = _parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return _run(a)
    except ScoreError as exc:
        print("score: %s" % exc, file=sys.stderr)
        return 2


def _run(a):
    if a.cmd == "collect":
        saved, have, unread = collect(a.year, a.member, a.since, a.out, a.offline, a.text_dir,
                                      a.pdf_dir, a.limit)
        print("%d PTR(s) saved to %s, %d already there." % (len(saved), a.out, have))
        if unread:
            print("Not read (%d): %s. Without pdftotext, install poppler or have Claude read "
                  "the PDFs." % (len(unread), ", ".join(unread[:10]) + (" ..." if len(unread) > 10 else "")))
        return 0
    if a.cmd == "score":
        paths, reports = _read_reports(a.reports)
        if not reports:
            raise ScoreError("no reports found (%s). Run: score.py collect --year YYYY" % ", ".join(a.reports))
        trades, skipped = trades_from_reports(reports, a.sales)
        res = score_members(trades, a.history, a.horizon, a.lag, a.until, a.benchmark.upper(),
                            a.min_trades)
        res["reports"] = len(reports)
        res["rows_left_out"] = skipped
        if a.out:
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(res, fh, indent=2)
                fh.write("\n")
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            sys.stdout.write(render(res))
            print("(%d report(s); %d row(s) left out: options, exchanges, partial sales%s, no ticker)"
                  % (len(reports), skipped, "" if a.sales else ", sales"))
        return 0
    if a.cmd == "top":
        scores = load_scores(a.scores)
        if scores is None:
            raise ScoreError("no scores at %s. Run: score.py score" % a.scores)
        ok = ("proven",) if a.grade == "proven" else ("proven", "promising")
        best = [m for m in sorted(scores.values(), key=lambda m: -m["score"]) if m["grade"] in ok]
        for m in best[:a.n]:
            print(m["member"])
        if not best:
            print("No member is graded %s." % " or ".join(ok), file=sys.stderr)
            return 1
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
