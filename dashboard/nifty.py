#!/usr/bin/env python3
"""NIFTY 50 by weight: which stocks move the index, what they say about its next move, and how often
that reading has been right. Standard library only; read only.

    python3 dashboard/nifty.py weights                 # the 50 stocks by weight, heaviest first
    python3 dashboard/nifty.py analyse                 # sentiment, signals, volume, levels, next move
    python3 dashboard/nifty.py backtest                # the success ratio of the signals, last year
    python3 dashboard/nifty.py refresh-weights         # re-estimate the 40 weights NSE does not publish

Weights. dashboard/data/nifty50.json holds the 50 constituents (NSE's ind_nifty50list.csv) and their
weights at the factsheet date. The top 10 and the 15 sector totals are NSE's own (the NIFTY 50
factsheet); the other 40 are estimates: each sector's remaining official weight split by market cap
(Yahoo share count x the factsheet-day close). Between factsheets every weight drifts with its price,
w = w0 x price / factsheet close, renormalised to 100%, which is how a cap-weighted index moves.

The model (one model, used live and in the backtest, so the success ratio describes what you see):
  each stock, from daily bars, scores -4..+4:
    trend      close above EMA20 above EMA50: +1; below both, EMA20 below EMA50: -1
    momentum   RSI(14) above 55: +1; below 45: -1
    close      where it closed in the day's range (close location value): top 35%: +1; bottom 35%: -1
    volume     volume at least 1.5x its 20-day average: +1 if the day was up, -1 if down
    BUY at +3 or more, SELL at -3 or less, else HOLD
  the index: 60% the weight-averaged stock score, 30% NIFTY's own trend, momentum and close,
  10% India VIX (up more than 5%: -1; down more than 5%: +1). Above +0.35 BULLISH, above +0.10
  MILDLY BULLISH, below -0.10 MILDLY BEARISH, below -0.35 BEARISH, else NEUTRAL. A call is the
  direction of the next session's close.
Intraday reads (VWAP, the 15-minute opening range, volume against the same time on earlier days)
are shown beside it as confirmation; they are not part of the scored model.

Success ratios: every session of the last year is replayed with only the data known at its close
(the weights are today's, a small look-ahead), and the call is checked against the next close. The
NIFTY opening-range breakout is replayed on the last 60 days of 5-minute bars. Each ratio comes with
its 95% Wilson interval and the base rate it has to beat. Past hit rates do not promise future ones.
Rule-based tooling, not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(HERE, "data", "nifty50.json")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ind = _load(os.path.join(HERE, "indicators.py"), "nifty_indicators")
alerts = _load(os.path.join(ROOT, "trader-alerts", "alerts.py"), "nifty_alerts")

NIFTY, VIX = "^NSEI", "^INDIAVIX"
W_STOCKS, W_NIFTY, W_VIX = 0.6, 0.3, 0.1
BULL, MILD = 0.35, 0.10
TTL = {"1d": 1800, "5m": 60, "5m60": 1800}
SHOW_MIN = 2.0          # the dashboard lists, maps and ranks only stocks of at least this weight (%)


class DataError(Exception):
    pass


# ---------------------------------------------------------------- data

def ysym(sym):
    return sym if sym.startswith("^") or "." in sym else sym + ".NS"


def chart(sym, rng, interval, get=None):
    """Yahoo bars as columns (struct of arrays): {"t": [IST datetime], "o", "h", "l", "c", "v"}."""
    url = "https://query2.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s" % (
        urllib.parse.quote(ysym(sym)), rng, interval)
    if get:
        text = get(url)
    else:
        code, text = alerts._get(url)
        if code != 200:
            raise DataError("Yahoo answered HTTP %d for %s" % (code, sym))
    try:
        res = json.loads(text)["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        raise DataError("Yahoo has no bars for %s" % sym)
    q = (res.get("indicators", {}).get("quote") or [{}])[0]
    cols = {"t": [], "o": [], "h": [], "l": [], "c": [], "v": []}
    vol = q.get("volume") or []
    for i, ts in enumerate(res.get("timestamp") or []):
        row = [(q.get(k) or [None] * (i + 1))[i] if i < len(q.get(k) or []) else None for k in ("open", "high", "low", "close")]
        if None in row:
            continue
        cols["t"].append(datetime.datetime.fromtimestamp(ts, IST))
        for k, v in zip("ohlc", row):
            cols[k].append(float(v))
        cols["v"].append(float(vol[i] or 0) if i < len(vol) else 0.0)
    if not cols["c"]:
        raise DataError("Yahoo has no bars for %s" % sym)
    return cols


class Store(object):
    """A time-to-live cache of bars keyed by (symbol, kind); `get` is swapped in tests."""

    def __init__(self, enabled=True, get=None):
        self.enabled, self.get_text, self.cache = enabled, get, {}

    def bars(self, items):
        """items: [(symbol, kind)] with kind "1d" (1 year daily), "5m" (5 days) or "5m60" (60 days)."""
        now, out, want = time.time(), {}, []
        for it in items:
            hit = self.cache.get(it)
            if hit and now - hit[0] < TTL[it[1]]:
                out[it] = hit[1]
            elif self.enabled:
                want.append(it)
        spec = {"1d": ("1y", "1d"), "5m": ("5d", "5m"), "5m60": ("60d", "5m")}

        def one(it):
            try:
                return it, chart(it[0], *spec[it[1]], get=self.get_text)
            except Exception:
                return it, None
        if want:
            with ThreadPoolExecutor(max_workers=8) as pool:
                for it, b in pool.map(one, want):
                    if b is not None:
                        self.cache[it] = (now, b)
                    out[it] = b
        return out


def load_weights(path=DATA):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def live_weights(doc, prices):
    """Factsheet weights drifted by price since the factsheet close, renormalised to 100."""
    raw = {}
    for s in doc["constituents"]:
        p, base = prices.get(s["symbol"]), s.get("base_close")
        raw[s["symbol"]] = s["weight"] * (p / base if p and base else 1.0)
    total = sum(raw.values()) or 1.0
    return {k: v * 100.0 / total for k, v in raw.items()}


# ---------------------------------------------------------------- the model

def daily_features(b):
    """Per-bar arrays for the daily model, computed once per symbol in O(n)."""
    c, h, l, v = b["c"], b["h"], b["l"], b["v"]
    e20, e50, rs = ind.ema(c, 20), ind.ema(c, 50), ind.rsi_series(c, 14)
    v20 = ind.sma(v, 20)
    atr = ind.atr_series(h, l, c, 14)
    return {"e20": e20, "e50": e50, "rsi": rs, "v20": v20, "atr": atr}


def score_at(b, f, i):
    """The -4..+4 score of bar i and its parts; None when indicators are still warming up."""
    c, h, l, v = b["c"][i], b["h"][i], b["l"][i], b["v"][i]
    if i < 1 or f["e50"][i] is None or f["rsi"][i] is None:
        return None
    parts = {}
    e20, e50 = f["e20"][i], f["e50"][i]
    parts["trend"] = 1 if c > e20 > e50 else -1 if c < e20 < e50 else 0
    r = f["rsi"][i]
    parts["momentum"] = 1 if r > 55 else -1 if r < 45 else 0
    clv = ((c - l) - (h - c)) / (h - l) if h > l else 0.0
    parts["close"] = 1 if clv > 0.3 else -1 if clv < -0.3 else 0
    avg = f["v20"][i - 1] if i >= 1 else None          # the average before today, so today does not dilute it
    rvol = v / avg if avg else None
    ret = c - b["c"][i - 1]
    parts["volume"] = (1 if ret > 0 else -1 if ret < 0 else 0) if rvol is not None and rvol >= 1.5 else 0
    s = sum(parts.values())
    return {"score": s, "parts": parts, "rsi": round(r, 1), "rvol": round(rvol, 2) if rvol else None,
            "clv": round(clv, 2), "signal": "BUY" if s >= 3 else "SELL" if s <= -3 else "HOLD"}


def index_tech_at(b, f, i):
    s = score_at(b, f, i)
    if not s:
        return None
    p = s["parts"]
    return (p["trend"] + p["momentum"] + p["close"]) / 3.0, s


def vix_vote(b, i):
    if not b or i < 1:
        return 0
    ch = (b["c"][i] - b["c"][i - 1]) / b["c"][i - 1]
    return -1 if ch > 0.05 else 1 if ch < -0.05 else 0


def label(s):
    if s is None:
        return "NO DATA"
    return ("BULLISH" if s > BULL else "MILDLY BULLISH" if s > MILD else "BEARISH" if s < -BULL
            else "MILDLY BEARISH" if s < -MILD else "NEUTRAL")


def composite(stock_scores, weights, nifty_tech, vix):
    """S in -1..+1 from {sym: score} and {sym: weight %}; the weight of missing stocks is left out."""
    have = [(weights[s], sc) for s, sc in stock_scores.items() if s in weights and sc is not None]
    wsum = sum(w for w, _ in have)
    c = sum(w * sc / 4.0 for w, sc in have) / wsum if wsum else 0.0
    return W_STOCKS * c + W_NIFTY * (nifty_tech or 0.0) + W_VIX * vix, c, wsum


def by_date(b):
    """{date: index} for aligning symbols that skipped or added a session. A hash map: O(1) lookups."""
    return {t.date(): i for i, t in enumerate(b["t"])}


FEATS = ("s_trend", "s_momentum", "s_close", "s_volume", "breadth", "n_trend", "n_momentum", "n_close", "vix")
FEAT_TEXT = {"s_trend": "the stocks' trend", "s_momentum": "the stocks' RSI", "s_close": "where the stocks closed in their range",
             "s_volume": "the stocks' volume-confirmed moves", "breadth": "the weight that rose",
             "n_trend": "NIFTY's trend", "n_momentum": "NIFTY's RSI", "n_close": "where NIFTY closed in its range",
             "vix": "India VIX", "model": "the sentiment model"}


def session_features(stock, weights, nparts, vix):
    """One session as a feature vector in -1..+1. stock {sym: (parts, return %)}; weights {sym: %}.
    Every feature is a weight-averaged vote, so a heavy stock counts for more."""
    have = [(weights[s], p, r) for s, (p, r) in stock.items() if s in weights and p]
    wsum = sum(w for w, _, _ in have) or 1.0
    f = {"s_" + k: sum(w * p[k] for w, p, _ in have) / wsum for k in ("trend", "momentum", "close", "volume")}
    f["breadth"] = sum(w * ((r > 0) - (r < 0)) for w, _, r in have) / wsum
    for k in ("trend", "momentum", "close"):
        f["n_" + k] = float((nparts or {}).get(k, 0))
    f["vix"] = float(vix)
    f["model"] = (W_STOCKS * (f["s_trend"] + f["s_momentum"] + f["s_close"] + f["s_volume"]) / 4.0
                  + W_NIFTY * (f["n_trend"] + f["n_momentum"] + f["n_close"]) / 3.0 + W_VIX * f["vix"])
    return f


def candidates():
    """Every rule the selection may pick: each feature, followed or faded, with a dead zone."""
    out = []
    for k in ("model",) + FEATS:
        for d, name in ((1, "follow"), (-1, "fade")):
            out.append({"id": "%s:%s" % (name, k), "feature": k, "dir": d, "dead": MILD if k == "model" else 0.1,
                        "text": "%s %s" % ("follow" if d > 0 else "fade", FEAT_TEXT[k])})
    return out


def call_of(c, f):
    v = f[c["feature"]] * c["dir"]
    return 1 if v > c["dead"] else -1 if v < -c["dead"] else 0


def score_rule(c, sessions):
    hits = n = 0
    for f, r in sessions:
        k = call_of(c, f)
        if k and r != 0:
            n += 1
            hits += (k > 0) == (r > 0)
    lo, hi = ind.wilson(hits, n)
    return {"hits": hits, "n": n, "ratio": round(hits / n, 3) if n else None,
            "low": round(lo, 3) if lo is not None else None, "high": round(hi, 3) if hi is not None else None}


def select_rule(sessions, split=0.6, min_calls=20):
    """Walk-forward selection: rank every rule on the first `split` of the sessions by the low end of its
    Wilson interval (so a lucky small sample does not win), then report the winner on the rest, which it
    never saw. Returns (chosen rule with train and test results, the top five)."""
    cut = int(len(sessions) * split)
    train, test = sessions[:cut], sessions[cut:]
    ranked = []
    for c in candidates():
        tr = score_rule(c, train)
        if tr["n"] >= min_calls:
            ranked.append(dict(c, train=tr, test=score_rule(c, test), all=score_rule(c, sessions)))
    ranked.sort(key=lambda x: -(x["train"]["low"] or 0))
    ups = sum(1 for _, r in test if r > 0)
    base = round(max(ups, len(test) - ups) / len(test), 3) if test else None
    chosen = ranked[0] if ranked else None
    if chosen:
        chosen["test_base"] = base
        t = chosen["test"]
        chosen["edge"] = bool(t["n"] >= min_calls and t["ratio"] is not None and base is not None
                              and t["low"] is not None and t["low"] > 0.5 and t["ratio"] > base)
    return chosen, ranked[:5], (train[-1][0].get("_date") if train else None)


# ---------------------------------------------------------------- intraday confirmation

def intraday_read(b5, today):
    """Today's VWAP, opening range and relative volume (cumulative volume against the same time on
    earlier days in the 5-day window), from 5-minute bars."""
    if not b5:
        return None
    days = {}
    for i, t in enumerate(b5["t"]):
        days.setdefault(t.date(), []).append(i)
    if today not in days:
        today = max(days)
    idx = days[today]
    h = [b5["h"][i] for i in idx]
    l = [b5["l"][i] for i in idx]
    c = [b5["c"][i] for i in idx]
    v = [b5["v"][i] for i in idx]
    vw = ind.vwap(h, l, c, v)[-1]
    start = datetime.datetime.combine(today, datetime.time(9, 15), IST)
    orr = [k for k, i in enumerate(idx) if b5["t"][i] < start + datetime.timedelta(minutes=15)]
    or_h = max(h[k] for k in orr) if orr else None
    or_l = min(l[k] for k in orr) if orr else None
    last_t = b5["t"][idx[-1]]
    cum_today = sum(v)
    past = []
    mins = lambda t: t.hour * 60 + t.minute
    for d, ids in days.items():
        if d >= today:
            continue
        times = [mins(b5["t"][i]) for i in ids]
        cum = []
        run = 0.0
        for i in ids:
            run += b5["v"][i]
            cum.append(run)
        got = ind.value_at_or_before(times, cum, mins(last_t))     # binary search by time of day
        if got:
            past.append(got)
    rvol = cum_today / (sum(past) / len(past)) if past and cum_today else None
    last = c[-1]
    return {"vwap": round(vw, 2) if vw else None, "vs_vwap": None if vw is None else ("above" if last >= vw else "below"),
            "or_high": or_h, "or_low": or_l,
            "or_pos": None if or_h is None or last_t < start + datetime.timedelta(minutes=15) else
            ("above" if last > or_h else "below" if last < or_l else "inside"),
            "rvol": round(rvol, 2) if rvol else None, "volume": cum_today, "last": last,
            "time": last_t.strftime("%H:%M"), "date": today.isoformat()}


# ---------------------------------------------------------------- analysis

def analyse(doc, store, now=None, with_backtest=True):
    now = now or datetime.datetime.now(IST)
    syms = [s["symbol"] for s in doc["constituents"]]
    got = store.bars([(s, "1d") for s in syms] + [(s, "5m") for s in syms] +
                     [(NIFTY, "1d"), (NIFTY, "5m"), (VIX, "1d")] + ([(NIFTY, "5m60")] if with_backtest else []))
    nb = got.get((NIFTY, "1d"))
    if not nb:
        raise DataError("no NIFTY daily bars from Yahoo")
    vb = got.get((VIX, "1d"))
    last_day = nb["t"][-1].date()
    prices = {s: got[(s, "1d")]["c"][-1] for s in syms if got.get((s, "1d"))}
    weights = live_weights(doc, prices)
    meta = {s["symbol"]: s for s in doc["constituents"]}
    nf = daily_features(nb)
    ni = len(nb["c"]) - 1
    nt = index_tech_at(nb, nf, ni)
    vix_i = by_date(vb).get(last_day) if vb else None
    vv = vix_vote(vb, vix_i) if vix_i is not None else 0
    prev_close = nb["c"][ni - 1]
    rows, scores, stock_now = [], {}, {}
    traded, traded_avg = 0.0, 0.0
    for s in syms:
        b = got.get((s, "1d"))
        if not b:
            rows.append({"symbol": s, "name": meta[s]["name"], "sector": meta[s]["sector"], "weight": round(weights[s], 2),
                         "weight_source": meta[s]["weight_source"], "error": "no data"})
            continue
        f = daily_features(b)
        i = len(b["c"]) - 1
        sc = score_at(b, f, i)
        scores[s] = sc["score"] if sc else None
        ret = (b["c"][i] / b["c"][i - 1] - 1) * 100 if i else None
        stock_now[s] = (sc["parts"] if sc else None, ret or 0.0)
        pts = prev_close * weights[s] / 100.0 * (ret or 0) / 100.0
        intra = intraday_read(got.get((s, "5m")), b["t"][i].date())
        traded += b["c"][i] * b["v"][i]
        if f["v20"][i - 1]:
            traded_avg += b["c"][i] * f["v20"][i - 1]
        rows.append({"symbol": s, "name": meta[s]["name"], "sector": meta[s]["sector"], "weight": round(weights[s], 2),
                     "weight_source": meta[s]["weight_source"], "price": round(b["c"][i], 2),
                     "change_pct": round(ret, 2) if ret is not None else None, "points": round(pts, 2),
                     "volume": b["v"][i], "rvol": sc["rvol"] if sc else None, "score": sc["score"] if sc else None,
                     "signal": sc["signal"] if sc else "HOLD", "parts": sc["parts"] if sc else None,
                     "rsi": sc["rsi"] if sc else None, "intraday": intra, "date": b["t"][i].date().isoformat()})
    rows.sort(key=lambda r: -r["weight"])
    S, c_part, covered = composite(scores, weights, nt[0] if nt else None, vv)
    live = [r for r in rows if r.get("change_pct") is not None]
    adv_w = sum(r["weight"] for r in live if r["change_pct"] > 0)
    # what is shown: the stocks of SHOW_MIN% weight or more (the sentiment above still uses all 50)
    shown = [r for r in rows if r["weight"] >= SHOW_MIN]
    shown_live = [r for r in shown if r.get("change_pct") is not None]
    rects = ind.squarify([r["weight"] for r in shown])
    for r, (x, y, w, h) in zip(shown, rects):
        r["tile"] = [round(x, 3), round(y, 3), round(w, 3), round(h, 3)]
    # levels for the next move: pivots from the last complete session, the ATR for the range
    done = ni if (now.date() > last_day or now.time() >= datetime.time(15, 30)) else ni - 1
    pv = ind.pivots(nb["h"][done], nb["l"][done], nb["c"][done])
    atr = nf["atr"][ni]
    last = nb["c"][ni]
    lab = label(S)
    n_intra = intraday_read(got.get((NIFTY, "5m")), last_day)
    plan = next_move(lab, last, pv, atr, n_intra)
    out = {
        "as_of": now.strftime("%Y-%m-%d %H:%M"), "session": last_day.isoformat(),
        "weights_as_of": doc["as_of"], "weights_source": doc["source"],
        "nifty": {"price": round(last, 2), "prev_close": round(prev_close, 2),
                  "change": round(last - prev_close, 2), "change_pct": round((last / prev_close - 1) * 100, 2),
                  "high": nb["h"][ni], "low": nb["l"][ni], "atr": round(atr, 2) if atr else None,
                  "rsi": nt[1]["rsi"] if nt else None, "parts": nt[1]["parts"] if nt else None,
                  "ema20": round(nf["e20"][ni], 2) if nf["e20"][ni] else None,
                  "ema50": round(nf["e50"][ni], 2) if nf["e50"][ni] else None,
                  "spark": [round(x, 2) for x in nb["c"][-60:]], "intraday": n_intra},
        "vix": {"price": vb["c"][vix_i], "change_pct": round((vb["c"][vix_i] / vb["c"][vix_i - 1] - 1) * 100, 2),
                "vote": vv} if vix_i else None,
        "sentiment": {"score": round(S, 3), "label": lab, "stocks": round(c_part, 3),
                      "nifty": round(nt[0], 3) if nt else None, "vix": vv, "weight_covered": round(covered, 1)},
        "breadth": {"up": sum(1 for r in live if r["change_pct"] > 0), "down": sum(1 for r in live if r["change_pct"] < 0),
                    "weight_up": round(adv_w, 2),
                    "buy": sum(1 for r in rows if r.get("signal") == "BUY"),
                    "sell": sum(1 for r in rows if r.get("signal") == "SELL")},
        "volume": {"traded_value": round(traded), "avg_traded_value": round(traded_avg),
                   "ratio": round(traded / traded_avg, 2) if traded_avg else None},
        "pivots": {k: round(v, 2) for k, v in pv.items()},
        "plan": plan,
        "movers": {"lifting": [{"symbol": r["symbol"], "points": r["points"]} for r in
                               ind.top_k([r for r in shown_live if r["points"] > 0], 5, key=lambda r: r["points"])],
                   "dragging": [{"symbol": r["symbol"], "points": r["points"]} for r in
                                ind.top_k([r for r in shown_live if r["points"] < 0], 5, key=lambda r: -r["points"])]},
        "show_min": SHOW_MIN,
        "shown": {"count": len(shown), "weight": round(sum(r["weight"] for r in shown), 2),
                  "points": round(sum(r["points"] or 0 for r in shown_live), 2)},
        "stocks": shown,
    }
    feats = session_features(stock_now, weights, nt[1]["parts"] if nt else None, vv)
    out["features"] = {k: round(v, 3) for k, v in feats.items()}
    if with_backtest:
        out["backtest"] = backtest(doc, got, syms)
        out["orb"] = orb_backtest(got.get((NIFTY, "5m60")))
        bi = out["backtest"]["index"]
        if bi["ratio"] is not None:
            base = out["backtest"]["base_best"]
            plan["tested"] = {"ratio": bi["ratio"], "low": bi["low"], "base": base,
                              "edge": bool(bi["low"] is not None and base is not None and bi["low"] > base)}
        ch = out["backtest"].get("chosen")
        if ch:
            k = call_of(ch, feats)
            raw = "UP" if k > 0 else "DOWN" if k < 0 else "NONE"
            # a call is made only when the chosen rule beat the base rate on sessions it never saw
            out["call"] = {"rule": ch["text"], "id": ch["id"], "direction": raw if ch["edge"] else "NO CALL", "raw": raw,
                           "value": round(feats[ch["feature"]], 3), "test": ch["test"], "train": ch["train"],
                           "test_base": ch["test_base"], "edge": ch["edge"]}
    return out


def next_move(lab, last, pv, atr, intra):
    """A rule-based plan for the next move from the sentiment and the levels. Not a prediction."""
    rng = [round(last - atr, 2), round(last + atr, 2)] if atr else None
    plan = {"bias": lab, "range": rng}
    if lab in ("BULLISH", "MILDLY BULLISH"):
        trig = max(pv["R1"], (intra or {}).get("or_high") or 0) if intra and intra.get("or_high") else pv["R1"]
        plan.update(side="LONG", trigger="above", level=round(trig, 2), stop=round(pv["P"], 2), target=round(pv["R2"], 2),
                    text="Bias up: a long setup triggers on a 5-minute close above %.2f, stop at the pivot %.2f, "
                         "target R2 %.2f. Below S1 %.2f the bias is wrong." % (trig, pv["P"], pv["R2"], pv["S1"]))
    elif lab in ("BEARISH", "MILDLY BEARISH"):
        trig = min(pv["S1"], intra["or_low"]) if intra and intra.get("or_low") else pv["S1"]
        plan.update(side="SHORT", trigger="below", level=round(trig, 2), stop=round(pv["P"], 2), target=round(pv["S2"], 2),
                    text="Bias down: a short setup triggers on a 5-minute close below %.2f, stop at the pivot %.2f, "
                         "target S2 %.2f. Above R1 %.2f the bias is wrong." % (trig, pv["P"], pv["S2"], pv["R1"]))
    else:
        plan.update(side="NONE", text="No edge: expect a range between S1 %.2f and R1 %.2f; wait for a break with volume."
                    % (pv["S1"], pv["R1"]))
    return plan


# ---------------------------------------------------------------- success ratios

def backtest(doc, got, syms):
    """Replay the daily model for every session in the data: the index call against the next close,
    and every stock's BUY or SELL against its own next close."""
    nb = got.get((NIFTY, "1d"))
    vb = got.get((VIX, "1d"))
    nf = daily_features(nb)
    vmap = by_date(vb) if vb else {}
    base_w = {s["symbol"]: s["weight"] for s in doc["constituents"]}
    stock = {}
    for s in syms:
        b = got.get((s, "1d"))
        if b:
            stock[s] = (b, daily_features(b), by_date(b))
    calls = {"BULL": [0, 0], "BEAR": [0, 0]}
    rets = {"BULL": ind.Welford(), "BEAR": ind.Welford(), "ALL": ind.Welford()}
    ups = days = 0
    sig = {"BUY": [0, 0], "SELL": [0, 0]}
    stock_up = stock_n = 0
    sessions = []
    for i in range(51, len(nb["c"]) - 1):
        d = nb["t"][i].date()
        nt = index_tech_at(nb, nf, i)
        if not nt:
            continue
        scores, parts_now = {}, {}
        for s, (b, f, idx) in stock.items():
            j = idx.get(d)
            if j is None or j + 1 >= len(b["c"]):
                continue
            sc = score_at(b, f, j)
            if not sc:
                continue
            scores[s] = sc["score"]
            parts_now[s] = (sc["parts"], (b["c"][j] / b["c"][j - 1] - 1) * 100)
            nxt = b["c"][j + 1] > b["c"][j]
            stock_n += 1
            stock_up += nxt
            if sc["signal"] == "BUY":
                sig["BUY"][1] += 1
                sig["BUY"][0] += nxt
            elif sc["signal"] == "SELL":
                sig["SELL"][1] += 1
                sig["SELL"][0] += (b["c"][j + 1] < b["c"][j])
        vi = vmap.get(d)
        vv = vix_vote(vb, vi) if vi is not None else 0
        S, _, _ = composite(scores, base_w, nt[0], vv)
        r = (nb["c"][i + 1] / nb["c"][i] - 1) * 100
        fv = session_features(parts_now, base_w, nt[1]["parts"], vv)
        fv["_date"] = d.isoformat()
        sessions.append((fv, r))
        days += 1
        ups += r > 0
        rets["ALL"].push(r)
        if S > MILD:
            calls["BULL"][1] += 1
            calls["BULL"][0] += r > 0
            rets["BULL"].push(r)
        elif S < -MILD:
            calls["BEAR"][1] += 1
            calls["BEAR"][0] += r < 0
            rets["BEAR"].push(r)
    hits = calls["BULL"][0] + calls["BEAR"][0]
    n = calls["BULL"][1] + calls["BEAR"][1]

    def ratio(h, k):
        lo, hi = ind.wilson(h, k)
        return {"hits": h, "n": k, "ratio": round(h / k, 3) if k else None,
                "low": round(lo, 3) if lo is not None else None, "high": round(hi, 3) if hi is not None else None}
    return {
        "sessions": days, "from": nb["t"][51].date().isoformat() if len(nb["t"]) > 51 else None,
        "to": nb["t"][-2].date().isoformat() if len(nb["t"]) > 1 else None,
        "index": ratio(hits, n), "bullish": ratio(*calls["BULL"]), "bearish": ratio(*calls["BEAR"]),
        "coverage": round(n / days, 3) if days else None,
        "base_up": round(ups / days, 3) if days else None,
        "base_best": round(max(ups, days - ups) / days, 3) if days else None,
        "avg_next_pct": {k: round(w.mean, 3) if w.n else None for k, w in rets.items()},
        "stock_buy": ratio(*sig["BUY"]), "stock_sell": ratio(*sig["SELL"]),
        "stock_base_up": round(stock_up / stock_n, 3) if stock_n else None,
        "note": "weights are today's for every past session (a small look-ahead); a ratio near its base rate is no edge",
        **_selection(sessions),
    }


def _selection(sessions):
    chosen, top, split = select_rule(sessions)
    strip = lambda c: {k: c[k] for k in ("id", "text", "train", "test", "all") if k in c}
    return {"chosen": dict(strip(chosen), feature=chosen["feature"], dir=chosen["dir"], dead=chosen["dead"],
                           test_base=chosen["test_base"], edge=chosen["edge"]) if chosen else None,
            "ranked": [strip(c) for c in top], "split": split,
            "candidates": len(candidates())}


def orb_backtest(b5):
    """NIFTY 15-minute opening-range breakout on 5-minute bars: the first close outside the range is the
    entry, the range midpoint the stop, 1R the target, 15:15 the time exit. Same bar: counted a stop."""
    if not b5:
        return None
    days = {}
    for i, t in enumerate(b5["t"]):
        days.setdefault(t.date(), []).append(i)
    res = {"trades": 0, "target": 0, "stop": 0, "time_win": 0, "time_loss": 0, "close_right": 0, "no_break": 0,
           "r": ind.Welford()}
    for d, ids in sorted(days.items()):
        start = datetime.datetime.combine(d, datetime.time(9, 15), IST)
        orr = [i for i in ids if b5["t"][i] < start + datetime.timedelta(minutes=15)]
        rest = [i for i in ids if start + datetime.timedelta(minutes=15) <= b5["t"][i] <= start.replace(hour=15, minute=15)]
        if len(orr) < 3 or not rest:
            continue
        hi, lo = max(b5["h"][i] for i in orr), min(b5["l"][i] for i in orr)
        mid = (hi + lo) / 2
        entry = side = None
        for k, i in enumerate(rest):
            if b5["c"][i] > hi:
                entry, side, after = b5["c"][i], 1, rest[k + 1:]
                break
            if b5["c"][i] < lo:
                entry, side, after = b5["c"][i], -1, rest[k + 1:]
                break
        if entry is None:
            res["no_break"] += 1
            continue
        risk = abs(entry - mid)
        if risk <= 0:
            continue
        tgt = entry + side * risk
        res["trades"] += 1
        outcome = None
        for i in after:
            hit_stop = b5["l"][i] <= mid if side > 0 else b5["h"][i] >= mid
            hit_tgt = b5["h"][i] >= tgt if side > 0 else b5["l"][i] <= tgt
            if hit_stop:
                outcome = -1.0
                res["stop"] += 1
                break
            if hit_tgt:
                outcome = 1.0
                res["target"] += 1
                break
        last = b5["c"][(after or [rest[-1]])[-1]]
        if outcome is None:
            outcome = side * (last - entry) / risk
            res["time_win" if outcome > 0 else "time_loss"] += 1
        res["r"].push(outcome)
        res["close_right"] += (b5["c"][ids[-1]] - entry) * side > 0
    t = res["trades"]
    wins = res["target"] + res["time_win"]
    lo, hi = ind.wilson(wins, t)
    lo2, hi2 = ind.wilson(res["close_right"], t)
    return {"days": len(days), "trades": t, "no_break": res["no_break"], "target": res["target"], "stop": res["stop"],
            "time_win": res["time_win"], "time_loss": res["time_loss"],
            "win_ratio": round(wins / t, 3) if t else None, "low": round(lo, 3) if lo is not None else None,
            "high": round(hi, 3) if hi is not None else None,
            "close_right": round(res["close_right"] / t, 3) if t else None,
            "close_low": round(lo2, 3) if lo2 is not None else None, "close_high": round(hi2, 3) if hi2 is not None else None,
            "avg_R": round(res["r"].mean, 3) if t else None, "std_R": round(res["r"].std, 3) if t > 1 else None}


# ---------------------------------------------------------------- weights snapshot

FACTSHEET = "https://archives.nseindia.com/content/indices/ind_nifty50.pdf"
LISTFILE = "https://archives.nseindia.com/content/indices/ind_nifty50list.csv"


def capped_split(total, caps_by_sym, cap):
    """Split `total` in proportion to caps_by_sym, no share above `cap`: water-filling. Fix the ones that
    hit the cap, share what is left among the rest, repeat; at most len(caps) rounds."""
    out, free, left = {}, dict(caps_by_sym), total
    while free:
        base = sum(free.values())
        if base <= 0:
            break
        over = {s: c for s, c in free.items() if left * c / base > cap}
        if not over:
            for s, c in free.items():
                out[s] = left * c / base
            return out
        for s in over:
            out[s] = cap
            left -= cap
            del free[s]
    return out


def build_weights(constituents, top, sectors, as_of, get_shares, closes):
    """constituents [(name, sector, symbol)], top {symbol: official %}, sectors {sector: official %},
    get_shares(symbol) -> share count, closes {symbol: factsheet-day close}. The 40 unpublished weights
    split each sector's remainder by market cap, none above the smallest official top-10 weight (a heavier
    stock would be in the factsheet's top 10)."""
    cap = min(top.values())
    key = lambda s: s.replace(",", "").strip().lower()
    sec_w = {key(k): v for k, v in sectors.items()}
    rest = {}
    for name, sector, sym in constituents:
        if sym not in top:
            rest.setdefault(key(sector), []).append(sym)
    caps = {}
    for syms in rest.values():
        for s in syms:
            sh = get_shares(s)
            if not sh or not closes.get(s):
                raise DataError("no share count or close for %s" % s)
            caps[s] = sh * closes[s]
    est = {}
    for k, syms in rest.items():
        left = sec_w[k] - sum(top[s] for n, sc, s in constituents if s in top and key(sc) == k)
        est.update(capped_split(max(0.0, left), {s: caps[s] for s in syms}, cap))
    out = []
    for name, sector, sym in constituents:
        if sym in top:
            w, src = top[sym], "official"
        else:
            w, src = est[sym], "estimated"
        out.append({"symbol": sym, "name": name, "sector": sector, "weight": round(w, 3), "weight_source": src,
                    "base_close": closes.get(sym)})
    out.sort(key=lambda r: -r["weight"])
    return {"as_of": as_of, "source": {"weights": FACTSHEET, "constituents": LISTFILE,
                                       "estimates": "sector remainder split by Yahoo share count x close"},
            "sectors": sectors, "constituents": out}


def yahoo_shares(sym, get=None):
    now = int(time.time())
    url = ("https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s"
           "?type=quarterlyOrdinarySharesNumber,annualOrdinarySharesNumber&period1=%d&period2=%d"
           % (urllib.parse.quote(ysym(sym)), now - 86400 * 900, now))
    text = get(url) if get else alerts._get(url)[1]
    best = None
    for r in json.loads(text)["timeseries"]["result"]:
        k = r["meta"]["type"][0]
        for x in r.get(k) or []:
            if x and (best is None or x["asOfDate"] > best[0]):
                best = (x["asOfDate"], x["reportedValue"]["raw"])
    return best[1] if best else None


# ---------------------------------------------------------------- printing

def render(a):
    s, n = a["sentiment"], a["nifty"]
    out = ["NIFTY 50  %.2f  %+.2f (%+.2f%%)   session %s   weights from the %s factsheet" % (
        n["price"], n["change"], n["change_pct"], a["session"], a["weights_as_of"]),
        "Sentiment %s (score %+.2f: stocks %+.2f, NIFTY %+.2f, VIX %+d)   weight up %.1f%%   BUY %d / SELL %d" % (
            s["label"], s["score"], s["stocks"], s["nifty"] or 0, s["vix"], a["breadth"]["weight_up"],
            a["breadth"]["buy"], a["breadth"]["sell"]),
        "Volume: traded value %.2fx its 20-day average" % (a["volume"]["ratio"] or 0),
        "Pivots  S2 %(S2).2f  S1 %(S1).2f  P %(P).2f  R1 %(R1).2f  R2 %(R2).2f" % a["pivots"],
        "Next move: %s%s" % (a["plan"]["text"], "" if not a["plan"].get("tested") or a["plan"]["tested"]["edge"] else
                              " (context, not an edge: this sentiment was right %.1f%% of the time, base %.1f%%)"
                              % (a["plan"]["tested"]["ratio"] * 100, a["plan"]["tested"]["base"] * 100)), ""]
    out.append("%-12s %6s %10s %8s %8s %6s %6s  %s" % ("Stock", "Wt%", "Price", "Chg%", "Points", "RVOL", "Score", "Signal"))
    for r in a["stocks"][:15]:
        if r.get("error"):
            continue
        out.append("%-12s %6.2f %10.2f %+8.2f %+8.2f %6s %+6d  %s%s" % (
            r["symbol"], r["weight"], r["price"], r["change_pct"] or 0, r["points"],
            "-" if r["rvol"] is None else "%.2f" % r["rvol"], r["score"] or 0, r["signal"],
            "" if r["weight_source"] == "official" else "  (weight est.)"))
    bt = a.get("backtest")
    if bt:
        i = bt["index"]
        out += ["", "Success ratio, %s to %s (%d sessions):" % (bt["from"], bt["to"], bt["sessions"]),
                "  index calls  %s of %s right = %s (95%%: %s-%s), a call on %s of days; up days were %s" % (
                    i["hits"], i["n"], i["ratio"], i["low"], i["high"], bt["coverage"], bt["base_up"]),
                "  stock BUY    %s of %s next day up = %s (base %s);  SELL %s of %s down = %s" % (
                    bt["stock_buy"]["hits"], bt["stock_buy"]["n"], bt["stock_buy"]["ratio"], bt["stock_base_up"],
                    bt["stock_sell"]["hits"], bt["stock_sell"]["n"], bt["stock_sell"]["ratio"])]
    if bt and bt.get("chosen"):
        c = bt["chosen"]
        out += ["", "Rule selection (walk-forward: ranked on sessions to %s, then tested on the rest):" % bt["split"]]
        for x in bt["ranked"]:
            out.append("  %-46s train %s (n=%s)  test %s (n=%s)" % (x["text"], x["train"]["ratio"], x["train"]["n"],
                                                                   x["test"]["ratio"], x["test"]["n"]))
        out.append("  chosen: %s; on unseen sessions %s right (95%%: %s-%s) vs base %s: %s" % (
            c["text"], c["test"]["ratio"], c["test"]["low"], c["test"]["high"], c["test_base"],
            "an edge" if c["edge"] else "no reliable edge"))
    cl = a.get("call")
    if cl:
        out.append("Next session call: %s%s" % (cl["direction"], "" if cl["edge"] else
                   " (no rule held up on unseen sessions; %s would say %s)" % (cl["rule"], cl["raw"])))
    o = a.get("orb")
    if o and o["trades"]:
        out.append("  NIFTY ORB    %d trades in %d days: %s won (95%%: %s-%s), avg %+.2fR" % (
            o["trades"], o["days"], o["win_ratio"], o["low"], o["high"], o["avg_R"]))
    out.append("Rule-based tooling, not financial advice. Past hit rates do not promise future ones.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY 50 by weight: signals, sentiment, next move, success ratio.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("weights", help="the constituents by weight")
    a = sub.add_parser("analyse", help="sentiment, signals, levels and the next move")
    a.add_argument("--json", action="store_true")
    a.add_argument("--no-backtest", action="store_true")
    sub.add_parser("backtest", help="the success ratios only")
    r = sub.add_parser("refresh-weights", help="re-estimate the unpublished weights from Yahoo share counts")
    r.add_argument("--as-of", help="the factsheet date YYYY-MM-DD (default: keep the file's)")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1
    try:
        doc = load_weights()
        if args.cmd == "weights":
            print("NIFTY 50 weights from the %s factsheet (%s)" % (doc["as_of"], doc["source"]["weights"]))
            for k, s in enumerate(doc["constituents"], 1):
                print("%2d. %-12s %6.2f%%  %-34s %s" % (k, s["symbol"], s["weight"], s["sector"],
                                                         "" if s["weight_source"] == "official" else "estimated"))
            print("Top 10: %.2f%% of the index." % sum(s["weight"] for s in doc["constituents"][:10]))
            return 0
        if args.cmd == "refresh-weights":
            as_of = args.as_of or doc["as_of"]
            day = datetime.date.fromisoformat(as_of)
            store = Store(True)
            syms = [s["symbol"] for s in doc["constituents"]]
            got = store.bars([(s, "1d") for s in syms])
            closes = {}
            for s in syms:
                b = got.get((s, "1d"))
                idx = by_date(b) if b else {}
                if day in idx:
                    closes[s] = b["c"][idx[day]]
            top = {s["symbol"]: s["weight"] for s in doc["constituents"] if s["weight_source"] == "official"}
            cons = [(s["name"], s["sector"], s["symbol"]) for s in sorted(doc["constituents"], key=lambda x: x["name"])]
            new = build_weights(cons, top, doc["sectors"], as_of, yahoo_shares, closes)
            with open(DATA, "w", encoding="utf-8") as fh:
                json.dump(new, fh, indent=1)
                fh.write("\n")
            print("Rewrote %s from %d share counts." % (DATA, sum(1 for s in new["constituents"] if s["weight_source"] == "estimated")))
            return 0
        res = analyse(doc, Store(True), with_backtest=args.cmd == "backtest" or not getattr(args, "no_backtest", False))
        if getattr(args, "json", False):
            print(json.dumps(res, indent=1, default=str))
        else:
            print(render(res))
        return 0
    except (DataError, OSError, ValueError, KeyError) as e:
        print("nifty.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
