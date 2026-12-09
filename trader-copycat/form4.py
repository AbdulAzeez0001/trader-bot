#!/usr/bin/env python3
"""Form 4 insider trades for trader-copycat. Standard library only.

Officers, directors and 10% owners must report a trade in their company's
stock on Form 4 within two business days. That makes it the fastest public
record of what insiders do with their own money.

    python3 form4.py trades AAPL                    # the last 90 days of insider trades
    python3 form4.py trades AAPL --days 365 --all   # every code, not just open market
    python3 form4.py watch --portfolio              # new filings on what you hold, once each
    python3 form4.py watch NVDA AMD --dry-run       # new filings, state file untouched
    python3 form4.py signals AAPL MSFT --days 730 --cluster --out trader/backtest/signals.json
    python3 form4.py bulk --from 2020q4 --to 2026q3 --cluster --out trader/backtest/insiders.json

What counts:
  - P (open-market or private purchase) is the signal: an insider spending
    their own cash at the market price.
  - S (open-market sale) is weaker: insiders sell for taxes, houses and
    diversification. A sale under a 10b5-1 plan was scheduled months
    before and says even less. Both are shown, sales marked "planned" when
    the filing ticks the 10b5-1 box or a footnote names the plan.
  - A (grant), M (option exercise), F (shares withheld for tax), G (gift)
    and the rest are compensation or paperwork, hidden unless --all.
  - A cluster is several different insiders buying in the open market
    within a few days. It is the pattern most studies find worth watching.

SEC's submissions list holds about the last 1,000 filings of a company, so
for a large company the history reaches back a year or two. The tool reads
the raw XML of each Form 4 (the same file the SEC page renders).

For a long backtest across every company, `bulk` reads SEC's quarterly
Insider Transactions Data Sets instead (one zip per quarter, every Form 4
filed that quarter), keeps the open-market purchases and caches them in
trader/form4-bulk/.

Every call to SEC carries your User-Agent (see edgar13f.py). Offline:
--offline DIR reads every URL from files in DIR, as edgar13f.py does.
"""

import argparse
import csv
import datetime as _dt
import importlib.util
import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("trader_edgar13f", os.path.join(HERE, "edgar13f.py"))
e13 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e13)

EdgarError = e13.EdgarError
FORMS = ("4", "4/A")
CODES = {
    "P": "open-market buy", "S": "open-market sale", "A": "grant or award",
    "D": "sold back to the company", "F": "shares withheld for tax", "M": "option exercise",
    "C": "conversion", "X": "option exercise", "G": "gift", "J": "other", "K": "swap",
    "V": "voluntary report", "I": "plan transaction", "W": "will or inheritance",
    "L": "small acquisition", "Z": "voting trust", "E": "option expired", "H": "option expired",
    "O": "out-of-the-money exercise", "U": "tender of shares",
}
MARKET = ("P", "S")
CLUSTER_DAYS = 14
CLUSTER_MIN = 3
CAVEATS = [
    "Insiders buy for one main reason and sell for many. Purchases say more than sales.",
    "Form 4 is filed up to two business days after the trade, and the price may already "
    "have moved.",
    "Education and tooling, not financial advice. Nothing here places an order.",
]


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find(node, path):
    """Namespace-blind find of a/b/c under node."""
    cur = [node]
    for part in path.split("/"):
        nxt = []
        for n in cur:
            nxt.extend(c for c in n if _local(c.tag) == part)
        cur = nxt
        if not cur:
            return None
    return cur[0]


def _text(node, path):
    """The text of path, or of path/value (Form 4 wraps most fields in <value>)."""
    n = _find(node, path) if node is not None else None
    if n is None:
        return None
    v = _find(n, "value")
    t = (v.text if v is not None else n.text) or ""
    t = t.strip()
    return t or None


def _num(text):
    try:
        return float(str(text).replace(",", "")) if text not in (None, "") else None
    except ValueError:
        return None


def _flag(text):
    return str(text or "").strip().lower() in ("1", "true", "y", "yes")


def _footnotes(root):
    out = {}
    for n in root.iter():
        if _local(n.tag) == "footnote" and n.get("id"):
            out[n.get("id")] = " ".join("".join(n.itertext()).split())
    return out


def _footnote_ids(node):
    return [n.get("id") for n in node.iter() if _local(n.tag) == "footnoteId" and n.get("id")]


def role_of(rel):
    parts = []
    if rel.get("officer"):
        parts.append(rel.get("title") or "Officer")
    if rel.get("director"):
        parts.append("Director")
    if rel.get("ten_pct"):
        parts.append("10% owner")
    if rel.get("other"):
        parts.append(rel.get("other_text") or "Other")
    return ", ".join(parts) or "Insider"


# A footnote saying the shares were sold to pay the tax on vesting stock: the
# company sold them automatically, the insider decided nothing.
TAX_SALE = re.compile(r"tax[- ]withholding|withh[eo]ld\w*\s.{0,80}\btax|"
                      r"(satisfy|cover|pay)\w*\s.{0,60}\btax|sell[- ]to[- ]cover", re.I | re.S)


def parse_form4(data):
    """A Form 4 XML -> {issuer, owners, trades, derivative_rows, planned}."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise EdgarError("not a Form 4 XML: %s" % exc)
    if _local(root.tag) != "ownershipDocument":
        raise EdgarError("not a Form 4 XML (root is %s)" % _local(root.tag))
    notes = _footnotes(root)
    issuer = {"cik": e13.cik10(_text(root, "issuer/issuerCik") or "0"),
              "name": _text(root, "issuer/issuerName"),
              "ticker": (_text(root, "issuer/issuerTradingSymbol") or "").upper() or None}
    owners = []
    for o in (c for c in root if _local(c.tag) == "reportingOwner"):
        rel = _find(o, "reportingOwnerRelationship")
        r = {"director": _flag(_text(rel, "isDirector")), "officer": _flag(_text(rel, "isOfficer")),
             "ten_pct": _flag(_text(rel, "isTenPercentOwner")), "other": _flag(_text(rel, "isOther")),
             "title": _text(rel, "officerTitle"), "other_text": _text(rel, "otherText")}
        owners.append({"name": _text(o, "reportingOwnerId/rptOwnerName"),
                       "cik": _text(o, "reportingOwnerId/rptOwnerCik"),
                       "role": role_of(r), "officer": r["officer"], "director": r["director"],
                       "ten_pct": r["ten_pct"]})
    plan_box = _flag(_text(root, "aff10b5One"))
    trades = []
    table = _find(root, "nonDerivativeTable")
    for t in (list(table) if table is not None else []):
        if _local(t.tag) != "nonDerivativeTransaction":
            continue
        code = _text(t, "transactionCoding/transactionCode")
        shares = _num(_text(t, "transactionAmounts/transactionShares"))
        price = _num(_text(t, "transactionAmounts/transactionPricePerShare"))
        side = _text(t, "transactionAmounts/transactionAcquiredDisposedCode")
        after = _num(_text(t, "postTransactionAmounts/sharesOwnedFollowingTransaction"))
        fn = " ".join(notes.get(i, "") for i in _footnote_ids(t))
        row = {"date": _text(t, "transactionDate"), "code": code,
               "what": CODES.get(code, "code %s" % code), "security": _text(t, "securityTitle"),
               "shares": shares, "price": price,
               "value": round(shares * price, 2) if shares and price else None,
               "acquired": side == "A", "owned_after": after,
               "direct": (_text(t, "ownershipNature/directOrIndirectOwnership") or "D") == "D",
               "planned": plan_box or bool(re.search(r"10b5-?1", fn, re.I)),
               "tax_sale": code == "S" and bool(TAX_SALE.search(fn))}
        if shares and after is not None:
            before = after - shares if side == "A" else after + shares
            row["stake_change_pct"] = round(100.0 * (after - before) / before, 1) if before > 0 else None
        trades.append(row)
    dtable = _find(root, "derivativeTable")
    nderiv = sum(1 for c in (list(dtable) if dtable is not None else [])
                 if _local(c.tag) == "derivativeTransaction")
    return {"issuer": issuer, "owners": owners, "trades": trades, "derivative_rows": nderiv,
            "planned": plan_box, "form": _local(root.tag)}


# ---------------------------------------------------------------- EDGAR

def raw_name(primary):
    """'xslF345X05/form4.xml' (the rendered page) -> 'form4.xml' (the raw XML)."""
    return primary.split("/")[-1] if primary else None


def list_form4(submissions, since=None):
    rec = submissions.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(rec.get("form", [])):
        if form not in FORMS:
            continue
        f = {"form": form, "accession": rec["accessionNumber"][i], "filed": rec["filingDate"][i],
             "primary": rec.get("primaryDocument", [""] * (i + 1))[i]}
        if since and f["filed"] < since:
            continue
        out.append(f)
    out.sort(key=lambda f: (f["filed"], f["accession"]), reverse=True)
    return out


def resolve(fetcher, what, tickers_path=None):
    """A ticker or a CIK -> (cik10, ticker or None)."""
    if re.fullmatch(r"\d{1,10}", what.strip()):
        return e13.cik10(what), None
    if tickers_path:
        with open(tickers_path, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        data = fetcher.get_json(e13.TICKERS_URL)
    want = e13.norm_ticker(what)
    for cik, t, _title in e13.load_company_tickers(data):
        if e13.norm_ticker(t) == want:
            return cik, want
    raise EdgarError("%s is not in SEC's ticker list. Give the company's CIK instead." % what)


def company_trades(fetcher, cik, since=None, limit=40, notes=None):
    """Every non-derivative row from the company's recent Form 4s, newest filing first."""
    sub = fetcher.get_json(e13.SUBMISSIONS % cik)
    filings = list_form4(sub, since)
    if notes is not None and len(filings) > limit:
        notes.append("%d Form 4s since %s; read the newest %d (raise --limit for more)."
                     % (len(filings), since, limit))
    rows = []
    for f in filings[:limit]:
        url = e13.archive_url(cik, f["accession"]) + raw_name(f["primary"])
        try:
            doc = parse_form4(fetcher.get(url))
        except EdgarError as exc:
            if notes is not None:
                notes.append("%s skipped: %s" % (f["accession"], exc))
            continue
        for o in doc["owners"][:1]:
            for t in doc["trades"]:
                rows.append(dict(t, insider=o["name"], role=o["role"], officer=o["officer"],
                                 director=o["director"], ten_pct=o["ten_pct"],
                                 co_filers=len(doc["owners"]) - 1,
                                 ticker=doc["issuer"]["ticker"], company=doc["issuer"]["name"],
                                 filed=f["filed"], accession=f["accession"], form=f["form"],
                                 url=url))
    rows.sort(key=lambda r: (r["date"] or "", r["filed"]), reverse=True)
    return sub.get("name"), rows


# ---------------------------------------------------------------- reading the trades

def market_only(rows, include_planned_sales=True):
    out = [r for r in rows if r["code"] in MARKET]
    if not include_planned_sales:
        out = [r for r in out if not (r["code"] == "S" and (r["planned"] or r.get("tax_sale")))]
    return out


def summarize(rows):
    """Per insider: open-market dollars bought and sold."""
    by = {}
    for r in market_only(rows):
        s = by.setdefault(r["insider"], {"insider": r["insider"], "role": r["role"],
                                         "bought": 0.0, "sold": 0.0, "planned_sold": 0.0,
                                         "buys": 0, "sells": 0})
        v = r["value"] or 0.0
        if r["code"] == "P":
            s["bought"] += v
            s["buys"] += 1
        else:
            s["sold"] += v
            s["sells"] += 1
            if r["planned"] or r.get("tax_sale"):
                s["planned_sold"] += v
    return sorted(by.values(), key=lambda s: -(s["bought"] + s["sold"]))


def clusters(rows, days=CLUSTER_DAYS, min_insiders=CLUSTER_MIN):
    """Windows where at least min_insiders different people bought in the open market.

    'public' is the filing date of the purchase that completed the cluster:
    the first day anyone could have known."""
    buys = sorted((r for r in rows if r["code"] == "P" and r["date"]),
                  key=lambda r: (r["date"], r["filed"]))
    found, used_until = [], None
    for i, r in enumerate(buys):
        start = _dt.date.fromisoformat(r["date"])
        if used_until and start <= used_until:
            continue
        window = [b for b in buys[i:]
                  if (_dt.date.fromisoformat(b["date"]) - start).days <= days]
        people = []
        for b in window:
            if b["insider"] not in people:
                people.append(b["insider"])
        if len(people) >= min_insiders:
            nth = people[min_insiders - 1]
            done = min(b["filed"] for b in window if b["insider"] == nth)
            found.append({"ticker": r["ticker"], "company": r["company"], "start": r["date"],
                          "end": max(b["date"] for b in window), "public": done,
                          "insiders": people, "buys": len(window),
                          "value": round(sum(b["value"] or 0 for b in window), 2),
                          "officers": sorted({b["insider"] for b in window if b["officer"]})})
            used_until = start + _dt.timedelta(days=days)
    return found


def to_events(rows, cluster=False, days=CLUSTER_DAYS, min_insiders=CLUSTER_MIN, min_value=0.0):
    """Buy events for trader-backtest (kind 'events'): actual = trade date, public = filed."""
    events = []
    if cluster:
        for c in clusters(rows, days, min_insiders):
            events.append({"actual": c["end"], "public": c["public"], "ticker": c["ticker"],
                           "side": "buy", "insiders": len(c["insiders"]), "value": c["value"]})
    else:
        seen = set()
        for r in rows:
            if r["code"] != "P" or (r["value"] or 0) < min_value or not r["ticker"]:
                continue
            key = (r["ticker"], r["filed"])
            if key in seen:
                continue
            seen.add(key)
            events.append({"actual": r["date"], "public": r["filed"], "ticker": r["ticker"],
                           "side": "buy", "insider": r["insider"], "value": r["value"]})
    events.sort(key=lambda ev: (ev["public"], ev["ticker"]))
    return events


# ---------------------------------------------------------------- bulk data sets

BULK_URL = ("https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/"
            "%s_form345.zip")
_MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
_TICKER = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z]{1,2})?$")


def quarters(start, end):
    """'2020q4', '2021q2' -> ['2020q4', '2021q1', '2021q2']."""
    def parse(q):
        m = re.fullmatch(r"(\d{4})q([1-4])", q.strip().lower())
        if not m:
            raise EdgarError("a quarter looks like 2024q1, not %r" % q)
        return int(m.group(1)), int(m.group(2))
    y, q = parse(start)
    ey, eq = parse(end)
    out = []
    while (y, q) <= (ey, eq):
        out.append("%dq%d" % (y, q))
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)
    return out


def bulk_date(text):
    """'15-NOV-2022' -> '2022-11-15'."""
    m = re.fullmatch(r"(\d{1,2})-([A-Z]{3})-(\d{4})", (text or "").strip().upper())
    if not m or m.group(2) not in _MONTHS:
        return None
    return "%s-%02d-%02d" % (m.group(3), _MONTHS[m.group(2)], int(m.group(1)))


def clean_ticker(raw):
    """'NYSE: SCS' -> 'SCS'; 'GEF,GEF.B' -> 'GEF'; '[ NONE ]' -> None."""
    t = (raw or "").upper().strip()
    t = re.sub(r"^(NYSE|NASDAQ|AMEX|OTC)\s*[:/]\s*", "", t)
    t = re.split(r"[,;/ ]+|\s+AND\s+", t)[0] if t else ""
    return t if _TICKER.match(t) else None


def bulk_purchases(data):
    """Open-market purchases (code P) from one quarter's zip, as form4 rows.

    One row per transaction; the first reporting owner speaks for the filing,
    as in company_trades."""
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(data))

    def table(name):
        return csv.DictReader(io.TextIOWrapper(z.open(name + ".tsv"), encoding="utf-8", errors="replace"),
                              delimiter="\t", quoting=csv.QUOTE_NONE)
    buys = {}
    for r in table("NONDERIV_TRANS"):
        if r["TRANS_CODE"] == "P" and r.get("TRANS_ACQUIRED_DISP_CD", "A") in ("A", ""):
            buys.setdefault(r["ACCESSION_NUMBER"], []).append(r)
    if not buys:
        return []
    subs = {r["ACCESSION_NUMBER"]: r for r in table("SUBMISSION")
            if r["ACCESSION_NUMBER"] in buys and r["DOCUMENT_TYPE"] in ("4", "4/A")}
    owners = {}
    for r in table("REPORTINGOWNER"):
        if r["ACCESSION_NUMBER"] in subs and r["ACCESSION_NUMBER"] not in owners:
            owners[r["ACCESSION_NUMBER"]] = r
    rows = []
    for acc, sub in subs.items():
        o = owners.get(acc, {})
        rel = set((o.get("RPTOWNER_RELATIONSHIP") or "").split(","))
        ticker = clean_ticker(sub["ISSUERTRADINGSYMBOL"])
        for t in buys[acc]:
            try:
                shares = float(t["TRANS_SHARES"] or 0)
                price = float(t["TRANS_PRICEPERSHARE"] or 0)
            except ValueError:
                shares = price = 0.0
            rows.append({"date": bulk_date(t["TRANS_DATE"]), "code": "P", "filed": bulk_date(sub["FILING_DATE"]),
                         "form": sub["DOCUMENT_TYPE"],
                         "ticker": ticker, "company": sub["ISSUERNAME"], "accession": acc,
                         "insider": o.get("RPTOWNERNAME") or "?", "role": o.get("RPTOWNER_TITLE") or "",
                         "officer": "Officer" in rel, "director": "Director" in rel,
                         "ten_pct": "TenPercentOwner" in rel, "shares": shares, "price": price,
                         "value": round(shares * price, 2) if shares and price else None})
    rows.sort(key=lambda r: (r["filed"] or "", r["accession"]))
    return rows


def load_bulk(fetcher, qs, cache="trader/form4-bulk", log=None):
    """Purchases for these quarters, from the cache or SEC (zips are not kept)."""
    os.makedirs(cache, exist_ok=True)
    rows = []
    for q in qs:
        path = os.path.join(cache, "%s-purchases.json" % q)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                got = json.load(fh)
        else:
            got = bulk_purchases(fetcher.get(BULK_URL % q))
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(got, fh)
            if log:
                log("%s: %d open-market purchase rows" % (q, len(got)))
        rows += got
    return rows


def filter_buys(rows, min_value=0.0, min_price=1.0, insiders="officers-directors"):
    """Drop what is not an insider spending real money at a real price.

    insiders: 'all', 'officers-directors' (no pure 10% owners: those are mostly
    funds), or 'officers'."""
    out, seen = [], set()
    for r in sorted(rows, key=lambda x: (x["filed"] or "", x["accession"])):
        if not r["ticker"] or not r["date"] or not r["filed"]:
            continue
        # a 4/A restates purchases already on a Form 4: count each once, at its first filing
        key = (r["ticker"], r["insider"], r["date"], r["shares"], r["price"])
        if key in seen and r.get("form") == "4/A":
            continue
        seen.add(key)
        if (r["price"] or 0) < min_price or (r["value"] or 0) < min_value:
            continue
        if insiders == "officers" and not r["officer"]:
            continue
        if insiders == "officers-directors" and not (r["officer"] or r["director"]):
            continue
        out.append(r)
    return out


def bulk_events(rows, cluster=False, days=CLUSTER_DAYS, min_insiders=CLUSTER_MIN):
    """to_events per ticker (clusters are found within one company)."""
    by = {}
    for r in rows:
        by.setdefault(r["ticker"], []).append(r)
    events = []
    for t in sorted(by):
        events += to_events(by[t], cluster, days, min_insiders)
    events.sort(key=lambda ev: (ev["public"], ev["ticker"]))
    return events


# ---------------------------------------------------------------- state (watch)

def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"seen": {}}


def save_state(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def unseen(rows, state):
    seen = state.setdefault("seen", {})
    return [r for r in rows if r["accession"] not in seen]


def remember(rows, state, today):
    for r in rows:
        state["seen"].setdefault(r["accession"], today)
    # keep the state small: forget accessions older than a year
    cut = (_dt.date.fromisoformat(today) - _dt.timedelta(days=400)).isoformat()
    state["seen"] = {k: v for k, v in state["seen"].items() if v >= cut}


# ---------------------------------------------------------------- output

def _money(v):
    return "$%s" % "{:,.0f}".format(v) if v is not None else "?"


def describe(r):
    verb = {"P": "BOUGHT", "S": "SOLD"}.get(r["code"], r["what"])
    extra = []
    if r["code"] == "S" and r.get("tax_sale"):
        extra.append("automatic sale to pay tax on vested shares")
    elif r["code"] == "S" and r["planned"]:
        extra.append("planned 10b5-1 sale")
    if r.get("stake_change_pct") is not None and r["code"] in MARKET:
        extra.append("stake %+.1f%%" % r["stake_change_pct"])
    if not r["direct"]:
        extra.append("indirect")
    shares = "{:,.0f}".format(r["shares"]) if r["shares"] else "?"
    price = "$%.2f" % r["price"] if r["price"] else "no price"
    return "%s  %-6s %s (%s) %s %s sh @ %s = %s%s  [filed %s]" % (
        r["date"], r["ticker"] or "?", r["insider"], r["role"], verb, shares, price,
        _money(r["value"]), (" (" + ", ".join(extra) + ")") if extra else "", r["filed"])


def render_trades(name, rows, show_all, since, found, notes, watch=()):
    shown = rows if show_all else market_only(rows)
    out = ["Insider trades in %s since %s (Form 4)%s" % (
        name, since, "" if show_all else ", open market only"), ""]
    if not shown:
        out.append("No %sinsider trades in this window." % ("" if show_all else "open-market "))
    for r in shown:
        flag = "  <- you hold it" if r["ticker"] in watch else ""
        out.append("  " + describe(r) + flag)
    hidden = len(rows) - len(shown)
    if hidden > 0:
        out.append("  (%d grant, exercise, tax and gift rows hidden; --all shows them)" % hidden)
    summ = summarize(rows)
    if summ:
        out += ["", "By insider (open market):"]
        for s in summ:
            bits = []
            if s["buys"]:
                bits.append("bought %s in %d trade(s)" % (_money(s["bought"]), s["buys"]))
            if s["sells"]:
                bits.append("sold %s in %d trade(s)%s" % (
                    _money(s["sold"]), s["sells"],
                    ", %s of it planned" % _money(s["planned_sold"]) if s["planned_sold"] else ""))
            out.append("  %s (%s): %s" % (s["insider"], s["role"], "; ".join(bits)))
    for c in found:
        out += ["", "CLUSTER BUY: %d insiders bought %s between %s and %s (%s in all); public "
                "on %s.%s" % (len(c["insiders"]), c["ticker"], c["start"], c["end"],
                              _money(c["value"]), c["public"],
                              " Officers: %s." % ", ".join(c["officers"]) if c["officers"] else "")]
    if notes:
        out += ["", "Notes:"] + ["  - " + n for n in notes]
    out += ["", "Read this first:"] + ["  - " + c for c in CAVEATS]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def _common(p):
    p.add_argument("--user-agent")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--tickers-file", metavar="FILE", help="company_tickers.json to use")
    p.add_argument("--offline", metavar="DIR", help="read every URL from files in DIR")
    p.add_argument("--limit", type=int, default=40, help="most Form 4s to read per company")
    p.add_argument("--cluster-days", type=int, default=CLUSTER_DAYS)
    p.add_argument("--cluster-min", type=int, default=CLUSTER_MIN)
    p.add_argument("--today", help="YYYY-MM-DD, for reproducible runs")


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("trades", help="one company's insider trades")
    p.add_argument("company", help="ticker or CIK")
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--all", action="store_true", help="also grants, exercises, tax and gifts")
    p.add_argument("--json", action="store_true")
    _common(p)

    p = sub.add_parser("watch", help="new insider filings for your stocks, each shown once")
    p.add_argument("companies", nargs="*", help="tickers or CIKs")
    p.add_argument("--portfolio", nargs="?", const="trader/portfolio.json", default=None,
                   help="also every holding in trader/portfolio.json")
    p.add_argument("--days", type=int, default=14, help="first run: look back this far")
    p.add_argument("--state", default="trader/state/form4.json")
    p.add_argument("--dry-run", action="store_true", help="do not update the state file")
    p.add_argument("--json", action="store_true")
    _common(p)

    p = sub.add_parser("signals", help="insider buys as events for trader-backtest")
    p.add_argument("companies", nargs="+", help="tickers or CIKs")
    p.add_argument("--days", type=int, default=730)
    p.add_argument("--cluster", action="store_true",
                   help="only cluster buys (default: every open-market purchase)")
    p.add_argument("--min-value", type=float, default=0.0, help="skip buys under this many dollars")
    p.add_argument("--out", default="trader/backtest/signals.json")
    _common(p)

    p = sub.add_parser("bulk", help="every company's insider buys from SEC's quarterly data sets")
    p.add_argument("--from", dest="start", required=True, help="first quarter, e.g. 2020q4")
    p.add_argument("--to", dest="end", required=True, help="last quarter, e.g. 2026q3")
    p.add_argument("--cluster", action="store_true", help="only cluster buys")
    p.add_argument("--insiders", choices=["all", "officers-directors", "officers"],
                   default="officers-directors", help="default leaves out pure 10%% owners (mostly funds)")
    p.add_argument("--min-value", type=float, default=0.0, help="skip buys under this many dollars")
    p.add_argument("--min-price", type=float, default=1.0, help="skip trades under this share price")
    p.add_argument("--cache", default="trader/form4-bulk")
    p.add_argument("--out", default="trader/backtest/insiders.json")
    _common(p)
    return ap


def _portfolio_tickers(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        raise EdgarError("could not read %s" % path)
    pos = doc.get("positions", doc)
    items = pos.keys() if isinstance(pos, dict) else [p.get("ticker") or p.get("symbol") for p in pos]
    return sorted({str(t).upper() for t in items if t})


def main(argv=None):
    ap = _parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return _run(a)
    except EdgarError as exc:
        print("form4: %s" % exc, file=sys.stderr)
        return 2


def _run(a):
    ua = e13.user_agent(a.user_agent, a.config)
    if not ua and not a.offline:
        raise EdgarError(e13.UA_HELP)
    fetcher = e13.Fetcher(ua, offline=a.offline)
    if a.cmd == "bulk":
        rows = load_bulk(fetcher, quarters(a.start, a.end), a.cache,
                         log=lambda m: print(m, file=sys.stderr, flush=True))
        kept = filter_buys(rows, a.min_value, a.min_price, a.insiders)
        events = bulk_events(kept, a.cluster, a.cluster_days, a.cluster_min)
        doc = {"kind": "events", "source": "form4-bulk" + ("-cluster" if a.cluster else ""),
               "filer": "insider %s (%s)" % ("cluster buys" if a.cluster else "buys", a.insiders),
               "signals": events,
               "notes": ["%d purchase rows, %d kept (%s, price >= $%g, value >= $%g)" % (
                   len(rows), len(kept), a.insiders, a.min_price, a.min_value)]}
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        print("%d events in %d tickers from %d purchase rows written to %s" % (
            len(events), len({e["ticker"] for e in events}), len(kept), a.out))
        return 0
    today = a.today or _dt.date.today().isoformat()
    since = (_dt.date.fromisoformat(today) - _dt.timedelta(days=a.days)).isoformat()

    if a.cmd == "trades":
        cik, _t = resolve(fetcher, a.company, a.tickers_file)
        notes = []
        name, rows = company_trades(fetcher, cik, since, a.limit, notes)
        found = clusters(rows, a.cluster_days, a.cluster_min)
        if a.json:
            print(json.dumps({"company": name, "cik": cik, "since": since, "trades": rows,
                              "by_insider": summarize(rows), "clusters": found, "notes": notes,
                              "caveats": CAVEATS}, indent=2))
        else:
            sys.stdout.write(render_trades(name, rows, a.all, since, found, notes))
        return 0

    if a.cmd == "watch":
        names = [c.upper() for c in a.companies]
        if a.portfolio:
            names += _portfolio_tickers(a.portfolio)
        names = sorted(set(names))
        if not names:
            raise EdgarError("name some tickers, or use --portfolio")
        state = load_state(a.state)
        first = not state.get("seen")
        report, notes, all_new = [], [], []
        for n in names:
            try:
                cik, _t = resolve(fetcher, n, a.tickers_file)
                name, rows = company_trades(fetcher, cik, since if first else
                                            state.get("last_check", since), a.limit, notes)
            except EdgarError as exc:
                notes.append("%s: %s" % (n, exc))
                continue
            new = unseen(rows, state)
            all_new.extend(new)
            mkt = market_only(new)
            found = clusters(rows, a.cluster_days, a.cluster_min)
            fresh = [c for c in found if c["public"] >= state.get("last_check", since)]
            if mkt or fresh:
                report.append({"company": name, "ticker": n, "trades": mkt, "clusters": fresh})
        if not a.dry_run:
            remember(all_new, state, today)
            state["last_check"] = today
            save_state(a.state, state)
        if a.json:
            print(json.dumps({"new": report, "notes": notes, "caveats": CAVEATS}, indent=2))
            return 0
        if not report:
            print("No new open-market insider trades for %s." % ", ".join(names))
        for item in report:
            print("%s (%s):" % (item["company"], item["ticker"]))
            for r in item["trades"]:
                print("  " + describe(r))
            for c in item["clusters"]:
                print("  CLUSTER BUY: %d insiders, %s, %s to %s" % (
                    len(c["insiders"]), _money(c["value"]), c["start"], c["end"]))
        for n in notes:
            print("note: " + n)
        return 0

    if a.cmd == "signals":
        events, notes = [], []
        for n in a.companies:
            cik, _t = resolve(fetcher, n, a.tickers_file)
            _name, rows = company_trades(fetcher, cik, since, a.limit, notes)
            events += to_events(rows, a.cluster, a.cluster_days, a.cluster_min, a.min_value)
        events.sort(key=lambda ev: (ev["public"], ev["ticker"]))
        doc = {"kind": "events", "source": "form4" + ("-cluster" if a.cluster else ""),
               "filer": "insider %s" % ("cluster buys" if a.cluster else "buys"),
               "signals": events, "notes": notes}
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
        print("%d insider buy events written to %s" % (len(events), a.out))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
