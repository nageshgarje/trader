"""The 100,000-path level simulator: its pool, first-touch rules, gap fills, drift removal and odds."""

import datetime
import math
import random
import unittest

from _load import load

lv = load("dashboard", "levels")
IST = lv.IST


def sessions(n, seed=3, drift=0.0, gap=0.0):
    """n full NIFTY sessions of 5-minute bars (75 bars, 09:15-15:25) plus the 15:30 print."""
    rnd = random.Random(seed)
    cols = {k: [] for k in "tohlcv"}
    p = 24000.0
    day = datetime.date(2026, 9, 1)
    made = 0
    while made < n:
        day += datetime.timedelta(days=1)
        if day.weekday() >= 5:
            continue
        p *= 1 + gap
        for k in range(75):
            o = p
            c = o * (1 + drift + rnd.gauss(0, 0.001))
            h, l = max(o, c) * 1.0005, min(o, c) * 0.9995
            t = datetime.datetime.combine(day, datetime.time(9, 15), IST) + datetime.timedelta(minutes=5 * k)
            for key, v in zip("tohlcv", (t, o, h, l, c, 1.0)):
                cols[key].append(v)
            p = c
        t = datetime.datetime.combine(day, datetime.time(15, 30), IST)
        for key, v in zip("tohlcv", (t, p, p, p, p, 0.0)):
            cols[key].append(v)
        made += 1
    return cols


class Store(object):
    def __init__(self, b):
        self.b = b

    def bars(self, items):
        return {k: self.b for k in items}


class Pool(unittest.TestCase):
    def test_full_sessions_only_and_slot_zero_carries_the_gap(self):
        b = sessions(5, gap=0.01)
        pool, used = lv.build_pool(b)
        self.assertEqual((len(pool), used), (75, 4))       # the first session has no previous close
        self.assertTrue(all(abs(o - 1.01) < 1e-9 for o, _, _, _ in pool[0]))
        self.assertTrue(all(abs(o - 1.0) < 1e-9 for o, _, _, _ in pool[10]))

    def test_flatten_takes_out_each_slots_drift(self):
        pool, _ = lv.build_pool(sessions(30, drift=0.0005, gap=0.004))
        flat, gs = lv.flatten(pool)
        for slot in flat:
            self.assertAlmostEqual(sum(math.log(c) for _, _, _, c in slot) / len(slot), 0.0, places=9)
        self.assertGreater(gs[0], 1.003)


class Simulate(unittest.TestCase):
    def test_same_seed_same_numbers(self):
        pool, _ = lv.build_pool(sessions(25))
        a = lv.simulate(pool, 24000, 0, 2000, 7, (50.0,))[0]
        b = lv.simulate(pool, 24000, 0, 2000, 7, (50.0,))[0]
        self.assertEqual(a, b)

    def test_a_driftless_walk_hits_1r_about_half_the_time_and_counts_add_up(self):
        pool, _ = lv.build_pool(sessions(40, seed=11))
        flat, _ = lv.flatten(pool)
        n = 20000
        res, closes, highs, lows = lv.simulate(flat, 24000, 0, n, 5, (60.0,))
        for side in (1, -1):
            t, s, _, nn, _ = res[(side, 60.0, 1.0)]
            self.assertEqual(t + s + nn, n)
            self.assertAlmostEqual(t / (t + s), 0.5, delta=0.03)
        self.assertTrue(all(h >= 0 >= l for h, l in zip(highs, lows)))
        self.assertTrue(all(l <= c <= h for c, h, l in zip(closes, highs, lows)))

    def test_a_gap_through_the_stop_fills_at_the_open(self):
        # every session opens 1% lower: a long with a 50-point stop is stopped at the open, about -240 points
        pool, _ = lv.build_pool(sessions(25, gap=-0.01))
        res, _, _, _ = lv.simulate(pool, 24000, 0, 500, 1, (50.0,), mults=(1.0,))
        t, s, _, nn, total = res[(1, 50.0, 1.0)]
        self.assertEqual(s, 500)
        self.assertAlmostEqual(total / 500, -240, delta=1)
        t, s, _, nn, total = res[(-1, 50.0, 1.0)]           # the short's target is through too: filled at the open
        self.assertEqual(t, 500)
        self.assertAlmostEqual(total / 500, 240, delta=1)


class Run(unittest.TestCase):
    def test_run_end_to_end(self):
        b = sessions(30, seed=4)
        after = datetime.datetime.combine(b["t"][-1].date() + datetime.timedelta(days=1), datetime.time(8, 0), IST)
        r = lv.run(Store(b), n=3000, now=after)
        self.assertFalse(r["live"])
        self.assertEqual(r["bars"], 75)
        self.assertEqual(len(r["plans"]), 2 * 3 * 4)
        for p in r["plans"]:
            self.assertAlmostEqual(p["p_target"] + p["p_stop"] + p["p_neither"], 1.0, places=3)
            self.assertIn("ev_pts_flat", p)
        g = r["range"]["close"]
        self.assertLessEqual(g["0.05"], g["0.5"])
        self.assertLessEqual(g["0.5"], g["0.95"])
        self.assertIn("simulated sessions", lv.render(r))
        last = b["t"][-1].date()
        cut = [i for i, t in enumerate(b["t"]) if t.date() < last or t.time() < datetime.time(12, 0)]
        part = {k: [b[k][i] for i in cut] for k in b}           # the last day stops at 11:55: the session is running
        live = lv.run(Store(part), n=1000, now=datetime.datetime.combine(last, datetime.time(12, 2), IST),
                      entry=24000, side="long", stop=40)
        self.assertTrue(live["live"])
        self.assertEqual(live["bars"], 75 - 33)                  # 12:00 to 15:25
        self.assertTrue(all(p["side"] == "LONG" for p in live["plans"]))

    def test_too_little_history_is_a_plain_error(self):
        with self.assertRaises(lv.nifty.DataError):
            lv.run(Store(sessions(5)), n=100)


if __name__ == "__main__":
    unittest.main()
