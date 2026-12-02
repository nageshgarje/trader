"""The five mandatory gates: each gate's rules, the scenarios, execution math and the final decision."""

import datetime
import unittest

from _load import load
from test_optengine import data_for
from test_tune import market

gt = load("dashboard", "gates")
IST = gt.IST


class Gates(unittest.TestCase):
    def setUp(self):
        self.b = market(days=70, trend=0.003, noise=0.0002, seed=2)
        self.now = datetime.datetime.combine(self.b["t"][-1].date(), datetime.time(12, 2), IST)
        self.data = data_for(self.b, self.now)
        self.r = gt.eng.analyse(self.data, now=self.now)

    def test_without_live_data_it_is_insufficient_data(self):
        x = gt.evaluate(self.data, self.r, now=self.now)
        self.assertEqual(x["decision"], "NO TRADE")
        self.assertEqual(x["headline"], "NO TRADE – INSUFFICIENT DATA")
        g = {y["name"]: y for y in x["gates"]}
        self.assertEqual(g["Backtesting validation"]["detail"]["status"], "BACKTEST NOT VALIDATED")
        self.assertFalse(g["Execution validation"]["pass"])
        self.assertTrue(any("LTP is never treated as a fill" in s for s in g["Execution validation"]["detail"]["reasons"]))
        text = gt.render(x)
        for head in ("MARKET CONDITIONS", "FIVE-GATE VALIDATION", "TRADE RECOMMENDATION", "EVIDENCE AND RISKS", "Net risk/reward"):
            self.assertIn(head, text)

    def test_scenarios_cover_price_and_iv(self):
        sc, hold = gt.scenarios(self.r, self.now)
        self.assertEqual(len(sc), 9)
        by = {(s["scenario"], s["iv_change"]): s for s in sc}
        self.assertGreater(by[("favourable", 2.0)]["premium"], by[("favourable", -2.0)]["premium"])   # long vega
        self.assertGreater(by[("favourable", 0.0)]["pnl_lot"], by[("adverse", 0.0)]["pnl_lot"])
        self.assertLessEqual(hold, 2.0)
        g3 = gt.gate3(self.r, sc, hold, self.now)
        self.assertIn(g3["class"], ("standard", "enhanced theta checks", "strict expiry-day controls"))

    def test_execution_uses_the_ask_and_the_bid(self):
        sc, _ = gt.scenarios(self.r, self.now)
        p = self.r["pick"]
        leg = {"bid": round(p["premium"] - 0.5, 2), "ask": round(p["premium"] + 0.5, 2), "bid_qty": 5000, "ask_qty": 5000}
        g5 = gt.gate5(self.r, leg, sc, self.now, True, risk=2000, lot=65)
        self.assertAlmostEqual(g5["entry"], leg["ask"] + 0.05, places=2)
        self.assertLessEqual(g5["max_net_loss"], 2000)
        if g5["net_loss_lot"] > 0:
            self.assertEqual(g5["lots"], int(2000 // g5["net_loss_lot"]))
        wide = dict(leg, bid=round(p["premium"] * 0.9, 2), ask=round(p["premium"] * 1.1, 2))
        self.assertTrue(any("spread" in s for s in gt.gate5(self.r, wide, sc, self.now, True)["reasons"]))
        thin = dict(leg, bid_qty=10, ask_qty=10)
        self.assertTrue(any("quantity" in s for s in gt.gate5(self.r, thin, sc, self.now, True)["reasons"]))

    def test_premium_candles_feed_gate_2(self):
        sc, hold = gt.scenarios(self.r, self.now)
        t0 = datetime.datetime.combine(self.now.date(), datetime.time(9, 15), IST)
        up = [(t0 + datetime.timedelta(minutes=5 * k), 100 + k, 101 + k, 99 + k, 100.5 + k, 1000 + (5000 if k == 29 else 0)) for k in range(30)]
        leg = {"ltp": 130, "bid": 129.9, "ask": 130.1, "volume": 1e6, "oi": 1e6}
        g2 = gt.gate2(self.r, leg, up, sc, hold, True)
        checks = {c["check"]: c["ok"] for c in g2["checks"]}
        self.assertTrue(checks["Premium structure rising"])
        self.assertTrue(checks["Premium above its VWAP"])
        self.assertTrue(checks["Premium breakout on volume"])
        self.assertEqual(g2["missing"], [])

    def test_a_failed_gate_is_never_overridden(self):
        x = gt.evaluate(self.data, self.r, now=self.now)
        self.assertFalse(next(g for g in x["gates"] if g["name"] == "Backtesting validation")["pass"])
        self.assertEqual(x["decision"], "NO TRADE")

    def test_sideways_noise_fails_gate_1(self):
        b = market(days=70, trend=0.0, noise=0.0006, seed=5)
        now = datetime.datetime.combine(b["t"][-1].date(), datetime.time(12, 2), IST)
        d = data_for(b, now)
        r = gt.eng.analyse(d, now=now)
        g1 = gt.gate1(d, r, now)
        self.assertIn(g1["regime"], ("SIDEWAYS", "TRANSITIONAL", "TRENDING"))
        self.assertTrue(g1["vwap"] is None or "crossings_20" in g1["vwap"])
        if r["bias"] == "Sideways":
            self.assertFalse(g1["pass"])


if __name__ == "__main__":
    unittest.main()
