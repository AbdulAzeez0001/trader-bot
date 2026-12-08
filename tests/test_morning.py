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
        key = args[0] if name in ("alerts", "clock") else name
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
        text, _ = self.brief(dict(ALL, x=(0, x, "")))
        self.assertIn("NVDA on X: bullish mood, busy chatter (mood neutral -> bullish)", text)
        self.assertIn("[NEWS] real", text)
        self.assertNotIn("made up", text)  # unverified claims stay out of the brief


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
        self.assertEqual(open("trader/state/news.json").read(), "trader/state/news.json")
        self.assertTrue(os.path.isfile("trader/briefs/2026-12-08.md"))

    def test_needs_a_git_checkout(self):
        with self.assertRaises(mo.MorningError):
            mo.sync("push", "nowhere", git=False)


if __name__ == "__main__":
    unittest.main()
