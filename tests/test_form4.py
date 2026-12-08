"""Form 4 insider trades. The fixtures are a made-up company (Example Robotics,
EXRB) with made-up insiders, written in the real Form 4 XML layout."""

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

f4 = load("trader-copycat", "form4")
bt = load("trader-backtest", "backtest")
DIR = os.path.join(FIX, "trader-form4")
TICK = os.path.join(DIR, "company_tickers.json")


def xml(acc):
    with open(os.path.join(DIR, acc.replace("-", ""), "wk-form4.xml"), "rb") as fh:
        return fh.read()


def rows():
    fetcher = f4.e13.Fetcher(None, offline=DIR)
    return f4.company_trades(fetcher, "0000999901", "2026-01-01")


def cli(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = f4.main(list(args) + ["--offline", DIR, "--tickers-file", TICK])
    return code, buf.getvalue()


class Parse(unittest.TestCase):
    def test_open_market_buy(self):
        doc = f4.parse_form4(xml("0009999010-26-000001"))
        self.assertEqual(doc["issuer"], {"cik": "0000999901", "name": "Example Robotics Inc",
                                         "ticker": "EXRB"})
        self.assertEqual(doc["owners"][0]["name"], "Alpha Jane")
        self.assertEqual(doc["owners"][0]["role"], "Chief Executive Officer, Director")
        t = doc["trades"][0]
        self.assertEqual((t["date"], t["code"], t["shares"], t["price"], t["value"]),
                         ("2026-09-01", "P", 10000.0, 20.0, 200000.0))
        self.assertTrue(t["acquired"])
        self.assertEqual(t["stake_change_pct"], 10.0)  # 100,000 -> 110,000
        self.assertFalse(t["planned"])

    def test_planned_sale_by_checkbox_and_by_footnote(self):
        self.assertTrue(f4.parse_form4(xml("0009999010-26-000004"))["trades"][0]["planned"])
        t = f4.parse_form4(xml("0009999010-26-000005"))["trades"][0]
        self.assertTrue(t["planned"])
        self.assertEqual(t["stake_change_pct"], -10.0)

    def test_grant_without_price_and_tax_withholding(self):
        doc = f4.parse_form4(xml("0009999010-26-000006"))
        self.assertEqual([t["code"] for t in doc["trades"]], ["A", "F"])
        self.assertIsNone(doc["trades"][0]["price"])
        self.assertIsNone(doc["trades"][0]["value"])
        self.assertEqual(doc["derivative_rows"], 1)

    def test_indirect_holding(self):
        self.assertFalse(f4.parse_form4(xml("0009999010-26-000002"))["trades"][0]["direct"])

    def test_not_a_form4(self):
        with self.assertRaises(f4.EdgarError):
            f4.parse_form4(b"<html><body>hello</body></html>")
        with self.assertRaises(f4.EdgarError):
            f4.parse_form4(b"not xml")

    def test_raw_name_strips_the_stylesheet_folder(self):
        self.assertEqual(f4.raw_name("xslF345X05/wk-form4.xml"), "wk-form4.xml")
        self.assertEqual(f4.raw_name("form4.xml"), "form4.xml")


class Reading(unittest.TestCase):
    def setUp(self):
        self.name, self.rows = rows()

    def test_only_form4s_newest_first(self):
        self.assertEqual(self.name, "Example Robotics Inc")
        self.assertEqual(len(self.rows), 7)
        self.assertEqual(self.rows[0]["filed"], "2026-10-13")
        self.assertTrue(all(r["ticker"] == "EXRB" for r in self.rows))

    def test_since_and_limit(self):
        fetcher = f4.e13.Fetcher(None, offline=DIR)
        _, recent = f4.company_trades(fetcher, "0000999901", "2026-10-01")
        self.assertEqual({r["filed"] for r in recent}, {"2026-10-02", "2026-10-07", "2026-10-13"})
        notes = []
        _, few = f4.company_trades(fetcher, "0000999901", "2026-01-01", limit=2, notes=notes)
        self.assertEqual(len({r["accession"] for r in few}), 2)
        self.assertIn("6 Form 4s", notes[0])

    def test_market_only_hides_paperwork(self):
        codes = [r["code"] for r in f4.market_only(self.rows)]
        self.assertEqual(sorted(codes), ["P", "P", "P", "S", "S"])
        self.assertEqual(len(f4.market_only(self.rows, include_planned_sales=False)), 3)

    def test_summary_by_insider(self):
        s = {x["insider"]: x for x in f4.summarize(self.rows)}
        self.assertEqual(s["Alpha Jane"]["bought"], 200000.0)  # the grant and tax rows do not count
        self.assertEqual(s["Delta Dan"]["planned_sold"], 200000.0)

    def test_cluster_buy(self):
        c = f4.clusters(self.rows)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["insiders"], ["Alpha Jane", "Beta Bob", "Gamma Carol"])
        self.assertEqual((c[0]["start"], c[0]["end"]), ("2026-09-01", "2026-09-08"))
        self.assertEqual(c[0]["public"], "2026-09-09")  # the third buyer's filing day
        self.assertEqual(c[0]["value"], 344500.0)
        self.assertEqual(c[0]["officers"], ["Alpha Jane", "Gamma Carol"])

    def test_no_cluster_when_spread_out_or_too_few(self):
        self.assertEqual(f4.clusters(self.rows, days=3), [])
        self.assertEqual(f4.clusters(self.rows, min_insiders=4), [])

    def test_events_for_the_backtester(self):
        every = f4.to_events(self.rows)
        self.assertEqual([e["public"] for e in every], ["2026-09-03", "2026-09-08", "2026-09-09"])
        self.assertTrue(all(e["side"] == "buy" for e in every))
        self.assertEqual(len(f4.to_events(self.rows, min_value=100000)), 2)
        cl = f4.to_events(self.rows, cluster=True)
        self.assertEqual([(e["actual"], e["public"]) for e in cl], [("2026-09-08", "2026-09-09")])


class Cli(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_trades_report(self):
        code, out = cli("trades", "EXRB", "--today", "2026-10-21")
        self.assertEqual(code, 0)
        self.assertIn("Alpha Jane (Chief Executive Officer, Director) BOUGHT 10,000 sh", out)
        self.assertIn("planned 10b5-1 sale", out)
        self.assertIn("2 grant, exercise, tax and gift rows hidden", out)
        self.assertIn("CLUSTER BUY: 3 insiders bought EXRB", out)
        self.assertIn("not financial advice", out)
        _, everything = cli("trades", "EXRB", "--today", "2026-10-21", "--all")
        self.assertIn("shares withheld for tax", everything)

    def test_unknown_ticker(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = cli("trades", "NOPE", "--today", "2026-10-21")
        self.assertEqual(code, 2)
        self.assertIn("not in SEC's ticker list", err.getvalue())

    def test_watch_says_each_filing_once(self):
        state = os.path.join(self.dir, "form4.json")
        code, first = cli("watch", "EXRB", "--state", state, "--today", "2026-10-08")
        self.assertEqual(code, 0)
        self.assertIn("Delta Dan", first)  # filed 2026-10-02, inside the first 14 days
        self.assertNotIn("Alpha Jane", first)  # September, before the first window
        _, second = cli("watch", "EXRB", "--state", state, "--today", "2026-10-21")
        self.assertNotIn("Delta Dan", second)
        self.assertIn("No new open-market insider trades", second)  # only a grant came in

    def test_watch_dry_run_leaves_the_state_alone(self):
        state = os.path.join(self.dir, "form4.json")
        cli("watch", "EXRB", "--state", state, "--today", "2026-10-08", "--dry-run")
        self.assertFalse(os.path.exists(state))

    def test_watch_reads_the_portfolio(self):
        port = os.path.join(self.dir, "portfolio.json")
        with open(port, "w") as fh:
            json.dump({"cash": 100, "positions": {"EXRB": {"shares": 10}}}, fh)
        _, out = cli("watch", "--portfolio", port, "--state", os.path.join(self.dir, "s.json"),
                     "--today", "2026-09-10", "--days", "14")
        self.assertIn("Example Robotics Inc (EXRB)", out)
        self.assertIn("CLUSTER BUY: 3 insiders", out)

    def test_signals_feed_the_backtester(self):
        out = os.path.join(self.dir, "signals.json")
        code, text = cli("signals", "EXRB", "--cluster", "--out", out, "--today", "2026-10-21")
        self.assertEqual(code, 0)
        self.assertIn("1 insider buy events", text)
        with open(out) as fh:
            sig = json.load(fh)
        hist = os.path.join(self.dir, "history")
        day, cal = dt.date(2026, 8, 3), []
        while day <= dt.date(2026, 12, 31):
            if day.weekday() < 5:
                cal.append(day)
            day += dt.timedelta(days=1)
        bt.write_history(hist, "SPY", [(c, 100.0, 100.0) for c in cal])
        bt.write_history(hist, "EXRB", [(c, 20.0 + 0.05 * i, 20.0 + 0.05 * i)
                                        for i, c in enumerate(cal)])
        r = bt.compare(sig, hist, cost_bps=0, end="2026-12-31")
        self.assertEqual(r["strategy"]["start"], "2026-09-10")  # the day after the cluster was public
        self.assertTrue(r["beat_benchmark"])
        self.assertGreater(r["hindsight"]["delay_cost_pct"], 0)


if __name__ == "__main__":
    unittest.main()
