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

    def test_tax_withholding_sale_found_in_footnote(self):
        base = xml("0009999010-26-000005").replace(b"<aff10b5One>1</aff10b5One>", b"<aff10b5One>0</aff10b5One>")
        tesla = (b"Pursuant to the issuer's equity plan, these shares were automatically withheld "
                 b"and sold by the issuer to satisfy the reporting person's tax withholding "
                 b"obligations related to the vesting of restricted stock units.")
        t = f4.parse_form4(base.replace(b"Sold under a Rule 10b5-1 trading plan adopted on May 1, 2026.", tesla))["trades"][0]
        self.assertTrue(t["tax_sale"])
        self.assertFalse(t["planned"])
        self.assertIn("automatic sale to pay tax", f4.describe(dict(t, insider="X", role="CFO",
                                                                  ticker="EXRB", filed="2026-12-08")))
        self.assertEqual(f4.market_only([dict(t, insider="X", role="CFO")], include_planned_sales=False), [])
        for text in (b"Sold under a Rule 10b5-1 trading plan adopted on May 1, 2026.",
                     b"Sold to diversify holdings; the reporting person paid the tax separately."):
            t = f4.parse_form4(base.replace(b"Sold under a Rule 10b5-1 trading plan adopted on May 1, 2026.", text))["trades"][0]
            self.assertFalse(t["tax_sale"], text)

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


def bulk_zip(subs, owners, trans):
    """A quarter zip in SEC's data-set layout (tab-separated, made-up filers)."""
    import zipfile

    def tsv(head, rows):
        return "\t".join(head) + "\n" + "".join("\t".join(r) + "\n" for r in rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", tsv(["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERNAME",
                                          "ISSUERTRADINGSYMBOL"], subs))
        z.writestr("REPORTINGOWNER.tsv", tsv(["ACCESSION_NUMBER", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP",
                                              "RPTOWNER_TITLE"], owners))
        z.writestr("NONDERIV_TRANS.tsv", tsv(["ACCESSION_NUMBER", "TRANS_DATE", "TRANS_CODE", "TRANS_SHARES",
                                              "TRANS_PRICEPERSHARE", "TRANS_ACQUIRED_DISP_CD"], trans))
    return buf.getvalue()


QZIP = bulk_zip(
    subs=[["a1", "05-FEB-2024", "4", "Example Robotics", "NYSE: EXRB"],
          ["a2", "06-FEB-2024", "4", "Example Robotics", "EXRB"],
          ["a3", "07-FEB-2024", "4/A", "Example Robotics", "EXRB"],
          ["a4", "08-FEB-2024", "4", "Big Fund Target", "BFT, BFT.B"],
          ["a5", "08-FEB-2024", "3", "Example Robotics", "EXRB"],
          ["a6", "09-FEB-2024", "4", "Penny Co", "PNY"]],
    owners=[["a1", "Doe Jane", "Director,Officer", "CEO"], ["a1", "Co Filer", "Director", ""],
            ["a2", "Roe Rick", "Director", ""], ["a3", "Poe Pat", "Officer", "CFO"],
            ["a4", "Big Fund LP", "TenPercentOwner", ""], ["a5", "New Guy", "Officer", "COO"],
            ["a6", "Low Lou", "Officer", "CEO"]],
    trans=[["a1", "01-FEB-2024", "P", "1000", "20.0", "A"], ["a1", "01-FEB-2024", "S", "50", "21.0", "D"],
           ["a2", "02-FEB-2024", "P", "500", "20.5", "A"], ["a3", "05-FEB-2024", "P", "200", "21.0", "A"],
           ["a4", "06-FEB-2024", "P", "100000", "10.0", "A"], ["a5", "07-FEB-2024", "P", "10", "20.0", "A"],
           ["a6", "08-FEB-2024", "P", "100000", "0.5", "A"]])


class Bulk(unittest.TestCase):
    def test_quarters_and_dates_and_tickers(self):
        self.assertEqual(f4.quarters("2020q4", "2021q2"), ["2020q4", "2021q1", "2021q2"])
        with self.assertRaises(f4.EdgarError):
            f4.quarters("2020-4", "2021q1")
        self.assertEqual(f4.bulk_date("5-FEB-2024"), "2024-02-05")
        self.assertIsNone(f4.bulk_date(""))
        for raw, want in [("NYSE: SCS", "SCS"), ("GEF,GEF.B", "GEF"), ("WSO; WSOB", "WSO"), ("Z AND ZG", "Z"),
                          ("BRK.B", "BRK.B"), ("[ NONE ]", None), ("1314152", None), ("", None)]:
            self.assertEqual(f4.clean_ticker(raw), want, raw)

    def test_purchases_only_from_form_4(self):
        rows = f4.bulk_purchases(QZIP)
        self.assertEqual([r["accession"] for r in rows], ["a1", "a2", "a3", "a4", "a6"])  # no sale, no Form 3
        a1 = rows[0]
        self.assertEqual((a1["insider"], a1["ticker"], a1["value"], a1["officer"], a1["director"]),
                         ("Doe Jane", "EXRB", 20000.0, True, True))  # the first owner speaks for the filing
        self.assertEqual(rows[3]["ticker"], "BFT")
        self.assertTrue(rows[3]["ten_pct"])

    def test_filters(self):
        rows = f4.bulk_purchases(QZIP)
        names = lambda kept: [r["insider"] for r in kept]
        self.assertEqual(names(f4.filter_buys(rows)), ["Doe Jane", "Roe Rick", "Poe Pat"])  # no fund, no penny
        self.assertEqual(names(f4.filter_buys(rows, insiders="all")), ["Doe Jane", "Roe Rick", "Poe Pat",
                                                                       "Big Fund LP"])
        self.assertEqual(names(f4.filter_buys(rows, insiders="officers")), ["Doe Jane", "Poe Pat"])
        self.assertEqual(names(f4.filter_buys(rows, min_value=5000)), ["Doe Jane", "Roe Rick"])

    def test_an_amendment_does_not_count_twice(self):
        rows = f4.bulk_purchases(QZIP)
        a1 = [r for r in rows if r["accession"] == "a1"][0]
        again = dict(a1, accession="a9", filed="2024-03-01", form="4/A")
        kept = f4.filter_buys(rows + [again])
        self.assertEqual([r["accession"] for r in kept if r["insider"] == "Doe Jane"], ["a1"])

    def test_cluster_from_three_insiders(self):
        kept = f4.filter_buys(f4.bulk_purchases(QZIP))
        ev = f4.bulk_events(kept, cluster=True)
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["ticker"], ev[0]["insiders"], ev[0]["public"]), ("EXRB", 3, "2024-02-07"))
        self.assertEqual(len(f4.bulk_events(kept)), 3)  # one event per (ticker, filing day)

    def test_cli_caches_each_quarter(self):
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(d, "2024q1_form345.zip"), "wb") as fh:
                fh.write(QZIP)
            cache, out = os.path.join(d, "cache"), os.path.join(d, "ins.json")
            args = ["bulk", "--from", "2024q1", "--to", "2024q1", "--offline", d, "--cache", cache,
                    "--out", out, "--cluster", "--user-agent", "test test@example.com"]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(f4.main(args), 0)
                os.remove(os.path.join(d, "2024q1_form345.zip"))  # second run: from the cache only
                self.assertEqual(f4.main(args), 0)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual((doc["kind"], len(doc["signals"])), ("events", 1))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
