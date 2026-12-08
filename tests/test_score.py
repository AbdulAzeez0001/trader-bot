"""Congress track records. Members and prices here are made up, except the
real PTR text fixtures used to test collect."""

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

sc = load("trader-pelosi", "score")
ptr = load("trader-pelosi", "ptr")
bt = load("trader-backtest", "backtest")
PFIX = os.path.join(FIX, "trader-pelosi")
ZIP = os.path.join(PFIX, "2026FD.zip")


def weekdays(start, end):
    day, out = start, []
    while day <= end:
        if day.weekday() < 5:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


def report(name, doc, filed, rows):
    return {"name": name, "doc_id": doc, "filed": filed,
            "rows": [{"type": t, "ticker": tk, "asset_type": at, "date": filed, "option": None}
                     for t, tk, at in rows]}


class Names(unittest.TestCase):
    def test_member_key(self):
        for n in ("Hon. Nancy Pelosi", "Nancy Pelosi", "Pelosi, Nancy", "PELOSI, NANCY"):
            self.assertEqual(sc.member_key(n), "pelosi nancy")
        self.assertEqual(sc.member_key("Hon. Maria Elvira Salazar"), "salazar maria")
        self.assertEqual(sc.member_key("Hon. Lloyd Doggett Jr."), "doggett lloyd")


def opt_row(kind, typ="P", exercised=False, ticker="UP1"):
    return {"type": typ, "ticker": ticker, "asset_type": "OP" if not exercised else "ST",
            "date": "2025-02-03", "option": {"contracts": 10, "kind": kind, "strike": 50.0,
                                             "expires": "2026-01-16", "exercised": exercised}}


class Options(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(sc.classify(opt_row("call")), ("buy", "call"))
        self.assertEqual(sc.classify(opt_row("put")), ("sell", "put"))
        self.assertEqual(sc.classify(opt_row("call", exercised=True)), (None, "option exercise"))
        self.assertEqual(sc.classify(opt_row("call", typ="S")), (None, "option sale"))
        self.assertEqual(sc.classify(opt_row("call"), options=False),
                         (None, "option (--stocks-only)"))
        self.assertEqual(sc.classify({"type": "P", "ticker": "X", "asset_type": "OP"}),
                         (None, "option of unknown kind"))
        self.assertEqual(sc.classify({"type": "S (partial)", "ticker": "X", "asset_type": "ST"}),
                         (None, "partial sale"))

    def test_real_ptr_calls_count_and_exercises_do_not(self):
        with open(os.path.join(PFIX, "ptr-20035143.txt"), encoding="utf-8") as fh:
            rep = ptr.parse_ptr_text(fh.read())
        reasons = {}
        trades, _ = sc.trades_from_reports([rep], reasons=reasons)
        stocks, _ = sc.trades_from_reports([rep], options=False)
        self.assertGreater(len(trades), len(stocks))
        self.assertTrue(any(t["via"] == "call" for t in trades))
        self.assertTrue(all(t["side"] == "buy" for t in trades))

    def test_put_scores_when_the_stock_falls(self):
        d = tempfile.mkdtemp()
        try:
            hist = os.path.join(d, "h")
            cal = weekdays(dt.date(2025, 1, 1), dt.date(2025, 12, 31))
            bt.write_history(hist, "SPY", [(x, 100.0, 100.0) for x in cal])
            bt.write_history(hist, "DN1", [(x, 50 * 0.999 ** i, 50 * 0.999 ** i)
                                           for i, x in enumerate(cal)])
            rep = report("Hon. Pat Putter", "P1", "2025-02-03", [])
            rep["rows"] = [opt_row("put", ticker="DN1")]
            trades, _ = sc.trades_from_reports([rep])
            res = sc.score_members(trades, hist, min_trades=1)
            m = res["members"][0]
            self.assertGreater(m["mean_excess_pct"], 0)
            self.assertEqual(m["via_options"], 1)
            self.assertIn("(1 via options)", sc.track_record({m["key"]: m}, "Pat Putter"))
        finally:
            shutil.rmtree(d)


class Scoring(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.hist = os.path.join(self.dir, "history")
        cal = weekdays(dt.date(2025, 1, 1), dt.date(2026, 6, 30))
        # SPY +0.02%/day; UP1..UP6 rise faster at different speeds, DN1..DN6 fall
        bt.write_history(self.hist, "SPY", [(d, 100 * 1.0002 ** i, 100 * 1.0002 ** i)
                                            for i, d in enumerate(cal)])
        for k in range(1, 7):
            up = [(d, 50 * (1.0005 + 0.0002 * k) ** i,) * 1 for i, d in enumerate(cal)]
            bt.write_history(self.hist, "UP%d" % k, [(d, p, p) for d, p in up])
            dn = [(d, 50 * (0.9999 - 0.0002 * k) ** i) for i, d in enumerate(cal)]
            bt.write_history(self.hist, "DN%d" % k, [(d, p, p) for d, p in dn])
        filed = ["2025-02-03", "2025-03-03", "2025-04-01", "2025-05-01", "2025-06-02", "2025-07-01"]
        self.reports = (
            [report("Hon. Ada Example", "A%d" % k, f, [("P", "UP%d" % k, "ST")])
             for k, f in enumerate(filed, 1)]
            + [report("Hon. Bo Sample", "B%d" % k, f, [("P", "DN%d" % k, "ST"),
                                                      ("S", "UP%d" % k, "ST")])
               for k, f in enumerate(filed, 1)]
            + [report("Hon. Cy Fewtrades", "C1", "2025-02-03",
                      [("P", "UP1", "ST"), ("P", "UP1", "OP"), ("E", "UP2", "ST"),
                       ("P", None, "AB")])]
            + [report("Hon. Ada Example", "A9", "2026-06-01", [("P", "UP1", "ST")])])  # still open

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_trades_from_reports(self):
        trades, skipped = sc.trades_from_reports(self.reports)
        self.assertEqual(len(trades), 14)  # 6 Ada + 1 open Ada + 6 Bo buys + 1 Cy
        self.assertEqual(skipped, 6 + 3)  # Bo's 6 sales, Cy's option, exchange, no ticker
        with_sales, _ = sc.trades_from_reports(self.reports, sales=True)
        self.assertEqual(len(with_sales), 20)

    def test_grades_and_order(self):
        trades, _ = sc.trades_from_reports(self.reports)
        res = sc.score_members(trades, self.hist)
        m = {x["member"]: x for x in res["members"]}
        self.assertEqual(m["Hon. Ada Example"]["grade"], "proven")
        self.assertEqual(m["Hon. Ada Example"]["trades"], 6)  # the open trade is not scored
        self.assertEqual(m["Hon. Ada Example"]["hit_rate_pct"], 100.0)
        self.assertEqual(m["Hon. Bo Sample"]["grade"], "no edge")
        self.assertLess(m["Hon. Bo Sample"]["mean_excess_pct"], 0)
        self.assertEqual(m["Hon. Cy Fewtrades"]["grade"], "too few")
        self.assertEqual([x["member"] for x in res["members"]][0], "Hon. Ada Example")
        self.assertEqual(res["unscored"]["open"], 1)
        # the score is the mean pulled toward zero: 6 trades keep 6/16 of it
        a = m["Hon. Ada Example"]
        self.assertAlmostEqual(a["score"], round(a["mean_excess_pct"] * 6 / 16, 2), places=2)

    def test_entry_is_the_day_after_the_filing(self):
        bench = bt.read_history(self.hist, "SPY")
        cal = sorted(bench)
        t = {"ticker": "UP1", "filed": "2025-01-31", "side": "buy"}  # a Friday
        res, why = sc.score_trade(t, {"UP1": bt.read_history(self.hist, "UP1")}, bench, cal, bt)
        self.assertIsNone(why)
        self.assertEqual(res["entry"], "2025-02-03")  # the Monday
        self.assertEqual(res["exit"], "2025-05-02")  # 90 days on, the last trading day before
        self.assertAlmostEqual(res["excess_pct"], res["stock_pct"] - res["spy_pct"], places=1)
        _, why = sc.score_trade(dict(t, ticker="NONE"), {}, bench, cal, bt)
        self.assertEqual(why, "no price")

    def test_sales_score_when_the_stock_then_lags(self):
        trades, _ = sc.trades_from_reports(self.reports, sales=True)
        res = sc.score_members(trades, self.hist)
        bo = [x for x in res["members"] if x["member"] == "Hon. Bo Sample"][0]
        self.assertEqual(bo["trades"], 12)
        self.assertEqual(bo["buys"], 6)

    def test_one_report_of_many_trades_is_one_decision(self):
        rep = report("Hon. Dee Batch", "D1", "2025-02-03",
                     [("P", "UP%d" % k, "ST") for k in range(1, 7)])
        trades, _ = sc.trades_from_reports([rep])
        m = sc.score_members(trades, self.hist)["members"][0]
        self.assertEqual((m["trades"], m["filings"]), (6, 1))
        self.assertEqual(m["grade"], "too few")  # six winners, but one decision
        self.assertIsNone(m["t_stat"])

    def test_until_keeps_the_future_out(self):
        trades, _ = sc.trades_from_reports(self.reports)
        res = sc.score_members(trades, self.hist, until="2025-03-31")
        self.assertEqual(res["unscored"]["after --until"], 2 * 4 + 1)
        self.assertTrue(all(x["grade"] == "too few" for x in res["members"]))

    def test_cli_score_top_and_ptr_line(self):
        rdir = os.path.join(self.dir, "reports")
        os.makedirs(rdir)
        for r in self.reports:
            with open(os.path.join(rdir, r["doc_id"] + ".json"), "w") as fh:
                json.dump(r, fh)
        out = os.path.join(self.dir, "scores.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sc.main(["score", os.path.join(rdir, "*.json"), "--history", self.hist,
                            "--out", out])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("Hon. Ada Example", text)
        self.assertIn("Not financial advice", text)
        self.assertIn("Score on one period", text)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sc.main(["top", "--scores", out])
        self.assertEqual(buf.getvalue().splitlines(), ["Hon. Ada Example"])
        line = sc.track_record(sc.load_scores(out), "Ada Example")
        self.assertTrue(line.startswith("Track record: PROVEN. 6 scored trade(s)"))
        self.assertIn("not scored yet", sc.track_record(sc.load_scores(out), "Someone Else"))

    def test_no_benchmark(self):
        with self.assertRaises(sc.ScoreError):
            sc.score_members([], os.path.join(self.dir, "empty"))


class Collect(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.text = os.path.join(self.dir, "text")
        os.makedirs(self.text)
        shutil.copy(os.path.join(PFIX, "ptr-20035590.txt"), os.path.join(self.text, "20035590.txt"))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_collect_saves_reports_once(self):
        out = os.path.join(self.dir, "reports")
        saved, have, unread = sc.collect([2026], ["gottheimer"], out_dir=out, offline_index=ZIP,
                                         text_dir=self.text)
        self.assertEqual(saved, ["20035590"])
        with open(os.path.join(out, "20035590.json")) as fh:
            rep = json.load(fh)
        self.assertEqual(rep["filed"], "2026-10-07")
        self.assertTrue(rep["rows"])
        again = sc.collect([2026], ["gottheimer"], out_dir=out, offline_index=ZIP,
                           text_dir=self.text)
        self.assertEqual((again[0], again[1]), ([], 1))

    def test_repair_fills_a_missing_name_and_flags_scans(self):
        path = os.path.join(self.dir, "8220710.json")
        with open(path, "w") as fh:
            json.dump({"name": None, "doc_id": "8220710", "filed": "2025-01-07", "rows": []}, fh)
        sc._repair(path, {"doc_id": "8220710", "name": "Hon. Some Member", "district": "XX01",
                          "filed": "2025-01-07"})
        with open(path) as fh:
            rep = json.load(fh)
        self.assertEqual(rep["name"], "Hon. Some Member")
        self.assertTrue(rep["scanned"])


class PtrNew(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.scores = os.path.join(self.dir, "scores.json")
        with open(self.scores, "w") as fh:
            json.dump({"members": [{"key": "pelosi nancy", "member": "Hon. Nancy Pelosi",
                                    "grade": "too few", "trades": 2, "mean_excess_pct": 0.0,
                                    "hit_rate_pct": 50.0, "t_stat": None, "score": 0.0}]}, fh)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_new(self, *extra):
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            ptr.main(["new", "--offline", ZIP, "--year", "2026", "--dry-run", "--today",
                      "2026-10-13", "--state", os.path.join(self.dir, "s.json"),
                      "--scores", self.scores] + list(extra))
        return buf.getvalue(), err.getvalue()

    def test_track_record_lines(self):
        out, _ = self.run_new("--member", "pelosi")
        self.assertIn("Track record: TOO FEW. 2 scored trade(s)", out)

    def test_min_grade_hides_unproven_members(self):
        out, err = self.run_new("--min-grade", "promising")
        self.assertNotIn("NEW ", out)
        self.assertIn("from members below promising, not shown", err)

    def test_no_scores_file_changes_nothing(self):
        os.remove(self.scores)
        out, _ = self.run_new("--member", "pelosi")
        self.assertNotIn("Track record", out)


class Amendments(unittest.TestCase):
    ROW = {"ticker": "EXRB", "type": "P", "date": "2026-11-02", "amount": "$1,001 - $15,000", "owner": "SP",
           "asset_type": "ST"}

    def test_a_restated_trade_counts_once_at_its_first_date(self):
        orig = {"name": "Hon. Jane Example", "filed": "2026-11-20", "doc_id": "1", "rows": [dict(self.ROW)] * 2}
        amend = {"name": "Jane Example", "filed": "2026-12-01", "doc_id": "2",
                 "rows": [dict(self.ROW), dict(self.ROW, ticker="EXCO")]}
        reasons = {}
        trades, skipped = sc.trades_from_reports([amend, orig], reasons=reasons)
        # two identical rows inside the original stay (separate trades); the amendment's repeat goes
        self.assertEqual([(t["ticker"], t["filed"]) for t in trades],
                         [("EXRB", "2026-11-20"), ("EXRB", "2026-11-20"), ("EXCO", "2026-12-01")])
        self.assertEqual(reasons, {"repeated in a later report (amendment)": 1})
        self.assertEqual(skipped, 1)

    def test_different_owner_or_amount_is_a_different_trade(self):
        a = {"name": "Hon. A", "filed": "2026-11-20", "doc_id": "1", "rows": [dict(self.ROW)]}
        b = {"name": "Hon. A", "filed": "2026-11-21", "doc_id": "2",
             "rows": [dict(self.ROW, owner="JT"), dict(self.ROW, amount="$15,001 - $50,000")]}
        trades, _ = sc.trades_from_reports([a, b])
        self.assertEqual(len(trades), 3)


if __name__ == "__main__":
    unittest.main()
