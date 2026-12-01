"""The indicator algorithms against slow, obviously-correct versions."""

import random
import unittest

from _load import load

ind = load("dashboard", "indicators")


class Algorithms(unittest.TestCase):
    def setUp(self):
        rnd = random.Random(7)
        self.xs = [100 + rnd.gauss(0, 2) for _ in range(300)]

    def test_sma_sliding_window_matches_naive(self):
        got = ind.sma(self.xs, 20)
        for i in range(len(self.xs)):
            want = None if i < 19 else sum(self.xs[i - 19:i + 1]) / 20
            if want is None:
                self.assertIsNone(got[i])
            else:
                self.assertAlmostEqual(got[i], want, places=9)

    def test_rolling_extremes_monotonic_deque_match_naive(self):
        for n in (1, 5, 37):
            mx, mn = ind.rolling_max(self.xs, n), ind.rolling_min(self.xs, n)
            for i in range(n - 1, len(self.xs)):
                self.assertEqual(mx[i], max(self.xs[i - n + 1:i + 1]))
                self.assertEqual(mn[i], min(self.xs[i - n + 1:i + 1]))
            self.assertTrue(all(v is None for v in mx[:n - 1]))

    def test_ema_and_wilder(self):
        e = ind.ema([1, 2, 3, 4, 5, 6], 3)
        self.assertEqual(e[:2], [None, None])
        self.assertAlmostEqual(e[2], 2.0)                    # seeded with the SMA
        self.assertAlmostEqual(e[3], 4 * 0.5 + 2.0 * 0.5)    # k = 2 / (n + 1) = 0.5
        w = ind.wilder([2, 4, 6, 8], 2)
        self.assertEqual(w, [None, 3.0, 4.5, 6.25])
        with self.assertRaises(ValueError):
            ind.ema([1], 0)

    def test_rsi_extremes_and_range(self):
        self.assertEqual(ind.rsi_series(list(range(1, 40)))[-1], 100.0)
        self.assertAlmostEqual(ind.rsi_series(list(range(40, 1, -1)))[-1], 0.0)
        r = [x for x in ind.rsi_series(self.xs) if x is not None]
        self.assertTrue(all(0 <= x <= 100 for x in r))

    def test_atr_uses_true_range(self):
        self.assertEqual(ind.true_ranges([10, 12], [9, 11], [9.5, 11.5]), [1, 2.5])

    def test_vwap_prefix_sums(self):
        v = ind.vwap([11, 13], [9, 11], [10, 12], [100, 300])
        self.assertAlmostEqual(v[0], 10)
        self.assertAlmostEqual(v[1], (10 * 100 + 12 * 300) / 400)
        self.assertEqual(ind.vwap([1], [1], [1], [0]), [None])

    def test_welford_matches_two_pass(self):
        w = ind.Welford()
        for x in self.xs:
            w.push(x)
        mean = sum(self.xs) / len(self.xs)
        var = sum((x - mean) ** 2 for x in self.xs) / (len(self.xs) - 1)
        self.assertAlmostEqual(w.mean, mean, places=9)
        self.assertAlmostEqual(w.var, var, places=9)
        self.assertEqual(ind.Welford().std, 0.0)

    def test_binary_search_top_k_slope_pivots(self):
        self.assertEqual(ind.value_at_or_before([1, 3, 5], ["a", "b", "c"], 4), "b")
        self.assertIsNone(ind.value_at_or_before([1, 3, 5], ["a", "b", "c"], 0))
        self.assertEqual(ind.top_k([3, 9, 1, 7], 2, key=lambda x: x), [9, 7])
        self.assertAlmostEqual(ind.slope([1, 3, 5, 7]), 2.0)
        self.assertEqual(ind.slope([4]), 0.0)
        p = ind.pivots(110, 90, 100)
        self.assertEqual((p["P"], p["R1"], p["S1"], p["R2"], p["S2"]), (100, 110, 90, 120, 80))

    def test_wilson_interval(self):
        lo, hi = ind.wilson(50, 100)
        self.assertAlmostEqual(lo, 0.4038, places=3)
        self.assertAlmostEqual(hi, 0.5962, places=3)
        lo, hi = ind.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0.2)                          # zero of ten is not "never"
        self.assertEqual(ind.wilson(0, 0), (None, None))

    def test_squarify_tiles_the_box_exactly(self):
        weights = [11.09, 9.99, 7.65, 5.4, 4.07, 3.98, 3.46, 3, 2.5, 1, 0.5, 0.3]
        rects = ind.squarify(weights)
        self.assertEqual(len(rects), len(weights))
        total = sum(weights)
        for (x, y, w, h), v in zip(rects, weights):
            self.assertAlmostEqual(w * h, v / total * 10000, places=6)     # area in proportion
            self.assertTrue(-1e-9 <= x and x + w <= 100 + 1e-9 and -1e-9 <= y and y + h <= 100 + 1e-9)
        self.assertAlmostEqual(sum(w * h for _, _, w, h in rects), 10000, places=6)
        self.assertLess(max(max(w / h, h / w) for _, _, w, h in rects), 8)   # squarified, not slivers
        self.assertEqual(ind.squarify([]), [])


if __name__ == "__main__":
    unittest.main()
