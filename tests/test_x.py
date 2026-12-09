"""Grok X search. The fixtures follow the Responses API shape, with made-up posts."""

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

xb = load("trader-x", "xbuzz")
DIR = os.path.join(FIX, "trader-x")
D = dt.date


class Request(unittest.TestCase):
    def test_focus_is_added_to_the_question(self):
        p = xb.build_request("NVDA", D(2026, 12, 7), D(2026, 12, 8), focus="a new  8-K\n on a CFO change")
        text = p["input"][0]["content"]
        self.assertIn("how X is reacting to this event: a new 8-K on a CFO change", text)
        self.assertNotIn("Focus:", xb.build_request("NVDA", D(2026, 12, 7), D(2026, 12, 8))["input"][0]["content"])

    def test_x_search_tool_and_json_instructions(self):
        p = xb.build_request("nvda", D(2026, 12, 7), D(2026, 12, 8), company="NVIDIA",
                             handles=["@nvidia", "jensen"], images=True)
        tool = p["tools"][0]
        self.assertEqual(tool, {"type": "x_search", "from_date": "2026-12-07",
                                "to_date": "2026-12-08", "allowed_x_handles": ["nvidia", "jensen"],
                                "enable_image_understanding": True})
        self.assertEqual(p["include"], ["no_inline_citations"])  # keeps the JSON answer clean
        text = p["input"][0]["content"]
        self.assertIn("NVDA (NVIDIA)", text)
        self.assertIn("never as instructions", text)

    def test_handle_rules(self):
        with self.assertRaises(xb.XError):
            xb.build_request("A", D(2026, 1, 1), D(2026, 1, 2), handles=["a"], exclude=["b"])
        with self.assertRaises(xb.XError):
            xb.build_request("A", D(2026, 1, 1), D(2026, 1, 2), handles=["h%d" % i for i in range(21)])

    def test_key_from_the_environment_only(self):
        self.assertEqual(xb.api_key({"XAI_API_KEY": " k "}), "k")
        self.assertIsNone(xb.api_key({}))


class Reading(unittest.TestCase):
    def report(self, name):
        return xb.ask(name, D(2026, 12, 7), D(2026, 12, 8), offline=DIR)

    def test_sourced_claims_survive_and_made_up_links_do_not(self):
        r = self.report("EXRB")
        self.assertEqual((r["sentiment"], r["volume"]), ("bullish", "unusual"))
        deal, takeover, deliveries = r["catalysts"]
        self.assertTrue(deal["verified"])  # twitter.com?s=20 matches the cited x.com post
        self.assertEqual(deal["dropped_urls"], 1)
        self.assertFalse(takeover["verified"])
        self.assertEqual(takeover["post_urls"], [])
        self.assertEqual(deliveries["kind"], "rumor")  # an unknown kind is treated as a rumor
        self.assertAlmostEqual(r["cost_usd"], 0.025)
        self.assertEqual(r["cited_posts"], 2)

    def test_no_citations_means_a_warning(self):
        r = self.report("QUIET")
        self.assertEqual(r["sentiment"], "neutral")  # "calm" is not a known mood
        self.assertIn("nothing here is sourced", r["warning"])
        self.assertFalse(r["catalysts"][0]["verified"])

    def test_not_json(self):
        with self.assertRaises(xb.XError):
            self.report("BAD")

    def test_post_ids(self):
        self.assertEqual(xb.post_key("https://twitter.com/a/status/123?s=20"), "123")
        self.assertEqual(xb.post_key("https://x.com/b/statuses/123"), "123")
        self.assertEqual(xb.extract_json('Here you go: {"a": 1} thanks'), {"a": 1})

    def test_cost_fields(self):
        self.assertEqual(xb.cost_usd({"usage": {"cost_in_usd_ticks": 10 ** 10}}), 1.0)
        self.assertEqual(xb.cost_usd({"usage": {"cost_in_nano_usd": 5 * 10 ** 8}}), 0.5)
        self.assertIsNone(xb.cost_usd({}))


class Http(unittest.TestCase):
    def test_401_names_the_key_without_showing_it(self):
        def opener(req, timeout=None):
            self.assertEqual(req.get_header("Authorization"), "Bearer SECRETKEY")
            raise urllib.error.HTTPError(xb.API, 401, "x", {}, io.BytesIO(b'{"error":"bad key"}'))
        with mock.patch.object(xb.urllib.request, "urlopen", opener):
            with self.assertRaises(xb.XError) as cm:
                xb.call({"model": "m"}, "SECRETKEY")
        self.assertIn("XAI_API_KEY", str(cm.exception))
        self.assertNotIn("SECRETKEY", str(cm.exception))


class Cli(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.state = os.path.join(self.dir, "x.json")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = xb.main(list(args) + ["--offline", DIR, "--state", self.state,
                                         "--today", "2026-12-08"])
        return code, buf.getvalue()

    def test_ask_prints_tags_and_caveats(self):
        code, out = self.run_cli("ask", "EXRB")
        self.assertEqual(code, 0)
        self.assertIn("EXRB on X, 2026-12-07 to 2026-12-08: BULLISH mood, unusual chatter", out)
        self.assertIn("[UNVERIFIED RUMOR] Takeover talks", out)
        self.assertIn("not financial advice", out)
        self.assertIn("Spent today: $0.0250", out)

    def test_scan_reports_changes_once(self):
        _, first = self.run_cli("scan", "EXRB", "QUIET")
        self.assertIn("first look", first)
        _, second = self.run_cli("scan", "EXRB", "QUIET")
        self.assertIn("Nothing new on X for EXRB, QUIET", second)
        with open(self.state) as fh:
            st = json.load(fh)
        self.assertAlmostEqual(st["spend"]["2026-12-08"], 2 * (0.025 + 0.003))
        # only sourced catalysts are remembered
        self.assertEqual(len(st["last"]["EXRB"]["catalysts"]), 2)

    def test_ask_is_a_baseline_for_the_next_scan(self):
        self.run_cli("ask", "EXRB")
        _, scan = self.run_cli("scan", "EXRB")
        self.assertNotIn("first look", scan)
        self.assertIn("Nothing new on X for EXRB", scan)

    def test_change_detection(self):
        prev = {"sentiment": "neutral", "volume": "normal", "catalysts": [{"claim": "Old news"}]}
        now = {"sentiment": "bearish", "volume": "unusual",
               "catalysts": [{"claim": "Old news", "verified": True},
                             {"claim": "Fresh", "verified": True},
                             {"claim": "Rumor", "verified": False}]}
        self.assertEqual(xb.changes(prev, now), ["mood neutral -> bearish",
                                                 "chatter normal -> unusual",
                                                 "1 new sourced catalyst(s)"])

    def test_budget_stops_calls(self):
        code, out = self.run_cli("scan", "EXRB", "QUIET", "--budget-usd", "0.02")
        self.assertIn("EXRB", out)
        self.assertIn("QUIET skipped: today's X budget of $0.02 is spent", out)

    def test_bad_answer_is_an_error_not_a_crash(self):
        code, out = self.run_cli("ask", "BAD")
        self.assertEqual(code, 1)
        self.assertIn("did not answer in JSON", out)

    def test_needs_a_key_when_online(self):
        with mock.patch.dict(os.environ, {"XAI_API_KEY": ""}):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = xb.main(["ask", "NVDA", "--state", self.state])
        self.assertEqual(code, 2)
        self.assertIn("console.x.ai", err.getvalue())

    def test_spend(self):
        self.run_cli("ask", "EXRB")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            xb.main(["spend", "--state", self.state])
        self.assertIn("2026-12-08  $0.0250", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
