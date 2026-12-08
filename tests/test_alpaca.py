"""Alpaca market data. The fixtures follow the API's response shape with made-up prices."""

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from unittest import mock

from _load import FIX, load

al = load("trader-alerts", "alpaca")
alerts = load("trader-alerts", "alerts")
bt = load("trader-backtest", "backtest")
DIR = os.path.join(FIX, "trader-alpaca")
YDIR = os.path.join(FIX, "trader-alerts")
D = dt.date
NO_KEYS = {"ALPACA_API_KEY": "", "ALPACA_SECRET_KEY": "", "APCA_API_KEY_ID": "",
           "APCA_API_SECRET_KEY": ""}


class Keys(unittest.TestCase):
    def test_both_names_work(self):
        self.assertEqual(al.keys({"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}), ("k", "s"))
        self.assertEqual(al.keys({"APCA_API_KEY_ID": "k2", "APCA_API_SECRET_KEY": "s2"}), ("k2", "s2"))
        self.assertIsNone(al.keys({"ALPACA_API_KEY": "k"}))  # half a pair is no pair
        self.assertIsNone(al.keys({}))

    def test_no_keys_no_client(self):
        with mock.patch.dict(os.environ, NO_KEYS):
            with self.assertRaises(al.AlpacaError) as cm:
                al.Client()
        self.assertIn("not in the chat", str(cm.exception))

    def test_share_class_spelling(self):
        self.assertEqual(al.norm("brk-b"), "BRK.B")
        self.assertEqual(al.norm("BRK/B"), "BRK.B")


class Quotes(unittest.TestCase):
    def setUp(self):
        self.client = al.Client(offline=DIR)

    def test_snapshot_to_quote(self):
        q, errors = al.quotes(["AAPL", "BRK-B", "ZZZZ"], self.client)
        self.assertEqual(sorted(q), ["AAPL", "BRK-B"])
        a = q["AAPL"]
        self.assertEqual((a["price"], a["prev_close"], a["open"], a["source"]),
                         (250.10, 247.00, 248.0, "alpaca"))
        self.assertEqual(a["time"], "2026-10-13T19:59:58Z")
        self.assertEqual(len(errors), 1)
        self.assertIn("ZZZZ", errors[0])

    def test_falls_back_to_the_day_close(self):
        q = al.parse_snapshot("X", {"dailyBar": {"c": 12.5, "t": "2026-10-13T04:00:00Z"}})
        self.assertEqual(q["price"], 12.5)
        with self.assertRaises(al.AlpacaError):
            al.parse_snapshot("X", {})


class History(unittest.TestCase):
    def test_pages_and_both_adjustments(self):
        h = al.history(["AAPL", "SPY", "GONE"], D(2026, 10, 1), D(2026, 10, 9),
                       al.Client(offline=DIR))
        self.assertEqual(sorted(h), ["AAPL", "SPY"])
        self.assertEqual(len(h["AAPL"]), 5)  # three days on page one, two on page two
        self.assertEqual(h["AAPL"][0], (D(2026, 10, 5), 100.0, 99.0))  # raw close, adjusted close
        self.assertEqual(h["SPY"][-1], (D(2026, 10, 9), 604.0, 591.92))

    def test_sip_refused_falls_back_to_iex(self):
        calls = []

        class Plan(al.Client):
            def get(self, path, params):
                calls.append(params["feed"])
                if params["feed"] == "sip":
                    raise al.AlpacaError("Alpaca said 403: subscription does not permit querying "
                                         "recent SIP data.")
                return {"bars": {"AAPL": [{"t": "2026-10-05T04:00:00Z", "c": 100.0}]}}
        notes = []
        h = al.history(["AAPL"], D(2026, 10, 1), D(2026, 10, 9), Plan(creds=("k", "s")), notes=notes)
        self.assertEqual(h["AAPL"], [(D(2026, 10, 5), 100.0, 100.0)])
        self.assertEqual(calls, ["sip", "iex", "iex"])
        self.assertIn("IEX", notes[0])


class Http(unittest.TestCase):
    def err(self, code, headers=None):
        return urllib.error.HTTPError("https://data.alpaca.markets/x", code, "x",
                                      headers or {}, io.BytesIO(b'{"message":"forbidden."}'))

    def test_headers_carry_the_keys_and_403_explains(self):
        seen = {}

        def opener(req, timeout=None):
            seen.update(dict(req.header_items()))
            raise self.err(403)
        client = al.Client(creds=("KEYID", "SECRET"), pause=0)
        with mock.patch.object(al.urllib.request, "urlopen", opener):
            with self.assertRaises(al.AlpacaError) as cm:
                client.get("/v2/stocks/snapshots", {"symbols": "AAPL"})
        self.assertEqual(seen.get("Apca-api-key-id"), "KEYID")
        self.assertIn("Check the keys", str(cm.exception))
        self.assertNotIn("SECRET", str(cm.exception))

    def test_429_waits_and_retries(self):
        answers = [self.err(429, {"Retry-After": "0"})]

        class Ok(object):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"AAPL": null}'

        def opener(req, timeout=None):
            if answers:
                raise answers.pop()
            return Ok()
        with mock.patch.object(al.urllib.request, "urlopen", opener):
            self.assertEqual(al.Client(creds=("k", "s"), pause=0).get("/v2/stocks/snapshots", {}),
                             {"AAPL": None})


class Fallback(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for name in os.listdir(YDIR):  # Yahoo quote files next to the Alpaca ones
            shutil.copy(os.path.join(YDIR, name), self.dir)
        for name in os.listdir(DIR):
            shutil.copy(os.path.join(DIR, name), self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_alerts_auto_uses_alpaca_then_yahoo(self):
        with mock.patch.dict(os.environ, NO_KEYS):
            q, errors = alerts.get_quotes(["AAPL", "KO", "NOPE"], "auto", self.dir)
        self.assertEqual(q["AAPL"]["source"], "alpaca")
        self.assertEqual(q["KO"]["source"], "yahoo")  # not in the Alpaca file
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("NOPE: alpaca:"))
        self.assertIn("yahoo:", errors[0])

    def test_alerts_auto_without_keys_is_yahoo(self):
        with mock.patch.dict(os.environ, NO_KEYS):
            self.assertEqual(alerts.auto_order(YDIR), ["yahoo", "stooq"])
            q, _ = alerts.get_quotes(["AAPL"], "auto", YDIR)
        self.assertEqual(q["AAPL"]["source"], "yahoo")

    def test_backtest_prices_auto(self):
        hist = os.path.join(self.dir, "history")
        buf = io.StringIO()
        with mock.patch.dict(os.environ, NO_KEYS), contextlib.redirect_stdout(buf):
            code = bt.main(["prices", "AAPL", "KO", "GONE", "--start", "2026-10-01",
                            "--end", "2026-10-09", "--offline", self.dir, "--history", hist])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("3 of 4 tickers", out)  # AAPL, KO, SPY; GONE nowhere
        self.assertIn("2 from alpaca, 1 from yahoo", out)
        self.assertIn("GONE (alpaca: no bars / yahoo:", out)
        self.assertEqual(bt.read_history(hist, "AAPL")[D(2026, 10, 9)], 102.96)
        self.assertEqual(bt.read_history(hist, "KO", adjusted=False)[D(2026, 10, 9)], 72.0)


if __name__ == "__main__":
    unittest.main()
