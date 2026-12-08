#!/usr/bin/env python3
"""Senate stock trades for trader-pelosi. Standard library only.

Senators file Periodic Transaction Reports (PTRs) on the Senate's eFD site
(efdsearch.senate.gov), not with the House Clerk. This reads them and writes
each report in the same shape as a House report, so score.py, the backtest
and the morning brief treat both chambers alike.

    python3 senate.py accept                          # once: record that YOU accept the site's terms
    python3 senate.py new --tickers NVDA AAPL --json  # reports not seen at the last check
    python3 senate.py collect --since 2024-01-01      # every PTR since then, into trader/pelosi/reports
    python3 senate.py fetch 66d86a8b-53af-49e8-b99d-95da7b3bdbe6 --json

The site shows reports only after you agree to its terms. Under the Ethics
in Government Act it is unlawful to use these reports for any unlawful
purpose; for any commercial purpose other than news and media; to determine
anyone's credit rating; or to solicit money for political, charitable or
other purposes. Personal research fits; selling the data or a product built
on it does not. This tool ticks the site's agreement box only after you
have run `senate.py accept`, which records your acceptance in
trader/config.json.

Paper filings are scanned images: they are listed and flagged, not read.
Not financial advice. Nothing here places an order.
"""

import argparse
import datetime as _dt
import html as _html
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://efdsearch.senate.gov"
HOME, SEARCH, DATA = "/search/home/", "/search/", "/search/report/data/"
PTR_TYPE = "[11]"
CONFIG = "trader/config.json"
REPORTS = "trader/pelosi/reports"
STATE = "trader/state/senate.json"
FIRST_DAYS = 45  # first `new`: look back this far (the disclosure deadline)
PAGE = 100
UA = "trader-bot research (python urllib)"
TERMS = ("The Senate's eFD site requires agreeing that you will not use these reports for any unlawful "
         "purpose; for any commercial purpose other than news and media; to determine anyone's credit "
         "rating; or to solicit money for political, charitable or other purposes (Ethics in Government "
         "Act). If you accept, run: python3 senate.py accept")

TYPES = {"purchase": "P", "sale (full)": "S", "sale": "S", "sale (partial)": "S (partial)", "exchange": "E"}
TYPE_NAMES = {"P": "purchase", "S": "sale", "S (partial)": "partial sale", "E": "exchange"}
OWNERS = {"self": ("", "self"), "spouse": ("SP", "spouse"), "joint": ("JT", "joint"),
          "child": ("DC", "dependent child"), "dependent child": ("DC", "dependent child")}
ASSET_TYPES = {"stock": "ST", "stock option": "OP"}  # everything else: kept, but not scored
AMOUNT = re.compile(r"\$([\d,]+)")
LEAD_TICKER = re.compile(r"^([A-Z]{1,5}(?:\.[A-Z])?)\s+-\s+")
OPTION = re.compile(r"Option Type:\s*(Call|Put).*?Strike price:\s*\$?([\d,.]+).*?Expires:\s*([\d/-]+)",
                    re.I | re.S)


class SenateError(Exception):
    pass


# ---------------------------------------------------------------- terms

def accepted(config=CONFIG):
    try:
        with open(config, encoding="utf-8") as fh:
            return json.load(fh).get("senate_terms_accepted")
    except (OSError, ValueError):
        return None


def accept(config=CONFIG, today=None):
    doc = {}
    if os.path.isfile(config):
        with open(config, encoding="utf-8") as fh:
            doc = json.load(fh)
    doc["senate_terms_accepted"] = today or _dt.date.today().isoformat()
    os.makedirs(os.path.dirname(config) or ".", exist_ok=True)
    with open(config, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    return doc["senate_terms_accepted"]


# ---------------------------------------------------------------- the site

class Site(object):
    """One browsing session: agree to the terms, then search and read reports."""

    def __init__(self, offline=None, pause=1.0):
        self.offline = offline
        self.pause = pause
        self._last = 0.0
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.ready = False

    def _open(self, path, data=None, headers=None):
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        h = {"User-Agent": UA}
        h.update(headers or {})
        body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
        try:
            with self.opener.open(urllib.request.Request(BASE + path, data=body, headers=h), timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise SenateError("the Senate site said %s for %s" % (exc.code, path))
        except urllib.error.URLError as exc:
            raise SenateError("could not reach efdsearch.senate.gov: %s" % exc.reason)

    def _csrf(self):
        for c in self.jar:
            if c.name == "csrftoken":
                return c.value
        return ""

    def agree(self):
        """Tick the site's agreement box, as a person does on the home page."""
        page = self._open(HOME)
        m = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)
        if not m:
            raise SenateError("the Senate site's home page changed: no agreement form found")
        self._open(HOME, {"prohibition_agreement": "1", "csrfmiddlewaretoken": m.group(1)},
                   {"Referer": BASE + HOME})
        self.ready = True

    def search(self, since, until=None):
        """Every PTR filed in [since, until], as search rows."""
        if self.offline:
            with open(os.path.join(self.offline, "search.json"), encoding="utf-8") as fh:
                return parse_search(json.load(fh)["data"], since, until)
        if not self.ready:
            self.agree()
        rows, start = [], 0
        while True:
            body = self._open(DATA, {
                "start": str(start), "length": str(PAGE), "report_types": PTR_TYPE, "filer_types": "[]",
                "submitted_start_date": _mdy(since) + " 00:00:00",
                "submitted_end_date": (_mdy(until) + " 23:59:59") if until else "",
                "candidate_state": "", "senator_state": "", "office_id": "", "first_name": "",
                "last_name": "", "csrfmiddlewaretoken": self._csrf()},
                {"Referer": BASE + SEARCH, "X-CSRFToken": self._csrf(), "X-Requested-With": "XMLHttpRequest"})
            try:
                doc = json.loads(body)
            except ValueError:
                raise SenateError("the Senate search did not answer with JSON (the site may have changed)")
            page = doc.get("data") or []
            rows += page
            start += PAGE
            if not page or start >= int(doc.get("recordsTotal") or 0):
                break
        return parse_search(rows, since, until)

    def report_page(self, link):
        if self.offline:
            with open(os.path.join(self.offline, "%s.html" % link.rstrip("/").split("/")[-1]),
                      encoding="utf-8") as fh:
                return fh.read()
        if not self.ready:
            self.agree()
        return self._open(link)


def _mdy(iso_date):
    y, m, d = iso_date.split("-")
    return "%s/%s/%s" % (m, d, y)


def iso(mdy):
    """'12/07/2026' -> '2026-12-07'; '2026-08-21' stays."""
    s = (mdy or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    return "%s-%02d-%02d" % (m.group(3), int(m.group(1)), int(m.group(2))) if m else None


def parse_search(rows, since=None, until=None):
    """[first, last, office, link html, filed] -> filings, newest first."""
    out = []
    for r in rows:
        if len(r) < 5:
            continue
        m = re.search(r'href="([^"]+)"', r[3])
        if not m:
            continue
        link = m.group(1)
        kind = "paper" if "/paper/" in link else "ptr"
        uuid = link.rstrip("/").split("/")[-1]
        filed = iso(r[4])
        if (since and filed and filed < since) or (until and filed and filed > until):
            continue
        office = _html.unescape(r[2])
        label = re.sub(r"\s*\([^)]*\)\s*$", "", office).strip()  # "(Senator)", "(Former Senator)"
        if "," in label:
            last, first = [x.strip() for x in label.split(",", 1)]
            name = "%s %s" % (first, last)
        else:  # paper filings carry only "Senator" there: use the name columns
            name = " ".join(_html.unescape("%s %s" % (r[0], r[1])).split())
        title = re.sub(r"<[^>]+>", "", r[3]).strip()
        out.append({"doc_id": "senate-%s" % uuid, "uuid": uuid, "name": "Sen. " + name, "office": office,
                    "filed": filed, "kind": kind, "amendment": "amendment" in title.lower(),
                    "title": title, "url": BASE + link, "link": link, "chamber": "senate"})
    out.sort(key=lambda f: (f["filed"] or "", f["doc_id"]), reverse=True)
    return out


# ---------------------------------------------------------------- one report

def _cells(tr):
    cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
    return cells


def _text(cell):
    t = re.sub(r"<br\s*/?>", " ", cell)
    t = re.sub(r"<[^>]+>", " ", t)
    return " ".join(_html.unescape(t).split())


def parse_row(cells, filed=None):
    """One transaction row (9 cells) -> a row in the House report shape."""
    if len(cells) < 8:
        return None
    _n, date, owner, ticker, asset, atype, ttype, amount = [_text(c) for c in cells[:8]]
    comment = _text(cells[8]) if len(cells) > 8 else ""
    name_only = _text(re.sub(r'<div class="text-muted">.*?</div>', "", cells[4], flags=re.S))
    if ticker in ("", "--"):
        m = LEAD_TICKER.match(name_only)
        ticker = m.group(1) if m else None
    code = TYPES.get(ttype.lower())
    own = OWNERS.get(owner.lower(), ("", owner.lower() or "self"))
    nums = [int(x.replace(",", "")) for x in AMOUNT.findall(amount)]
    row = {"owner": own[0], "owner_name": own[1], "type": code or ttype, "type_name": TYPE_NAMES.get(code, ttype),
           "date": iso(date), "amount": amount, "amount_low": nums[0] if nums else None,
           "amount_high": nums[1] if len(nums) > 1 else None, "ticker": ticker or None,
           "asset": LEAD_TICKER.sub("", name_only).strip(" -"), "asset_type": ASSET_TYPES.get(atype.lower(), atype),
           "asset_type_name": atype, "description": comment if comment not in ("", "--") else None}
    opt = OPTION.search(asset)
    if opt or atype.lower() == "stock option":
        row["asset_type"] = "OP"
        if opt:
            row["option"] = {"contracts": None, "kind": opt.group(1).lower(),
                             "strike": float(opt.group(2).replace(",", "")), "expires": iso(opt.group(3)),
                             "exercised": "exercise" in (comment or "").lower()}
    if filed and row["date"]:
        days = (_dt.date.fromisoformat(filed) - _dt.date.fromisoformat(row["date"])).days
        row["days_to_disclose"] = days
        row["late"] = days > FIRST_DAYS
    return row


def parse_report(page, filing):
    """A PTR page -> a report in the House shape."""
    body = page[page.find("<tbody"):page.find("</tbody>")] if "<tbody" in page else ""
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        r = parse_row(_cells(tr), filing.get("filed"))
        if r:
            rows.append(r)
    return {"name": filing["name"], "status": "Senator", "district": None, "chamber": "senate",
            "doc_id": filing["doc_id"], "filed": filing["filed"], "url": filing["url"],
            "amendment": filing.get("amendment", False), "rows": rows}


def read(site, filing):
    """The report for a filing, or a stub for a scanned paper filing."""
    if filing["kind"] == "paper":
        return {"name": filing["name"], "status": "Senator", "district": None, "chamber": "senate",
                "doc_id": filing["doc_id"], "filed": filing["filed"], "url": filing["url"],
                "scanned": True, "rows": []}
    return parse_report(site.report_page(filing["link"]), filing)


# ---------------------------------------------------------------- state

def load_state(path=STATE):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"seen": []}


def save_state(state, path=STATE):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def since_for(state, today, days=FIRST_DAYS):
    """Search from a few days before the last check (late postings), or FIRST_DAYS back."""
    last = (state.get("last_check") or "")[:10]
    if last:
        return (_dt.date.fromisoformat(last) - _dt.timedelta(days=7)).isoformat()
    return (_dt.date.fromisoformat(today) - _dt.timedelta(days=days)).isoformat()


# ---------------------------------------------------------------- CLI

def _need_terms(a):
    if a.offline:
        return
    if not accepted(a.config):
        raise SenateError(TERMS)


def render(rep, tickers=()):
    out = ["%s, filed %s%s  %s" % (rep["name"], rep["filed"], " (amendment)" if rep.get("amendment") else "",
                                    rep["url"])]
    if rep.get("scanned"):
        out.append("  scanned paper filing: open the link to read it")
    for r in rep["rows"]:
        flag = "  <-- on your list" if r.get("ticker") and r["ticker"] in tickers else ""
        what = r["type_name"]
        if r.get("option"):
            what += " %s option (strike $%g, expires %s)" % (r["option"]["kind"], r["option"]["strike"],
                                                            r["option"]["expires"])
        out.append("  %s %-6s %s, %s, %s (%s)%s" % (r["date"], r.get("ticker") or "--", what, r["amount"],
                                                   r["asset"][:40], r["owner_name"], flag))
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--config", default=CONFIG)
        p.add_argument("--offline", metavar="DIR", help="search.json and <uuid>.html files")
        p.add_argument("--pause", type=float, default=1.0, help="seconds between requests (default 1)")
        p.add_argument("--today", help="YYYY-MM-DD, for reproducible runs")
    p = sub.add_parser("accept", help="record that you accept the Senate site's terms")
    p.add_argument("--config", default=CONFIG)
    p = sub.add_parser("new", help="reports not seen at the last check")
    p.add_argument("--tickers", nargs="*", default=[], help="flag trades in these")
    p.add_argument("--state", default=STATE)
    p.add_argument("--dry-run", action="store_true", help="do not update the state file")
    p.add_argument("--json", action="store_true")
    common(p)
    p = sub.add_parser("collect", help="every PTR in a date range, saved for score.py")
    p.add_argument("--since", required=True, help="YYYY-MM-DD")
    p.add_argument("--until")
    p.add_argument("--out", default=REPORTS)
    common(p)
    p = sub.add_parser("fetch", help="one report by its id")
    p.add_argument("uuid")
    p.add_argument("--json", action="store_true")
    common(p)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return _run(a)
    except SenateError as exc:
        print("senate: %s" % exc, file=sys.stderr)
        return 2


def _run(a):
    if a.cmd == "accept":
        print(TERMS.split(" If you accept")[0])
        print("Recorded your acceptance on %s in %s." % (accept(a.config), a.config))
        return 0
    _need_terms(a)
    site = Site(a.offline, a.pause)
    today = a.today or _dt.date.today().isoformat()

    if a.cmd == "fetch":
        filing = {"doc_id": "senate-%s" % a.uuid, "uuid": a.uuid, "name": "Senator", "filed": None,
                  "kind": "ptr", "link": "/search/view/ptr/%s/" % a.uuid, "url": BASE + "/search/view/ptr/%s/" % a.uuid}
        rep = read(site, filing)
        print(json.dumps(rep, indent=2) if a.json else render(rep), end="" if not a.json else "\n")
        return 0 if rep["rows"] else 1

    if a.cmd == "collect":
        filings = site.search(a.since, a.until)
        os.makedirs(a.out, exist_ok=True)
        saved = have = scanned = 0
        for i, f in enumerate(filings, 1):
            path = os.path.join(a.out, "%s.json" % f["doc_id"])
            if os.path.isfile(path):
                have += 1
                continue
            rep = read(site, f)
            scanned += 1 if rep.get("scanned") else 0
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(rep, fh, indent=2)
            saved += 1
            if i % 25 == 0:
                print("%d of %d filings looked at, %d saved so far" % (i, len(filings), saved), flush=True)
        print("%d Senate PTR(s) saved to %s, %d already there; %d are scanned paper filings that cannot "
              "be scored." % (saved, a.out, have, scanned))
        return 0

    # new
    state = load_state(a.state)
    seen = set(state.get("seen", []))
    filings = site.search(since_for(state, today), today)
    fresh = [f for f in filings if f["doc_id"] not in seen]
    tickers = {t.upper() for t in a.tickers}
    reports = []
    for f in fresh:
        reports.append({"filing": f, "report": read(site, f)})
    if not a.dry_run:
        state["seen"] = sorted(seen | {f["doc_id"] for f in filings})
        state["last_check"] = _dt.datetime.now().replace(microsecond=0).isoformat()
        save_state(state, a.state)
    if a.json:
        print(json.dumps({"new": fresh, "reports": reports}, indent=2))
    else:
        if not fresh:
            print("No new Senate trade reports.")
        for rep in reports:
            sys.stdout.write(render(rep["report"], tickers))
        print("Not financial advice. Senate data: personal research only, under the site's terms.")
    return 0 if fresh else 1


if __name__ == "__main__":
    sys.exit(main())
