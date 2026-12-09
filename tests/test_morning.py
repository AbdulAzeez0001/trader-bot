"""Morning brief. The tools underneath are stubbed: each has its own tests."""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

from _load import load

mo = load("trader-morning", "morning")

CLOCK = {"now_new_york": "2026-12-08 08:00", "open": False, "reason": "before the open",
         "next_open": "2026-12-08 09:30"}
QUOTES = {"quotes": {"NVDA": {"price": 110.0, "prev_close": 100.0, "source": "yahoo"},
                     "AAPL": {"price": 200.0, "prev_close": None, "source": "yahoo"}}, "errors": []}
NEWS = {"items": [
    {"ticker": "NVDA", "kind": "8-K", "title": "NVIDIA filed a 8-K: results", "link": "https://sec/x"},
    {"ticker": "NVDA", "kind": "headline", "title": "h1"},
    {"ticker": "NVDA", "kind": "headline", "title": "h2"},
    {"ticker": "AAPL", "kind": "headline", "title": "a1"}]}
FORM4 = {"new": [{"company": "NVIDIA", "ticker": "NVDA", "trades": [
    {"insider": "Doe Jane", "role": "CFO", "code": "S", "value": 1500000.0, "date": "2026-12-01", "planned": True},
    {"insider": "Roe Rick", "role": "Director", "code": "P", "value": 250000.0, "date": "2026-12-02"}],
    "clusters": [{"insiders": ["a", "b", "c"], "value": 900000.0, "start": "2026-11-20", "end": "2026-12-02"}]}]}
PTR = {"new": [{"name": "Hon. A"}, {"name": "Hon. B"}], "reports": [
    {"filing": {"name": "Hon. A"}, "report": {"name": "Hon. A", "filed": "2026-12-05", "rows": [
        {"ticker": "NVDA", "type_name": "purchase", "amount": "$1,001 - $15,000", "date": "2026-11-20",
         "option": {"kind": "call"}},
        {"ticker": "MSFT", "type_name": "sale", "amount": "$1,001 - $15,000", "date": "2026-11-20"}]}},
    {"filing": {"name": "Hon. B"}, "report": None}]}


def fake(answers, calls):
    def run_tool(name, args, timeout=600):
        calls.append((name, args))
        key = args[0] if name in ("alerts", "clock") else "x-" + args[0] if name == "x" else name
        return answers.get(key, (1, None, "boom"))
    return run_tool


ALL = {"clock": (0, CLOCK, ""), "quote": (0, QUOTES, ""), "news": (0, NEWS, ""),
       "form4": (0, FORM4, ""), "ptr": (0, PTR, "")}


class Watchlist(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "trader", "watchlist.json")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mo.main(list(args) + ["--file", self.path])
        return code, out.getvalue()

    def test_add_remove_list(self):
        self.assertEqual(mo.load_watchlist(self.path), [])
        self.run_cli("watch", "add", "nvda", "AAPL", "TSLA", "NVDA")
        self.assertEqual(mo.load_watchlist(self.path), ["NVDA", "AAPL", "TSLA"])  # upper, no repeats
        self.run_cli("watch", "remove", "tsla")
        code, out = self.run_cli("watch", "list")
        self.assertEqual((code, out.strip()), (0, "Watchlist: NVDA, AAPL"))

    def test_brief_needs_a_watchlist(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code, _ = self.run_cli("brief")
        self.assertEqual(code, 2)


class Brief(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = os.getcwd()
        os.chdir(self.dir)
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop("XAI_API_KEY", None)

    def tearDown(self):
        self.env.stop()
        os.chdir(self.old)
        shutil.rmtree(self.dir)

    def brief(self, answers, dry_run=False):
        calls = []
        with mock.patch.object(mo, "run_tool", fake(answers, calls)):
            text = mo.brief(["NVDA", "AAPL"], dry_run=dry_run, today="2026-12-08")
        return text, calls

    def test_every_section(self):
        text, calls = self.brief(ALL)
        self.assertIn("# Morning brief, 2026-12-08: NVDA, AAPL", text)
        self.assertIn("NYSE closed, before the open", text)
        self.assertIn("Next open 2026-12-08 09:30", text)
        self.assertIn("NVDA $110.00 (+10.00% vs previous close); AAPL $200.00.", text)
        # filings come before headlines
        self.assertLess(text.index("NVDA FILING: NVIDIA filed a 8-K"), text.index("NVDA: h1"))
        self.assertIn("NVDA: Doe Jane (CFO) SOLD $1,500,000 on 2026-12-01 (planned 10b5-1)", text)
        self.assertIn("NVDA: Roe Rick (Director) BOUGHT $250,000 on 2026-12-02", text)
        self.assertIn("CLUSTER BUY, 3 insiders bought $900,000", text)
        self.assertIn("NVDA: Hon. A, purchase call options", text)
        self.assertNotIn("MSFT", text)  # not on the watchlist
        self.assertNotIn("## X", text)  # no key, no section
        self.assertNotIn("## Price alerts", text)  # no rules file
        self.assertTrue(text.rstrip().endswith("Not financial advice."))
        # the Congress check is told which tickers to flag, and to read the reports
        ptr_args = dict(calls)["ptr"]
        self.assertIn("--read", ptr_args)
        self.assertEqual(ptr_args[ptr_args.index("--tickers") + 1:][:2], ["NVDA", "AAPL"])

    def test_senate_joins_the_house(self):
        senate = {"new": [{"name": "Sen. Jane Example"}], "reports": [
            {"filing": {"name": "Sen. Jane Example"}, "report": {"name": "Sen. Jane Example", "filed": "2026-12-04",
                                                               "rows": [{"ticker": "AAPL", "type": "S (partial)",
                                                                         "type_name": "partial sale",
                                                                         "amount": "$50,001 - $100,000",
                                                                         "date": "2026-11-30"}]}}]}
        text, calls = self.brief(dict(ALL, senate=(0, senate, "")))
        self.assertIn("NVDA: Hon. A, purchase call options", text)
        self.assertIn("AAPL: Sen. Jane Example, partial sale, $50,001 - $100,000, traded 2026-11-30", text)
        self.assertIn("--tickers", dict(calls)["senate"])

    def test_senate_not_accepted_is_one_line(self):
        text, _ = self.brief(dict(ALL, senate=(2, None, "senate: ... If you accept, run: python3 senate.py accept")))
        self.assertIn("NVDA: Hon. A", text)
        self.assertIn("Senate: could not check (senate: ... If you accept, run: python3 senate.py accept).", text)

    def test_headlines_are_capped(self):
        many = {"items": [{"ticker": "NVDA", "kind": "headline", "title": "h%d" % i} for i in range(7)]}
        text, _ = self.brief(dict(ALL, news=(0, many, "")))
        self.assertIn("NVDA: h3", text)
        self.assertNotIn("NVDA: h4", text)
        self.assertIn("NVDA: ... 3 more headline(s)", text)

    def test_quiet_day(self):
        quiet = dict(ALL, news=(0, {"items": []}, ""), form4=(0, {"new": []}, ""),
                     ptr=(0, {"new": [{"name": "Hon. B"}], "reports": [PTR["reports"][1]]}, ""))
        text, _ = self.brief(quiet)
        self.assertIn("News: nothing new.", text)
        self.assertIn("Insiders: no new open-market trades.", text)
        self.assertIn("1 new filing(s) from Congress (1 scanned or unreadable); none touch your stocks.", text)

    def test_a_broken_source_does_not_stop_the_brief(self):
        text, _ = self.brief(dict(ALL, news=(1, None, "Traceback\nNewsError: SEC said 403")))
        self.assertIn("News: could not check (NewsError: SEC said 403).", text)
        self.assertIn("Insider trades", text)

    def test_dry_run_is_passed_down(self):
        open("alerts.json", "w").close()
        os.makedirs("trader")
        os.rename("alerts.json", "trader/alerts.json")
        answers = dict(ALL, check=(0, {"rings": [{"message": "NVDA above $105"}]}, ""))
        text, calls = self.brief(answers, dry_run=True)
        self.assertIn("ALERT: NVDA above $105", text)
        by = {}
        for name, args in calls:
            by.setdefault(name, []).append(args)
        self.assertIn("--no-write", [a for a in by["alerts"] if a[0] == "check"][0])
        for name in ("news", "form4", "ptr"):
            self.assertIn("--dry-run", by[name][0])

    def test_x_only_with_a_key(self):
        os.environ["XAI_API_KEY"] = "proxy"
        x = {"reports": [{"ticker": "NVDA", "sentiment": "bullish", "volume": "busy",
                          "changes": ["mood neutral -> bullish"],
                          "catalysts": [{"kind": "news", "claim": "real", "verified": True},
                                        {"kind": "rumor", "claim": "made up", "verified": False}]},
                         {"ticker": "AAPL", "changes": []}]}
        quiet = dict(ALL, news=(0, {"items": []}, ""), form4=(0, {"new": []}, ""), ptr=(0, {"new": []}, ""))
        text, calls = self.brief(dict(quiet, **{"x-scan": (0, x, "")}))
        self.assertIn("NVDA on X: bullish mood, busy chatter (mood neutral -> bullish)", text)
        self.assertIn("[NEWS] real", text)
        self.assertNotIn("made up", text)  # unverified claims stay out of the brief
        self.assertNotIn("ask", [a[0] for n, a in calls if n == "x"])  # nothing flagged, nothing asked

    def test_flagged_tickers_get_a_focused_search(self):
        os.environ["XAI_API_KEY"] = "proxy"
        ask = {"reports": [{"ticker": "NVDA", "summary": "Posts discuss the 8-K.", "sentiment": "mixed",
                            "volume": "busy", "catalysts": []}]}
        scan = {"reports": [{"ticker": "AAPL", "changes": []}]}
        text, calls = self.brief(dict(ALL, **{"x-ask": (0, ask, ""), "x-scan": (0, scan, "")}))
        xs = [a for n, a in calls if n == "x"]
        asked = [a for a in xs if a[0] == "ask"]
        self.assertEqual([a[1] for a in asked], ["NVDA"])
        why = asked[0][asked[0].index("--focus") + 1]
        # the filing ranks first, then the cluster buy, the insider buy, the Congress buy
        self.assertTrue(why.startswith("a new SEC filing"), why)
        self.assertLess(why.index("3 insiders buying"), why.index("a stock purchase disclosed"))
        self.assertIn("a new SEC filing: NVIDIA filed a 8-K: results", why)
        self.assertIn("a stock purchase disclosed by Hon. A", why)
        scanned = [a for a in xs if a[0] == "scan"][0]
        self.assertIn("AAPL", scanned)
        self.assertNotIn("NVDA", scanned)  # not searched twice
        self.assertIn("NVDA on X, about a new SEC filing", text)
        self.assertIn("Posts discuss the 8-K. (mixed mood, busy chatter)", text)

    def test_at_most_three_focused_searches(self):
        os.environ["XAI_API_KEY"] = "proxy"
        flags = {}
        for i, t in enumerate(["AAA", "BBB", "CCC", "DDD"]):
            mo.flag(flags, t, "reason %s" % t, 3 - i)  # DDD ranks first
        calls = []
        with mock.patch.object(mo, "run_tool", fake({}, calls)):
            mo.section_x(["AAA", "BBB", "CCC", "DDD"], False, flags)
        asked = [a[1] for n, a in calls if a[0] == "ask"]
        self.assertEqual(asked, ["DDD", "CCC", "BBB"])
        self.assertEqual([a for n, a in calls if a[0] == "scan"][0][1:2], ["AAA"])

    def test_earnings_section(self):
        earn = {"earnings": [
            {"ticker": "NVDA", "next": {"estimate": "2026-12-10", "days_until": 2, "days_since_last": 89,
                                        "window": ["2026-12-03", "2026-12-17"], "last": "2026-09-10"}},
            {"ticker": "AAPL", "next": {"estimate": "2027-01-28", "days_until": 51, "days_since_last": 36,
                                        "window": ["2027-01-21", "2027-02-04"], "last": "2026-11-02"}},
            {"ticker": "TSLA", "next": {"estimate": "2027-03-01", "days_until": 83, "days_since_last": 1,
                                        "window": ["2027-02-22", "2027-03-08"], "last": "2026-12-07"}}]}
        flags = {}
        calls = []
        with mock.patch.object(mo, "run_tool", fake({"analyst": (0, earn, "")}, calls)):
            lines = mo.section_earnings(["NVDA", "AAPL", "TSLA"], "2026-12-08", flags)
        self.assertIn("NVDA SOON: next report around 2026-12-10, 2 day(s) away", lines[0])
        self.assertIn("AAPL: next report around 2027-01-28, 51 day(s) away", lines[1])
        self.assertIn("TSLA: REPORTED 2026-12-07", lines[2])
        self.assertIn("estimated", lines[-1])
        self.assertEqual(sorted(flags), ["NVDA", "TSLA"])
        self.assertIn("--today", calls[0][1])


DAY1 = """# Morning brief, 2026-12-07: NVDA, AAPL

## Price alerts
- ALERT: NVDA below $117

## News and filings
- NVDA FILING: NVIDIA filed a 8-K: results https://sec/x
- NVDA: headline one

## Insider trades
- Insiders: no new open-market trades.

## Congress
- NVDA: Hon. A, purchase, $1,001 - $15,000, traded 2026-11-20, filed 2026-12-05
  Track record: B.
- Tested 2024 to 2026: copying every member's buys lost to SPY; a good past record carried forward only weakly (docs/RESULTS.md). Context, not a signal.

## X
- X: nothing new.
"""
DAY2 = DAY1.replace("2026-12-07", "2026-12-08").replace("headline one", "headline two")


class Week(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = os.getcwd()
        os.chdir(self.dir)
        os.makedirs("trader/briefs")
        for day, text in (("2026-11-30", DAY1), ("2026-12-07", DAY1), ("2026-12-08", DAY2)):
            with open("trader/briefs/%s.md" % day, "w") as fh:
                fh.write(text)
        with open("trader/briefs/week-2026-12-04.md", "w") as fh:
            fh.write("# an older weekly page is not a daily brief\n")

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.dir)

    def test_parse_brief(self):
        sec = mo.parse_brief(DAY1)
        self.assertEqual(sec["Price alerts"], ["ALERT: NVDA below $117"])
        self.assertEqual(sec["Congress"][:1], ["NVDA: Hon. A, purchase, $1,001 - $15,000, traded 2026-11-20, "
                                               "filed 2026-12-05 | Track record: B."])

    def test_week_change(self):
        closes = [("2026-11-28", 100.0), ("2026-12-01", 110.0), ("2026-12-08", 99.0)]
        a, b, pct = mo.week_change(closes, "2026-12-01")
        self.assertEqual((a[0], b[0], round(pct, 1)), ("2026-12-01", "2026-12-08", -10.0))
        self.assertEqual(mo.week_change(closes, "2026-11-29")[0][0], "2026-11-28")  # a weekend: the close before
        self.assertIsNone(mo.week_change(closes, "2026-11-01"))

    def test_week_page(self):
        os.makedirs(mo.WEEK_HISTORY)
        for t, rows in (("NVDA", [("2026-12-01", 150.0), ("2026-12-08", 120.0)]),
                        ("SPY", [("2026-12-01", 600.0), ("2026-12-08", 594.0)])):
            with open(os.path.join(mo.WEEK_HISTORY, t + ".csv"), "w") as fh:
                fh.write("date,close,adjclose\n" + "".join("%s,%s,%s\n" % (d, c, c) for d, c in rows))
        earn = {"earnings": [{"ticker": "NVDA", "next": {"estimate": "2027-02-24", "days_until": 78,
                                                         "days_since_last": 21, "last": "2026-11-17",
                                                         "window": ["2027-02-17", "2027-03-03"]}}]}
        calls = []
        with mock.patch.object(mo, "run_tool", fake({"backtest": (0, None, ""), "analyst": (0, earn, "")}, calls)):
            text = mo.week(["NVDA", "AAPL"], today="2026-12-08")
        self.assertIn("From 2 daily brief(s): 2026-12-07, 2026-12-08.", text)  # not 11-30, not the weekly page
        self.assertIn("NVDA -20.0% (-19.0 points vs SPY): $150.00 on 2026-12-01 to $120.00 on 2026-12-08", text)
        self.assertIn("AAPL: no prices", text)
        self.assertEqual(text.count("ALERT: NVDA below $117"), 1)  # the same line on two days shows once
        self.assertIn("12-07: NVDA FILING", text)
        self.assertIn("plus 2 headline(s)", text)
        self.assertIn("## Insider trades\n- nothing this week", text)
        self.assertNotIn("Context, not a signal", text)  # the daily note is not repeated
        self.assertIn("next report around 2027-02-24", text)
        # prices go to their own folder and are refetched, never into the backtest's history
        bt = [a for n, a in calls if n == "backtest"][0]
        self.assertEqual(bt[bt.index("--history") + 1], mo.WEEK_HISTORY)
        self.assertIn("--refresh", bt)
        self.assertIn("SPY", bt)


class Review(unittest.TestCase):
    def earn(self, today, **n):
        base = {"estimate": "2027-01-28", "days_until": 51, "days_since_last": 36, "last": "2026-11-02",
                "window": ["2027-01-21", "2027-02-04"]}
        base.update(n)
        flags = {}
        with mock.patch.object(mo, "run_tool", fake({"analyst": (0, {"earnings": [{"ticker": "AAPL", "next": base}]}, "")}, [])):
            lines = mo.section_earnings(["AAPL"], today, flags)
        return lines[0], flags

    def test_monday_sees_a_friday_report(self):
        line, flags = self.earn("2026-12-07", days_since_last=3, last="2026-12-04")  # a Monday
        self.assertIn("REPORTED 2026-12-04", line)
        self.assertIn("AAPL", flags)
        line, _ = self.earn("2026-12-08", days_since_last=3, last="2026-12-05")  # a Tuesday: old news
        self.assertNotIn("REPORTED", line)

    def test_a_passed_estimate_reads_as_due(self):
        line, flags = self.earn("2026-12-08", days_until=-2, estimate="2026-12-06", days_since_last=90)
        self.assertEqual(line, "AAPL SOON: expected around 2026-12-06 and not yet filed (window to 2027-02-04)")
        self.assertIn("earnings due", flags["AAPL"][0][1])

    def test_a_second_brief_the_same_day_is_added_below(self):
        d = tempfile.mkdtemp()
        try:
            mo.save_brief(d, "2026-12-08", "# Morning brief\n\n## Insider trades\n- first\n")
            mo.save_brief(d, "2026-12-08", "# Morning brief\n\n## Insider trades\n- second\n")
            with open(os.path.join(d, "2026-12-08.md")) as fh:
                text = fh.read()
            self.assertEqual(mo.parse_brief(text)["Insider trades"], ["first", "second"])
        finally:
            shutil.rmtree(d)

    def test_x_says_why_it_could_not_check(self):
        os.environ["XAI_API_KEY"] = "proxy"
        try:
            budget = {"reports": [], "errors": ["NVDA skipped: today's X budget of $1.00 is spent"]}
            with mock.patch.object(mo, "run_tool", fake({"x-ask": (1, budget, ""), "x-scan": (1, budget, "")}, [])):
                lines = mo.section_x(["NVDA", "AAPL"], False, {"NVDA": [(0, "a cluster buy")]})
            self.assertIn("NVDA on X: could not check (NVDA skipped: today's X budget of $1.00 is spent).", lines)
            self.assertIn("X: NVDA skipped: today's X budget of $1.00 is spent", lines)
        finally:
            os.environ.pop("XAI_API_KEY", None)

    def test_today_is_new_york(self):
        self.assertRegex(mo.ny_today(), r"^\d{4}-\d{2}-\d{2}$")


class Saving(unittest.TestCase):
    def test_brief_is_saved_by_date_unless_dry_run(self):
        d = tempfile.mkdtemp()
        old = os.getcwd()
        os.chdir(d)
        try:
            mo.save_watchlist(["NVDA"])
            with mock.patch.object(mo, "brief", return_value="# brief\n"), \
                    contextlib.redirect_stdout(io.StringIO()):
                mo.main(["brief", "--now", "2026-12-08T08:00"])
                mo.main(["brief", "--dry-run", "--now", "2026-12-09T08:00"])
            self.assertEqual(sorted(os.listdir("trader/briefs")), ["2026-12-08.md"])
        finally:
            os.chdir(old)
            shutil.rmtree(d)


class Sync(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = os.getcwd()
        os.chdir(self.dir)
        os.makedirs("repo/.git")
        os.makedirs("trader/state/ptr-pdfs")
        os.makedirs("trader/briefs")
        os.makedirs("trader/history")
        for f in ["trader/watchlist.json", "trader/alerts.json", "trader/state/news.json",
                  "trader/state/ptr-pdfs/1.pdf", "trader/briefs/2026-12-08.md", "trader/history/NVDA.csv",
                  "trader/collect.log"]:
            with open(f, "w") as fh:
                fh.write(f)

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.dir)

    def test_push_keeps_only_what_cannot_be_rebuilt(self):
        mo.sync("push", "repo", git=False)
        kept = sorted(os.path.relpath(os.path.join(r, f), "repo/trader")
                      for r, _, fs in os.walk("repo/trader") for f in fs)
        self.assertEqual(kept, ["alerts.json", "briefs/2026-12-08.md", "state/news.json", "watchlist.json"])

    def test_pull_restores_into_a_fresh_folder(self):
        mo.sync("push", "repo", git=False)
        shutil.rmtree("trader")
        mo.sync("pull", "repo", git=False)
        with open("trader/state/news.json") as fh:
            self.assertEqual(fh.read(), "trader/state/news.json")
        self.assertTrue(os.path.isfile("trader/briefs/2026-12-08.md"))

    def test_needs_a_git_checkout(self):
        with self.assertRaises(mo.MorningError):
            mo.sync("push", "nowhere", git=False)


if __name__ == "__main__":
    unittest.main()


class SaleNote(unittest.TestCase):
    def test_tax_sale_note(self):
        r = {"code": "S", "planned": False, "tax_sale": True}
        self.assertIn("automatic sale to pay tax", mo.sale_note(r))
        self.assertIn("planned 10b5-1", mo.sale_note({"code": "S", "planned": True}))
        self.assertEqual(mo.sale_note({"code": "S", "planned": False}), "")
        self.assertEqual(mo.sale_note({"code": "P", "tax_sale": True}), "")


class ProvenBuys(unittest.TestCase):
    def test_purchases_by_proven_members_only(self):
        sc = load("trader-pelosi", "score")
        scores = {sc.member_key("Sen. Good Trader"): {
                      "grade": "proven", "trades": 40, "filings": 12, "mean_excess_pct": 2.5,
                      "hit_rate_pct": 60.0, "t_stat": 2.3},
                  sc.member_key("Hon. Lucky Guess"): {
                      "grade": "promising", "trades": 9, "filings": 6, "mean_excess_pct": 9.0,
                      "hit_rate_pct": 70.0, "t_stat": 1.5}}
        rows = [{"ticker": "XOM", "type": "P", "type_name": "purchase", "amount": "$1,001 - $15,000",
                 "date": "2026-12-01"},
                {"ticker": "NVDA", "type": "P", "type_name": "purchase", "amount": "$1,001 - $15,000",
                 "date": "2026-12-01"},
                {"ticker": "CVX", "type": "S", "type_name": "sale", "amount": "$1,001 - $15,000",
                 "date": "2026-12-01"}]
        reports = [{"report": {"name": "Sen. Good Trader", "filed": "2026-12-08", "rows": rows}},
                   {"report": {"name": "Hon. Lucky Guess", "filed": "2026-12-08", "rows": rows}}]
        out = mo.proven_buys(reports, ["NVDA"], scores, sc)
        self.assertEqual(len(out), 2)  # XOM only: NVDA is on the watchlist, CVX is a sale
        self.assertIn("PROVEN MEMBER BUY: Sen. Good Trader, purchase XOM", out[0])
        self.assertIn("Track record: PROVEN", out[1])
        self.assertNotIn("Lucky", " ".join(out))
        self.assertEqual(mo.proven_buys(reports, ["NVDA"], None, sc), [])


class Preview(unittest.TestCase):
    ROWS = [  # newest first; the October quarter is missing, as for NVDA in December 2026
        {"end": "2026-07-26", "fiscal": "Q2 2027", "filed": "2026-08-26", "revenue": 96.2e9,
         "revenue_yoy": 105.9, "eps_diluted": 2.46, "eps_yoy": 127.8, "gross_margin": 75.0,
         "operating_margin": 66.2},
        {"end": "2026-04-26", "fiscal": "Q1 2027", "filed": "2026-05-28", "revenue": 81.6e9, "eps_diluted": 2.39},
        {"end": "2026-01-25", "fiscal": "Q4 2026", "filed": "2026-02-25", "revenue": 68.1e9, "eps_diluted": 1.76},
        {"end": "2025-10-26", "fiscal": "Q3 2026", "filed": "2025-11-19", "revenue": 57.0e9, "eps_diluted": 1.30}]

    def test_year_ago_quarter_by_date_and_stale_note(self):
        lines = mo.preview_lines("NVDA", self.ROWS, {"estimate": "2027-02-24", "last": "2026-11-17"})
        self.assertIn("last quarter (Q2 2027, to 2026-07-26) revenue $96.20B (+105.9% vs a year earlier)", lines[0])
        self.assertIn("Behind: the last earnings release (8-K, 2026-11-17)", lines[1])
        # the quarter a year before the one about to be reported, not the fourth row
        self.assertIn("(Q4 2026) brought revenue $68.10B and EPS $1.76", lines[2])

    def test_up_to_date_numbers_have_no_note(self):
        lines = mo.preview_lines("NVDA", self.ROWS, {"estimate": "2026-11-19", "last": "2026-08-26"})
        self.assertEqual(len(lines), 2)
        self.assertIn("(Q3 2026)", lines[1])
        self.assertEqual(mo.preview_lines("X", []), ["X before the report: no quarterly numbers in its SEC filings."])

    def test_preview_only_close_to_the_report(self):
        def answers(days):
            n = {"estimate": "2027-01-28", "days_until": days, "days_since_last": 80, "last": "2026-10-30",
                 "window": ["2027-01-21", "2027-02-04"]}
            return {"analyst": (0, {"earnings": [{"ticker": "AAPL", "next": n}]}, "")}
        for days, want in ((6, 1), (5, 2)):
            calls = []
            with mock.patch.object(mo, "run_tool", fake(answers(days), calls)):
                mo.section_earnings(["AAPL"], "2027-01-23", {})
            self.assertEqual(len(calls), want, days)
        self.assertIn("--quarters", calls[1][1])
