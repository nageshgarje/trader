#!/usr/bin/env python3
"""Is each NIFTY indicator calling the day right, and can better settings do it more accurately? Over
100,000 trials, scored on days they were not tuned on, rerun through the session. Standard library only.

    python3 dashboard/tune.py                        # one search now, printed
    python3 dashboard/tune.py watch --folder .       # all day: a search every 30 minutes, 09:15 to the close
    python3 dashboard/tune.py watch --every 60       # a search every minute
    python3 dashboard/tune.py --json

The trials. Eight indicator families on 5-minute bars (signals from NIFTYBEES, which has volume; outcomes
from the NIFTY index): EMA fast/slow, RSI with a band round 50, price against VWAP with a band and a
volume filter, the opening-range breakout with its length and a buffer, Supertrend period and multiplier,
ADX with +DI/-DI and a strength threshold, MACD fast/slow/signal, and the full setup with its thresholds.
About 3,400 settings, each checked at any of the 15 combinations of the 09:45, 10:30, 12:00 and 13:30
decision times, followed or faded: 3,400 x 15 x 2, a little over 100,000 trials.

How a trial is scored, and why the best one is not simply taken. Each call at a decision time is right
when NIFTY closes the day on its side. Accuracy is balanced accuracy (50% is a coin flip whatever the
market did), and t is the mean signed return per day over its standard error, so four calls on one day
count once. Among 100,000 trials the best score on any one stretch of data is always high by luck alone.
So the days are split in time: each family's setting, decision times and direction are picked on the
first 60% of the days, and judged only on the last 40%, which played no part in the pick.

Adoption, fixed in code: a family's pick is adopted only if, on the unseen days, its t is 2.5 or more,
its balanced accuracy at least 53%, its one-trade-a-day P&L positive after Indian futures costs, it made
20+ calls on 10+ days, and it beat the family's usual setting. An adopted setting is written to
trader/state/tuned_params.json and enters the paper test from the next session (dashboard/paper.py), so
it is then judged on days nobody had seen when it was chosen. Nothing is ever adopted on today alone.

Dummy trades: every family keeps two paper books from 2 December 2026, its usual setting and the tuned pick
frozen at the day's first search, one trade a day each after costs (trader/state/dummy_trades.json).
Each trade also has its option version (dashboard/optbook.py): a SHORT call buys the at-the-money PE (the
put side), a LONG call the CE (the call side), with its NIFTY target and stop, the premium at each, and the
P&L after option costs. Over
the days, the tuned books against the usual books are the test of whether tuning improves accuracy.

Today, live: every family's usual setting and its current pick are scored on today's decision times as
the day goes, against NIFTY's move from the call to now (to the close once the day ends). One day is a
handful of calls: it shows what is happening, it decides nothing. Not financial advice.
"""

import argparse
import datetime
import hashlib
import importlib.util
import itertools
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("tune_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


paper = _load("paper")
optbook = _load("optbook")
study = paper.study
ind = study.ind
nifty = paper.nifty
IST = paper.IST

DECISIONS = study.DECISIONS                       # 09:45, 10:30, 12:00, 13:30
SUBSETS = [c for k in range(1, 5) for c in itertools.combinations(range(4), k)]   # 15
SPLIT = 0.6
ADOPT = {"t": 2.5, "balanced": 0.53, "calls": 20, "days": 10}
STATE = ("trader", "state")
EVERY = 30 * 60
CLOSE_RUN = datetime.time(15, 36)

DEFAULTS = {
    "ema": {"fast": 9, "slow": 20}, "rsi": {"n": 14, "band": 0}, "vwap": {"band": 0.0, "vr": 0.0},
    "orb": {"bars": 3, "buffer": 0.0}, "supertrend": {"n": 10, "mult": 3.0}, "adx": {"n": 14, "thr": 25},
    "macd": {"fast": 12, "slow": 26, "sig": 9}, "setup": {"pair": [9, 20], "band": 0, "adx": 20, "vr": 1.0},
}
NAMES = {"ema": "EMA fast vs slow", "rsi": "RSI vs 50", "vwap": "Price vs VWAP", "orb": "Opening-range breakout",
         "supertrend": "Supertrend", "adx": "ADX with +DI / -DI", "macd": "MACD vs signal", "setup": "Full setup"}


def grid():
    """{family: [params]}: about 3,400 settings."""
    g = {"ema": [{"fast": f, "slow": s} for f in range(3, 21) for s in range(f + 2, 61, 2)],
         "rsi": [{"n": n, "band": b} for n in range(5, 31) for b in range(0, 16)],
         "vwap": [{"band": round(b * 0.02, 2), "vr": v} for b in range(16) for v in (0.0, 0.8, 1.0, 1.2, 1.5)],
         "orb": [{"bars": k, "buffer": round(b * 0.02, 2)} for k in range(1, 13) for b in range(11)],
         "supertrend": [{"n": n, "mult": 1.0 + 0.25 * m} for n in range(5, 31) for m in range(17)],
         "adx": [{"n": n, "thr": t} for n in range(7, 29) for t in range(10, 41, 2)],
         "macd": [{"fast": f, "slow": s, "sig": g_} for f in range(5, 16) for s in range(16, 41, 2) for g_ in range(5, 13)],
         "setup": [{"pair": list(p), "band": b, "adx": a, "vr": v} for p in ((9, 20), (5, 13), (12, 26))
                   for b in range(0, 11, 2) for a in range(15, 31, 3) for v in (0.8, 1.0, 1.2, 1.5)]}
    return g


def key_of(family, params):
    return family + ":" + ",".join("%s=%s" % (k, params[k]) for k in sorted(params))


# ---------------------------------------------------------------- indicator states, with caches

class Ctx(object):
    """One set of 5-minute bars (NIFTYBEES) and caches of every series the families need."""

    def __init__(self, b):
        self.b, self.c, self.h, self.l, self.v = b, b["c"], b["h"], b["l"], b["v"]
        self.n = len(self.c)
        self._c = {}
        days = {}
        for i, t in enumerate(b["t"]):
            days.setdefault(t.date(), []).append(i)
        self.days = days
        vw = [None] * self.n
        self.k_in_day = [0] * self.n
        for d, ids in days.items():
            part = ind.vwap([self.h[i] for i in ids], [self.l[i] for i in ids], [self.c[i] for i in ids], [self.v[i] for i in ids])
            for k, i in enumerate(ids):
                vw[i] = part[k]
                self.k_in_day[i] = k
        self.vw = vw
        self.vr = ind.volume_ratio(self.v, 20)

    def memo(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    def ema(self, n):
        return self.memo(("ema", n), lambda: ind.ema(self.c, n))

    def rsi(self, n):
        return self.memo(("rsi", n), lambda: ind.rsi_series(self.c, n))

    def adx(self, n):
        return self.memo(("adx", n), lambda: ind.adx(self.h, self.l, self.c, n))

    def st(self, n, m):
        return self.memo(("st", n, m), lambda: ind.supertrend(self.h, self.l, self.c, n, m)[1])

    def macd(self, f, s, g):
        def make():
            line = self.memo(("macdline", f, s), lambda: ind._sub(self.ema(f), self.ema(s)))
            return line, ind._ema_opt(line, g)
        return self.memo(("macd", f, s, g), make)

    def orange(self, k):
        """(high, low) of each day's first k bars, at every later bar of that day."""
        def make():
            hi, lo = [None] * self.n, [None] * self.n
            for ids in self.days.values():
                if len(ids) <= k:
                    continue
                H, L = max(self.h[i] for i in ids[:k]), min(self.l[i] for i in ids[:k])
                for i in ids[k:]:
                    hi[i], lo[i] = H, L
            return hi, lo
        return self.memo(("or", k), make)


def _sgn(x):
    return 1 if x > 0 else -1 if x < 0 else 0


def state_at(ctx, family, p, i):
    """The call (+1, -1, 0) of one setting at bar i. Missing data is no call."""
    c = ctx.c[i]
    try:
        if family == "ema":
            return _sgn(ctx.ema(p["fast"])[i] - ctx.ema(p["slow"])[i])
        if family == "rsi":
            r = ctx.rsi(p["n"])[i]
            return 1 if r > 50 + p["band"] else -1 if r < 50 - p["band"] else 0
        if family == "vwap":
            vw, vr = ctx.vw[i], ctx.vr[i]
            if p["vr"] and (vr is None or vr < p["vr"]):
                return 0
            d = (c / vw - 1) * 100
            return 1 if d > p["band"] else -1 if d < -p["band"] else 0
        if family == "orb":
            hi, lo = ctx.orange(p["bars"])
            if hi[i] is None:
                return 0
            f = p["buffer"] / 100.0
            return 1 if c > hi[i] * (1 + f) else -1 if c < lo[i] * (1 - f) else 0
        if family == "supertrend":
            return ctx.st(p["n"], p["mult"])[i] or 0
        if family == "adx":
            a, pdi, mdi = ctx.adx(p["n"])
            return _sgn(pdi[i] - mdi[i]) if a[i] > p["thr"] else 0
        if family == "macd":
            line, sig = ctx.macd(p["fast"], p["slow"], p["sig"])
            return _sgn(line[i] - sig[i])
        if family == "setup":
            f, s = p["pair"]
            e1, e2 = ctx.ema(f)[i], ctx.ema(s)[i]
            r, a, vr, vw = ctx.rsi(14)[i], ctx.adx(14)[0][i], ctx.vr[i], ctx.vw[i]
            if a <= p["adx"] or vr is None or vr <= p["vr"]:
                return 0
            if c > vw and e1 > e2 and r > 50 + p["band"]:
                return 1
            if c < vw and e1 < e2 and r < 50 - p["band"]:
                return -1
            return 0
    except (TypeError, ZeroDivisionError, KeyError, IndexError):
        return 0
    return 0


def states(b, family, params):
    """The full state series of one setting (for the paper test)."""
    ctx = Ctx(b)
    return [state_at(ctx, family, params, i) for i in range(ctx.n)]


# ---------------------------------------------------------------- decision points and scoring

def decision_points(etf, idx, now=None):
    """[(day, slot 0-3, etf bar index, idx bar index, return to the close %, final)] for every decision
    time with a matching index bar. Today's points use the latest index price, final=False."""
    now = now or datetime.datetime.now(IST)
    at, last = {}, {}
    for k, t in enumerate(idx["t"]):
        at[t] = k
        if t.time() < paper.CLOSE:
            last[t.date()] = k
    days = {}
    for i, t in enumerate(etf["t"]):
        days.setdefault(t.date(), []).append(i)
    out = []
    for d in sorted(days):
        if d not in last:
            continue
        final = d < now.date() or now.time() >= paper.CLOSE
        for s, (hh, mm) in enumerate(DECISIONS):
            hit = [i for i in days[d] if (etf["t"][i].hour, etf["t"][i].minute) == (hh, mm)]
            if not hit or etf["t"][hit[0]] not in at:
                continue
            k = at[etf["t"][hit[0]]]
            if etf["t"][hit[0]] + datetime.timedelta(minutes=5) > now or last[d] <= k:
                continue
            out.append((d, s, hit[0], k, (idx["c"][last[d]] / idx["c"][k] - 1) * 100, final))
    return out


def tally(calls):
    """calls: [(day, slot, state, ret)] -> per slot: [a, b, c, d, {day: [sum, n]}], following the state."""
    per = [[0, 0, 0, 0, {}] for _ in range(4)]
    for d, s, st, r in calls:
        if not st or r == 0:
            continue
        x = per[s]
        if st > 0:
            x[0 if r > 0 else 1] += 1
        else:
            x[2 if r > 0 else 3] += 1
        e = x[4].setdefault(d, [0.0, 0])
        e[0] += st * r
        e[1] += 1
    return per


def metrics(per, subset, direction=1):
    a = b = c = d = 0
    days = {}
    for s in subset:
        x = per[s]
        a, b, c, d = a + x[0], b + x[1], c + x[2], d + x[3]
        for day, (sm, n) in x[4].items():
            e = days.setdefault(day, [0.0, 0])
            e[0] += sm
            e[1] += n
    n = a + b + c + d
    if not n:
        return {"calls": 0, "days": 0, "balanced": None, "t": None, "ratio": None}
    up = a / (a + c) if a + c else 0.5            # up days called up
    dn = d / (b + d) if b + d else 0.5            # down days called down
    bal = (up + dn) / 2
    hits = a + d
    if direction < 0:
        bal, hits = 1 - bal, b + c
    means = [direction * sm / k for sm, k in days.values()]
    m = sum(means) / len(means)
    sd = math.sqrt(sum((x - m) ** 2 for x in means) / (len(means) - 1)) if len(means) > 1 else 0.0
    t = m / (sd / math.sqrt(len(means))) if sd > 0 else None
    return {"calls": n, "days": len(means), "balanced": round(bal, 4), "ratio": round(hits / n, 4),
            "t": round(t, 2) if t is not None else None, "mean_ret": round(m, 4)}


def trade_pnl(points, st_of, subset, direction, idx, lot=paper.LOT, costs=None):
    """One trade a day: the first call among the subset's times, in at the index close of that bar, out
    at the day's last bar. Net points after costs, summed, and the number of trades."""
    first = {}
    for p in points:
        d, s, i, k, r, final = p
        if s in subset and st_of[i] and d not in first:
            first[d] = (k, st_of[i] * direction, r)
    net, n = 0.0, 0
    for d, (k, side, r) in first.items():
        e = idx["c"][k]
        x = e * (1 + r / 100.0)
        net += side * (x - e) - paper.round_trip(e, x, lot, side, costs)["total"] / lot
        n += 1
    return round(net, 1), n


# ---------------------------------------------------------------- the search

def search(etf, idx, now=None, families=None, log=None):
    now = now or datetime.datetime.now(IST)
    t0 = time.time()
    ctx = Ctx(etf)
    pts = decision_points(etf, idx, now)
    hist = [p for p in pts if p[5]]
    live = [p for p in pts if not p[5]]
    days = sorted({p[0] for p in hist})
    if len(days) < 20:
        raise nifty.DataError("only %d finished days of 5-minute bars; need 20" % len(days))
    cut_day = days[int(len(days) * SPLIT)]
    train = [p for p in hist if p[0] < cut_day]
    test = [p for p in hist if p[0] >= cut_day]
    need = sorted({p[2] for p in pts})
    G = grid()
    trials = 0
    out = {}
    for fam in (families or list(G)):
        best = None
        default_st = {i: state_at(ctx, fam, DEFAULTS[fam], i) for i in need}
        for params in G[fam]:
            st = {i: state_at(ctx, fam, params, i) for i in need}
            ptr = tally([(p[0], p[1], st[p[2]], p[4]) for p in train])
            for sub in SUBSETS:
                m = metrics(ptr, sub, 1)
                trials += 2                              # followed and faded: the fade mirrors the follow
                if m["days"] < 15 or m["t"] is None:
                    continue
                direction = 1 if m["t"] >= 0 else -1
                score = abs(m["t"])
                if best is None or score > best[0]:
                    best = (score, params, sub, direction, st)
        if best is None:
            continue
        score, params, sub, direction, st = best
        pte = tally([(p[0], p[1], st[p[2]], p[4]) for p in test])
        ptr = tally([(p[0], p[1], st[p[2]], p[4]) for p in train])
        dte = tally([(p[0], p[1], default_st[p[2]], p[4]) for p in test])
        dtr = tally([(p[0], p[1], default_st[p[2]], p[4]) for p in train])
        all4 = (0, 1, 2, 3)
        pick = {"params": params, "times": ["%02d:%02d" % DECISIONS[s] for s in sub], "subset": list(sub),
                "direction": "follow" if direction > 0 else "fade", "train": metrics(ptr, sub, direction),
                "test": metrics(pte, sub, direction)}
        pick["test"]["net_pts"], pick["test"]["trades"] = trade_pnl(test, st, sub, direction, idx)
        dflt = {"params": DEFAULTS[fam], "times": ["%02d:%02d" % x for x in DECISIONS], "direction": "follow",
                "train": metrics(dtr, all4, 1), "test": metrics(dte, all4, 1)}
        dflt["test"]["net_pts"], dflt["test"]["trades"] = trade_pnl(test, default_st, all4, 1, idx)
        T = pick["test"]
        reasons = []
        if (T["t"] or 0) < ADOPT["t"]:
            reasons.append("unseen t %s is below %s" % (T["t"], ADOPT["t"]))
        if (T["balanced"] or 0) < ADOPT["balanced"]:
            reasons.append("unseen balanced accuracy %s is below %s" % (T["balanced"], ADOPT["balanced"]))
        if T["calls"] < ADOPT["calls"] or T["days"] < ADOPT["days"]:
            reasons.append("only %d calls on %d unseen days" % (T["calls"], T["days"]))
        if T["net_pts"] <= 0:
            reasons.append("loses %.1f points after costs on unseen days" % -T["net_pts"])
        if T["net_pts"] <= dflt["test"]["net_pts"]:
            reasons.append("does not beat the usual setting after costs")
        pick["adopt"], pick["reasons"] = not reasons, reasons
        today = []
        for p in live + [p for p in hist if p[0] == now.date()]:
            for who, s_ in (("usual", default_st), ("pick", st)):
                if who == "pick" and p[1] not in sub:
                    continue
                call = s_[p[2]] * (direction if who == "pick" else 1)
                if call:
                    today.append({"who": who, "time": "%02d:%02d" % DECISIONS[p[1]], "call": call, "move_pct": round(p[4], 3),
                                  "right": (call > 0) == (p[4] > 0) if p[4] else None, "final": p[5]})
        out[fam] = {"name": NAMES[fam], "settings": len(G[fam]), "pick": pick, "usual": dflt, "today": today}
        if log:
            log("%-24s best of %d: %s" % (NAMES[fam], len(G[fam]) * len(SUBSETS) * 2, key_of(fam, params)))
    return {"as_of": now.strftime("%Y-%m-%d %H:%M"), "trials": trials, "families": out,
            "train": [days[0].isoformat(), (cut_day - datetime.timedelta(days=1)).isoformat()],
            "test": [cut_day.isoformat(), days[-1].isoformat()], "days": len(days),
            "today_points": len(live), "seconds": round(time.time() - t0, 1), "rule": ADOPT}


# ---------------------------------------------------------------- state files, the paper test hook

def tuned_path(folder):
    return os.path.join(folder, *STATE, "tuned_params.json")


def load_tuned(folder):
    try:
        with open(tuned_path(folder), encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {"adopted": []}
    except (OSError, ValueError):
        return {"adopted": []}


def _write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1)
    os.replace(tmp, path)


def adopt(folder, res, now):
    """Write newly adopted picks to tuned_params.json (kept, never edited); they start the next day."""
    doc = load_tuned(folder)
    have = {a["key"] for a in doc.get("adopted", [])}
    new = []
    for fam, x in res["families"].items():
        p = x["pick"]
        if not p["adopt"]:
            continue
        k = key_of(fam, p["params"]) + "@" + "".join(map(str, p["subset"])) + p["direction"][0]
        if k in have:
            continue
        rid = "tuned_" + hashlib.sha1(k.encode()).hexdigest()[:8]
        entry = {"id": rid, "key": k, "family": fam, "name": "%s (tuned)" % NAMES[fam], "params": p["params"],
                 "subset": p["subset"], "direction": 1 if p["direction"] == "follow" else -1,
                 "adopted_at": now.strftime("%Y-%m-%d %H:%M"), "starts": (now.date() + datetime.timedelta(days=1)).isoformat(),
                 "train": p["train"], "test": p["test"]}
        doc.setdefault("adopted", []).append(entry)
        new.append(entry)
    if new:
        _write(tuned_path(folder), doc)
    return new


def record(folder, res, new):
    path = os.path.join(folder, *STATE, "tuning.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        doc = {}
    day = res["as_of"][:10]
    runs = [r for r in doc.get("runs", []) if r.get("as_of", "")[:10] == day]
    runs.append({"as_of": res["as_of"], "trials": res["trials"], "seconds": res["seconds"],
                 "adopted": [e["name"] for e in new],
                 "best": {f: {"key": key_of(f, x["pick"]["params"]), "test_t": x["pick"]["test"]["t"],
                              "test_bal": x["pick"]["test"]["balanced"], "adopt": x["pick"]["adopt"]}
                          for f, x in res["families"].items()}})
    _write(path, {"latest": res, "runs": runs})


# ---------------------------------------------------------------- dummy trades: usual vs tuned, every family

DUMMY_START = datetime.date(2026, 12, 2)


def dummy_path(folder):
    return os.path.join(folder, *STATE, "dummy_trades.json")


def book_stats(trades):
    cl = [t for t in trades if t["status"] == "closed"]
    n = len(cl)
    if not n:
        return {"n": 0}
    wins = sum(1 for t in cl if t["net_pts"] > 0)
    right = sum(1 for t in cl if t["right"])
    lo, hi = ind.wilson(right, n)
    xs = [t["net_pts"] for t in cl]
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    return {"n": n, "wins": wins, "right": right, "accuracy": round(right / n, 4),
            "acc_low": round(lo, 4), "acc_high": round(hi, 4), "net_pts": round(sum(xs), 1),
            "avg_pts": round(m, 2), "t": round(m / (sd / math.sqrt(n)), 2) if n > 1 and sd > 0 else None}


def dummy_update(folder, res, etf, idx, now, start=DUMMY_START, vix=None):
    """Two dummy books per family: the usual setting, and the tuned pick frozen at the day's first search
    (its pick uses finished days only). Each takes the first call of the day at its decision times, one
    lot, in at that 5-minute bar's NIFTY close, out at the day's close; net of costs. Right = the close is
    on the call's side. Kept in trader/state/dummy_trades.json; finished days are never rewritten."""
    path = dummy_path(folder)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        doc = {}
    doc.setdefault("start", start.isoformat())
    picks, trades = doc.setdefault("picks", {}), doc.setdefault("trades", {})
    today = now.date().isoformat()
    if today not in picks and now.date() >= start and res.get("families"):
        picks[today] = {f: {"params": x["pick"]["params"], "subset": x["pick"]["subset"],
                            "direction": 1 if x["pick"]["direction"] == "follow" else -1, "frozen_at": now.strftime("%H:%M")}
                        for f, x in res["families"].items()}
    ctx = Ctx(etf)
    pts = [p for p in decision_points(etf, idx, now) if p[0].isoformat() >= doc["start"]]
    by_day = {}
    for p in pts:
        by_day.setdefault(p[0].isoformat(), []).append(p)
    for day, ps in by_day.items():
        if day < today and all(t.get("status") == "closed" for t in trades.get(day, {}).values()) and trades.get(day):
            continue                                     # a finished day stays as it was recorded
        books = {}
        for fam in DEFAULTS:
            specs = [("usual", DEFAULTS[fam], (0, 1, 2, 3), 1)]
            pk = (picks.get(day) or {}).get(fam)
            if pk:
                specs.append(("tuned", pk["params"], tuple(pk["subset"]), pk["direction"]))
            for book, params, subset, direction in specs:
                for d, s, i, k, r, final in sorted(ps, key=lambda p: p[1]):
                    if s not in subset:
                        continue
                    call = state_at(ctx, fam, params, i) * direction
                    if not call:
                        continue
                    e = idx["c"][k]
                    x = e * (1 + r / 100.0)
                    gross = call * (x - e)
                    cost = paper.round_trip(e, x, paper.LOT, call)["total"] / paper.LOT
                    books[fam + ":" + book] = {"family": fam, "book": book, "time": "%02d:%02d" % DECISIONS[s], "side": call,
                                               "entry": round(e, 2), "exit": round(x, 2), "gross_pts": round(gross, 2),
                                               "net_pts": round(gross - cost, 2), "right": (call > 0) == (r > 0) if r else False,
                                               "status": "closed" if final else "open",
                                               "option": optbook.trade(idx, vix, k, call, now)}
                    break
        trades[day] = books
    out = {"start": doc["start"], "books": {}}
    for fam in DEFAULTS:
        for book in ("usual", "tuned"):
            k = fam + ":" + book
            ts = [dict(t, date=day) for day, bs in sorted(trades.items()) for kk, t in bs.items() if kk == k]
            out["books"][k] = {"family": fam, "name": NAMES[fam], "book": book, "stats": book_stats(ts),
                               "option_stats": optbook.stats([t["option"] for t in ts if t.get("option")]),
                               "today": next((t for t in ts if t["date"] == today), None),
                               "pick": (picks.get(today) or {}).get(fam) if book == "tuned" else {"params": DEFAULTS[fam]}}
    doc["summary"] = out
    _write(path, doc)
    return out


class Bars(study.Store):
    SPEC = dict(study.Store.SPEC, **{"5m60": ("60d", "5m", 60)})


def cycle(store, folder, now=None, log=print):
    now = now or datetime.datetime.now(IST)
    got = store.bars([("NIFTYBEES", "5m60"), ("^NSEI", "5m60"), ("^INDIAVIX", "5m60")])
    etf, idx = got.get(("NIFTYBEES", "5m60")), got.get(("^NSEI", "5m60"))
    if not etf or not idx:
        raise nifty.DataError("no 5-minute NIFTY / NIFTYBEES bars from Yahoo")
    res = search(etf, idx, now, log=None)
    vix = got.get(("^INDIAVIX", "5m60"))
    new = adopt(folder, res, now) if folder else []
    if folder:
        res["dummy"] = dummy_update(folder, res, etf, idx, now, vix=vix)
        record(folder, res, new)
    log("[%s] %d trials in %.0f s; adopted: %s" % (res["as_of"], res["trials"], res["seconds"],
                                                    ", ".join(e["name"] for e in new) or "none"))
    return res, new


def _until(when, sleep):
    """Wait until the wall-clock time `when`, in steps of at most 30 s, so a laptop that sleeps (which
    stops a single long sleep's clock) still wakes on time."""
    while True:
        left = (when - datetime.datetime.now(IST)).total_seconds()
        if left <= 0:
            return
        sleep(min(30.0, max(0.5, left)))


def watch(folder, log=print, sleep=time.sleep, every=EVERY):
    """A search now, then every `every` seconds (30 minutes unless set) through the session, and a last
    one after the close. Each search takes a few seconds; the bars are fetched fresh at most once a minute."""
    every = max(60, int(every))
    store = Bars(True)
    while True:
        now = datetime.datetime.now(IST)
        if now.weekday() >= 5:
            log("NSE is shut today (weekend): one search on the last sessions, then done.")
            cycle(store, folder, now, log)
            return
        if now.time() < datetime.time(9, 15):
            log("[%s] before the open: a search on the last sessions now, the next at 09:16." % now.strftime("%H:%M"))
            cycle(store, folder, now, log)
            _until(datetime.datetime.combine(now.date(), datetime.time(9, 16), IST), sleep)
            continue
        try:
            cycle(store, folder, now, log)
        except (nifty.DataError, OSError, ValueError) as e:
            log("[%s] skipped: %s" % (now.strftime("%H:%M"), e))
        if now.time() >= CLOSE_RUN:
            log("Session over: final search done.")
            return
        nxt = now + datetime.timedelta(seconds=every)
        close = datetime.datetime.combine(now.date(), CLOSE_RUN, IST)
        _until(min(nxt, close), sleep)


# ---------------------------------------------------------------- output

def render(res):
    pc = lambda x: "-" if x is None else "%.1f%%" % (x * 100)
    out = ["%s trials on %d days of 5-minute NIFTY: picked on %s to %s, judged on %s to %s (%.0f s)." % (
        "{:,}".format(res["trials"]), res["days"], res["train"][0], res["train"][1], res["test"][0], res["test"][1], res["seconds"]), ""]
    out.append("%-24s %-38s %-7s %-22s %8s %6s %8s | %8s %6s %8s  %s" % ("Family", "Pick (setting)", "Dir", "Times", "Bal", "t", "Net pts",
                                                                       "Usual", "t", "Net pts", "Adopt"))
    for fam, x in res["families"].items():
        p, u = x["pick"], x["usual"]
        out.append("%-24s %-38s %-7s %-22s %8s %6s %8s | %8s %6s %8s  %s" % (
            x["name"], ",".join("%s=%s" % kv for kv in sorted(p["params"].items()))[:38], p["direction"], " ".join(p["times"]),
            pc(p["test"]["balanced"]), p["test"]["t"], p["test"]["net_pts"], pc(u["test"]["balanced"]), u["test"]["t"],
            u["test"]["net_pts"], "YES" if p["adopt"] else "no"))
    out.append("")
    for fam, x in res["families"].items():
        if not x["pick"]["adopt"]:
            out.append("  %s: not adopted, %s." % (x["name"], "; ".join(x["pick"]["reasons"])))
    live = [(x["name"], t) for x in res["families"].values() for t in x["today"]]
    if live:
        out += ["", "Today so far:"]
        for name, t in live:
            out.append("  %-24s %-5s %s %s, NIFTY %+.2f%% since%s: %s" % (
                name, t["who"], t["time"], "UP" if t["call"] > 0 else "DOWN", t["move_pct"], "" if not t["final"] else " (to the close)",
                "right" if t["right"] else "wrong" if t["right"] is False else "flat"))
    out.append("Balanced accuracy and t are on the unseen days only. Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score and tune NIFTY's 5-minute indicators, 100,000 trials at a time.")
    ap.add_argument("cmd", nargs="?", default="run", choices=("run", "watch"))
    ap.add_argument("--every", type=int, default=EVERY, help="watch: seconds between searches (default 1800, at least 60)")
    ap.add_argument("--folder", default=None, help="the project folder that holds trader/ (writes the results there)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    log = lambda s: print(s, flush=True)
    try:
        if a.cmd == "watch":
            watch(a.folder or ".", log, every=a.every)
            return 0
        res, _ = cycle(Bars(True), a.folder, log=lambda s: None)
    except (nifty.DataError, OSError, ValueError) as e:
        print("tune.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=1) if a.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
