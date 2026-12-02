"""The 1,000-trade dry run: every call a trade, accuracy with its interval, the vote, options for each."""

import datetime
import unittest

from _load import load
from test_tune import market

dr = load("dashboard", "dryrun")
IST = dr.IST


class Store(object):
    def __init__(self, b):
        self.b = b

    def bars(self, items):
        return {k: (self.b if k[0] != "^INDIAVIX" else {"t": self.b["t"], "c": [15.0] * len(self.b["t"])}) for k in items}


class DryRun(unittest.TestCase):
    def after(self, b):
        return datetime.datetime.combine(b["t"][-1].date() + datetime.timedelta(days=1), datetime.time(9, 0), IST)

    def test_a_trend_is_called_right_and_every_call_is_a_trade(self):
        b = market(days=40, trend=0.004, noise=0.0002)
        r = dr.run(Store(b), "5m", self.after(b))
        rows = {x["id"]: x for x in r["rows"]}
        self.assertEqual(set(rows), set(dr.tune.DEFAULTS) | {"vote"})
        ema = rows["ema"]
        self.assertGreater(ema["n"], 40)                                 # several calls a day, each a trade
        self.assertEqual(ema["pe"] + ema["ce"], ema["n"])
        self.assertGreater(ema["accuracy"], 0.8)
        self.assertGreater(ema["z"], dr.Z_NINE)
        self.assertEqual(r["trades"], sum(x["n"] for x in r["rows"]))
        self.assertIn("Most accurate", dr.render(r))

    def test_noise_is_about_a_coin_flip(self):
        b = market(days=40, trend=0.0, noise=0.0008, seed=9)
        r = dr.run(Store(b), "5m", self.after(b))
        for x in r["rows"]:                                              # one may clear 50% by luck among nine,
            if x["n"]:                                                   # but none clears the corrected bar
                self.assertLess(x["z"] or 0, dr.Z_NINE)
        self.assertIn("not clearly better than a coin flip", dr.render(r))


if __name__ == "__main__":
    unittest.main()
