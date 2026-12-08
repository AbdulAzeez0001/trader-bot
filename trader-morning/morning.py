#!/usr/bin/env python3
"""The morning brief for trader-morning. Standard library only.

Runs the other skills on your watchlist and puts what is NEW since the last
brief on one page: the market clock, prices, price alerts, news and 8-Ks,
insider trades (Form 4), Congress trades in your stocks, and X buzz when Grok
is set up. Each tool keeps its own memory, so an item shows once.

    python3 morning.py watch add NVDA AAPL TSLA    # trader/watchlist.json
    python3 morning.py watch list
    python3 morning.py watch remove TSLA
    python3 morning.py brief                       # the brief; saved to trader/briefs/<date>.md
    python3 morning.py brief --dry-run             # look without marking anything as seen

It reads; it never trades. Not financial advice.
"""

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = {
    "clock": os.path.join(ROOT, "trader-alerts", "alerts.py"),
    "alerts": os.path.join(ROOT, "trader-alerts", "alerts.py"),
    "news": os.path.join(ROOT, "trader-news", "news.py"),
    "form4": os.path.join(ROOT, "trader-copycat", "form4.py"),
    "ptr": os.path.join(ROOT, "trader-pelosi", "ptr.py"),
    "score": os.path.join(ROOT, "trader-pelosi", "score.py"),
    "x": os.path.join(ROOT, "trader-x", "xbuzz.py"),
}
WATCHLIST = "trader/watchlist.json"
MAX_NEWS = 4  # per ticker


class MorningError(Exception):
    pass


# ---------------------------------------------------------------- watchlist

def load_watchlist(path=WATCHLIST):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return []
    return [t.upper() for t in doc.get("tickers", [])]


def save_watchlist(tickers, path=WATCHLIST):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"tickers": tickers,
                   "note": "Watched, not owned. Owned positions go in trader/portfolio.json."},
                  fh, indent=2)
        fh.write("\n")


# ---------------------------------------------------------------- running the tools

def run_tool(name, args, timeout=600):
    """Run one skill's script; (exit code, parsed JSON or None, stderr)."""
    cmd = [sys.executable, TOOLS[name]] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, "timed out after %ds" % timeout
    try:
        data = json.loads(p.stdout) if p.stdout.strip() else None
    except ValueError:
        data = None
    return p.returncode, data, (p.stderr or "").strip()


def _err(stderr, fallback):
    lines = [l for l in (stderr or "").splitlines() if l.strip()]
    return lines[-1] if lines else fallback


def section_market(now):
    _, data, err = run_tool("clock", ["clock", "--json"] + (["--now", now] if now else []))
    if not data:
        return ["Market: could not read the clock (%s)." % _err(err, "no answer")]
    line = "NYSE %s, %s (New York %s)." % ("OPEN" if data["open"] else "closed", data["reason"],
                                          data["now_new_york"])
    if not data["open"] and data.get("next_open"):
        line += " Next open %s." % data["next_open"]
    return [line]


def section_prices(tickers):
    _, data, err = run_tool("alerts", ["quote"] + tickers + ["--json"])
    if not data or not data.get("quotes"):
        return ["Prices: unavailable (%s)." % _err(err, "no quotes")]
    out = []
    for t in tickers:
        q = data["quotes"].get(t)
        if not q:
            continue
        chg = ""
        if q.get("prev_close"):
            chg = " (%+.2f%% vs previous close)" % (100.0 * (q["price"] / q["prev_close"] - 1))
        out.append("%s $%.2f%s" % (t, q["price"], chg))
    return ["Prices (delayed, %s): %s." % (data["quotes"][next(iter(data["quotes"]))]["source"],
                                          "; ".join(out))]


def section_alerts(dry_run):
    if not os.path.isfile("trader/alerts.json"):
        return []
    args = ["check", "--json"] + (["--no-write"] if dry_run else [])
    _, data, err = run_tool("alerts", args)
    if data is None:
        return ["Price alerts: could not check (%s)." % _err(err, "no answer")]
    rings = data.get("rings") or []
    return ["ALERT: " + r["message"] for r in rings] or ["Price alerts: nothing hit."]


def section_news(tickers, dry_run):
    _, data, err = run_tool("news", ["--tickers"] + tickers + ["--json"] +
                            (["--dry-run"] if dry_run else []))
    if data is None:
        return ["News: could not check (%s)." % _err(err, "no answer")]
    items = data.get("items") or []
    if not items:
        return ["News: nothing new."]
    out = []
    for t in tickers:
        mine = [i for i in items if i.get("ticker") == t]
        filings = [i for i in mine if i.get("kind") != "headline"]
        heads = [i for i in mine if i.get("kind") == "headline"]
        for i in filings:  # SEC filings first: they are the company's own words
            out.append("%s FILING: %s %s" % (t, i["title"], i.get("link", "")))
        for i in heads[:MAX_NEWS]:
            out.append("%s: %s" % (t, i["title"]))
        if len(heads) > MAX_NEWS:
            out.append("%s: ... %d more headline(s)" % (t, len(heads) - MAX_NEWS))
    return out


def section_insiders(tickers, dry_run):
    _, data, err = run_tool("form4", ["watch"] + tickers + ["--json"] +
                            (["--dry-run"] if dry_run else []))
    if data is None:
        return ["Insiders: could not check (%s)." % _err(err, "no answer")]
    out = []
    for item in data.get("new") or []:
        for r in item.get("trades") or []:
            verb = "BOUGHT" if r["code"] == "P" else "SOLD"
            out.append("%s: %s (%s) %s $%s on %s%s" % (
                item["ticker"], r["insider"], r["role"], verb,
                "{:,.0f}".format(r["value"]) if r.get("value") else "?", r["date"],
                " (planned 10b5-1)" if r["code"] == "S" and r.get("planned") else ""))
        for c in item.get("clusters") or []:
            out.append("%s: CLUSTER BUY, %d insiders bought $%s between %s and %s" % (
                item["ticker"], len(c["insiders"]), "{:,.0f}".format(c["value"]), c["start"], c["end"]))
    return out or ["Insiders: no new open-market trades."]


def section_congress(tickers, dry_run):
    args = ["new", "--json", "--read", "--tickers"] + tickers + (["--dry-run"] if dry_run else [])
    _, data, err = run_tool("ptr", args, timeout=900)
    if data is None:
        return ["Congress: could not check (%s)." % _err(err, "no answer")]
    scores = None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("trader_pelosi_score", TOOLS["score"])
        sc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sc)
        scores = sc.load_scores()
    except Exception:  # scores are a bonus; the brief goes on without them
        sc = None
    new = data.get("new") or []
    out = []
    for rep in data.get("reports") or []:
        report = rep.get("report") or {}
        hits = [r for r in report.get("rows", []) if (r.get("ticker") or "").upper() in tickers]
        if not hits:
            continue
        who = report.get("name") or rep["filing"]["name"]
        for r in hits:
            what = r.get("type_name") or r.get("type")
            if r.get("option"):
                what += " %s options" % r["option"]["kind"]
            out.append("%s: %s, %s, %s, traded %s, filed %s" % (
                r["ticker"], who, what, r.get("amount"), r.get("date"), report.get("filed")))
        line = sc.track_record(scores, who) if sc is not None else None
        if line:
            out.append("    " + line)
    unread = [r for r in data.get("reports") or [] if r.get("report") is None]
    tail = "%d new filing(s) from Congress%s; none touch your stocks." % (
        len(new), " (%d scanned or unreadable)" % len(unread) if unread else "")
    return out or ["Congress: " + tail]


def section_x(tickers, dry_run):
    if not os.environ.get("XAI_API_KEY"):
        return []
    _, data, err = run_tool("x", ["scan"] + tickers + ["--json"] + (["--dry-run"] if dry_run else []))
    if data is None:
        return ["X: could not check (%s)." % _err(err, "no answer")]
    out = []
    for r in data.get("reports") or []:
        if r.get("changes"):
            out.append("%s on X: %s mood, %s chatter (%s)" % (r["ticker"], r["sentiment"], r["volume"],
                                                              "; ".join(r["changes"])))
            for c in r.get("catalysts") or []:
                if c.get("verified"):
                    out.append("    [%s] %s" % (c["kind"].upper(), c["claim"]))
    return out or ["X: nothing new."]


def brief(tickers, dry_run=False, now=None, today=None):
    today = today or _dt.date.today().isoformat()
    sections = [("Market", section_market(now)), ("Prices", section_prices(tickers)),
                ("Price alerts", section_alerts(dry_run)), ("News and filings", section_news(tickers, dry_run)),
                ("Insider trades", section_insiders(tickers, dry_run)),
                ("Congress", section_congress(tickers, dry_run)), ("X", section_x(tickers, dry_run))]
    out = ["# Morning brief, %s: %s" % (today, ", ".join(tickers)), ""]
    for title, lines in sections:
        if not lines:
            continue
        out.append("## " + title)
        out += ["- " + l if not l.startswith("    ") else "  " + l.strip() for l in lines]
        out.append("")
    out.append("Leads to read, not orders. Nothing here places a trade. Not financial advice.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("watch", help="the watchlist")
    p.add_argument("action", choices=["add", "remove", "list"])
    p.add_argument("tickers", nargs="*")
    p.add_argument("--file", default=WATCHLIST)
    p = sub.add_parser("brief", help="everything new on the watchlist")
    p.add_argument("--file", default=WATCHLIST)
    p.add_argument("--dry-run", action="store_true", help="do not mark anything as seen")
    p.add_argument("--now", help="ISO time for the market clock, for reproducible runs")
    p.add_argument("--out", default="trader/briefs", help="folder for <date>.md ('' to skip)")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    tickers = load_watchlist(a.file)
    if a.cmd == "watch":
        if a.action == "add":
            for t in a.tickers:
                if t.upper() not in tickers:
                    tickers.append(t.upper())
            save_watchlist(tickers, a.file)
        elif a.action == "remove":
            gone = {t.upper() for t in a.tickers}
            tickers = [t for t in tickers if t not in gone]
            save_watchlist(tickers, a.file)
        print("Watchlist: %s" % (", ".join(tickers) or "empty"))
        return 0
    if not tickers:
        print("The watchlist is empty: morning.py watch add NVDA AAPL", file=sys.stderr)
        return 2
    today = (a.now or _dt.date.today().isoformat())[:10]
    text = brief(tickers, a.dry_run, a.now, today)
    sys.stdout.write(text)
    if a.out and not a.dry_run:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "%s.md" % today), "w", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
