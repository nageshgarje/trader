#!/usr/bin/env python3
"""NIFTY target and stop levels from 100,000 simulated sessions. Standard library only.

    python3 dashboard/levels.py                     # from the last price, 100,000 paths, seed 19
    python3 dashboard/levels.py --side long --entry 25900 --stop 175
    python3 dashboard/levels.py --paths 200000 --json

How a path is made (trader-timemachine's method, on NIFTY):
  1. The pool: 60 days of NIFTY 5-minute bars, full sessions only (75 bars, 09:15 to 15:25 IST; the 15:30
     print is left out). For every bar slot of the day, each past session's bar as ratios to the previous
     bar's close: (high, low, close) / previous close. Slot 0 is measured from the previous day's close,
     so it carries the overnight gap.
  2. A path starts at the price now and walks the rest of today's session; with the market shut, the whole
     next session from the last close. For each bar i it picks a slot j = i + randint(-2, 2), kept in
     range, then one past bar from that slot at random, scaled to the path's current price. The opening
     bar (slot 0, which carries the overnight gap) is only ever drawn for a session's first bar.
  3. Every path is checked against every stop and target at once. Inside a bar the stop is checked before
     the target, so a bar that touches both counts as the stop. A trade that hits neither is closed at the
     session's last bar.

Out of it, for a long and a short from the entry, for each stop and target (1R, 1.5R, 2R, 3R):
P(target first), P(stop first), P(neither), and the expected points after Indian futures costs. Plus the
range: where the close, the session high and the session low land (5th to 95th percentile), and the
chance of touching each level.

Why 100,000: a probability from N paths has a standard error of at most 0.5 / sqrt(N); at 100,000 that is
0.16 points, so a 95% band of about +/-0.3 points. The simulation is only as good as the last 60 days:
it has no view on direction beyond what those days held, and news can do what they never did. A
positive expected value here is not an edge; the backtest is the test of one. Not financial advice.
"""

import argparse
import bisect
import datetime
import importlib.util
import json
import math
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("lv_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


paper = _load("paper")
nifty = paper.nifty
IST = paper.IST

PATHS = 100000
SEED = 19
WINDOW = 2
SLOTS = 75                                  # 09:15 .. 15:25
MULTS = (1.0, 1.5, 2.0, 3.0)
OPEN = datetime.time(9, 15)


def slot_of(t):
    return ((t.hour * 60 + t.minute) - (9 * 60 + 15)) // 5


def build_pool(b):
    """{slot: [(o, h, l, c) ratios]} from full sessions, and the number of sessions used."""
    days = {}
    for i, t in enumerate(b["t"]):
        if t.time() < OPEN or t.time() >= paper.CLOSE:
            continue
        days.setdefault(t.date(), []).append(i)
    pool = [[] for _ in range(SLOTS)]
    prev_close, used = None, 0
    for d in sorted(days):
        ids = days[d]
        slots = [slot_of(b["t"][i]) for i in ids]
        full = len(ids) == SLOTS and slots == list(range(SLOTS))
        if full and prev_close:
            p = prev_close
            for k, i in enumerate(ids):
                pool[k].append((b["o"][i] / p, b["h"][i] / p, b["l"][i] / p, b["c"][i] / p))
                p = b["c"][i]
            used += 1
        prev_close = b["c"][ids[-1]]
    return pool, used


def flatten(pool):
    """The same pool with its drift taken out, slot by slot (the opening gap included): every bar of a slot
    divided by that slot's geometric mean close ratio, so up and down are equally likely on average at
    every time of day and only the size and shape of the moves is kept. Returns the pool and the average
    drift per bar as a ratio."""
    out, gs = [], []
    for slot in pool:
        logs = [math.log(c) for (_, _, _, c) in slot]
        g = math.exp(sum(logs) / len(logs)) if logs else 1.0
        gs.append(g)
        out.append([(o / g, h / g, l / g, c / g) for (o, h, l, c) in slot])
    return out, gs


def simulate(pool, price, start, n=PATHS, seed=SEED, stops=(), mults=MULTS, window=WINDOW):
    """n paths from price over slots start..SLOTS-1. For each stop s and multiple m, counts of target-first
    and stop-first for a long and a short, and the sum of the closing move of those that hit neither.
    Returns the counts and the closes, highs and lows (as points from the entry)."""
    rnd = random.Random(seed)
    last = SLOTS - 1
    # slot 0 holds the opening bar, measured from the previous close, so it carries the overnight gap:
    # the first bar of a session always draws from it, and no later bar ever does
    slots = [[0] * (2 * window + 1)] + [[min(last, max(1, i + d)) for d in range(-window, window + 1)] for i in range(1, SLOTS)]
    stops = sorted(stops)
    # thresholds per side: a level is hit when the running high (long target, short stop) or the running
    # low (long stop, short target) reaches it; record the first bar index of each, or None
    up_levels = sorted({s * m for s in stops for m in mults} | set(stops))
    up_index = {v: k for k, v in enumerate(up_levels)}
    U = len(up_levels)
    res = {(side, s, m): [0, 0, 0.0, 0, 0.0] for side in (1, -1) for s in stops for m in mults}  # tgt, stop, sum_neither, n_neither, sum_pnl
    closes, highs, lows = [], [], []
    choice, randint = rnd.choice, rnd.randint
    for _ in range(n):
        p = price
        hi = lo = 0.0
        first_up = [None] * U
        first_dn = [None] * U
        ku = kd = 0
        step = 0
        gap = None
        for i in range(start, SLOTS):
            ro, rh, rl, rc = choice(pool[slots[i][randint(0, 2 * window)]])
            if gap is None:
                gap = p * ro - price          # the open of the first bar: an overnight gap fills there
            h, l = p * rh - price, p * rl - price
            p = p * rc
            if h > hi:
                hi = h
                while ku < U and up_levels[ku] <= hi:
                    first_up[ku] = step
                    ku += 1
            if -l > lo:
                lo = -l
                while kd < U and up_levels[kd] <= lo:
                    first_dn[kd] = step
                    kd += 1
            step += 1
        move = p - price
        closes.append(move)
        highs.append(hi)
        lows.append(-lo)
        for s in stops:
            su, sd = first_up[up_index[s]], first_dn[up_index[s]]
            for m in mults:
                v = up_index[s * m]
                tgt = s * m
                tu, td = first_up[v], first_dn[v]
                # long: target up at tu, stop down at sd; the stop wins a tie (same bar). A level the first
                # bar opens through fills at that open, worse than the stop or better than the target.
                r = res[(1, s, m)]
                if sd is not None and (tu is None or sd <= tu):
                    r[1] += 1
                    r[4] += gap if sd == 0 and gap <= -s else -s
                elif tu is not None:
                    r[0] += 1
                    r[4] += gap if tu == 0 and gap >= tgt else tgt
                else:
                    r[2] += move
                    r[3] += 1
                    r[4] += move
                r = res[(-1, s, m)]
                if su is not None and (td is None or su <= td):
                    r[1] += 1
                    r[4] += -gap if su == 0 and gap >= s else -s
                elif td is not None:
                    r[0] += 1
                    r[4] += -gap if td == 0 and gap <= -tgt else tgt
                else:
                    r[2] -= move
                    r[3] += 1
                    r[4] -= move
    return res, closes, highs, lows


def pct(sorted_xs, q):
    return sorted_xs[min(len(sorted_xs) - 1, int(q * len(sorted_xs)))]


def summarize(res, closes, highs, lows, price, n, lot=paper.LOT, costs=None):
    cost_pts = paper.round_trip(price, price, lot, 1, costs)["total"] / lot
    plans = []
    for (side, s, m), (t, st, sum_n, nn, total) in res.items():
        pt, ps, pn = t / n, st / n, nn / n
        avg_n = sum_n / nn if nn else 0.0
        ev = total / n - cost_pts                 # gap fills included
        plans.append({"side": "LONG" if side > 0 else "SHORT", "stop_pts": s, "target_r": m, "target_pts": round(s * m, 1),
                      "stop": round(price - side * s, 2), "target": round(price + side * s * m, 2),
                      "p_target": round(pt, 4), "p_stop": round(ps, 4), "p_neither": round(pn, 4),
                      "breakeven_p": round(1 / (1 + m), 4), "avg_neither_pts": round(avg_n, 1),
                      "ev_pts": round(ev, 2), "ev_rs": round(ev * lot, 0)})
    plans.sort(key=lambda x: (x["side"], x["stop_pts"], x["target_r"]))
    c, h, l = sorted(closes), sorted(highs), sorted(lows)
    qs = (0.05, 0.25, 0.5, 0.75, 0.95)
    rng = {"close": {str(q): round(price + pct(c, q), 2) for q in qs},
           "high": {str(q): round(price + pct(h, q), 2) for q in qs},
           "low": {str(q): round(price + pct(l, q), 2) for q in qs}}
    step = max(25, round(pct(h, 0.5) / 2 / 25) * 25) if h else 50
    touch = []
    for k in range(1, 7):
        d = step * k
        touch.append({"pts": d, "up": round(price + d, 2), "down": round(price - d, 2)})
    for row in touch:                         # one pass each with bisect on the sorted lists
        d = row["pts"]
        row["p_up"] = round((len(h) - bisect.bisect_left(h, d)) / n, 4)
        row["p_down"] = round(bisect.bisect_right(l, -d) / n, 4)
    best = max(plans, key=lambda x: x["ev_pts"]) if plans else None
    return {"plans": plans, "range": rng, "touch": touch, "best": best, "cost_pts": round(cost_pts, 2),
            "se_pp": round(50 / math.sqrt(n), 2)}


def run(store, n=PATHS, seed=SEED, now=None, entry=None, side=None, stop=None, stops=None, lot=paper.LOT, costs=None):
    now = now or datetime.datetime.now(IST)
    got = store.bars([("^NSEI", "5m60")])
    b = got.get(("^NSEI", "5m60"))
    if not b:
        raise nifty.DataError("no NIFTY 5-minute bars from Yahoo")
    pool, used = build_pool(b)
    if used < 20:
        raise nifty.DataError("only %d full NIFTY sessions in the data; need 20" % used)
    last_t, price = b["t"][-1], b["c"][-1]
    for k in range(len(b["t"]) - 1, -1, -1):          # the last regular bar, not the 15:30 print
        if b["t"][k].time() < paper.CLOSE:
            last_t, price = b["t"][k], b["c"][k]
            break
    live = last_t.date() == now.date() and now.time() < paper.CLOSE
    start = slot_of(last_t) + 1 if live else 0
    if live and start >= SLOTS:
        live, start = False, 0
    price = float(entry) if entry else price
    if stops is None:
        stops = (stop,) if stop else (50.0, 100.0, 175.0)
    t0 = time.time()
    res, closes, highs, lows = simulate(pool, price, start, n, seed, stops)
    out = summarize(res, closes, highs, lows, price, n, lot, costs)
    flat_pool, gs = flatten(pool)
    fres, fc, fh, fl = simulate(flat_pool, price, start, n, seed, stops)
    flat = summarize(fres, fc, fh, fl, price, n, lot, costs)
    fk = {(p["side"], p["stop_pts"], p["target_r"]): p for p in flat["plans"]}
    for p in out["plans"]:
        f = fk[(p["side"], p["stop_pts"], p["target_r"])]
        p.update({"p_target_flat": f["p_target"], "p_stop_flat": f["p_stop"], "ev_pts_flat": f["ev_pts"], "ev_rs_flat": f["ev_rs"]})
    out["flat_range"] = flat["range"]
    out["drift_pts_session"] = round(price * (math.exp(sum(math.log(x) for x in gs[start:])) - 1), 1)
    if side:
        out["plans"] = [p for p in out["plans"] if p["side"] == side.upper()]
    out["best"] = max(out["plans"], key=lambda x: x["ev_pts"]) if out["plans"] else None
    out["best_flat"] = max(out["plans"], key=lambda x: x["ev_pts_flat"]) if out["plans"] else None
    horizon = ("the rest of today's session from %s" % (last_t + datetime.timedelta(minutes=5)).strftime("%H:%M")) if live else \
        "the next full session (from the last close, gap included)"
    return dict(out, **{"as_of": now.strftime("%Y-%m-%d %H:%M"), "paths": n, "seed": seed, "sessions": used,
                        "price": round(price, 2), "last_bar": last_t.strftime("%Y-%m-%d %H:%M"), "live": live,
                        "horizon": horizon, "bars": SLOTS - start, "seconds": round(time.time() - t0, 1), "lot": lot})


def render(r):
    out = ["NIFTY levels from %s simulated sessions (seed %d, %d past sessions, %s)." % (
        "{:,}".format(r["paths"]), r["seed"], r["sessions"], r["horizon"]),
        "Entry %.2f. Each probability is within +/-%.2f percentage points (one standard error). Costs %.1f pts a round trip." % (
            r["price"], r["se_pp"], r["cost_pts"]),
        "Two runs of %s paths: the 60 days as they were (drift %+.1f pts over the horizon), and the same moves with that drift taken out." % (
            "{:,}".format(r["paths"]), r["drift_pts_session"]), ""]
    g = r["range"]
    out.append("Close  5%% %.0f · 25%% %.0f · median %.0f · 75%% %.0f · 95%% %.0f" % tuple(g["close"][q] for q in ("0.05", "0.25", "0.5", "0.75", "0.95")))
    out.append("High   median %.0f · 95%% %.0f      Low  median %.0f · 5%% %.0f" % (
        g["high"]["0.5"], g["high"]["0.95"], g["low"]["0.5"], g["low"]["0.05"]))
    out.append("Touch: " + "  ".join("±%d: %.0f%% / %.0f%%" % (t["pts"], t["p_up"] * 100, t["p_down"] * 100) for t in r["touch"]))
    out += ["", "%-6s %5s %5s %9s %9s %7s %7s %7s %6s %8s %8s" % ("Side", "Stop", "Tgt R", "Stop at", "Target", "P(tgt)", "P(stop)", "Neither", "B/even", "EV pts", "No drift")]
    for p in r["plans"]:
        out.append("%-6s %5.0f %5.1f %9.2f %9.2f %6.1f%% %6.1f%% %6.1f%% %5.1f%% %+8.2f %+8.2f" % (
            p["side"], p["stop_pts"], p["target_r"], p["stop"], p["target"], p["p_target"] * 100, p["p_stop"] * 100,
            p["p_neither"] * 100, p["breakeven_p"] * 100, p["ev_pts"], p["ev_pts_flat"]))
    b, f = r["best"], r["best_flat"]
    out.append("")
    if f and f["ev_pts_flat"] > 0:
        out.append("Best with the drift taken out: %s, stop %.2f, target %.2f (%+.1f pts a trade)." % (f["side"], f["stop"], f["target"], f["ev_pts_flat"]))
    else:
        out.append("With the drift taken out, no stop and target has a positive expectation after costs (best %+.1f pts): "
                   "the levels give odds, not an edge." % (f["ev_pts_flat"] if f else 0))
    if b and b["ev_pts"] > 0:
        out.append("With the drift kept, the best is %s, stop %.2f, target %.2f (%+.1f pts, Rs %+.0f a lot): that comes from the "
                   "last 60 days' trend continuing." % (b["side"], b["stop"], b["target"], b["ev_pts"], b["ev_rs"]))
    out.append("Simulation from the last 60 days, not a forecast. Not financial advice. (%.1f s)" % r["seconds"])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY target and stop levels from simulated sessions.")
    ap.add_argument("--paths", type=int, default=PATHS)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--entry", type=float)
    ap.add_argument("--side", choices=("long", "short"))
    ap.add_argument("--stop", type=float, help="stop distance in points (default: 50, 100 and 175)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(paper.study.Store(True), a.paths, a.seed, entry=a.entry, side=a.side, stop=a.stop)
    except (nifty.DataError, OSError, ValueError) as e:
        print("levels.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
