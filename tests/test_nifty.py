"""NIFTY 50 weights, the model, the success ratios and the walk-forward selection, on synthetic markets."""

import datetime
import json
import math
import random
import unittest
import urllib.parse

from _load import load

nifty = load("dashboard", "nifty")
IST = nifty.IST


def yahoo_json(times, o, h, l, c, v):
    return json.dumps({"chart": {"result": [{"meta": {}, "timestamp": [int(t.timestamp()) for t in times],
                                             "indicators": {"quote": [{"open": list(o), "high": list(h), "low": list(l),
                                                                       "close": list(c), "volume": list(v)}]}}],
                                 "error": None}})


def trading_days(end, n):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return out[::-1]


class Market(object):
    """A fake Yahoo: daily and 5-minute bars for every symbol from a seeded random walk."""

    def __init__(self, days=230, end=datetime.date(2026, 11, 30)):
        self.days = trading_days(end, days)
        self.daily = {}

    def walk(self, sym, vol=0.012):
        if sym in self.daily:
            return self.daily[sym]
        rnd = random.Random(sum(map(ord, sym)) * 7919)
        p, rows = 100.0 + rnd.random() * 50, []
        for d in self.days:
            o = p
            c = p * (1 + rnd.gauss(0, vol))
            h, l = max(o, c) * (1 + abs(rnd.gauss(0, vol / 3))), min(o, c) * (1 - abs(rnd.gauss(0, vol / 3)))
            rows.append((datetime.datetime.combine(d, datetime.time(9, 15), IST), o, h, l, c, 1e6 * (0.5 + rnd.random())))
            p = c
        self.daily[sym] = rows
        return rows

    def get(self, url):
        sym = urllib.parse.unquote(url.split("/chart/")[1].split("?")[0])
        q = urllib.parse.parse_qs(url.split("?")[1])
        rows = self.walk(sym)
        if q["interval"][0] == "1d":
            return yahoo_json(*zip(*rows))
        n_days = 5 if q["range"][0] == "5d" else 60
        T, O, H, L, C, V = [], [], [], [], [], []
        for (t0, o, h, l, c, v) in rows[-n_days:]:
            p = o
            for k in range(75):
                x = o + (c - o) * (k + 1) / 75.0
                T.append(t0 + datetime.timedelta(minutes=5 * k))
                O.append(p)
                C.append(x)
                H.append(max(p, x) * 1.0005)
                L.append(min(p, x) * 0.9995)
                V.append(v / 75.0)
                p = x
        return yahoo_json(T, O, H, L, C, V)


class Weights(unittest.TestCase):
    def test_the_bundled_snapshot_is_consistent(self):
        doc = nifty.load_weights()
        cons = doc["constituents"]
        self.assertEqual(len(cons), 50)
        self.assertEqual(len({c["symbol"] for c in cons}), 50)
        self.assertAlmostEqual(sum(c["weight"] for c in cons), 100.0, delta=0.05)
        official = [c for c in cons if c["weight_source"] == "official"]
        self.assertEqual(len(official), 10)
        self.assertEqual(cons[0]["symbol"], "HDFCBANK")
        floor = min(c["weight"] for c in official)
        self.assertTrue(all(c["weight"] <= floor + 1e-9 for c in cons if c["weight_source"] == "estimated"))
        key = lambda s: s.replace(",", "").lower()
        for sector, w in doc["sectors"].items():         # every sector adds up to NSE's figure
            got = sum(c["weight"] for c in cons if key(c["sector"]) == key(sector))
            self.assertAlmostEqual(got, w, delta=0.02, msg=sector)

    def test_capped_split_water_fills(self):
        out = nifty.capped_split(10.0, {"A": 80, "B": 15, "C": 5}, 4.0)
        self.assertEqual(out["A"], 4.0)
        self.assertAlmostEqual(out["B"] + out["C"], 6.0)
        self.assertLessEqual(out["B"], 4.0 + 1e-9)
        self.assertAlmostEqual(nifty.capped_split(3.0, {"A": 1, "B": 2}, 9)["B"], 2.0)

    def test_build_weights_keeps_sectors_and_the_cap(self):
        cons = [("A Bank", "Fin", "A"), ("B Bank", "Fin", "B"), ("C Bank", "Fin", "C"), ("D Tech", "Tech", "D"),
                ("E Tech", "Tech", "E")]
        doc = nifty.build_weights(cons, {"A": 40.0, "D": 20.0}, {"Fin": 70.0, "Tech": 30.0}, "2026-11-30",
                                  lambda s: {"B": 900, "C": 100, "E": 10}[s], {k: 1 for k in "ABCDE"})
        w = {c["symbol"]: c["weight"] for c in doc["constituents"]}
        self.assertEqual((w["A"], w["D"], w["E"]), (40.0, 20.0, 10.0))
        self.assertEqual(w["B"], 20.0)                    # capped at the smallest official weight
        self.assertEqual(w["C"], 10.0)                    # the excess goes to the others in the sector

    def test_live_weights_drift_with_price(self):
        doc = {"constituents": [{"symbol": "A", "weight": 50, "base_close": 100}, {"symbol": "B", "weight": 50, "base_close": 10}]}
        w = nifty.live_weights(doc, {"A": 200, "B": 10})
        self.assertAlmostEqual(w["A"], 200 / 3.0)
        self.assertAlmostEqual(w["A"] + w["B"], 100)


class Model(unittest.TestCase):
    def test_score_parts(self):
        n = 80
        c = [100.0 + i for i in range(n)]
        b = {"t": list(range(n)), "o": c, "h": [x + 0.5 for x in c], "l": [x - 2 for x in c], "c": c,
             "v": [1000.0] * (n - 1) + [5000.0]}
        f = nifty.daily_features(b)
        s = nifty.score_at(b, f, n - 1)
        self.assertEqual(s["parts"], {"trend": 1, "momentum": 1, "close": 1, "volume": 1})
        self.assertEqual((s["score"], s["signal"], s["rvol"]), (4, "BUY", 5.0))
        self.assertIsNone(nifty.score_at(b, f, 10))       # still warming up

    def test_labels_and_composite(self):
        self.assertEqual([nifty.label(x) for x in (0.5, 0.2, 0, -0.2, -0.5, None)],
                         ["BULLISH", "MILDLY BULLISH", "NEUTRAL", "MILDLY BEARISH", "BEARISH", "NO DATA"])
        S, c, covered = nifty.composite({"A": 4, "B": -4, "C": None}, {"A": 75, "B": 25, "C": 10}, 1.0, 1)
        self.assertAlmostEqual(c, 0.5)
        self.assertAlmostEqual(S, 0.6 * 0.5 + 0.3 + 0.1)
        self.assertEqual(covered, 100)

    def test_walk_forward_finds_a_planted_edge_and_rejects_noise(self):
        rnd = random.Random(3)
        planted, noise = [], []
        for _ in range(200):
            f = {k: rnd.choice([-1.0, 0.0, 1.0]) for k in nifty.FEATS}
            f["model"] = rnd.uniform(-1, 1)
            r = rnd.gauss(0, 1)
            g = dict(f)
            g["n_close"] = -1.0 if r > 0 else 1.0           # NIFTY's close predicts the reverse...
            if rnd.random() < 0.2:
                g["n_close"] = -g["n_close"]                 # ...80% of the time
            planted.append((g, r))
            noise.append((f, r))
        chosen, _, _ = nifty.select_rule(planted)
        self.assertEqual(chosen["id"], "fade:n_close")
        self.assertTrue(chosen["edge"])
        self.assertGreater(chosen["test"]["ratio"], 0.65)
        chosen, _, _ = nifty.select_rule(noise)
        self.assertLess(chosen["test"]["ratio"], 0.65)        # noise does not keep its training score


class Analysis(unittest.TestCase):
    def test_analyse_end_to_end_on_a_fake_market(self):
        m = Market()
        a = nifty.analyse(nifty.load_weights(), nifty.Store(True, m.get),
                          now=datetime.datetime(2026, 11, 30, 16, 0, tzinfo=IST))
        self.assertTrue(all(r["weight"] >= nifty.SHOW_MIN for r in a["stocks"]))     # under 2% is not shown
        self.assertEqual(len(a["stocks"]), a["shown"]["count"])
        self.assertTrue(10 <= len(a["stocks"]) < 50)
        self.assertEqual(a["stocks"][0]["symbol"], "HDFCBANK")
        self.assertAlmostEqual(sum(r["weight"] for r in a["stocks"]), a["shown"]["weight"], delta=0.05)
        self.assertNotIn("sectors", a)
        self.assertEqual(a["sentiment"]["weight_covered"], 100.0)                  # but all 50 still count
        self.assertIn(a["sentiment"]["label"], ("BULLISH", "MILDLY BULLISH", "NEUTRAL", "MILDLY BEARISH", "BEARISH"))
        self.assertTrue(all(len(r["tile"]) == 4 for r in a["stocks"]))
        self.assertLessEqual(len(a["movers"]["lifting"]), 5)
        self.assertEqual(set(a["pivots"]), {"P", "R1", "R2", "R3", "S1", "S2", "S3"})
        self.assertIn(a["plan"]["side"], ("LONG", "SHORT", "NONE"))
        bt = a["backtest"]
        self.assertGreater(bt["sessions"], 150)
        self.assertEqual(bt["candidates"], 20)
        self.assertIn(a["call"]["direction"], ("UP", "DOWN", "NONE", "NO CALL"))
        if not a["call"]["edge"]:
            self.assertEqual(a["call"]["direction"], "NO CALL")
        o = a["orb"]
        self.assertEqual(o["days"], 60)
        self.assertEqual(o["target"] + o["stop"] + o["time_win"] + o["time_loss"], o["trades"])
        self.assertTrue(math.isfinite(sum(r["points"] for r in a["stocks"])))
        self.assertIn("Success ratio", nifty.render(a))

    def test_intraday_rvol_by_time_of_day(self):
        t0 = datetime.datetime(2026, 11, 27, 9, 15, tzinfo=IST)
        b = {"t": [], "o": [], "h": [], "l": [], "c": [], "v": []}
        for day, vol in ((0, 100.0), (3, 300.0)):          # Friday 100 a bar, Monday 300 a bar
            for k in range(10):
                b["t"].append(t0 + datetime.timedelta(days=day, minutes=5 * k))
                for col in "ohlc":
                    b[col].append(100.0 + k)
                b["v"].append(vol)
        r = nifty.intraday_read(b, datetime.date(2026, 11, 30))
        self.assertEqual(r["rvol"], 3.0)
        self.assertEqual(r["or_pos"], "above")
        self.assertEqual(r["or_high"], 102.0)

    def test_orb_backtest_counts_a_clean_win(self):
        t0 = datetime.datetime(2026, 11, 30, 9, 15, tzinfo=IST)
        closes = [100, 101, 100.5, 102, 103, 104, 105, 106]
        b = {"t": [t0 + datetime.timedelta(minutes=5 * k) for k in range(8)], "o": closes, "c": closes,
             "h": [c + 0.2 for c in closes], "l": [c - 0.2 for c in closes], "v": [1] * 8}
        o = nifty.orb_backtest(b)
        self.assertEqual((o["trades"], o["target"], o["stop"], o["win_ratio"]), (1, 1, 0, 1.0))


class DashboardWiring(unittest.TestCase):
    def test_dashboard_carries_the_analysis(self):
        dash = load("dashboard", "dashboard")
        m = Market()
        n = dash.Nifty(True, m.get)
        out = n.get({})
        self.assertNotIn("error", out)
        self.assertIs(n.get({}), out)                     # cached
        self.assertIsNone(dash.Nifty(True, m.get).get({"dashboard": {"nifty": False}}))
        self.assertIsNone(dash.Nifty(False).get({}))


if __name__ == "__main__":
    unittest.main()
