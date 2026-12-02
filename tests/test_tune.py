"""The indicator tuner: 100,000+ trials, walk-forward picks, the adoption bar, and the paper-test hook."""

import datetime
import json
import os
import random
import tempfile
import unittest

from _load import load

tune = load("dashboard", "tune")
IST = tune.IST


def market(days=60, seed=1, trend=0.0012, noise=0.0004):
    """5-minute sessions (75 bars + the 15:30 print). trend > 0: each day drifts one way all day, so
    trend-following calls at 09:45 are right about the close; trend 0: pure noise."""
    rnd = random.Random(seed)
    cols = {k: [] for k in "tohlcv"}
    p = 24000.0
    d = datetime.date(2026, 8, 31)
    made = 0
    while made < days:
        d += datetime.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        way = rnd.choice((-1, 1))
        for k in range(75):
            o = p
            c = o * (1 + way * trend / 10 + rnd.gauss(0, noise))
            t = datetime.datetime.combine(d, datetime.time(9, 15), IST) + datetime.timedelta(minutes=5 * k)
            for key, v in zip("tohlcv", (t, o, max(o, c) * 1.0002, min(o, c) * 0.9998, c, 1000.0 + rnd.random() * 500)):
                cols[key].append(v)
            p = c
        t = datetime.datetime.combine(d, datetime.time(15, 30), IST)
        for key, v in zip("tohlcv", (t, p, p, p, p, 0.0)):
            cols[key].append(v)
        made += 1
    return cols


class Store(object):
    def __init__(self, b):
        self.b = b

    def bars(self, items):
        return {k: self.b for k in items}


class Grid(unittest.TestCase):
    def test_over_100000_trials(self):
        g = tune.grid()
        self.assertEqual(set(g), set(tune.DEFAULTS))
        self.assertEqual(len(tune.SUBSETS), 15)
        self.assertGreaterEqual(sum(len(v) for v in g.values()) * 15 * 2, 100000)


class Metrics(unittest.TestCase):
    def test_fade_mirrors_follow_and_days_count_once(self):
        calls = [(d, 0, 1, 1.0 if d % 3 else -1.0) for d in range(30)] + [(d, 1, 1, 1.0 if d % 3 else -1.0) for d in range(30)]
        per = tune.tally(calls)
        f, a = tune.metrics(per, (0, 1), 1), tune.metrics(per, (0, 1), -1)
        self.assertEqual(f["calls"], 60)
        self.assertEqual(f["days"], 30)
        self.assertAlmostEqual(f["balanced"] + a["balanced"], 1.0)
        self.assertEqual(f["t"], -a["t"])
        self.assertAlmostEqual(f["ratio"], 40 / 60, places=3)


class Search(unittest.TestCase):
    def test_a_real_trend_is_found_and_adopted(self):
        b = market(trend=0.004, noise=0.0002)
        now = datetime.datetime.combine(b["t"][-1].date() + datetime.timedelta(days=1), datetime.time(8, 0), IST)
        res = tune.search(b, b, now, families=["ema", "orb"])
        self.assertGreaterEqual(res["trials"], 1000)
        ema = res["families"]["ema"]["pick"]
        self.assertEqual(ema["direction"], "follow")
        self.assertGreater(ema["test"]["balanced"], 0.8)
        self.assertGreater(ema["test"]["net_pts"], 0)
        self.assertTrue(any(x["pick"]["adopt"] for x in res["families"].values()))
        with tempfile.TemporaryDirectory() as tmp:
            new = tune.adopt(tmp, res, now)
            self.assertTrue(new)
            self.assertEqual(tune.adopt(tmp, res, now), [])                 # adopted once, kept
            doc = tune.load_tuned(tmp)
            self.assertEqual(doc["adopted"][0]["starts"], (now.date() + datetime.timedelta(days=1)).isoformat())
            tune.record(tmp, res, new)
            with open(os.path.join(tmp, "trader", "state", "tuning.json")) as fh:
                self.assertEqual(len(json.load(fh)["runs"]), 1)
            # the paper test picks the adopted setting up as a rule of its own, from its start
            later = now + datetime.timedelta(days=3)
            r = tune.paper.run(Store(b), tmp, datetime.date(2026, 11, 1), now=later)
            tuned = [x for x in r["rules"] if x.get("tuned")]
            self.assertEqual(len(tuned), len(new))
            self.assertEqual(tuned[0]["start"], doc["adopted"][0]["starts"])

    def test_noise_is_not_adopted(self):
        b = market(trend=0.0, noise=0.0008, seed=4)
        now = datetime.datetime.combine(b["t"][-1].date() + datetime.timedelta(days=1), datetime.time(8, 0), IST)
        res = tune.search(b, b, now, families=["ema", "rsi", "supertrend"])
        self.assertFalse(any(x["pick"]["adopt"] for x in res["families"].values()))
        for x in res["families"].values():
            self.assertTrue(x["pick"]["reasons"])

    def test_today_is_scored_live_and_never_trained_on(self):
        b = market(days=40, trend=0.004, noise=0.0002)
        last = b["t"][-1].date()
        keep = [i for i, t in enumerate(b["t"]) if t.date() < last or t.time() < datetime.time(11, 0)]
        part = {k: [b[k][i] for i in keep] for k in b}
        now = datetime.datetime.combine(last, datetime.time(11, 2), IST)
        res = tune.search(part, part, now, families=["ema"])
        self.assertEqual(res["today_points"], 2)                            # 09:45 and 10:30 have passed
        self.assertLess(res["test"][1], last.isoformat())
        today = res["families"]["ema"]["today"]
        self.assertTrue(today and all(not t["final"] for t in today))
        self.assertIn("Today so far", tune.render(res))


class Dummy(unittest.TestCase):
    def test_books_freeze_the_morning_pick_and_keep_finished_days(self):
        b = market(days=45, trend=0.004, noise=0.0002)
        days = sorted({t.date() for t in b["t"]})
        start = days[-3]
        with tempfile.TemporaryDirectory() as tmp:
            # the morning of the second-to-last day: the pick is frozen, that day's trades are still to come
            d1 = days[-2]
            keep = [i for i, t in enumerate(b["t"]) if t.date() < d1 or (t.date() == d1 and t.time() < datetime.time(9, 20))]
            part = {k: [b[k][i] for i in keep] for k in b}
            morning = datetime.datetime.combine(d1, datetime.time(9, 20), IST)
            res = tune.search(part, part, morning, families=["ema"])
            tune.dummy_update(tmp, res, part, part, morning, start=start)
            # after the close of the last day: a later search picks something else, the frozen pick stands
            after = datetime.datetime.combine(days[-1], datetime.time(16, 0), IST)
            res2 = tune.search(b, b, after, families=["ema"])
            res2["families"]["ema"]["pick"]["params"] = {"fast": 3, "slow": 59}
            out = tune.dummy_update(tmp, res2, b, b, after, start=start)
            with open(tune.dummy_path(tmp)) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["picks"][d1.isoformat()]["ema"]["params"], res["families"]["ema"]["pick"]["params"])
            u = out["books"]["ema:usual"]["stats"]
            self.assertEqual(u["n"], 3)                                   # three days from the start, one trade each
            self.assertGreaterEqual(u["accuracy"], 2 / 3)
            self.assertGreaterEqual(out["books"]["ema:tuned"]["stats"]["n"], 1)
            for day, books in doc["trades"].items():
                self.assertTrue(all(t["status"] == "closed" for t in books.values()))


if __name__ == "__main__":
    unittest.main()
