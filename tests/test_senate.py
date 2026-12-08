"""Senate PTRs. The fixtures are made-up senators and companies in the layout of
efdsearch.senate.gov (search JSON rows and a report page)."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

se = load("trader-pelosi", "senate")
sc = load("trader-pelosi", "score")
DIR = os.path.join(FIX, "trader-senate")
UUID = "aaaa1111-0000-4000-8000-000000000001"


def page():
    with open(os.path.join(DIR, UUID + ".html"), encoding="utf-8") as fh:
        return fh.read()


def search_rows():
    with open(os.path.join(DIR, "search.json"), encoding="utf-8") as fh:
        return json.load(fh)["data"]


class Search(unittest.TestCase):
    def test_rows_become_filings(self):
        fs = se.parse_search(search_rows())
        self.assertEqual([f["filed"] for f in fs], ["2026-11-20", "2026-11-18", "2026-06-01"])  # newest first
        a = fs[0]
        self.assertEqual((a["name"], a["doc_id"], a["kind"], a["chamber"]),
                         ("Sen. Jane Example", "senate-" + UUID, "ptr", "senate"))
        self.assertEqual(a["url"], "https://efdsearch.senate.gov/search/view/ptr/%s/" % UUID)
        self.assertEqual(fs[1]["kind"], "paper")
        self.assertTrue(fs[2]["amendment"])

    def test_names_from_paper_and_former_senators(self):
        rows = [["Rob", "Sample", "Senator", '<a href="/search/view/paper/x1/">Periodic Transaction Report</a>',
                 "11/18/2026"],
                ["Old", "Timer", "Timer, Old (Former Senator)", '<a href="/search/view/ptr/x2/">PTR</a>', "11/17/2026"],
                ["Kim", "Nobody", "Former Senator", '<a href="/search/view/ptr/x3/">PTR</a>', "11/16/2026"]]
        self.assertEqual([f["name"] for f in se.parse_search(rows)],
                         ["Sen. Rob Sample", "Sen. Old Timer", "Sen. Kim Nobody"])

    def test_date_range(self):
        self.assertEqual(len(se.parse_search(search_rows(), since="2026-11-01")), 2)
        self.assertEqual(len(se.parse_search(search_rows(), until="2026-11-19")), 2)

    def test_dates(self):
        self.assertEqual(se.iso("11/20/2026"), "2026-11-20")
        self.assertEqual(se.iso("2027-01-15"), "2027-01-15")
        self.assertIsNone(se.iso("--"))
        self.assertEqual(se._mdy("2026-01-05"), "01/05/2026")


class Report(unittest.TestCase):
    def setUp(self):
        self.f = se.parse_search(search_rows())[0]
        self.rep = se.parse_report(page(), self.f)
        self.rows = self.rep["rows"]

    def test_house_shape(self):
        self.assertEqual((self.rep["name"], self.rep["filed"], self.rep["chamber"], len(self.rows)),
                         ("Sen. Jane Example", "2026-11-20", "senate", 5))
        r = self.rows[0]
        self.assertEqual((r["ticker"], r["type"], r["type_name"], r["date"], r["owner"], r["asset_type"]),
                         ("EXRB", "P", "purchase", "2026-11-02", "", "ST"))
        self.assertEqual((r["amount_low"], r["amount_high"], r["days_to_disclose"]), (15001, 50000, 18))
        self.assertEqual(r["asset"], "Example Robotics, Inc. - Common Stock")

    def test_ticker_from_the_asset_name(self):
        r = self.rows[1]
        self.assertEqual((r["ticker"], r["type"], r["owner"], r["asset"]),
                         ("EXCO", "S (partial)", "JT", "Example Cola Company Common Stock"))

    def test_option(self):
        r = self.rows[2]
        self.assertEqual((r["asset_type"], r["owner_name"]), ("OP", "spouse"))
        self.assertEqual(r["option"], {"contracts": None, "kind": "call", "strike": 75.0,
                                       "expires": "2027-01-15", "exercised": False})
        self.assertEqual(r["asset"], "Example Robotics, Inc. Common Stock")  # option details not in the name

    def test_bonds_and_others_are_kept_unscored(self):
        bond, other = self.rows[3], self.rows[4]
        self.assertEqual((bond["ticker"], bond["asset_type"], bond["type"]), (None, "Municipal Security", "S"))
        self.assertEqual(bond["description"], "All transactions notified to Filer on November 20, 2026")
        self.assertEqual((other["type"], other["owner"], other["asset"]), ("E", "DC", "Example Holdings LLC & Co"))

    def test_scorer_reads_it_like_a_house_report(self):
        got = [sc.classify(r) for r in self.rows]
        self.assertEqual(got[0], ("buy", "stock"))
        self.assertEqual(got[2], ("buy", "call"))
        self.assertEqual(got[3][0], None)
        self.assertEqual(sc.member_key(self.rep["name"]), sc.member_key("Jane Example"))

    def test_paper_filing_is_a_stub(self):
        paper = se.parse_search(search_rows())[1]
        rep = se.read(None, paper)
        self.assertEqual((rep["rows"], rep["scanned"], rep["name"]), ([], True, "Sen. Rob Sample"))


class Terms(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = os.path.join(self.dir, "trader", "config.json")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_nothing_is_fetched_until_accepted(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = se.main(["new", "--config", self.cfg, "--state", os.path.join(self.dir, "s.json")])
        self.assertEqual(code, 2)
        self.assertIn("commercial purpose", err.getvalue())
        self.assertIn("senate.py accept", err.getvalue())

    def test_accept_keeps_the_rest_of_the_config(self):
        os.makedirs(os.path.dirname(self.cfg))
        with open(self.cfg, "w") as fh:
            json.dump({"sec_user_agent": "x y@example.com"}, fh)
        with contextlib.redirect_stdout(io.StringIO()):
            se.main(["accept", "--config", self.cfg])
        with open(self.cfg) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["sec_user_agent"], "x y@example.com")
        self.assertTrue(se.accepted(self.cfg))


class New(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.state = os.path.join(self.dir, "senate.json")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_new(self, *extra):
        out = io.StringIO()
        args = ["new", "--offline", DIR, "--state", self.state, "--today", "2026-12-08", "--json"] + list(extra)
        with contextlib.redirect_stdout(out):
            code = se.main(args)
        return code, json.loads(out.getvalue())

    def test_first_run_looks_back_45_days_then_only_new(self):
        code, doc = self.run_new()
        self.assertEqual(code, 0)
        self.assertEqual([f["doc_id"] for f in doc["new"]], ["senate-" + UUID, "senate-bbbb2222-0000-4000-8000-000000000002"])
        self.assertEqual(len(doc["reports"][0]["report"]["rows"]), 5)
        self.assertTrue(doc["reports"][1]["report"]["scanned"])
        code, doc = self.run_new()
        self.assertEqual((code, doc["new"]), (1, []))

    def test_dry_run_remembers_nothing(self):
        self.run_new("--dry-run")
        self.assertFalse(os.path.exists(self.state))

    def test_since_for(self):
        self.assertEqual(se.since_for({}, "2026-12-08"), "2026-10-24")
        self.assertEqual(se.since_for({"last_check": "2026-12-07T08:00:00"}, "2026-12-08"), "2026-11-30")


class Collect(unittest.TestCase):
    def test_saves_reports_for_score_py(self):
        d = tempfile.mkdtemp()
        try:
            out = os.path.join(d, "reports")
            # the amendment page is not in the fixture: collect only the November filings
            with contextlib.redirect_stdout(io.StringIO()):
                se.main(["collect", "--since", "2026-11-01", "--offline", DIR, "--out", out])
            self.assertEqual(sorted(os.listdir(out)), ["senate-%s.json" % UUID,
                                                       "senate-bbbb2222-0000-4000-8000-000000000002.json"])
            with open(os.path.join(out, "senate-%s.json" % UUID)) as fh:
                self.assertEqual(json.load(fh)["doc_id"], "senate-" + UUID)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
