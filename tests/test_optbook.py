"""The option version of a call: side, strike, expiry, target and stop, premiums and option costs."""

import datetime
import unittest

from _load import load

ob = load("dashboard", "optbook")
IST = ob.IST


def bars(day, closes, spread=5.0):
    t0 = datetime.datetime.combine(day, datetime.time(9, 15), IST)
    t = [t0 + datetime.timedelta(minutes=5 * k) for k in range(len(closes))]
    return {"t": t, "o": closes, "h": [c + spread for c in closes], "l": [c - spread for c in closes], "c": closes}


def flat_vix(b, v=15.0):
    return {"t": list(b["t"]), "c": [v] * len(b["t"])}


class Basics(unittest.TestCase):
    def test_side_strike_expiry(self):
        self.assertEqual(ob.side_of(-1)[0], "PE")
        self.assertIn("PUT side", ob.side_of(-1)[1])
        self.assertEqual(ob.side_of(1)[0], "CE")
        self.assertEqual(ob.next_expiry(datetime.date(2026, 12, 2)), datetime.date(2026, 12, 8))   # Wednesday -> Tuesday
        self.assertEqual(ob.next_expiry(datetime.date(2026, 12, 8)), datetime.date(2026, 12, 15))  # never on its last day
        self.assertEqual(ob.next_expiry(datetime.date(2026, 12, 7)), datetime.date(2026, 12, 8))

    def test_costs(self):
        c = ob.option_costs(200, 220, 65)
        self.assertEqual(c["brokerage"], 40.0)
        self.assertAlmostEqual(c["stt"], 220 * 65 * 0.001, places=2)       # on the sell side only
        self.assertAlmostEqual(c["stamp"], 200 * 65 * 0.00003, places=2)
        self.assertAlmostEqual(c["slippage"], 65.0)
        self.assertAlmostEqual(c["total"], sum(v for k, v in c.items() if k != "total"), places=1)

    def test_atm_premium_is_sensible(self):
        t = datetime.datetime(2026, 12, 2, 9, 50, tzinfo=IST)
        p = ob.premium(25650, 25650, datetime.date(2026, 12, 8), t, 16.0, "PE")
        self.assertTrue(150 < p < 260)                                       # about 0.4 x S x sigma x sqrt(T)
        self.assertLess(ob.premium(25650, 25650, datetime.date(2026, 12, 8), t + datetime.timedelta(hours=5), 16.0, "PE"), p)


class Trades(unittest.TestCase):
    def setUp(self):
        self.day = datetime.date(2026, 12, 2)
        self.after = datetime.datetime.combine(self.day, datetime.time(16, 0), IST)

    def test_a_down_call_buys_the_pe_and_hits_its_target(self):
        closes = [25600 - 4 * k for k in range(75)]                       # falls 296 points by 15:25
        b = bars(self.day, closes)
        o = ob.trade(b, flat_vix(b), 6, -1, self.after)
        self.assertEqual((o["kind"], o["strike"], o["expiry"]), ("PE", 25600, "2026-12-08"))
        self.assertEqual(o["how"], "target")
        self.assertEqual(o["nifty_out"], o["nifty_target"])
        self.assertAlmostEqual(o["nifty_target"], closes[6] - 200)
        self.assertGreater(o["premium_out"], o["premium_in"])
        self.assertTrue(o["made_money"] and o["direction_right"])
        self.assertGreater(o["premium_target"], o["premium_in"])
        self.assertGreater(o["premium_in"], o["premium_stop"])

    def test_the_stop_and_the_flat_time(self):
        b = bars(self.day, [25600 + 3 * k for k in range(75)])            # rises against a PE
        o = ob.trade(b, flat_vix(b), 6, -1, self.after)
        self.assertEqual(o["how"], "stop")
        self.assertLess(o["pnl_rs"], 0)
        b = bars(self.day, [25600 + (k % 2) for k in range(75)])          # goes nowhere: out at 15:15
        o = ob.trade(b, flat_vix(b), 6, 1, self.after)
        self.assertEqual((o["kind"], o["how"]), ("CE", "flat at 15:15"))
        self.assertLess(o["pnl_rs"], 0)                                    # time decay and costs

    def test_a_running_trade_is_open(self):
        b = bars(self.day, [25600 - k for k in range(75)])
        o = ob.trade(b, flat_vix(b), 6, -1, datetime.datetime.combine(self.day, datetime.time(11, 0), IST))
        self.assertEqual(o["status"], "open")
        self.assertEqual(ob.stats([o])["n"], 0)


if __name__ == "__main__":
    unittest.main()
