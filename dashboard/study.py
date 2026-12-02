#!/usr/bin/env python3
"""Which indicator has actually called NIFTY's next move? Every common indicator, replayed on ten years
of NIFTY sessions and sixty days of 5-minute bars, scored the same way, ranked on data it was not tuned on.

    python3 dashboard/study.py                 # the ranking, with today's reading of every indicator
    python3 dashboard/study.py --json

How a rule is scored. Each rule turns an indicator into a state on every bar: +1 (up), -1 (down) or 0
(no call). On daily bars the call is checked against the close 1 and 2 sessions later; on 5-minute bars,
at four decision times (09:45, 10:30, 12:00, 13:30), against that day's close.
  ratio      calls in the right direction / calls, with its 95% Wilson interval
  base       the share of the more common direction over the same bars: what always guessing scores
  spread     mean next return after an up call minus after a down call, in %, with Welch's t
Walk-forward: the first 60% of the bars decide each rule's direction (follow it, or fade it when it
was right less than half the time); the last 40%, which it never saw, is the score that ranks it. A rule
has an edge only when the low end of its unseen interval clears both 50% and its base rate.
Twenty-odd rules on one market will throw up a lucky one; that is why the ranking is out of sample and
the bar is the interval's low end, not the point estimate. Rule-based study, not financial advice.

What cannot be replayed here: PCR, open interest, OI change, max pain and the Greeks need daily
option-chain history, which no free source gives a script; they are shown live (dashboard/options.py).
ATR has no direction by design: it is scored for what it does, sizing the next day's range.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("study_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ind = _load("indicators")
nifty = _load("nifty")
IST = nifty.IST
SPLIT = 0.6
MIN_TEST = 40
DECISIONS = ((9, 45), (10, 30), (12, 0), (13, 30))


# ---------------------------------------------------------------- the rules

def daily_rules(b, vix=None, etf=None):
    """{rule id: (group, plain text, [state per bar])} for daily bars b (columns t o h l c v)."""
    h, l, c, v = b["h"], b["l"], b["c"], b["v"]
    n = len(c)
    e9, e20, e50, e200 = ind.ema(c, 9), ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200)
    rsi = ind.rsi_series(c, 14)
    mline, msig, mhist = ind.macd(c)
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    _, st = ind.supertrend(h, l, c, 10, 3.0)
    sk, sd = ind.stochastic(h, l, c)
    _, bu, bl, pb, bw = ind.bollinger(c, 20, 2.0)
    bw_lo = ind.rolling_min([x if x is not None else 9e9 for x in bw], 120)
    vol = v if any(v) else (etf or [0] * n)
    vr = ind.volume_ratio(vol, 20)
    ob = ind.obv(c, vol)
    ob20 = ind.ema(ob, 20)
    cr = ind.crosses(e9, e20)

    def st_(f):
        out = []
        for i in range(n):
            try:
                out.append(f(i))
            except (TypeError, ValueError, ZeroDivisionError, IndexError):   # warming up: no call
                out.append(0)
        return out
    sgn = lambda x: 1 if x > 0 else -1 if x < 0 else 0
    R = {
        "ema9_20": ("Trend", "EMA 9 above EMA 20", st_(lambda i: sgn(e9[i] - e20[i]))),
        "ema9_20_cross": ("Trend", "EMA 9 crosses EMA 20 (the day of the cross)", cr),
        "px_ema20": ("Trend", "Close above EMA 20", st_(lambda i: sgn(c[i] - e20[i]))),
        "px_ema50": ("Trend", "Close above EMA 50", st_(lambda i: sgn(c[i] - e50[i]))),
        "px_ema200": ("Trend", "Close above EMA 200", st_(lambda i: sgn(c[i] - e200[i]))),
        "ema_stack": ("Trend", "EMA 20 > 50 > 200 (or the reverse)", st_(lambda i: 1 if e20[i] > e50[i] > e200[i] else -1 if e20[i] < e50[i] < e200[i] else 0)),
        "adx_di": ("Trend", "ADX above 25, direction from +DI / -DI", st_(lambda i: sgn(pdi[i] - mdi[i]) if adx[i] > 25 else 0)),
        "supertrend": ("Trend", "Supertrend (10, 3) green or red", st_(lambda i: st[i] or 0)),
        "rsi50": ("Momentum", "RSI(14) above or below 50", st_(lambda i: sgn(rsi[i] - 50))),
        "rsi_7030": ("Momentum", "RSI(14) above 70: down; below 30: up", st_(lambda i: -1 if rsi[i] > 70 else 1 if rsi[i] < 30 else 0)),
        "macd": ("Momentum", "MACD above its signal line", st_(lambda i: sgn(mline[i] - msig[i]))),
        "macd_hist": ("Momentum", "MACD histogram rising or falling", st_(lambda i: sgn(mhist[i] - mhist[i - 1]) if i else 0)),
        "stoch": ("Momentum", "Stochastic %K above %D", st_(lambda i: sgn(sk[i] - sd[i]))),
        "stoch_8020": ("Momentum", "Stochastic above 80: down; below 20: up", st_(lambda i: -1 if sk[i] > 80 else 1 if sk[i] < 20 else 0)),
        "bb_band": ("Volatility", "Close outside a Bollinger band: back toward the middle", st_(lambda i: -1 if c[i] > bu[i] else 1 if c[i] < bl[i] else 0)),
        "bb_squeeze": ("Volatility", "Bollinger squeeze (6-month narrowest) then a close outside", st_(lambda i: (1 if c[i] > bu[i] else -1 if c[i] < bl[i] else 0) if i >= 5 and min(bw[i - 5:i + 1]) <= bw_lo[i] * 1.05 else 0)),
        "volume": ("Volume", "Day's direction on volume above its previous 20-day average", st_(lambda i: sgn(c[i] - c[i - 1]) if vr[i] > 1 else 0)),
        "obv": ("Volume", "OBV above its 20-day EMA", st_(lambda i: sgn(ob[i] - ob20[i]))),
        "day": ("Price", "Today's direction (yesterday's move repeats)", st_(lambda i: sgn(c[i] - c[i - 1]) if i else 0)),
    }
    if vix:
        R["vix"] = ("India VIX", "India VIX up over 5%: down; down over 5%: up",
                    st_(lambda i: -1 if vix[i] / vix[i - 1] > 1.05 else 1 if vix[i] / vix[i - 1] < 0.95 else 0))
        v20x = ind.sma([x or 0 for x in vix], 20)
        R["vix_level"] = ("India VIX", "India VIX above its 20-day average: down", st_(lambda i: -sgn(vix[i] - v20x[i])))
    R["setup"] = ("Combination", "The recommended setup: EMA 9 > 20, RSI > 50, ADX > 20, volume above average",
                  st_(lambda i: (1 if e9[i] > e20[i] and rsi[i] > 50 else -1 if e9[i] < e20[i] and rsi[i] < 50 else 0)
                      if adx[i] > 20 and vr[i] > 1 else 0))
    R["vote"] = ("Combination", "Majority of EMA 9/20, Supertrend, MACD, RSI 50, OBV",
                 st_(lambda i: sgn(sum(R[k][2][i] for k in ("ema9_20", "supertrend", "macd", "rsi50", "obv")))))
    return R


def intraday_rules(b, or_bars=3, label="5-minute"):
    """{rule id: (group, text, [state per bar])} for intraday bars; b is NIFTYBEES (it has volume).
    or_bars: how many bars make the opening range (3 five-minute bars = 15 minutes; 1 hourly bar = 60)."""
    h, l, c, v = b["h"], b["l"], b["c"], b["v"]
    n = len(c)
    days = {}
    for i, t in enumerate(b["t"]):
        days.setdefault(t.date(), []).append(i)
    vw = [None] * n
    orh, orl = [None] * n, [None] * n
    for d, ids in days.items():
        part = ind.vwap([h[i] for i in ids], [l[i] for i in ids], [c[i] for i in ids], [v[i] for i in ids])
        hi = lo = None
        for k, i in enumerate(ids):
            vw[i] = part[k]
            if k < or_bars:
                hi = h[i] if hi is None else max(hi, h[i])
                lo = l[i] if lo is None else min(lo, l[i])
            else:
                orh[i], orl[i] = hi, lo
    e9, e20 = ind.ema(c, 9), ind.ema(c, 20)
    rsi = ind.rsi_series(c, 14)
    mline, msig, _ = ind.macd(c)
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    _, st = ind.supertrend(h, l, c, 10, 3.0)
    vr = ind.volume_ratio(v, 20)
    sgn = lambda x: 1 if x > 0 else -1 if x < 0 else 0

    def st_(f):
        out = []
        for i in range(n):
            try:
                out.append(f(i))
            except (TypeError, ValueError, ZeroDivisionError, IndexError):
                out.append(0)
        return out
    rng = "%d-minute" % (or_bars * (5 if label == "5-minute" else 60))
    R = {
        "vwap": ("Intraday", "Price above session VWAP (%s)" % label, st_(lambda i: sgn(c[i] - vw[i]))),
        "orb": ("Intraday", "Outside the %s opening range" % rng, st_(lambda i: 1 if c[i] > orh[i] else -1 if c[i] < orl[i] else 0)),
        "ema9_20": ("Intraday", "EMA 9 above EMA 20 (%s)" % label, st_(lambda i: sgn(e9[i] - e20[i]))),
        "rsi50": ("Intraday", "RSI(14) above 50 (%s)" % label, st_(lambda i: sgn(rsi[i] - 50))),
        "macd": ("Intraday", "MACD above signal (%s)" % label, st_(lambda i: sgn(mline[i] - msig[i]))),
        "supertrend": ("Intraday", "Supertrend (10, 3) (%s)" % label, st_(lambda i: st[i] or 0)),
        "adx_di": ("Intraday", "ADX above 25, +DI vs -DI (%s)" % label, st_(lambda i: sgn(pdi[i] - mdi[i]) if adx[i] > 25 else 0)),
        "setup": ("Intraday", "The recommended setup (%s): above VWAP, EMA 9 > 20, RSI > 50, ADX > 20, volume up" % label,
                  st_(lambda i: (1 if c[i] > vw[i] and e9[i] > e20[i] and rsi[i] > 50 else
                                 -1 if c[i] < vw[i] and e9[i] < e20[i] and rsi[i] < 50 else 0) if adx[i] > 20 and vr[i] > 1 else 0)),
    }
    return R, days


# ---------------------------------------------------------------- scoring

def _ratio(h, n):
    lo, hi = ind.wilson(h, n)
    return {"hits": h, "n": n, "ratio": round(h / n, 4) if n else None,
            "low": round(lo, 4) if lo is not None else None, "high": round(hi, 4) if hi is not None else None}


def score(states, rets, idx, direction=1, cluster=None):
    """Calls over the bars idx: states[i] * direction against rets[i] (the forward return, % or None).
    cluster[i] (a day) groups calls that are not independent: then t is computed over the clusters (the
    mean signed return per day), not over the calls, so four calls on one day count as one sample."""
    hits = n = ups = seen = 0
    tp = fn = tn = fp = 0                       # for balanced accuracy over the called bars
    up_w, dn_w = ind.Welford(), ind.Welford()
    per = {}
    for i in idx:
        r = rets[i]
        if r is None or r == 0:
            continue
        seen += 1
        ups += r > 0
        s = states[i] * direction
        if not s:
            continue
        n += 1
        hits += (s > 0) == (r > 0)
        if r > 0:
            tp += s > 0
            fn += s < 0
        else:
            tn += s < 0
            fp += s > 0
        (up_w if s > 0 else dn_w).push(r)
        if cluster is not None:
            per.setdefault(cluster[i], []).append((1 if s > 0 else -1) * r)
    out = _ratio(hits, n)
    # balanced accuracy: the mean of the share of up days called up and down days called down. A rule
    # that always says "up" in a rising market scores 50% here however high its hit ratio looks.
    out["balanced"] = round(((tp / (tp + fn)) if tp + fn else 0.5) / 2 + ((tn / (tn + fp)) if tn + fp else 0.5) / 2, 4) if n else None
    out["base"] = round(max(ups, seen - ups) / seen, 4) if seen else None
    out["coverage"] = round(n / seen, 3) if seen else None
    if up_w.n and dn_w.n:
        out["spread"] = round(up_w.mean - dn_w.mean, 4)
        se = math.sqrt(up_w.var / up_w.n + dn_w.var / dn_w.n) if up_w.n > 1 and dn_w.n > 1 else 0
        out["t"] = round(out["spread"] / se, 2) if se else None
    else:
        out["spread"] = out["t"] = None
    if cluster is not None:
        w = ind.Welford()
        for xs in per.values():
            w.push(sum(xs) / len(xs))
        out["clusters"] = w.n
        out["t"] = round(w.mean / (w.std / math.sqrt(w.n)), 2) if w.n > 2 and w.std > 0 else None
    return out


def walk_forward(states, rets, valid, split=SPLIT, cluster=None):
    """Direction from the first part (follow the rule if the returns after its up calls beat those after
    its down calls, else fade it), score on the rest. Edge: on the unseen part the spread is significant
    (Welch t of 2 or more, about 95%) and balanced accuracy is above 52%."""
    cut = int(len(valid) * split)
    train, test = valid[:cut], valid[cut:]
    tr = score(states, rets, train, 1, cluster)
    ref = tr["spread"] if tr["spread"] is not None else ((tr["ratio"] or 0.5) - 0.5)
    d = 1 if ref >= 0 else -1
    te = score(states, rets, test, d, cluster)
    edge = bool(te["n"] >= MIN_TEST and (te["t"] or 0) >= 2.0 and (te["balanced"] or 0) > 0.52)
    return {"dir": d, "train": score(states, rets, train, d, cluster), "test": te, "edge": edge,
            "split": None}


def forward(c, h):
    return [((c[i + h] / c[i] - 1) * 100 if i + h < len(c) else None) for i in range(len(c))]


def study_daily(b, vix_b=None, etf_b=None, warm=210):
    """Every daily rule, at 1 and 2 sessions, full sample and walk-forward."""
    dates = [t.date() for t in b["t"]]
    vix = None
    if vix_b:
        vm = {t.date(): x for t, x in zip(vix_b["t"], vix_b["c"])}
        vix, last = [], None
        for d in dates:
            last = vm.get(d, last)
            vix.append(last)
    etf = None
    if etf_b and not any(b["v"]):
        em = {t.date(): x for t, x in zip(etf_b["t"], etf_b["v"])}
        etf = [em.get(d, 0.0) for d in dates]
    rules = daily_rules(b, vix, etf)
    valid = list(range(warm, len(b["c"])))
    out = []
    for h in (1, 2):
        rets = forward(b["c"], h)
        idx = [i for i in valid if rets[i] is not None]
        for rid, (group, text, states) in rules.items():
            wf = walk_forward(states, rets, idx)
            out.append({"id": rid, "group": group, "text": text, "horizon": "%dd" % h,
                        "all": score(states, rets, idx, 1), **wf, "now": states[-1] * wf["dir"],
                        "raw_now": states[-1]})
    cut = idx[int(len(idx) * SPLIT)] if idx else None
    return out, (dates[warm].isoformat(), dates[cut].isoformat() if cut is not None else None, dates[-1].isoformat()), rules


def study_intraday(b, or_bars=3, label="5-minute", decisions=DECISIONS, prefix="i_", px=None):
    """Each intraday rule at the decision times (at the close of the bar that starts then), against the
    day's close. The signal reads b (NIFTYBEES, for its volume); the outcome is NIFTY's own move from px
    (the index bars, matched by time) when given. Scoring the ETF's own price instead flatters fade rules:
    NIFTYBEES drifts from the index intraday and drifts back, a move no NIFTY trade can capture."""
    rules, days = intraday_rules(b, or_bars, label)
    at_px, px_day = {}, {}
    if px:
        for k, t in enumerate(px["t"]):
            at_px[t] = k
            px_day[t.date()] = k                # the last index bar of each day
    pts = []                                    # (bar index, return to the close %)
    for d, ids in sorted(days.items()):
        close = b["c"][ids[-1]]
        for hh, mm in decisions:
            at = [i for i in ids if (b["t"][i].hour, b["t"][i].minute) <= (hh, mm)]
            if at and at[-1] != ids[-1]:
                i = at[-1]
                if px:
                    k = at_px.get(b["t"][i])
                    if k is None or d not in px_day or px_day[d] <= k:
                        continue
                    pts.append((i, (px["c"][px_day[d]] / px["c"][k] - 1) * 100))
                else:
                    pts.append((i, (close / b["c"][i] - 1) * 100))
    rets = [None] * len(b["c"])
    for i, r in pts:
        rets[i] = r
    idx = [i for i, _ in pts]
    day = [t.date() for t in b["t"]]
    out = []
    for rid, (group, text, states) in rules.items():
        wf = walk_forward(states, rets, idx, cluster=day)
        out.append({"id": prefix + rid, "group": group, "text": text, "horizon": "to close",
                    "all": score(states, rets, idx, 1, day), **wf, "now": states[-1] * wf["dir"], "raw_now": states[-1]})
    return out, (b["t"][0].date().isoformat(), b["t"][-1].date().isoformat(), len(days), len(idx))


def atr_calibration(b):
    """How well ATR(14) sizes the next session: the share of days whose move stayed inside 0.5x, 1x, 1.5x."""
    a = ind.atr_series(b["h"], b["l"], b["c"], 14)
    inside = {0.5: 0, 1.0: 0, 1.5: 0}
    n = 0
    for i in range(20, len(b["c"]) - 1):
        if a[i] is None:
            continue
        n += 1
        mv = abs(b["c"][i + 1] - b["c"][i])
        for k in inside:
            inside[k] += mv <= k * a[i]
    return {"n": n, "inside": {str(k): round(v / n, 3) for k, v in inside.items()} if n else {},
            "atr": round(a[-1], 2) if a[-1] else None,
            "atr_pct": round(a[-1] / b["c"][-1] * 100, 2) if a[-1] else None}


def breadth_study(got, syms, nb):
    """The advance-decline ratio of the 50 constituents (one year of their bars) as a next-day call."""
    maps = {}
    for s in syms:
        x = got.get((s, "1d"))
        if x:
            maps[s] = {t.date(): k for k, t in enumerate(x["t"])}
    dates = [t.date() for t in nb["t"]]
    st = [0] * len(dates)
    adr = [None] * len(dates)
    for i, d in enumerate(dates):
        up = dn = 0
        for s, m in maps.items():
            k = m.get(d)
            if k:
                x = got[(s, "1d")]["c"]
                up += x[k] > x[k - 1]
                dn += x[k] < x[k - 1]
        if up + dn:
            r = up / max(dn, 1)
            adr[i] = round(r, 2)
            st[i] = 1 if r > 1.5 else -1 if r < 1 / 1.5 else 0
    rets = forward(nb["c"], 1)
    idx = [i for i in range(len(dates)) if adr[i] is not None and rets[i] is not None]
    if len(idx) < 60:
        return None
    wf = walk_forward(st, rets, idx)
    return {"id": "adr", "group": "Breadth", "text": "Advance-decline ratio of the 50 above 1.5 or below 0.67",
            "horizon": "1d", "all": score(st, rets, idx, 1), **wf, "now": st[-1] * wf["dir"], "raw_now": st[-1],
            "adr_now": adr[-1], "short_history": True}


# ---------------------------------------------------------------- the whole study

def current(b, rules_daily):
    """Today's values, for the readout."""
    h, l, c = b["h"], b["l"], b["c"]
    e = {k: ind.ema(c, k)[-1] for k in (9, 20, 50, 200)}
    m, s, hist = ind.macd(c)
    a, p, mm = ind.adx(h, l, c)
    stl, std = ind.supertrend(h, l, c)
    k, d = ind.stochastic(h, l, c)
    mid, up, lo, pb, bw = ind.bollinger(c)
    r = lambda x, n=2: None if x is None else round(x, n)
    return {"close": r(c[-1]), "ema": {str(k2): r(v) for k2, v in e.items()}, "rsi": r(ind.rsi_series(c)[-1], 1),
            "macd": r(m[-1]), "macd_signal": r(s[-1]), "macd_hist": r(hist[-1]), "adx": r(a[-1], 1),
            "plus_di": r(p[-1], 1), "minus_di": r(mm[-1], 1), "supertrend": r(stl[-1]), "supertrend_dir": std[-1],
            "stoch_k": r(k[-1], 1), "stoch_d": r(d[-1], 1), "bb_upper": r(up[-1]), "bb_lower": r(lo[-1]),
            "bb_pctb": r(pb[-1], 3), "bb_width": r(bw[-1], 4),
            "states": {rid: st[-1] for rid, (_, _, st) in rules_daily.items()}}


def run(store, nifty_store=None, doc=None):
    """The study, from a Store of bars (nifty.Store-compatible)."""
    got = store.bars([("^NSEI", "10y"), ("^INDIAVIX", "10y"), ("NIFTYBEES", "10y"), ("NIFTYBEES", "5m60"),
                      ("NIFTYBEES", "1h730"), ("^NSEI", "5m60"), ("^NSEI", "1h730")])
    nb = got.get(("^NSEI", "10y"))
    if not nb:
        raise nifty.DataError("no NIFTY history from Yahoo")
    daily, span, rules = study_daily(nb, got.get(("^INDIAVIX", "10y")), got.get(("NIFTYBEES", "10y")))
    intra, ispan = (study_intraday(got[("NIFTYBEES", "5m60")], px=got.get(("^NSEI", "5m60")))
                    if got.get(("NIFTYBEES", "5m60")) else ([], None))
    hourly, hspan = (study_intraday(got[("NIFTYBEES", "1h730")], 1, "hourly", ((10, 15), (11, 15), (12, 15), (13, 15)), "h_",
                                    px=got.get(("^NSEI", "1h730")))
                     if got.get(("NIFTYBEES", "1h730")) else ([], None))
    extra = []
    if nifty_store is not None and doc is not None:
        syms = [s["symbol"] for s in doc["constituents"]]
        g2 = nifty_store.bars([(s, "1d") for s in syms] + [("^NSEI", "1d")])
        if g2.get(("^NSEI", "1d")):
            br = breadth_study(g2, syms, g2[("^NSEI", "1d")])
            if br:
                extra.append(br)
    rows = daily + extra + intra + hourly
    rank_key = lambda x: (x["test"]["t"] if x["test"]["t"] is not None else -9, x["test"]["balanced"] or 0)
    ranked = sorted([x for x in rows if x["test"]["n"] >= MIN_TEST], key=rank_key, reverse=True)
    best = ranked[0] if ranked else None
    live = None
    if best:
        hb = got.get(("NIFTYBEES", "1h730")) if best["id"].startswith("h_") else (
            got.get(("NIFTYBEES", "5m60")) if best["id"].startswith("i_") else nb)
        if hb:
            last_t = hb["t"][-1]
            intraday = best["id"].startswith(("h_", "i_"))
            window = ((10, 15), (13, 15)) if best["id"].startswith("h_") else ((9, 45), (13, 30))
            in_window = intraday and window[0] <= (last_t.hour, last_t.minute) <= window[1] and \
                last_t.date() == datetime.datetime.now(IST).date()
            call = best["now"]
            live = {"bar": last_t.strftime("%Y-%m-%d %H:%M"), "state": best["raw_now"], "call": call,
                    "direction": "DOWN" if call < 0 else "UP" if call > 0 else "NONE",
                    "active": bool(in_window) if intraday else True,
                    "window": "%02d:%02d-%02d:%02d IST bar starts" % (window[0] + window[1]) if intraday else "at the close",
                    "horizon": best["horizon"]}
    now_daily = [x for x in daily if x["horizon"] == "1d"]
    bull = sum(1 for x in now_daily if x["raw_now"] > 0)
    bear = sum(1 for x in now_daily if x["raw_now"] < 0)
    return {
        "as_of": datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M"),
        "span": {"from": span[0], "split": span[1], "to": span[2], "sessions": len(nb["c"])},
        "intraday_span": {"from": ispan[0], "to": ispan[1], "days": ispan[2], "decisions": ispan[3]} if ispan else None,
        "hourly_span": {"from": hspan[0], "to": hspan[1], "days": hspan[2], "decisions": hspan[3]} if hspan else None,
        "tested": len(rows), "lucky_expected": round(len(rows) * 0.025, 1),
        "rows": rows, "ranked": [x["id"] + ":" + x["horizon"] for x in ranked],
        "best": best, "edges": [x for x in ranked if x["edge"]], "live": live,
        "readout": current(nb, rules), "tally": {"bullish": bull, "bearish": bear, "neutral": len(now_daily) - bull - bear},
        "atr": atr_calibration(nb),
        "not_replayable": ["PCR", "Open interest", "OI change", "Max pain", "Option Greeks"],
    }


class Store(object):
    """Bars with a long time-to-live (the study only changes once a day)."""
    SPEC = {"10y": ("10y", "1d", 6 * 3600), "5m60": ("60d", "5m", 1800), "1h730": ("730d", "1h", 3 * 3600)}

    def __init__(self, enabled=True, get=None):
        self.enabled, self.get_text, self.cache = enabled, get, {}

    def bars(self, items):
        now, out = time.time(), {}
        for it in items:
            hit = self.cache.get(it)
            if hit and now - hit[0] < self.SPEC[it[1]][2]:
                out[it] = hit[1]
                continue
            if not self.enabled:
                continue
            rng, iv, _ = self.SPEC[it[1]]
            try:
                b = nifty.chart(it[0], rng, iv, get=self.get_text)
            except Exception:
                b = None
            if b:
                self.cache[it] = (now, b)
            out[it] = b
        return out


def render(res):
    sp = res["span"]
    out = ["NIFTY indicator study: %s to %s (%d sessions); ranked on %s to %s, which no rule was tuned on"
           % (sp["from"], sp["to"], sp["sessions"], sp["split"], sp["to"]), ""]
    out.append("%-58s %-8s %-13s %-13s %-6s %-9s %-7s %s" % ("Rule", "Horizon", "All (n)", "Unseen (n)", "Base",
                                                              "Balanced", "t", "Edge"))
    by = {x["id"] + ":" + x["horizon"]: x for x in res["rows"]}
    for key in res["ranked"]:
        x = by[key]
        out.append("%-58s %-8s %-13s %-13s %-6s %-9s %-7s %s" % (
            (x["text"] + ("" if x["dir"] > 0 else " [faded]"))[:58], x["horizon"],
            "%.1f%% (%d)" % (x["all"]["ratio"] * 100, x["all"]["n"]) if x["all"]["ratio"] else "-",
            "%.1f%% (%d)" % (x["test"]["ratio"] * 100, x["test"]["n"]), "%.1f%%" % (x["test"]["base"] * 100),
            "%.1f%%" % (x["test"]["balanced"] * 100), "%+.2f" % x["test"]["t"] if x["test"]["t"] is not None else "-",
            "YES" if x["edge"] else "no"))
    b = res["best"]
    if b:
        out += ["", "Most accurate on unseen data: %s, %s%s: right %.1f%% (base %.1f%%), balanced %.1f%%, "
                "spread %+.3f%% a %s (t %+.2f); %s." % (
            b["text"], b["horizon"], " (faded)" if b["dir"] < 0 else "", b["test"]["ratio"] * 100, b["test"]["base"] * 100,
            b["test"]["balanced"] * 100, b["test"]["spread"] or 0, "day" if b["horizon"] == "1d" else "period",
            b["test"]["t"] or 0, "an edge" if b["edge"] else "not a reliable edge")]
    a = res["atr"]
    out.append("ATR(14) %s (%.2f%%): the next close stayed within 1x ATR on %.0f%% of %d days."
               % (a["atr"], a["atr_pct"], a["inside"]["1.0"] * 100, a["n"]))
    t = res["tally"]
    out.append("Today: %d indicators read up, %d down, %d no call." % (t["bullish"], t["bearish"], t["neutral"]))
    out.append("Not replayable without option-chain history: " + ", ".join(res["not_replayable"]) + ".")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay every common indicator on NIFTY and rank them out of sample.")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = run(Store(True), nifty.Store(True), nifty.load_weights())
    except (nifty.DataError, OSError, ValueError) as e:
        print("study.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=1, default=str) if a.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
