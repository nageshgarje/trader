"""The Rs 10 lakh backtest: exits, the account, and no hindsight in direction, stop or exit."""

import datetime
import unittest

from _load import load

bt = load("dashboard", "backtest")
IST = bt.IST


class Walk(unittest.TestCase):
    def test_stop_target_and_close(self):
        bars = [(100, 104, 98, 103), (103, 112, 101, 110)]
        self.assertEqual(bt._walk(1, 100, bars, 5, 10)[:2], (110, "target"))
        self.assertEqual(bt._walk(1, 100, bars, 1, 10)[:2], (99, "stop"))
        self.assertEqual(bt._walk(1, 100, bars, None, None)[:2], (110, "close"))
        self.assertEqual(bt._walk(-1, 100, bars, 3, None)[:2], (103, "stop"))

    def test_a_bar_that_touches_both_is_a_stop(self):
        self.assertEqual(bt._walk(1, 100, [(100, 120, 80, 100)], 10, 10)[:2], (90, "stop"))

    def test_a_gap_through_the_stop_fills_at_the_open(self):
        self.assertEqual(bt._walk(1, 100, [(80, 85, 75, 82)], 10, 20, gap=True)[:2], (80, "stop"))
        self.assertEqual(bt._walk(1, 100, [(130, 135, 125, 131)], 10, 20, gap=True)[:2], (130, "target"))


def trade(day, gross, how="close", entry=24000.0):
    return {"date": day, "side": 1, "entry": entry, "exit": entry + gross, "how": how, "mae": 0.0, "gross_pts": gross}


class Account(unittest.TestCase):
    def test_one_lot_pnl_after_costs(self):
        a = bt.account([trade("2026-01-01", 100), trade("2026-01-02", -50)])
        costs = sum(bt.paper.round_trip(24000, 24000 + g, 65, 1)["total"] for g in (100, -50))
        self.assertAlmostEqual(a["pnl"], 50 * 65 - costs, places=1)
        self.assertEqual((a["trades"], a["lots"]), (2, [1, 1]))
        self.assertGreater(a["max_dd"], 0)

    def test_ruin_stops_the_account(self):
        a = bt.account([trade("2026-01-01", -2000), trade("2026-01-02", 100)], capital=300000)
        self.assertTrue(a["ruined"])
        self.assertEqual(a["trades"], 1)

    def test_risk_sizing_compounds_and_skips_what_it_cannot_afford(self):
        a = bt.account([trade("2026-01-01", 100)], capital=1000000, risk_pct=1, stop=175)
        self.assertEqual((a["trades"], a["skipped"]), (0, 1))
        a = bt.account([trade("2026-01-01", 100)], capital=5000000, risk_pct=1, stop=175)
        self.assertEqual(a["lots"], [4, 4])


class NoHindsight(unittest.TestCase):
    def test_direction_stop_and_exit_come_from_the_first_60_percent(self):
        days = [(datetime.date(2024, 1, 1) + datetime.timedelta(days=k)).isoformat() for k in range(100)]

        def make(mult, stop, target):
            # the rule loses when followed for the first 60 days and wins after: the fade is learnt
            # from the early part, so the late part (where following would have won) loses
            return [trade(d, mult * (-40 if k < 60 else 40)) for k, d in enumerate(days)]
        r = bt.test_rule(make)
        self.assertEqual(r["dir"], -1)
        self.assertEqual(r["split"], days[60])
        self.assertLess(r["result"]["pnl"], 0)
        self.assertGreater(r["exits"][r["best_exit"]]["train"]["pnl"], 0)

    def test_buy_and_hold_yardstick(self):
        t0 = datetime.datetime(2025, 1, 1, tzinfo=IST)
        nb = {"t": [t0 + datetime.timedelta(days=k) for k in range(400)], "c": [20000 + 10 * k for k in range(400)]}
        h = bt.hold(nb, "2025-02-01")
        self.assertEqual(h["from"], "2025-02-01")
        self.assertAlmostEqual(h["pnl"], (h["exit"] - h["entry"]) * 65 - bt.paper.round_trip(h["entry"], h["exit"], 65, 1)["total"], places=1)
        self.assertIsNotNone(h["per_year"])


if __name__ == "__main__":
    unittest.main()
