"""The paper test: Indian futures costs, position size, the one-trade-a-day replay and its ledger."""

import datetime
import json
import os
import tempfile
import unittest

from _load import load

paper = load("dashboard", "paper")
IST = paper.IST


def day_bars(day, closes, spread=2.0):
    """5-minute bars from 09:15, one per close, plus the 15:30 print."""
    t0 = datetime.datetime.combine(day, datetime.time(9, 15), IST)
    t = [t0 + datetime.timedelta(minutes=5 * k) for k in range(len(closes))]
    t.append(datetime.datetime.combine(day, datetime.time(15, 30), IST))
    c = list(closes) + [closes[-1]]
    return {"t": t, "o": c, "h": [x + spread for x in c], "l": [x - spread for x in c], "c": c, "v": [1000.0] * len(c)}


def join(*bs):
    out = {k: [] for k in "tohlcv"}
    for b in bs:
        for k in out:
            out[k] += b[k]
    return out


def breakout_day(day, base, move, dip=0.0):
    """A tight 15-minute range, a break above it at 09:45, then a steady drift of move points to 15:25.
    dip pulls the price down that far just after the entry (to test the stop)."""
    closes = [base, base + 1, base - 1]                     # 09:15-09:25: the opening range
    closes += [base] * 3                                    # 09:30-09:40: inside it
    closes += [base + 10]                                   # 09:45: the breakout
    rest = 75 - len(closes)
    for k in range(rest):
        x = base + 10 + move * (k + 1) / rest
        if dip and k in (1, 2):
            x = base + 10 - dip
        closes.append(x)
    return day_bars(day, closes)


class Store(object):
    def __init__(self, etf, idx):
        self.b = {("NIFTYBEES", "5m60"): etf, ("^NSEI", "5m60"): idx}

    def bars(self, items):
        return {k: self.b.get(k) for k in items}


class Costs(unittest.TestCase):
    def test_round_trip_parts(self):
        c = paper.round_trip(24000, 24000, 65, 1)
        self.assertEqual((c["brokerage"], c["stt"], c["stamp"], c["slippage"]), (40.0, 312.0, 31.2, 130.0))
        self.assertAlmostEqual(c["exchange"], 53.98)
        self.assertAlmostEqual(c["gst"], round(0.18 * (40 + 53.976 + 3.12), 2))
        self.assertAlmostEqual(c["total"], 587.78)

    def test_stt_on_the_sell_side_whichever_comes_first(self):
        long_ = paper.round_trip(24000, 24100, 65, 1)       # sells at 24,100
        short = paper.round_trip(24100, 24000, 65, -1)      # sells at 24,100 too
        self.assertEqual(long_["stt"], short["stt"])
        self.assertAlmostEqual(long_["stt"], 24100 * 65 * 0.0002)

    def test_overrides(self):
        self.assertEqual(paper.round_trip(100, 100, 1, 1, {"slippage_pts": 0})["slippage"], 0)


class Size(unittest.TestCase):
    def test_risk_caps_the_lots(self):
        s = paper.size(2000000, 1, 175, 25893.25)
        self.assertEqual((s["lots"], s["limited_by"]), (1, "risk"))
        self.assertLessEqual(s["max_loss"], s["budget"])
        self.assertAlmostEqual(s["per_lot_risk"], 175 * 65 + s["cost_per_lot"], places=2)

    def test_too_little_capital_is_zero_lots_and_says_what_one_needs(self):
        s = paper.size(500000, 1, 175, 25893.25)
        self.assertEqual(s["lots"], 0)
        self.assertGreater(s["min_capital"], 1000000)

    def test_margin_caps_the_lots(self):
        s = paper.size(300000, 50, 10, 25000)
        self.assertEqual((s["lots"], s["limited_by"]), (1, "margin"))

    def test_daily_limit_and_bad_input(self):
        s = paper.size(3000000, 1, 100, 25000, daily_loss_pct=2)
        self.assertEqual(s["daily_limit"], 60000)
        self.assertGreaterEqual(s["trades_to_limit"], 1)
        self.assertIsNone(paper.size(0, 1, 100, 25000))
        self.assertIsNone(paper.size(100000, 1, None, 25000))


class Replay(unittest.TestCase):
    def setUp(self):
        d1, d2 = datetime.date(2026, 11, 30), datetime.date(2026, 12, 1)
        self.etf = join(breakout_day(d1, 100, 2), breakout_day(d2, 100, 3, dip=6))
        self.idx = join(breakout_day(d1, 24000, 80), breakout_day(d2, 24000, 120, dip=60))
        self.after = datetime.datetime(2026, 12, 2, 9, 0, tzinfo=IST)

    def test_one_trade_a_day_at_the_breakout(self):
        tr = paper.replay(self.etf, self.idx, "orb", self.after)
        self.assertEqual([t["date"] for t in tr], ["2026-11-30", "2026-12-01"])
        t = tr[0]
        self.assertEqual((t["side"], t["time"], t["entry_time"], t["entry"], t["how"]), (1, "09:45", "09:50", 24010, "close"))
        self.assertAlmostEqual(t["exit"], 24090)                # the 15:25 bar, not the 15:30 print
        self.assertAlmostEqual(t["gross_pts"], 80)

    def test_the_stop_exits_at_the_stop(self):
        tr = paper.replay(self.etf, self.idx, "orb", self.after, stop=50)
        t = tr[1]
        self.assertEqual((t["how"], t["exit"], t["gross_pts"], t["mae"]), ("stop", 23960, -50, 50))
        self.assertEqual(paper.stop_from(paper.replay(self.etf, self.idx, "orb", self.after)), 65.0)

    def test_an_unclosed_bar_is_not_a_trade_and_a_running_day_is_open(self):
        self.assertEqual(len(paper.replay(self.etf, self.idx, "orb", datetime.datetime(2026, 12, 1, 9, 48, tzinfo=IST))), 1)
        tr = paper.replay(self.etf, self.idx, "orb", datetime.datetime(2026, 12, 1, 12, 0, tzinfo=IST))
        self.assertEqual(tr[-1]["status"], "open")

    def test_net_and_stats(self):
        tr = paper.net([{"entry": 24000, "exit": 24100, "side": 1, "gross_pts": 100, "status": "closed", "how": "close"},
                        {"entry": 24000, "exit": 24050, "side": -1, "gross_pts": -50, "status": "closed", "how": "stop"},
                        {"entry": 24000, "exit": 24030, "side": 1, "gross_pts": 30, "status": "closed", "how": "close"}])
        self.assertTrue(all(t["cost_pts"] > 8 for t in tr))
        s = paper.stats(tr)
        self.assertEqual((s["n"], s["wins"], s["stops"]), (3, 2, 1))
        self.assertAlmostEqual(s["net_pts"], 80 - sum(t["cost_pts"] for t in tr), places=1)
        self.assertAlmostEqual(s["max_dd_pts"], -tr[1]["net_pts"], places=2)
        self.assertEqual(paper.stats([])["n"], 0)


class Run(unittest.TestCase):
    def test_ledger_freezes_stops_and_keeps_finished_trades(self):
        days = [datetime.date(2026, 11, 26), datetime.date(2026, 11, 27), datetime.date(2026, 11, 30), datetime.date(2026, 12, 1)]
        etf = join(*[breakout_day(d, 100, 2) for d in days])
        idx = join(*[breakout_day(d, 24000, 80) for d in days])
        now = datetime.datetime(2026, 12, 1, 16, 0, tzinfo=IST)
        with tempfile.TemporaryDirectory() as tmp:
            r = paper.run(Store(etf, idx), tmp, datetime.date(2026, 11, 30), now=now, capital=3000000)
            orb = next(x for x in r["rules"] if x["id"] == "orb")
            self.assertEqual(orb["paper"]["n"], 2)
            self.assertEqual(orb["backtest"]["n"], 2)
            self.assertEqual(orb["today"]["state"], "closed")
            with open(os.path.join(tmp, "trader", "state", "paper_nifty.json")) as fh:
                led = json.load(fh)
            self.assertEqual(led["start"], "2026-11-30")
            self.assertEqual(len(led["trades"]["orb"]), 2)
            stop = led["stops"]["orb"]
            # Yahoo forgets the old days: the ledger still has them, and the stop does not move
            r2 = paper.run(Store(join(*[breakout_day(d, 100, 2) for d in days[3:]]), join(*[breakout_day(d, 24000, 80) for d in days[3:]])),
                           tmp, datetime.date(2026, 11, 30), now=now)
            orb2 = next(x for x in r2["rules"] if x["id"] == "orb")
            self.assertEqual((orb2["paper"]["n"], orb2["stop_pts"]), (2, stop))
            self.assertIn("paper test", paper.render(r).lower())
            self.assertIsNotNone(r["sizing"])

    def test_the_dashboard_carries_it(self):
        dash = load("dashboard", "dashboard")
        with tempfile.TemporaryDirectory() as tmp:
            s = dash.state(tmp, dash.Quotes(False), now="2026-12-01T10:00:00Z", papers=dash.Paper(False))
            self.assertIn("paper_test", s)
            self.assertIsNone(s["paper_test"])


if __name__ == "__main__":
    unittest.main()
