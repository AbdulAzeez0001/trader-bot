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
    python3 morning.py week                        # Friday: the week on one page
    python3 morning.py sync pull --repo ../trader-bot-data   # restore from a PRIVATE git repo
    python3 morning.py sync push --repo ../trader-bot-data   # save there after the brief

It reads; it never trades. Not financial advice.
"""

import argparse
import csv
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
    "analyst": os.path.join(ROOT, "trader-analyst", "facts.py"),
    "senate": os.path.join(ROOT, "trader-pelosi", "senate.py"),
    "backtest": os.path.join(ROOT, "trader-backtest", "backtest.py"),
}
WATCHLIST = "trader/watchlist.json"
MAX_NEWS = 4  # per ticker
MAX_FOCUS = 3  # focused X searches per brief, at about $0.10 each
EARNINGS_SOON = 3  # days: flag a report this close
PREVIEW_DAYS = 5  # days: show last quarter's numbers before a report this close


# What gets the focused X searches first. Company news moves prices; the tests in
# docs/RESULTS.md found no edge in copying insider or Congress buys, so those
# come last.
RANK = {"reported": 0, "filing": 1, "earnings due": 2, "cluster": 3, "insider buy": 4, "congress": 5}

INSIDER_NOTE = ("Tested 2020 to 2026: buying after insider purchases, clusters included, did not "
                "beat SPY per trade (docs/RESULTS.md). Context, not a signal.")
CONGRESS_NOTE = ("Tested 2024 to 2026: copying every member's buys lost to SPY; a good past record "
                 "carried forward only weakly (docs/RESULTS.md). Context, not a signal.")


def flag(flags, ticker, reason, rank):
    """Remember why a ticker stood out today; lower rank = asked about first."""
    if flags is not None:
        flags.setdefault(ticker, []).append((rank, reason))


class MorningError(Exception):
    pass


def ny_today():
    """Today in New York: the market's date, not the container's (UTC)."""
    try:
        from zoneinfo import ZoneInfo
        return _dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:  # no time zone data: fall back to the machine's date
        return _dt.date.today().isoformat()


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


def section_news(tickers, dry_run, flags=None):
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
            flag(flags, t, "a new SEC filing: %s" % i["title"], RANK["filing"])
        for i in heads[:MAX_NEWS]:
            out.append("%s: %s" % (t, i["title"]))
        if len(heads) > MAX_NEWS:
            out.append("%s: ... %d more headline(s)" % (t, len(heads) - MAX_NEWS))
    return out


def sale_note(r):
    if r["code"] != "S":
        return ""
    if r.get("tax_sale"):
        return " (automatic sale to pay tax on vested shares, not the insider's choice)"
    return " (planned 10b5-1)" if r.get("planned") else ""


def section_insiders(tickers, dry_run, flags=None):
    _, data, err = run_tool("form4", ["watch"] + tickers + ["--json"] +
                            (["--dry-run"] if dry_run else []))
    if data is None:
        return ["Insiders: could not check (%s)." % _err(err, "no answer")]
    out = []
    for item in data.get("new") or []:
        for r in item.get("trades") or []:
            verb = "BOUGHT" if r["code"] == "P" else "SOLD"
            if r["code"] == "P":
                flag(flags, item["ticker"], "an open-market insider purchase by %s (%s)" % (r["insider"], r["role"]), RANK["insider buy"])
            out.append("%s: %s (%s) %s $%s on %s%s" % (
                item["ticker"], r["insider"], r["role"], verb,
                "{:,.0f}".format(r["value"]) if r.get("value") else "?", r["date"],
                sale_note(r)))
        for c in item.get("clusters") or []:
            flag(flags, item["ticker"], "%d insiders buying shares within days of each other" % len(c["insiders"]), RANK["cluster"])
            out.append("%s: CLUSTER BUY, %d insiders bought $%s between %s and %s" % (
                item["ticker"], len(c["insiders"]), "{:,.0f}".format(c["value"]), c["start"], c["end"]))
    if any(" BOUGHT " in o or "CLUSTER BUY" in o for o in out):
        out.append(INSIDER_NOTE)
    return out or ["Insiders: no new open-market trades."]


def section_congress(tickers, dry_run, flags=None):
    """House (ptr.py) and Senate (senate.py) reports, new since the last brief."""
    dry = ["--dry-run"] if dry_run else []
    data, notes = {"new": [], "reports": []}, []
    for tool, args, timeout in (("ptr", ["new", "--json", "--read", "--tickers"] + tickers + dry, 900),
                                ("senate", ["new", "--json", "--tickers"] + tickers + dry, 600)):
        _, got, err = run_tool(tool, args, timeout=timeout)
        if got is None:
            notes.append("%s: could not check (%s)." % ("House" if tool == "ptr" else "Senate",
                                                        _err(err, "no answer")))
            continue
        data["new"] += got.get("new") or []
        data["reports"] += got.get("reports") or []
    if len(notes) == 2:
        return ["Congress: " + " ".join(notes)]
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
            if is_purchase(r):
                flag(flags, r["ticker"].upper(), "a stock purchase disclosed by %s" % who, RANK["congress"])
        line = sc.track_record(scores, who) if sc is not None else None
        if line:
            out.append("    " + line)
    out += proven_buys(data.get("reports") or [], tickers, scores, sc)
    if out:
        out.append(CONGRESS_NOTE)
    unread = [r for r in data.get("reports") or [] if not r.get("report") or r["report"].get("scanned")]
    tail = "%d new filing(s) from Congress%s; none touch your stocks." % (
        len(new), " (%d scanned or unreadable)" % len(unread) if unread else "")
    return (out or ["Congress: " + tail]) + notes


def is_purchase(r):
    return r.get("type") == "P" or "purchase" in (r.get("type_name") or "").lower()


def proven_buys(reports, tickers, scores, sc):
    """Purchases of any stock by members whose record is graded proven: a lead
    outside the watchlist (stocks on it are listed above already)."""
    if sc is None or not scores:
        return []
    out = []
    for rep in reports:
        report = rep.get("report") or {}
        who = report.get("name") or (rep.get("filing") or {}).get("name")
        m = scores.get(sc.member_key(who)) if who else None
        if not m or m.get("grade") != "proven":
            continue
        buys = [r for r in report.get("rows", []) if is_purchase(r) and r.get("ticker")
                and r["ticker"].upper() not in tickers]
        for r in buys:
            what = r.get("type_name") or r.get("type")
            if r.get("option"):
                what += " %s options" % r["option"]["kind"]
            out.append("PROVEN MEMBER BUY: %s, %s %s, %s, traded %s, filed %s (not on your watchlist)" % (
                who, what, r["ticker"].upper(), r.get("amount"), r.get("date"), report.get("filed")))
        if buys:
            out.append("    " + sc.track_record(scores, who) + " A lead to research, not a signal to copy.")
    return out


def section_earnings(tickers, today, flags=None):
    _, data, err = run_tool("analyst", tickers + ["--next-earnings", "--json", "--today", today], timeout=300)
    if data is None:
        return ["Earnings: could not estimate (%s)." % _err(err, "no answer")]
    out = []
    ahead = []
    for e in data.get("earnings") or []:
        t, n = e["ticker"], e.get("next") or {}
        if "estimate" in n and n["days_until"] <= PREVIEW_DAYS and not (
                0 <= n["days_since_last"] <= (3 if _dt.date.fromisoformat(today).weekday() == 0 else 1)):
            ahead.append((t, n))
        if "estimate" not in n:
            out.append("%s: %s" % (t, n.get("note") or "no earnings 8-Ks found"))
            continue
        # since the last weekday brief: on a Monday that covers Friday after the close
        fresh = 3 if _dt.date.fromisoformat(today).weekday() == 0 else 1
        if 0 <= n["days_since_last"] <= fresh:
            out.append("%s: REPORTED %s. The earnings 8-K is under News and filings." % (t, n["last"]))
            flag(flags, t, "the earnings report filed %s" % n["last"], RANK["reported"])
            continue
        if n["days_until"] < 0:  # inside the window, past the estimate, no 8-K yet
            out.append("%s SOON: expected around %s and not yet filed (window to %s)%s" % (
                t, n["estimate"], n["window"][1], ". " + n["note"] if n.get("note") else ""))
            if n["days_until"] >= -7:
                flag(flags, t, "earnings due (expected around %s)" % n["estimate"], RANK["earnings due"])
            continue
        soon = n["days_until"] <= EARNINGS_SOON
        out.append("%s%s: next report around %s, %d day(s) away (estimate, window %s to %s)%s" % (
            t, " SOON" if soon else "", n["estimate"], n["days_until"], n["window"][0], n["window"][1],
            ". " + n["note"] if n.get("note") else ""))
        if soon:
            flag(flags, t, "earnings expected around %s" % n["estimate"], RANK["earnings due"])
    if ahead:
        out += earnings_preview(ahead)
    if out:
        out.append("Dates are estimated from last year's earnings 8-Ks; the company announces the real one.")
    return out


def _usd(v):
    return "$%.2fB" % (v / 1e9) if abs(v) >= 1e9 else "$%.0fM" % (v / 1e6)


def _pct(v, what="vs a year earlier"):
    return " (%+.1f%% %s)" % (v, what) if v is not None else ""


def preview_lines(t, rows, nxt=None):
    """Last quarter's numbers, and the year-ago quarter the next report is compared with.

    nxt is the next-earnings estimate: its date picks the year-ago quarter (the
    last one ending a year before it), and its last 8-K shows stale numbers."""
    nxt = nxt or {}
    if not rows:
        return ["%s before the report: no quarterly numbers in its SEC filings." % t]
    last = rows[0]
    out = ["%s before the report: last quarter (%s, to %s) revenue %s%s, diluted EPS %s%s, "
           "gross margin %s, operating margin %s." % (
               t, last.get("fiscal"), last.get("end"),
               _usd(last["revenue"]) if last.get("revenue") is not None else "?", _pct(last.get("revenue_yoy")),
               "$%.2f" % last["eps_diluted"] if last.get("eps_diluted") is not None else "?",
               _pct(last.get("eps_yoy")),
               "%.1f%%" % last["gross_margin"] if last.get("gross_margin") is not None else "?",
               "%.1f%%" % last["operating_margin"] if last.get("operating_margin") is not None else "?")]
    if nxt.get("last") and last.get("filed") and nxt["last"] > last["filed"]:
        out.append("    Behind: the last earnings release (8-K, %s) is newer than these numbers; its "
                   "10-Q is not in SEC's data yet." % nxt["last"])
    base = None
    if nxt.get("estimate"):
        cut = (_dt.date.fromisoformat(nxt["estimate"]) - _dt.timedelta(days=365)).isoformat()
        older = [r for r in rows if (r.get("end") or "9") < cut]
        base = max(older, key=lambda r: r["end"]) if older else None
    if base:
        out.append("    The bar: a year earlier that quarter (%s) brought revenue %s and EPS %s. "
                   "Growth is measured against these." % (
                       base.get("fiscal"),
                       _usd(base["revenue"]) if base.get("revenue") is not None else "?",
                       "$%.2f" % base["eps_diluted"] if base.get("eps_diluted") is not None else "?"))
    return out


def earnings_preview(ahead):
    """ahead: [(ticker, next-earnings estimate)]."""
    tickers = [t for t, _ in ahead]
    _, data, err = run_tool("analyst", tickers + ["--no-filings", "--quarters", "8", "--json"], timeout=300)
    if not isinstance(data, list):
        return ["Earnings preview: could not read the numbers (%s)." % _err(err, "no answer")]
    by = {d.get("ticker"): d for d in data}
    out = []
    for t, n in ahead:
        rows = ((by.get(t) or {}).get("result") or {}).get("rows") or []
        out += preview_lines(t, rows, n)
    out.append("Analyst forecasts are not included: these are the company's own past numbers.")
    return out


def _x_lines(r, head):
    out = [head]
    for c in r.get("catalysts") or []:
        if c.get("verified"):
            out.append("    [%s] %s" % (c["kind"].upper(), c["claim"]))
    return out


def section_x(tickers, dry_run, flags=None):
    """Flagged tickers get a search about why they were flagged; the rest a scan for changes."""
    if not os.environ.get("XAI_API_KEY"):
        return []
    flags = flags or {}
    focus = sorted((t for t in flags if t in tickers), key=lambda t: min(r for r, _ in flags[t]))[:MAX_FOCUS]
    out = []
    for t in focus:
        why = "; ".join(reason for _, reason in sorted(flags[t]))
        _, data, err = run_tool("x", ["ask", t, "--focus", why, "--json"])
        reps = (data or {}).get("reports") or []
        if not reps:
            why = "; ".join((data or {}).get("errors") or []) or _err(err, "no answer")
            out.append("%s on X: could not check (%s)." % (t, why))
            continue
        r = reps[0]
        out += _x_lines(r, "%s on X, about %s: %s (%s mood, %s chatter)" % (
            t, why, r.get("summary", ""), r.get("sentiment"), r.get("volume")))
    rest = [t for t in tickers if t not in focus]
    if rest:
        _, data, err = run_tool("x", ["scan"] + rest + ["--json"] + (["--dry-run"] if dry_run else []))
        if data is None:
            out.append("X: could not check (%s)." % _err(err, "no answer"))
        else:
            out += ["X: %s" % e for e in data.get("errors") or []]  # e.g. the daily budget is spent
            for r in data.get("reports") or []:
                if r.get("changes"):
                    out += _x_lines(r, "%s on X: %s mood, %s chatter (%s)" % (
                        r["ticker"], r["sentiment"], r["volume"], "; ".join(r["changes"])))
    return out or ["X: nothing new."]


def brief(tickers, dry_run=False, now=None, today=None):
    today = today or ny_today()
    flags = {}
    sections = [("Market", section_market(now)), ("Prices", section_prices(tickers)),
                ("Price alerts", section_alerts(dry_run)),
                ("Earnings", section_earnings(tickers, today, flags)),
                ("News and filings", section_news(tickers, dry_run, flags)),
                ("Insider trades", section_insiders(tickers, dry_run, flags)),
                ("Congress", section_congress(tickers, dry_run, flags))]
    sections.append(("X", section_x(tickers, dry_run, flags)))  # last: it asks about the flags above
    out = ["# Morning brief, %s: %s" % (today, ", ".join(tickers)), ""]
    for title, lines in sections:
        if not lines:
            continue
        out.append("## " + title)
        out += ["- " + l if not l.startswith("    ") else "  " + l.strip() for l in lines]
        out.append("")
    out.append("Leads to read, not orders. Nothing here places a trade. Not financial advice.")
    return "\n".join(out) + "\n"


def save_brief(folder, today, text):
    """Write trader/briefs/<date>.md. A second run on the same day only has what is
    new since the first, so it is added below it, never written over it."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "%s.md" % today)
    mode = "a" if os.path.isfile(path) else "w"
    with open(path, mode, encoding="utf-8") as fh:
        if mode == "a":
            fh.write("\n---\n\n")
        fh.write(text)
    return path


# ---------------------------------------------------------------- the week

WEEK_HISTORY = "trader/cache/week"  # its own folder: never overwrite the backtest's long histories
# brief section -> which of its lines a weekly page keeps
WEEK_KEEP = [("Price alerts", lambda l: l.startswith("ALERT")),
             ("News and filings", lambda l: " FILING: " in l),
             ("Insider trades", lambda l: not l.startswith("Insiders:") and l != INSIDER_NOTE),
             ("Congress", lambda l: not l.startswith("Congress:") and l != CONGRESS_NOTE),
             ("X", lambda l: not l.startswith("X:"))]


def parse_brief(text):
    """{section title: [lines]} from a saved brief. Indented lines join the line above."""
    out, cur = {}, None
    for raw in text.splitlines():
        if raw.startswith("## "):
            cur = out.setdefault(raw[3:].strip(), [])
        elif cur is not None and raw.startswith("- "):
            cur.append(raw[2:].strip())
        elif cur is not None and raw.startswith("  ") and raw.strip() and cur:
            cur[-1] += " | " + raw.strip()
    return out


def week_briefs(folder, start, end):
    """Saved daily briefs dated start..end, oldest first: [(date, sections)]."""
    found = []
    if not os.path.isdir(folder):
        return found
    for name in sorted(os.listdir(folder)):
        day = name[:-3]
        if name.endswith(".md") and len(day) == 10 and start <= day <= end:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                found.append((day, parse_brief(fh.read())))
    return found


def read_closes(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                v = row.get("adjclose") or row.get("close")
                if v:
                    out.append((row["date"], float(v)))
    except (OSError, ValueError):
        return []
    return out


def week_change(closes, start):
    """(first close on or before start, last close, % change), or None."""
    before = [c for c in closes if c[0] <= start]
    if not before or not closes:
        return None
    a, b = before[-1], closes[-1]
    return a, b, 100.0 * (b[1] / a[1] - 1)


def section_week_prices(tickers, start, today, history=WEEK_HISTORY):
    names = tickers + ["SPY"]
    fetch_from = (_dt.date.fromisoformat(start) - _dt.timedelta(days=10)).isoformat()
    _, _, err = run_tool("backtest", ["prices"] + names + ["--start", fetch_from, "--end", today,
                                                           "--history", history, "--refresh"])
    moves = {}
    for t in names:
        ch = week_change(read_closes(os.path.join(history, "%s.csv" % t)), start)
        if ch:
            moves[t] = ch
    if not moves:
        return ["Prices: unavailable (%s)." % _err(err, "no history")]
    spy = moves.get("SPY")
    out = []
    for t in tickers:
        if t not in moves:
            out.append("%s: no prices" % t)
            continue
        a, b, pct = moves[t]
        vs = " (%+.1f points vs SPY)" % (pct - spy[2]) if spy else ""
        out.append("%s %+.1f%%%s: $%.2f on %s to $%.2f on %s" % (t, pct, vs, a[1], a[0], b[1], b[0]))
    if spy:
        out.append("SPY %+.1f%%" % spy[2])
    return out


def week(tickers, today=None, days=7, folder="trader/briefs"):
    today = today or ny_today()
    start = (_dt.date.fromisoformat(today) - _dt.timedelta(days=days)).isoformat()
    briefs = week_briefs(folder, (_dt.date.fromisoformat(start) + _dt.timedelta(days=1)).isoformat(), today)
    out = ["# The week to %s: %s" % (today, ", ".join(tickers)), "",
           "From %d daily brief(s)%s." % (len(briefs), ": " + ", ".join(d for d, _ in briefs) if briefs else
                                         "; none saved this week, so only prices and earnings"), ""]
    out += ["## Prices"] + ["- " + l for l in section_week_prices(tickers, start, today)] + [""]
    headlines = 0
    for title, keep in WEEK_KEEP:
        seen, lines = set(), []
        for day, sec in briefs:
            for l in sec.get(title, []):
                if title == "News and filings" and " FILING: " not in l:
                    headlines += 1
                if keep(l) and l not in seen:
                    seen.add(l)
                    lines.append("%s: %s" % (day[5:], l))
        out.append("## " + title)
        out += ["- " + l for l in lines] or ["- nothing this week"]
        if title == "News and filings" and headlines:
            out.append("- plus %d headline(s) in the daily briefs" % headlines)
        out.append("")
    earn = section_earnings(tickers, today)
    out += ["## Earnings ahead"] + ["- " + l for l in earn] + [""]
    out.append("A summary of leads, not orders. Nothing here places a trade. Not financial advice.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- sync with a private repo

# small files that cannot be rebuilt: what you watch, your rules, what you have seen
SYNC_FILES = ["watchlist.json", "alerts.json", "config.json", "portfolio.json", "metrics.json"]
SYNC_DIRS = ["briefs"]
SYNC_STATE = ".json"  # trader/state/*.json; state/ptr-pdfs and the price caches are rebuilt


def _sync_paths(base):
    out = [f for f in SYNC_FILES if os.path.isfile(os.path.join(base, f))]
    for d in SYNC_DIRS:
        for root, _, files in os.walk(os.path.join(base, d)):
            out += [os.path.relpath(os.path.join(root, f), base) for f in files]
    st = os.path.join(base, "state")
    if os.path.isdir(st):
        out += [os.path.join("state", f) for f in os.listdir(st) if f.endswith(SYNC_STATE)
                and os.path.isfile(os.path.join(st, f))]
    return sorted(out)


def _copy(paths, src, dst):
    import shutil
    for rel in paths:
        os.makedirs(os.path.dirname(os.path.join(dst, rel)) or dst, exist_ok=True)
        shutil.copy2(os.path.join(src, rel), os.path.join(dst, rel))
    return len(paths)


def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    if p.returncode:
        raise MorningError("git %s: %s" % (" ".join(args), (p.stderr or p.stdout).strip()))
    return p.stdout


def sync(action, repo, local="trader", git=True):
    """pull: repo/trader -> ./trader. push: ./trader -> repo/trader, then commit and push.

    The repo must be PRIVATE: it holds your watchlist, alerts and the contact
    email in config.json."""
    if not os.path.isdir(os.path.join(repo, ".git")):
        raise MorningError("%s is not a git checkout; clone your private data repo there" % repo)
    remote = os.path.join(repo, "trader")
    if action == "pull":
        if git:
            _git(repo, "pull", "-q", "--ff-only")
        n = _copy(_sync_paths(remote), remote, local) if os.path.isdir(remote) else 0
        return "Restored %d file(s) from %s." % (n, repo)
    n = _copy(_sync_paths(local), local, remote)
    if git:
        _git(repo, "add", "-A", "trader")
        if not _git(repo, "status", "--porcelain").strip():
            return "Nothing changed; %s is up to date." % repo
        _git(repo, "commit", "-q", "-m", "trader data %s" % _dt.date.today().isoformat())
        _git(repo, "push", "-q")
    return "Saved %d file(s) to %s." % (n, repo)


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
    p = sub.add_parser("week", help="the week on one page, from the saved briefs")
    p.add_argument("--file", default=WATCHLIST)
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--today", help="YYYY-MM-DD, for reproducible runs")
    p.add_argument("--out", default="trader/briefs", help="folder for week-<date>.md ('' to skip)")
    p = sub.add_parser("sync", help="restore from or save to a PRIVATE git repo")
    p.add_argument("action", choices=["pull", "push"])
    p.add_argument("--repo", required=True, help="a local clone of your private data repo")
    p.add_argument("--no-git", action="store_true", help="copy files only")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    if a.cmd == "sync":
        try:
            print(sync(a.action, a.repo, git=not a.no_git))
        except MorningError as e:
            print("error: %s" % e, file=sys.stderr)
            return 1
        return 0
    tickers = load_watchlist(a.file)
    if a.cmd == "week":
        if not tickers:
            print("The watchlist is empty: morning.py watch add NVDA AAPL", file=sys.stderr)
            return 2
        today = a.today or ny_today()
        text = week(tickers, today, a.days, a.out or "trader/briefs")
        sys.stdout.write(text)
        if a.out:
            os.makedirs(a.out, exist_ok=True)
            with open(os.path.join(a.out, "week-%s.md" % today), "w", encoding="utf-8") as fh:
                fh.write(text)
        return 0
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
    today = (a.now or ny_today())[:10]
    text = brief(tickers, a.dry_run, a.now, today)
    sys.stdout.write(text)
    if a.out and not a.dry_run:
        save_brief(a.out, today, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
