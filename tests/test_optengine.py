"""The options engine: the checklist, the format, Rs 2,000 sizing, stale data and the backtest's splits."""

import datetime
import random
import unittest

from _load import load
from test_tune import market

oe = load("dashboard", "optengine")
bt = load("dashboard", "optbacktest")
IST = oe.IST


def daily_of(b):
    rows = oe.group(oe.session(b), lambda t: t.date())
    return {"t": [datetime.datetime.combine(r[0], datetime.time(9, 15), IST) for r in rows], "o": [r[1] for r in rows],
            "h": [r[2] for r in rows], "l": [r[3] for r in rows], "c": [r[4] for r in rows], "v": [r[5] for r in rows]}


def hourly_of(b):
    rows = oe.group(oe.session(b), lambda t: (t.date(), (t.hour * 60 + t.minute - 555) // 60))
    return oe.cols(rows)


def data_for(b, now, chain=None, vix=15.0):
    v = {"t": list(b["t"]), "o": [vix] * len(b["t"]), "h": [vix] * len(b["t"]), "l": [vix] * len(b["t"]), "c": [vix] * len(b["t"]), "v": [0.0] * len(b["t"])}
    d = daily_of(b)
    rnd = random.Random(3)
    vd = dict(d, c=[vix + rnd.uniform(-4, 4) for _ in d["c"]])
    return {"now": now, "m5": oe.session(b), "etf": oe.session(b), "vix5": v, "d1": d, "h1": hourly_of(b), "vixd": vd, "chain": chain}


class Engine(unittest.TestCase):
    def setUp(self):
        self.b = market(days=70, trend=0.003, noise=0.0002, seed=2)
        self.day = self.b["t"][-1].date()
        self.now = datetime.datetime.combine(self.day, datetime.time(12, 2), IST)

    def test_format_and_honest_labels(self):
        r = oe.analyse(data_for(self.b, self.now), now=self.now)
        text = oe.render(r)
        for head in ("MARKET SNAPSHOT", "TRADE SETUP", "EVIDENCE", "CONFIDENCE", "FINAL DECISION", "Signal score", "Missing data"):
            self.assertIn(head, text)
        self.assertEqual(r["snapshot"]["futures"]["status"], "unavailable")
        self.assertTrue(any("FII/DII" in m for m in r["missing"]))
        self.assertIn("calculated", r["pick"]["premium_source"])          # no chain: estimates, said so
        self.assertEqual(len(r["parts"]), 7)
        self.assertTrue(0 <= r["score"] <= 70)

    def test_no_chain_means_no_trade_whatever_the_score(self):
        r = oe.analyse(data_for(self.b, self.now), now=self.now)
        self.assertEqual(r["decision"], "NO TRADE")
        self.assertFalse(next(c for c in r["checks"] if c["check"].startswith("Option chain"))["ok"])
        self.assertIn("NO TRADE – WAIT FOR A BETTER SETUP", oe.render(r))

    def test_contracts_and_sizing(self):
        r = oe.analyse(data_for(self.b, self.now), risk=2000, now=self.now)
        kinds = {c["moneyness"]: c for c in r["contracts"]}
        atm, itm = kinds["ATM"], kinds["1 strike ITM"]
        self.assertEqual(atm["kind"], itm["kind"])
        self.assertEqual(itm["strike"] - atm["strike"], -50 if atm["kind"] == "CE" else 50)
        for c in r["contracts"]:
            self.assertLessEqual(c["lots"] * c["loss_per_lot"], 2000)
            self.assertGreater(c["loss_per_lot"], 0)
        self.assertAlmostEqual(r["move_t1"], 2 * r["stop_pts"], delta=0.2)    # target 1 is twice the stop
        self.assertEqual(oe.analyse(data_for(self.b, self.now), risk=100, now=self.now)["pick"]["lots"], 0)

    def test_closed_market_is_not_live(self):
        later = datetime.datetime.combine(self.day + datetime.timedelta(days=1), datetime.time(8, 0), IST)
        r = oe.analyse(data_for(self.b, later), now=later)
        self.assertEqual(r["snapshot"]["spot"]["status"], "stale")
        self.assertFalse(next(c for c in r["checks"] if c["check"] == "Live data")["ok"])

    def test_noise_has_no_clear_bias_or_no_trade(self):
        b = market(days=70, trend=0.0, noise=0.0006, seed=5)
        now = datetime.datetime.combine(b["t"][-1].date(), datetime.time(12, 2), IST)
        r = oe.analyse(data_for(b, now), now=now)
        self.assertEqual(r["decision"], "NO TRADE")


class Backtest(unittest.TestCase):
    def test_splits_and_metrics(self):
        m = bt.metrics([{"pnl": x, "how": "flat"} for x in (100, -50, -50, 200, -30)])
        self.assertEqual((m["trades"], m["max_losing_run"], m["pnl"]), (5, 2, 170))
        self.assertAlmostEqual(m["profit_factor"], 300 / 130, places=2)
        self.assertEqual(m["max_drawdown"], 100)
        self.assertEqual(bt.metrics([])["trades"], 0)
        c = [{"date": "2026-01-0%d" % d, "score": s, "ok": True, "pnl": 1} for d, s in ((1, 50), (1, 55), (2, 40), (3, 58))]
        self.assertEqual([x["date"] for x in bt.pick_trades(c, "2026-01-01", "2026-01-04", 50)], ["2026-01-01", "2026-01-03"])


if __name__ == "__main__":
    unittest.main()
