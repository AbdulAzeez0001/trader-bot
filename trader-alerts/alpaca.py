#!/usr/bin/env python3
"""Alpaca market data for trader-alerts and trader-backtest. Standard library only.

Alpaca's market data API is free with any Alpaca account (paper trading is
enough) and, unlike the Yahoo chart JSON, it is an official, documented API.

    python3 alpaca.py check                       # are the keys set and working?
    python3 alpaca.py quote AAPL KO               # latest trade and day bar per ticker
    python3 alpaca.py bars AAPL --start 2025-01-01 --end 2025-12-31

Keys come from the environment, never from a file in the project and never
from the chat. Either pair works:
    ALPACA_API_KEY and ALPACA_SECRET_KEY     (the names the Alpaca MCP server uses)
    APCA_API_KEY_ID and APCA_API_SECRET_KEY  (the names Alpaca's own SDKs use)

Feeds:
  - quotes default to "iex" (free plan, real time, but IEX's own trades only,
    a few percent of volume, so the last price can lag the consolidated tape);
  - daily history defaults to "sip" (every US exchange; the free plan allows it
    for anything older than 15 minutes) and falls back to "iex" if the plan
    refuses.
Daily bars come split- and dividend-adjusted ("adjustment=all") plus raw, so
trader-backtest gets the same close / adjclose pair it gets from Yahoo.

Offline (the tests): DIR/alpaca-snapshots.json, DIR/alpaca-bars-<adjustment>.json
and DIR/alpaca-bars-<adjustment>-<page token>.json stand in for the network.
"""

import argparse
import datetime as _dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DATA = "https://data.alpaca.markets"
CHUNK = 100  # symbols per request
UA = "trader-skill/1.0 (+https://github.com/Jakeschincariol/trader-skill)"
KEY_HELP = ("Alpaca keys are not set. Make a free Alpaca account (paper trading is enough), "
            "create API keys on its dashboard, then set them in your shell, not in a file in "
            "the project and not in the chat:\n"
            "  export ALPACA_API_KEY=...\n"
            "  export ALPACA_SECRET_KEY=...")


class AlpacaError(Exception):
    pass


def keys(env=None):
    env = os.environ if env is None else env
    for a, b in (("ALPACA_API_KEY", "ALPACA_SECRET_KEY"),
                 ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")):
        if env.get(a, "").strip() and env.get(b, "").strip():
            return env[a].strip(), env[b].strip()
    return None


def norm(sym):
    """BRK-B / BRK/B -> BRK.B (Alpaca writes share classes with a dot)."""
    return sym.upper().replace("-", ".").replace("/", ".")


class Client(object):
    def __init__(self, creds=None, offline=None, pause=0.35, retries=2):
        self.creds = creds if creds is not None else keys()
        self.offline = offline
        self.pause = pause
        self.retries = retries
        self._last = 0.0
        if not self.creds and not offline:
            raise AlpacaError(KEY_HELP)

    def _offline_file(self, path, params):
        if path.endswith("/snapshots"):
            name = "alpaca-snapshots.json"
        else:
            name = "alpaca-bars-%s%s.json" % (params.get("adjustment", "raw"),
                                              "-" + params["page_token"] if params.get("page_token") else "")
        full = os.path.join(self.offline, name)
        if not os.path.isfile(full):
            raise AlpacaError("offline: no file %s" % full)
        with open(full, encoding="utf-8") as fh:
            return json.load(fh)

    def get(self, path, params):
        if self.offline:
            return self._offline_file(path, params)
        url = DATA + path + "?" + urllib.parse.urlencode(params)
        headers = {"APCA-API-KEY-ID": self.creds[0], "APCA-API-SECRET-KEY": self.creds[1],
                   "Accept": "application/json", "User-Agent": UA}
        for attempt in range(self.retries + 1):
            gap = time.time() - self._last
            if gap < self.pause:
                time.sleep(self.pause - gap)
            self._last = time.time()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                            timeout=30) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:300]
                if e.code == 429 and attempt < self.retries:
                    time.sleep(float(e.headers.get("Retry-After") or 3))
                    continue
                if e.code in (401, 403):
                    raise AlpacaError("Alpaca said %d: %s. Check the keys, and that your plan "
                                      "includes this feed." % (e.code, body.strip() or "forbidden"),
                                      ) from None
                raise AlpacaError("Alpaca said %d for %s: %s" % (e.code, path, body)) from None
            except urllib.error.URLError as e:
                raise AlpacaError("could not reach data.alpaca.markets: %s" % e.reason) from None
            except ValueError:
                raise AlpacaError("Alpaca returned something that is not JSON for %s" % path)
        raise AlpacaError("Alpaca kept saying 429 (too many requests); try again in a minute")


# ---------------------------------------------------------------- quotes

def parse_snapshot(sym, snap):
    """One /v2/stocks/snapshots entry -> the quote dict trader-alerts uses."""
    if not snap:
        raise AlpacaError("Alpaca has no data for %s (check the ticker)" % sym)
    trade = snap.get("latestTrade") or {}
    day = snap.get("dailyBar") or {}
    prev = snap.get("prevDailyBar") or {}
    price = trade.get("p") or day.get("c")
    if not price:
        raise AlpacaError("Alpaca has no price for %s" % sym)
    when = trade.get("t") or day.get("t") or ""
    if when:
        when = when[:19] + "Z"
    return {"symbol": sym, "price": float(price), "open": day.get("o"), "high": day.get("h"),
            "low": day.get("l"), "prev_close": prev.get("c"), "time": when, "source": "alpaca"}


def quotes(symbols, client, feed="iex"):
    """{SYM: quote} and [errors]; SYM spelled as the caller spelled it (upper case)."""
    out, errors = {}, []
    wanted = [s.upper() for s in symbols]
    for i in range(0, len(wanted), CHUNK):
        part = wanted[i:i + CHUNK]
        try:
            data = client.get("/v2/stocks/snapshots",
                              {"symbols": ",".join(norm(s) for s in part), "feed": feed})
        except AlpacaError as e:
            errors.extend("%s: %s" % (s, e) for s in part)
            continue
        data = data.get("snapshots", data) if isinstance(data, dict) else {}
        for s in part:
            try:
                out[s] = parse_snapshot(s, data.get(norm(s)))
            except AlpacaError as e:
                errors.append(str(e))
    return out, errors


# ---------------------------------------------------------------- daily history

def _bars(client, syms, start, end, adjustment, feed):
    """{ALPACA_SYM: {date: close}} for one adjustment, every page."""
    out, token = {}, None
    while True:
        params = {"symbols": ",".join(syms), "timeframe": "1Day", "start": start.isoformat(),
                  "end": end.isoformat(), "adjustment": adjustment, "feed": feed,
                  "limit": 10000, "sort": "asc"}
        if token:
            params["page_token"] = token
        data = client.get("/v2/stocks/bars", params)
        for sym, rows in (data.get("bars") or {}).items():
            series = out.setdefault(sym, {})
            for b in rows or []:
                try:
                    series[_dt.date.fromisoformat(b["t"][:10])] = float(b["c"])
                except (KeyError, TypeError, ValueError):
                    continue
        token = data.get("next_page_token")
        if not token:
            return out


def history(symbols, start, end, client, feed="sip", notes=None):
    """{SYM: [(date, close, adjclose)]} oldest first, for every symbol Alpaca knows.

    Symbols with no bars are simply absent; the caller says which."""
    wanted = [s.upper() for s in symbols]
    result = {}
    for i in range(0, len(wanted), CHUNK):
        part = wanted[i:i + CHUNK]
        syms = [norm(s) for s in part]
        use = feed
        try:
            adj = _bars(client, syms, start, end, "all", use)
        except AlpacaError as e:
            if use != "sip" or "403" not in str(e):
                raise
            use = "iex"
            if notes is not None:
                notes.append("Alpaca refused the SIP feed on this plan; used IEX closes, which "
                             "can differ slightly from the official close.")
            adj = _bars(client, syms, start, end, "all", use)
        raw = _bars(client, syms, start, end, "raw", use)
        for s, a in zip(part, syms):
            series = adj.get(a)
            if not series:
                continue
            r = raw.get(a, {})
            result[s] = [(day, r.get(day, close), close) for day, close in sorted(series.items())]
    return result


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("check", help="are the keys set and working?")
    p = sub.add_parser("quote", help="latest trade and day bar")
    p.add_argument("symbols", nargs="+")
    p.add_argument("--feed", default="iex", choices=["iex", "sip", "delayed_sip"])
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("bars", help="daily closes, adjusted and raw")
    p.add_argument("symbols", nargs="+")
    p.add_argument("--start", required=True)
    p.add_argument("--end", default=_dt.date.today().isoformat())
    p.add_argument("--feed", default="sip", choices=["iex", "sip"])
    for p in sub.choices.values():
        p.add_argument("--offline", metavar="DIR")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        client = Client(offline=a.offline)
        if a.cmd == "check":
            q, err = quotes(["SPY"], client)
            if not q:
                raise AlpacaError("; ".join(err))
            print("Alpaca keys work: SPY last $%.2f at %s (IEX feed)." % (q["SPY"]["price"],
                                                                         q["SPY"]["time"]))
            return 0
        if a.cmd == "quote":
            q, err = quotes(a.symbols, client, a.feed)
            if a.json:
                print(json.dumps({"quotes": q, "errors": err}, indent=2))
            else:
                for s, x in q.items():
                    print("%-6s $%.2f  prev close %s  %s" % (s, x["price"], x["prev_close"], x["time"]))
                for e in err:
                    print("error: " + e)
            return 0 if q else 1
        notes = []
        h = history(a.symbols, _dt.date.fromisoformat(a.start), _dt.date.fromisoformat(a.end),
                    client, a.feed, notes)
        for s in [x.upper() for x in a.symbols]:
            rows = h.get(s)
            print("%-6s %s" % (s, "%d days, %s to %s, last close $%.2f (adjusted $%.2f)" % (
                len(rows), rows[0][0], rows[-1][0], rows[-1][1], rows[-1][2]) if rows else "no bars"))
        for n in notes:
            print("note: " + n)
        return 0
    except AlpacaError as e:
        print("alpaca: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
