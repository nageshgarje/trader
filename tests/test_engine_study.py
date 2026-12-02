"""The formulas against worked examples, the 5-minute engine, and the indicator study's scoring."""

import datetime
import random
import unittest

from _load import load
from test_nifty import Market

ind = load("dashboard", "indicators")
engine = load("dashboard", "engine")
study = load("dashboard", "study")
IST = engine.IST


class WorkedExamples(unittest.TestCase):
    """The examples from the indicator notes, to the cent."""

    def test_ema_step(self):
        # previous EMA 24,000 (twenty closes of 24,000 seed it), new close 24,100, EMA 20
        e = ind.ema([24000.0] * 20 + [24100.0], 20)
        self.assertAlmostEqual(2 / 21, 0.095238, places=6)
        self.assertEqual(round(e[-1], 2), 24009.52)

    def test_rsi_from_average_gain_and_loss(self):
        # over 2 periods: +40 then -20 -> average gain 20, average loss 10, RS 2
        self.assertEqual(round(ind.rsi_series([100.0, 140.0, 120.0], 2)[-1], 2), 66.67)

    def test_vwap_three_candles(self):
        tp = [24000.0, 24020.0, 24010.0]
        self.assertEqual(round(ind.vwap(tp, tp, tp, [1000, 2000, 1500])[-1], 2), 24012.22)

    def test_macd_histogram(self):
        self.assertEqual((24100 - 24050) - 35, 15)
        c = [100 + (i % 7) * 1.5 + i * 0.2 for i in range(80)]
        line, sig, hist = ind.macd(c)
        e12, e26 = ind.ema(c, 12), ind.ema(c, 26)
        self.assertAlmostEqual(line[-1], e12[-1] - e26[-1])
        self.assertAlmostEqual(hist[-1], line[-1] - sig[-1])

    def test_bollinger_bands(self):
        c = [23950.0, 24050.0] * 10                  # SMA 24,000, standard deviation 50
        mid, up, lo, pb, bw = ind.bollinger(c, 20, 2.0)
        self.assertEqual((round(mid[-1], 2), round(up[-1], 2), round(lo[-1], 2)), (24000, 24100, 23900))

    def test_true_range_and_atr_smoothing(self):
        self.assertEqual(ind.true_ranges([24000, 24100], [24000, 24000], [24050, 24050])[-1], 100)
        a = ind.atr_series([10.0] * 14 + [30.0], [0.0] * 14 + [0.0], [5.0] * 15, 14)
        self.assertAlmostEqual(a[-1], (13 * 10 + 30) / 14.0)       # ATR_t = (13 ATR_t-1 + TR_t) / 14

    def test_volume_ratio_uses_the_previous_20(self):
        r = ind.volume_ratio([100000.0] * 20 + [200000.0], 20)
        self.assertEqual(r[-1], 2.0)
        self.assertIsNone(r[5])

    def test_obv_rules(self):
        self.assertEqual(ind.obv([10, 11, 11, 9], [5, 7, 3, 2]), [0, 7, 7, 5])


class Classic(unittest.TestCase):
    def test_trend_indicators_read_a_trend(self):
        n = 120
        up = [100 + i * 1.0 for i in range(n)]
        h, l = [x + 1 for x in up], [x - 1 for x in up]
        adx, pdi, mdi = ind.adx(h, l, up, 14)
        self.assertGreater(adx[-1], 40)
        self.assertGreater(pdi[-1], mdi[-1])
        _, d = ind.supertrend(h, l, up, 10, 3)
        self.assertEqual(d[-1], 1)
        dn = up[::-1]
        _, d = ind.supertrend([x + 1 for x in dn], [x - 1 for x in dn], dn, 10, 3)
        self.assertEqual(d[-1], -1)
        k, dd = ind.stochastic(h, l, up)
        self.assertTrue(all(0 <= x <= 100 for x in k if x is not None))
        self.assertEqual(ind.crosses([1, 3, 1], [2, 2, 2]), [0, 1, -1])


def fives(day, closes, vol=1000.0):
    t0 = datetime.datetime.combine(day, datetime.time(9, 15), IST)
    t = [t0 + datetime.timedelta(minutes=5 * k) for k in range(len(closes))]
    return {"t": t, "o": closes, "h": [c + 2 for c in closes], "l": [c - 2 for c in closes], "c": closes,
            "v": [vol] * len(closes)}


class Engine(unittest.TestCase):
    def test_a_clean_uptrend_reads_bullish(self):
        days = [datetime.date(2026, 11, 24) + datetime.timedelta(days=k) for k in range(5)]
        cols = {"t": [], "o": [], "h": [], "l": [], "c": [], "v": []}
        p = 24000.0
        rnd = random.Random(1)
        for d in days:
            if d.weekday() >= 5:
                continue
            closes = []
            for _ in range(76):                      # 75 candles and the 15:30 print
                p += 3 + rnd.uniform(-2, 2)
                closes.append(p)
            b = fives(d, closes, 1000.0)
            b["v"][-2] = 3000.0                      # a busy last candle
            for k in cols:
                cols[k] += b[k]
        eb = dict(cols)
        r = engine.compute(cols, eb, now=datetime.datetime(2026, 11, 28, 15, 20, tzinfo=IST))
        self.assertEqual(r["candle"][11:], "15:25")    # the 15:30 print is dropped
        self.assertEqual(len(r["rows"]), 15)
        self.assertEqual(r["bias"], "BULLISH")
        self.assertGreaterEqual(r["bull"], 7)
        self.assertEqual(r["setup"], 1)
        vol = next(x for x in r["rows"] if x["key"] == "volume")
        self.assertEqual(vol["value"], 3.0)
        self.assertLess(r["stop"]["long"], r["price"])

    def test_too_few_candles_is_a_plain_error(self):
        with self.assertRaises(engine.nifty.DataError):
            engine.compute(fives(datetime.date(2026, 11, 30), [100.0] * 20))


class Scoring(unittest.TestCase):
    def test_always_up_is_no_skill_however_high_its_hit_ratio(self):
        rets = [1.0] * 70 + [-1.0] * 30
        s = study.score([1] * 100, rets, range(100))
        self.assertEqual((s["ratio"], s["base"], s["balanced"]), (0.7, 0.7, 0.5))

    def test_a_perfect_rule_and_its_fade(self):
        rnd = random.Random(2)
        rets = [rnd.choice([-1.0, 1.0]) * rnd.uniform(0.1, 2) for _ in range(400)]
        states = [1 if r > 0 else -1 for r in rets]
        wf = study.walk_forward(states, rets, list(range(400)))
        self.assertEqual((wf["dir"], wf["test"]["balanced"], wf["edge"]), (1, 1.0, True))
        wf = study.walk_forward([-x for x in states], rets, list(range(400)))
        self.assertEqual(wf["dir"], -1)                       # learnt to fade it on the first 60%
        noise = [rnd.choice([-1, 1]) for _ in range(400)]
        self.assertFalse(study.walk_forward(noise, rets, list(range(400)))["edge"])

    def test_clustered_t_counts_days_not_calls(self):
        rets, states, day = [], [], []
        rnd = random.Random(5)
        for d in range(30):
            r = rnd.gauss(0.2, 1)
            for _ in range(4):                       # four calls a day that all share one outcome
                rets.append(r)
                states.append(1)
                day.append(d)
        flat = study.score(states, rets, range(len(rets)))
        clus = study.score(states, rets, range(len(rets)), cluster=day)
        self.assertEqual(clus["clusters"], 30)
        self.assertIsNone(flat["t"])                 # one-sided: no down calls to compare
        self.assertIsNotNone(clus["t"])


class IndexOutcome(unittest.TestCase):
    def test_intraday_rules_are_scored_on_the_index_not_the_etf(self):
        d = datetime.date(2026, 11, 30)
        etf = fives(d, [100 + 0.1 * k for k in range(75)])            # the ETF drifts up all day
        idx = fives(d, [24000 - 2.0 * k for k in range(75)])          # NIFTY itself falls
        own, _ = study.study_intraday(etf)
        mixed, _ = study.study_intraday(etf, px=idx)
        r_own = next(x for x in own if x["id"] == "i_vwap")["all"]
        r_idx = next(x for x in mixed if x["id"] == "i_vwap")["all"]
        self.assertEqual((r_own["ratio"], r_idx["ratio"]), (1.0, 0.0))


class Refresh(unittest.TestCase):
    def test_stale_value_is_served_while_the_next_one_is_computed(self):
        import threading
        dash = load("dashboard", "dashboard")
        gate, calls = threading.Event(), []

        def compute():
            calls.append(1)
            if len(calls) > 1:
                gate.wait(5)                          # a slow refresh
            return len(calls)
        r = dash.Refresher(0)
        self.assertEqual(r.get(compute), 1)           # the first call waits for its value
        self.assertEqual(r.get(compute), 1)           # expired: the old value comes back at once
        self.assertEqual(r.get(compute), 1)           # and only one refresh runs
        gate.set()
        for _ in range(100):
            if r.value == 2:
                break
            threading.Event().wait(0.02)
        self.assertEqual((r.value, len(calls)), (2, 2))


class StudyRun(unittest.TestCase):
    def test_the_study_runs_end_to_end(self):
        m = Market(days=900)
        res = study.run(study.Store(True, m.get))
        self.assertGreater(res["tested"], 30)
        ids = {x["id"] for x in res["rows"]}
        for k in ("ema9_20", "supertrend", "macd", "rsi50", "bb_band", "obv", "vix", "setup", "i_vwap", "h_setup"):
            self.assertIn(k, ids)
        self.assertIsNotNone(res["best"])
        for x in res["rows"]:
            self.assertIn(x["dir"], (1, -1))
            if x["test"]["n"]:
                self.assertTrue(0 <= x["test"]["balanced"] <= 1)
        self.assertEqual(set(res["tally"]), {"bullish", "bearish", "neutral"})
        self.assertIn("Most accurate", study.render(res))


if __name__ == "__main__":
    unittest.main()
