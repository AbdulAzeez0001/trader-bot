import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

bt = load("trader-backtest", "backtest")
D = dt.date


def weekdays(start, end):
    day, out = start, []
    while day <= end:
        if day.weekday() < 5:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.hist = os.path.join(self.dir, "history")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def series(self, sym, prices):
        bt.write_history(self.hist, sym, [(k, v, v) for k, v in sorted(prices.items())])


class Calendar(unittest.TestCase):
    def test_trades_the_next_trading_day(self):
        cal = weekdays(D(2026, 8, 10), D(2026, 8, 21))
        # filed Friday 14 Aug -> traded Monday 17 Aug
        self.assertEqual(cal[bt.trading_index(cal, D(2026, 8, 14), 1)], D(2026, 8, 17))
        # filed on a Saturday -> Monday too
        self.assertEqual(cal[bt.trading_index(cal, D(2026, 8, 15), 1)], D(2026, 8, 17))
        self.assertEqual(cal[bt.trading_index(cal, D(2026, 8, 14), 3)], D(2026, 8, 19))
        self.assertIsNone(bt.trading_index(cal, D(2026, 8, 21), 1))

    def test_price_on_carries_the_last_close(self):
        s = {D(2026, 1, 2): 10.0, D(2026, 1, 5): 11.0}
        self.assertEqual(bt.price_on(s, D(2026, 1, 4)), 10.0)
        self.assertIsNone(bt.price_on(s, D(2026, 1, 1)))


class Engine(Tmp):
    def setUp(self):
        super().setUp()
        self.cal = weekdays(D(2026, 1, 1), D(2026, 1, 30))
        n = len(self.cal)
        self.series("SPY", {day: 100.0 + i for i, day in enumerate(self.cal)})
        self.series("AAA", {day: 10.0 + 10.0 * i / (n - 1) for i, day in enumerate(self.cal)})
        self.series("BBB", {day: 50.0 for day in self.cal})

    def sig(self, snaps):
        return {"kind": "snapshots", "source": "test", "signals": snaps}

    def test_one_stock_doubles(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31", "targets": {"AAA": 100}}])
        r = bt.run(s, self.hist, cost_bps=0)
        self.assertEqual(r["strategy"]["start"], "2026-01-01")
        self.assertAlmostEqual(r["strategy"]["end_value"], 20000.0, places=2)
        self.assertEqual(r["trades"], 1)
        self.assertTrue(r["beat_benchmark"])

    def test_costs_are_charged_and_cash_never_goes_negative(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31", "targets": {"AAA": 100}}])
        r = bt.run(s, self.hist, cost_bps=100)
        self.assertGreater(r["costs_usd"], 98)
        self.assertLess(r["strategy"]["end_value"], 20000.0)
        self.assertGreaterEqual(min(v for _, v in r["curve"]), 0)

    def test_rebalance_splits_by_weight(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31",
                       "targets": {"AAA": 50, "BBB": 50}}])
        r = bt.run(s, self.hist, cost_bps=0)
        # half doubles, half flat
        self.assertAlmostEqual(r["strategy"]["end_value"], 15000.0, places=2)

    def test_missing_history_is_dropped_and_said(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31",
                       "targets": {"AAA": 50, "GONE": 50}}])
        r = bt.run(s, self.hist, cost_bps=0)
        self.assertEqual(r["no_history"], ["GONE"])
        self.assertAlmostEqual(r["strategy"]["end_value"], 20000.0, places=2)
        self.assertTrue(any("GONE" in n for n in r["notes"]))

    def test_delay_cost_shows_in_compare(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2026-01-15", "targets": {"AAA": 100}}])
        r = bt.compare(s, self.hist, cost_bps=0)
        self.assertEqual(r["at"], "public")
        self.assertEqual(r["strategy"]["start"], "2026-01-16")
        self.assertGreater(r["hindsight"]["total_return_pct"], r["strategy"]["total_return_pct"])
        self.assertGreater(r["hindsight"]["delay_cost_pct"], 0)

    def test_render_says_beat_or_lagged_and_the_caveats(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31", "targets": {"BBB": 100}}])
        text = bt.render(bt.compare(s, self.hist))
        self.assertIn("Lagged SPY", text)
        self.assertIn("not financial advice", text)
        self.assertIn("Read this first", text)
        self.assertIn("dropped", text)

    def test_an_empty_quarter_goes_to_cash(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31", "targets": {"AAA": 100}},
                      {"actual": "2026-01-14", "public": "2026-01-14", "targets": {}}])
        r = bt.run(s, self.hist, cost_bps=0)
        sells = [t for t in r["trade_log"] if t["side"] == "sell"]
        self.assertEqual([t["ticker"] for t in sells], ["AAA"])
        self.assertEqual(r["curve"][-1][1], r["curve"][-2][1])  # all cash: flat at the end

    def test_no_benchmark_history_is_an_error(self):
        s = self.sig([{"actual": "2025-12-31", "public": "2025-12-31", "targets": {"AAA": 100}}])
        with self.assertRaises(bt.BacktestError):
            bt.run(s, self.hist, benchmark="QQQ")


class Forward(Tmp):
    def setUp(self):
        super().setUp()
        cal = weekdays(D(2024, 1, 1), D(2025, 12, 31))
        self.series("SPY", {day: 100.0 * 1.0003 ** i for i, day in enumerate(cal)})
        for k in range(1, 5):  # S1 grows slowest ... S4 fastest, in both periods
            self.series("S%d" % k, {day: 100.0 * (1.0001 + 0.0002 * k) ** i
                                    for i, day in enumerate(cal)})

    def sig(self, t):
        return {"kind": "snapshots", "source": "test", "filer": "copy " + t,
                "signals": [{"actual": "2024-01-02", "public": "2024-01-02", "targets": {t: 100}}]}

    def test_persistent_winners_are_picked_and_win(self):
        named = [("copy S%d" % k, self.sig("S%d" % k)) for k in range(1, 5)]
        f = bt.forward(named, self.hist, "2025-01-01", top=2, cost_bps=0)
        self.assertEqual([r["name"] for r in f["table"]], ["copy S4", "copy S3", "copy S2", "copy S1"])
        self.assertEqual(f["picked"]["names"], ["copy S4", "copy S3"])
        self.assertGreater(f["picked"]["test"]["total_return_pct"],
                           f["bottom"]["test"]["total_return_pct"])
        self.assertEqual(f["rank_correlation"], 1.0)
        self.assertEqual(f["table"][0]["form_start"], "2024-01-03")
        text = bt.render_forward(f)
        self.assertIn("never used to choose", text)
        self.assertIn("Some persistence", text)

    def test_a_strategy_without_data_before_the_split_is_left_out(self):
        late = {"kind": "snapshots", "filer": "late", "signals": [
            {"actual": "2025-06-02", "public": "2025-06-02", "targets": {"S4": 100}}]}
        named = [("copy S%d" % k, self.sig("S%d" % k)) for k in range(1, 4)] + [("late", late)]
        f = bt.forward(named, self.hist, "2025-01-01", top=1, cost_bps=0)
        self.assertNotIn("late", [r["name"] for r in f["table"]])
        self.assertTrue(any(n.startswith("late left out") for n in f["notes"]))

    def test_spearman(self):
        self.assertEqual(bt.spearman([1, 2, 3], [10, 20, 30]), 1.0)
        self.assertEqual(bt.spearman([1, 2, 3], [30, 20, 10]), -1.0)
        self.assertIsNone(bt.spearman([1, 2], [1, 2]))


class Stats(unittest.TestCase):
    def test_drawdown_and_return(self):
        days = weekdays(D(2026, 1, 1), D(2026, 1, 8))
        curve = list(zip(days, [100, 120, 90, 110, 130, 125]))
        s = bt.stats(curve)
        self.assertEqual(s["total_return_pct"], 25.0)
        self.assertEqual(s["max_drawdown_pct"], -25.0)
        self.assertEqual(s["max_drawdown_on"], days[2].isoformat())
        self.assertIsNone(s["cagr_pct"])  # under three months


class Events(unittest.TestCase):
    def ev(self, public, ticker, side, actual=None):
        return {"public": public, "actual": actual or public, "ticker": ticker, "side": side}

    def test_buys_share_equally_and_sales_exit(self):
        snaps = bt.events_to_snapshots([self.ev("2026-01-05", "AAA", "buy"),
                                        self.ev("2026-01-06", "BBB", "buy"),
                                        self.ev("2026-01-07", "AAA", "sell")])
        self.assertEqual([s["targets"] for s in snaps],
                         [{"AAA": 100.0}, {"AAA": 50.0, "BBB": 50.0}, {"BBB": 100.0}, {}])
        self.assertEqual(snaps[-1]["public"], "2027-01-07")  # BBB leaves after 365 days

    def test_unsold_stocks_leave_after_hold_days_one_at_a_time(self):
        snaps = bt.events_to_snapshots([self.ev("2026-01-01", "AAA", "buy"),
                                        self.ev("2026-01-11", "BBB", "buy")], hold_days=30)
        self.assertEqual([(s["public"], sorted(s["targets"])) for s in snaps],
                         [("2026-01-01", ["AAA"]), ("2026-01-11", ["AAA", "BBB"]),
                          ("2026-02-01", ["BBB"]), ("2026-02-11", [])])

    def test_actual_dates_are_used_for_hindsight(self):
        snaps = bt.events_to_snapshots([self.ev("2026-02-01", "AAA", "buy", "2026-01-02")],
                                       at="actual", hold_days=10)
        self.assertEqual(snaps[0]["actual"], "2026-01-02")

    def test_from_ptr_reports(self):
        ptr = load("trader-pelosi", "ptr")
        with open(os.path.join(FIX, "trader-pelosi", "ptr-20035143.txt"), encoding="utf-8") as fh:
            rep = ptr.parse_ptr_text(fh.read())
        sig = bt.signals_pelosi([rep])
        self.assertEqual(sig["kind"], "events")
        self.assertTrue(sig["signals"])
        for e in sig["signals"]:
            self.assertEqual(e["public"], rep["filed"])
            self.assertIn(e["side"], ("buy", "sell"))
        # option rows are left out unless asked
        self.assertLess(len(sig["signals"]),
                        len(bt.signals_pelosi([rep], stocks_only=False)["signals"]))
        self.assertEqual(bt.signals_pelosi([rep], members=["nobody"])["signals"], [])


class NoRebalance(Tmp):
    """--no-rebalance: each event buys one slice and holds it whole until it is sold."""

    def setUp(self):
        super().setUp()
        self.cal = weekdays(D(2026, 1, 1), D(2026, 3, 31))
        self.series("SPY", {day: 100.0 for day in self.cal})
        # AAA doubles over the period; BBB and CCC are flat; ZIG jumps up and down every day
        n = len(self.cal)
        self.series("AAA", {day: 10.0 + 10.0 * i / (n - 1) for i, day in enumerate(self.cal)})
        self.series("BBB", {day: 50.0 for day in self.cal})
        self.series("CCC", {day: 20.0 for day in self.cal})
        self.series("ZIG", {day: 10.0 if i % 2 else 12.0 for i, day in enumerate(self.cal)})

    def sig(self, events):
        return {"kind": "events", "source": "test",
                "signals": [{"public": p, "actual": p, "ticker": t, "side": s} for p, t, s in events]}

    def test_each_event_is_one_buy_and_one_sell(self):
        events = [("2026-01-02", "AAA", "buy"), ("2026-01-09", "BBB", "buy"),
                  ("2026-01-16", "CCC", "buy"), ("2026-01-23", "ZIG", "buy")]
        r = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=30, rebalance=False, slots=4)
        self.assertEqual(r["trades"], 2 * len(events))
        self.assertFalse(r["rebalance"])
        self.assertEqual(r["slots"], 4)
        # the rebalancing default trades far more on the same events
        full = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=30)
        self.assertGreater(full["trades"], r["trades"])
        for t in ("AAA", "BBB", "CCC", "ZIG"):
            sides = [x["side"] for x in r["trade_log"] if x["ticker"] == t]
            self.assertEqual(sides, ["buy", "sell"], t)

    def test_held_positions_are_never_trimmed(self):
        events = [("2026-01-02", "AAA", "buy"), ("2026-01-20", "BBB", "buy")]
        r = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=365, rebalance=False, slots=4)
        aaa = [x for x in r["trade_log"] if x["ticker"] == "AAA"]
        self.assertEqual([x["side"] for x in aaa], ["buy"])  # BBB joining did not touch AAA
        self.assertAlmostEqual(aaa[0]["usd"], 2500.0, places=2)
        # BBB's slice is a quarter of the value on its day, AAA's gain included
        bbb = [x for x in r["trade_log"] if x["ticker"] == "BBB"][0]
        self.assertGreater(bbb["usd"], 2500.0)
        # with two slots the cash left (5000) caps the second buy below its slice
        r2 = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=365, rebalance=False, slots=2)
        self.assertAlmostEqual(r2["trade_log"][1]["usd"], 5000.0, places=2)

    def test_a_buy_with_no_cash_is_skipped_and_said(self):
        events = [("2026-01-02", "BBB", "buy"), ("2026-01-05", "CCC", "buy"),
                  ("2026-01-06", "ZIG", "buy")]
        r = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=365, rebalance=False, slots=2)
        self.assertEqual(sorted(x["ticker"] for x in r["trade_log"]), ["BBB", "CCC"])
        self.assertTrue(any("skipped for want of cash" in n and "ZIG" in n for n in r["notes"]))

    def test_a_disclosed_sale_frees_the_slot(self):
        events = [("2026-01-02", "BBB", "buy"), ("2026-01-05", "BBB", "sell"),
                  ("2026-01-06", "CCC", "buy")]
        r = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=365, rebalance=False, slots=1)
        self.assertEqual([(x["ticker"], x["side"]) for x in r["trade_log"]],
                         [("BBB", "buy"), ("BBB", "sell"), ("CCC", "buy")])

    def test_repeat_buys_do_not_add(self):
        events = [("2026-01-02", "AAA", "buy"), ("2026-01-09", "AAA", "buy")]
        r = bt.run(self.sig(events), self.hist, cost_bps=0, hold_days=365, rebalance=False, slots=2)
        self.assertEqual(r["trades"], 1)
        self.assertTrue(any("already held" in n for n in r["notes"]))

    def test_sells_after_hold_days_like_the_default(self):
        events = [("2026-01-02", "BBB", "buy")]
        kw = dict(cost_bps=0, hold_days=10)
        r = bt.run(self.sig(events), self.hist, rebalance=False, slots=1, **kw)
        full = bt.run(self.sig(events), self.hist, **kw)
        self.assertEqual([(x["date"], x["side"]) for x in r["trade_log"]],
                         [(x["date"], x["side"]) for x in full["trade_log"]])

    def test_auto_slots_and_cli(self):
        events = [("2026-01-02", "AAA", "buy"), ("2026-01-02", "BBB", "buy"),
                  ("2026-01-02", "CCC", "buy")]
        path = os.path.join(self.dir, "signals.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.sig(events), fh)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = bt.main(["run", path, "--history", self.hist, "--no-rebalance",
                            "--hold-days", "30", "--cost-bps", "0", "--at", "public"])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("each buy is 1/3 of the portfolio", text)
        self.assertIn("6 trades", text)
        self.assertIn("--slots auto: 3", text)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bt.main(["run", path, "--history", self.hist, "--slots", "3"]), 2)

    def test_snapshots_are_refused(self):
        s = {"kind": "snapshots", "signals": [{"public": "2026-01-02", "actual": "2026-01-02",
                                               "targets": {"AAA": 100}}]}
        with self.assertRaises(bt.BacktestError):
            bt.run(s, self.hist, rebalance=False)


class Parsers(Tmp):
    def test_yahoo_history(self):
        doc = {"chart": {"result": [{"meta": {"gmtoffset": -14400},
                                     "timestamp": [1767364200, 1767623400],
                                     "indicators": {"quote": [{"close": [100.0, None]}],
                                                    "adjclose": [{"adjclose": [99.0, None]}]}}]}}
        rows = bt.parse_yahoo_hist(json.dumps(doc), "AAPL")
        self.assertEqual(rows, [(D(2026, 1, 2), 100.0, 99.0)])
        with self.assertRaises(bt.BacktestError):
            bt.parse_yahoo_hist('{"chart": {"result": []}}', "ZZZZ")

    def test_stooq_history(self):
        rows = bt.parse_stooq_hist("Date,Open,High,Low,Close,Volume\n2026-01-05,1,2,1,1.5,10\n"
                                   "2026-01-02,1,2,1,1.25,10\n", "AAPL")
        self.assertEqual(rows, [(D(2026, 1, 2), 1.25, 1.25), (D(2026, 1, 5), 1.5, 1.5)])
        with self.assertRaises(bt.BacktestError):
            bt.parse_stooq_hist("No data", "ZZZZ")

    def test_covers_spots_a_short_file(self):
        rows = [(d, 1.0, 1.0) for d in weekdays(D(2024, 12, 2), D(2026, 1, 30))]
        bt.write_history(self.hist, "AAPL", rows)
        self.assertTrue(bt.covers(self.hist, "AAPL", D(2024, 12, 1), D(2026, 1, 30)))
        self.assertFalse(bt.covers(self.hist, "AAPL", D(2020, 1, 1), D(2026, 1, 30)))
        self.assertFalse(bt.covers(self.hist, "AAPL", D(2024, 12, 1), D(2026, 6, 30)))
        self.assertFalse(bt.covers(self.hist, "NONE", D(2024, 12, 1), D(2026, 1, 30)))

    def test_history_round_trip_prefers_adjusted(self):
        bt.write_history(self.hist, "abc", [(D(2026, 1, 2), 10.0, 9.0)])
        self.assertEqual(bt.read_history(self.hist, "ABC"), {D(2026, 1, 2): 9.0})
        self.assertEqual(bt.read_history(self.hist, "ABC", adjusted=False), {D(2026, 1, 2): 10.0})
        self.assertIsNone(bt.read_history(self.hist, "NOPE"))


class Berkshire(Tmp):
    """The two real Berkshire 13Fs in the copycat fixtures, on made-up prices."""

    def test_end_to_end(self):
        out = os.path.join(self.dir, "signals.json")
        cc = os.path.join(FIX, "trader-copycat")
        with contextlib.redirect_stdout(io.StringIO()):
            code = bt.main(["signals-13f", "1067983", "--top", "5", "--offline", cc,
                            "--tickers", os.path.join(cc, "company_tickers.json"),
                            "--map", os.path.join(self.dir, "none.json"), "--out", out])
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as fh:
            sig = json.load(fh)
        self.assertEqual([s["public"] for s in sig["signals"]], ["2026-05-15", "2026-08-14"])
        self.assertIn("GOOGL", sig["signals"][1]["targets"])
        self.assertNotIn("GOOGL", sig["signals"][0]["targets"])

        cal = weekdays(D(2026, 3, 2), D(2026, 10, 30))
        for i, t in enumerate(bt.signal_tickers(sig) + ["SPY"]):
            self.series(t, {day: 100.0 * (1 + (0.001 * (i - 2)) * k) for k, day in enumerate(cal)})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = bt.main(["run", out, "--history", self.hist,
                            "--out", os.path.join(self.dir, "result.json")])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("BERKSHIRE HATHAWAY INC", text)
        self.assertIn("2026-05-18 to 2026-10-30", text)  # filed Friday, bought Monday
        self.assertIn("the delay cost", text)
        with open(os.path.join(self.dir, "result.json"), encoding="utf-8") as fh:
            r = json.load(fh)
        sold = {t["ticker"] for t in r["trade_log"] if t["side"] == "sell"}
        self.assertIn("CVX", sold)  # out of the top 5 in Q2
        bought_q2 = {t["ticker"] for t in r["trade_log"]
                     if t["date"] == "2026-08-17" and t["side"] == "buy"}
        self.assertIn("GOOGL", bought_q2)


class PelosiAmendments(unittest.TestCase):
    def test_signals_count_a_restated_trade_once(self):
        row = {"ticker": "EXRB", "type": "P", "date": "2026-11-02", "amount": "$1,001 - $15,000",
               "owner": "SP", "asset_type": "ST"}
        orig = {"name": "Hon. Jane Example", "filed": "2026-11-20", "doc_id": "1", "rows": [row]}
        amend = {"name": "Hon. Jane Example", "filed": "2026-12-01", "doc_id": "2",
                 "rows": [row, dict(row, ticker="EXCO")]}
        sig = bt.signals_pelosi([amend, orig])
        self.assertEqual([(e["ticker"], e["public"]) for e in sig["signals"]],
                         [("EXRB", "2026-11-20"), ("EXCO", "2026-12-01")])


class OddReplies(unittest.TestCase):
    def test_stooq_row_with_extra_cells(self):
        text = "Date,Open,High,Low,Close,Volume\n2026-01-02,1,1,1,10.5,100\n2026-01-05,1,1,1,11,100,junk,more\n"
        # the extra cells are dropped; the date and close of that row are still read
        self.assertEqual(bt.parse_stooq_hist(text, "X"), [(bt.d("2026-01-02"), 10.5, 10.5),
                                                         (bt.d("2026-01-05"), 11.0, 11.0)])

    def test_an_unreadable_reply_is_one_missing_ticker(self):
        from unittest import mock

        def fake(sym, start, end, src, offline):
            if sym == "ODD":
                raise AttributeError("'list' object has no attribute 'strip'")
            return [("2026-01-02", 1.0, 1.0)]
        with mock.patch.object(bt, "download_history", side_effect=fake):
            got, missing, _ = bt.fetch_histories(["ODD", "OK"], "2026-01-01", "2026-01-31", source="yahoo", pause=0)
        self.assertEqual(sorted(got), ["OK"])
        self.assertIn("could not read the reply", missing["ODD"][0])


class SavesAsItGoes(unittest.TestCase):
    def test_each_ticker_is_handed_over_as_it_arrives(self):
        from unittest import mock
        seen, logs = [], []

        def fake(sym, start, end, src, offline):
            if sym == "BAD":
                raise bt.BacktestError("no data")
            if sym == "BOOM":
                raise KeyboardInterrupt  # the run is stopped half way
            return [("2026-01-02", 1.0, 1.0)]
        with mock.patch.object(bt, "download_history", side_effect=fake):
            with self.assertRaises(KeyboardInterrupt):
                bt.fetch_histories(["AAA", "BAD", "BBB", "BOOM", "CCC"], "2026-01-01", "2026-01-31",
                                   source="yahoo", pause=0, on_got=lambda t, r, s: seen.append((t, s)),
                                   log=logs.append, every=2)
        self.assertEqual(seen, [("AAA", "yahoo"), ("BBB", "yahoo")])  # kept before the stop
        self.assertEqual(logs, ["yahoo: 2 of 5 tried, 1 saved so far"])


if __name__ == "__main__":
    unittest.main()


class FetchErrors(unittest.TestCase):
    def test_connection_reset_is_a_backtest_error(self):
        from unittest import mock

        def boom(*a, **k):
            raise ConnectionResetError(104, "Connection reset by peer")

        with mock.patch.object(bt.urllib.request, "urlopen", boom):
            with self.assertRaises(bt.BacktestError) as cm:
                bt.fetch("https://query1.finance.yahoo.com/v8/finance/chart/X?a=1")
        self.assertIn("lost the connection", str(cm.exception))


class MissingOnly(Tmp):
    def test_missing_only_skips_short_files(self):
        from unittest import mock
        # a late listing: its file can never cover the full range
        self.series("LATE", {dt.date(2026, 6, 1): 10.0, dt.date(2026, 6, 2): 11.0})
        asked = {}

        def fake(need, *a, **k):
            asked["need"] = list(need)
            return {}, {}, []

        for extra, want in (([], ["LATE", "NEW", "SPY"]), (["--missing-only"], ["NEW", "SPY"])):
            with mock.patch.object(bt, "fetch_histories", fake), \
                    contextlib.redirect_stdout(io.StringIO()):
                bt.main(["prices", "LATE", "NEW", "--start", "2020-01-02", "--end", "2026-12-01",
                         "--history", self.hist] + extra)
            self.assertEqual(sorted(asked["need"]), want)
