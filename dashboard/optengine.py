#!/usr/bin/env python3
"""NIFTY options buying: one recommendation (BUY CE, BUY PE or NO TRADE) built to a fixed checklist, with
every input marked as observed, calculated, assumed or unavailable. Standard library only.

    python3 dashboard/optengine.py                    # the recommendation now
    python3 dashboard/optengine.py --risk 2000 --json
    python3 dashboard/optengine.py backtest           # the same rules on 2 years of hourly NIFTY

The profile: NIFTY index options, buying only, intraday (out by 15:15), at most Rs 2,000 lost per trade
including costs, a NIFTY move of at least 20 points to the first target, reward at least 1.5 times the
risk on the premium (2 or more preferred). Trades are rare by design: the default answer is NO TRADE.

What it reads, and from where (each item is stamped with its source, time and status):
  NIFTY spot, today's and the previous day's OHLC   Yahoo ^NSEI 5-minute bars (delayed)
  India VIX                                         Yahoo ^INDIAVIX (delayed)
  Volume                                            NIFTYBEES 5-minute volume (NIFTY itself has none)
  Option chain: OI, change in OI, IV, bid/ask       Kite Connect when a token is set, else the last chain
                                                    saved in trader/options.json; stale unless from today
  Not available to a script, always listed as missing: NIFTY futures, FII/DII flows, global cues and the
  event calendar, and an IV rank (it needs a history of option IV; India VIX's own 1-year percentile is
  shown as a stand-in, labelled as such).

The analysis: monthly, weekly and daily trend (10 years of daily bars), the 1-hour trend (2 years), the
15-minute structure (swing highs and lows, the previous day's high and low, the opening range, breakouts,
retests, failed breakouts and gaps) and the 5-minute entry (EMA 9/20/50/200, VWAP, RSI 14, MACD 12/26/9,
Supertrend 10/3, ATR 14, Bollinger 20/2, ADX 14, relative volume). Then the chain, the contract (ATM against
one strike in the money, with delta, gamma, theta and vega), the stop, the targets and the size.

The score: seven parts, 0 to 10 each, 70 in all (trend, structure, VWAP/EMA, momentum/volume, chain,
Greeks/IV, risk-reward). 60+ is a strong setup if every entry check passes; 52-59 means wait; under 52 is
no trade. The score is a research heuristic, not a probability of profit: it was not fitted to make
money, and the backtest is the only evidence of what it does.

Premiums: a chain from today gives observed premiums and IV. Without one, premiums and Greeks are
Black-Scholes estimates from NIFTY, India VIX and the time to expiry, marked calculated. Not financial
advice; it places no orders.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("oe_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


study = _load("study")
optbook = _load("optbook")
ind = study.ind
nifty = study.nifty
options = optbook.options
IST = study.IST

RISK = 2000.0
LOT = 65
MIN_MOVE = 20.0
RR_MIN, RR_PREFER = 1.5, 2.0
STRONG, MODERATE = 60, 52
STEP = 50
FLAT_BY = datetime.time(15, 15)
OPEN, CLOSE = datetime.time(9, 15), datetime.time(15, 30)
UNAVAILABLE = ["NIFTY futures price (no free source; Kite Connect gives it)",
               "FII/DII flows (published after the close by NSE; not fetched)",
               "Global cues and the event calendar (not fetched)",
               "IV rank or percentile of NIFTY options (needs an IV history; India VIX percentile shown instead)"]


class Bars(study.Store):
    SPEC = dict(study.Store.SPEC, **{"5m60": ("60d", "5m", 60)})


# ---------------------------------------------------------------- small helpers

def item(value, source, as_of=None, status="observed", note=None):
    return {"value": value, "source": source, "as_of": as_of, "status": status, "note": note}


def last(xs):
    for x in reversed(xs):
        if x is not None:
            return x
    return None


def group(b, keyf):
    """OHLC bars grouped by keyf(t): [(key, o, h, l, c, v, t_first)]."""
    out = []
    for i, t in enumerate(b["t"]):
        k = keyf(t)
        if out and out[-1][0] == k:
            _, o, h, l, c, v, t0 = out[-1]
            out[-1] = (k, o, max(h, b["h"][i]), min(l, b["l"][i]), b["c"][i], v + (b["v"][i] or 0), t0)
        else:
            out.append((k, b["o"][i], b["h"][i], b["l"][i], b["c"][i], b["v"][i] or 0, t))
    return out


def cols(rows):
    return {"t": [r[6] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows],
            "l": [r[3] for r in rows], "c": [r[4] for r in rows], "v": [r[5] for r in rows]}


def session(b):
    keep = [i for i, t in enumerate(b["t"]) if OPEN <= t.time() < CLOSE]
    return {k: [b[k][i] for i in keep] for k in b}


def trend(c):
    """+1 when the close is above EMA 20 and EMA 9 is above EMA 20, -1 for the mirror, 0 otherwise."""
    if len(c) < 21:
        return 0
    e9, e20 = ind.ema(c, 9)[-1], ind.ema(c, 20)[-1]
    if c[-1] > e20 and e9 > e20:
        return 1
    if c[-1] < e20 and e9 < e20:
        return -1
    return 0


def swings(h, l, k=2):
    """Confirmed swing highs and lows: a bar higher (lower) than the k bars on each side."""
    out = []
    for i in range(k, len(h) - k):
        if h[i] == max(h[i - k:i + k + 1]) and h[i] > max(h[i - k:i] + h[i + 1:i + k + 1]):
            out.append(("H", i, h[i]))
        if l[i] == min(l[i - k:i + k + 1]) and l[i] < min(l[i - k:i] + l[i + 1:i + k + 1]):
            out.append(("L", i, l[i]))
    return out


def structure(h, l):
    sw = swings(h, l)
    hs = [x for x in sw if x[0] == "H"][-2:]
    ls = [x for x in sw if x[0] == "L"][-2:]
    if len(hs) < 2 or len(ls) < 2:
        return 0, "not enough swings yet", hs, ls
    hh, hl = hs[1][2] > hs[0][2], ls[1][2] > ls[0][2]
    if hh and hl:
        return 1, "higher highs and higher lows", hs, ls
    if not hh and not hl:
        return -1, "lower highs and lower lows", hs, ls
    return 0, "mixed swings (%s high, %s low)" % ("higher" if hh else "lower", "higher" if hl else "lower"), hs, ls


def level_state(c, h, l, level, side):
    """How price treats a level on 5-minute bars since it was first crossed: 'confirmed' (two closes beyond
    and none back), 'retest' (came back within 0.05% and held), 'failed' (closed back inside: a failed
    breakout or liquidity sweep), 'swept' (a wick through, no close beyond), or None (never reached)."""
    if level is None:
        return None
    beyond = [i for i in range(len(c)) if (c[i] - level) * side > 0]
    wick = any((h[i] - level) * side > 0 if side > 0 else (level - l[i]) > 0 for i in range(len(c)))
    if not beyond:
        return "swept" if wick else None
    first = beyond[0]
    after = range(first, len(c))
    if (c[-1] - level) * side <= 0:
        return "failed"
    if len([i for i in after if (c[i] - level) * side > 0]) < 2:
        return None
    touched = any(abs((l[i] if side > 0 else h[i]) - level) <= level * 0.0005 for i in after if i > first)
    return "retest" if touched else "confirmed"


# ---------------------------------------------------------------- data

def gather(store, folder=None, now=None, chain_doc=None):
    now = now or datetime.datetime.now(IST)
    got = store.bars([("^NSEI", "5m60"), ("NIFTYBEES", "5m60"), ("^INDIAVIX", "5m60"), ("^NSEI", "10y"),
                      ("^NSEI", "1h730"), ("^INDIAVIX", "10y")])
    m5, etf = got.get(("^NSEI", "5m60")), got.get(("NIFTYBEES", "5m60"))
    if not m5:
        raise nifty.DataError("no NIFTY 5-minute bars from Yahoo")
    m5 = session(m5)
    if chain_doc is None and folder:
        try:
            with open(os.path.join(folder, "trader", "options.json"), encoding="utf-8") as fh:
                chain_doc = json.load(fh)
        except (OSError, ValueError):
            chain_doc = None
    return {"now": now, "m5": m5, "etf": session(etf) if etf else None, "vix5": got.get(("^INDIAVIX", "5m60")),
            "d1": got.get(("^NSEI", "10y")), "h1": got.get(("^NSEI", "1h730")), "vixd": got.get(("^INDIAVIX", "10y")),
            "chain": chain_doc}


# ---------------------------------------------------------------- the analysis

def analyse(data, risk=RISK, lot=LOT, now=None, entry_minutes=5):
    """entry_minutes: the entry bars' length (5 live; 60 in the backtest, where the opening range is the
    first hour and the 15-minute view is the hourly one)."""
    now = now or data["now"]
    bar = datetime.timedelta(minutes=entry_minutes)
    m5 = data["m5"]
    done = [i for i, t in enumerate(m5["t"]) if t + bar <= now]          # finished bars only
    if len(done) < 30:
        raise nifty.DataError("too few finished bars")
    m5 = {k: [m5[k][i] for i in done] for k in m5}
    t_last = m5["t"][-1]
    day = t_last.date()
    live = day == now.date() and OPEN <= now.time() < CLOSE and (now - t_last - bar).total_seconds() < 15 * 60
    status = "delayed" if live else "stale"
    stamp = (t_last + bar).strftime("%Y-%m-%d %H:%M")
    or_n = max(1, 15 // entry_minutes)
    spot = m5["c"][-1]
    snap = {"spot": item(round(spot, 2), "Yahoo ^NSEI 5-minute", stamp, status,
                         None if live else "the market is %s: this is the last bar" % ("closed" if not (OPEN <= now.time() < CLOSE) or now.weekday() >= 5 else "not updating")),
            "futures": item(None, None, None, "unavailable")}
    vx = data.get("vix5")
    vix = vx["c"][-1] if vx and vx.get("c") else None
    snap["vix"] = item(round(vix, 2) if vix else None, "Yahoo ^INDIAVIX 5-minute",
                       vx["t"][-1].strftime("%Y-%m-%d %H:%M") if vix else None, status if vix else "unavailable")
    days = group(m5, lambda t: t.date())
    today = days[-1]
    prev = days[-2] if len(days) > 1 else None
    snap["today_ohlc"] = item({"open": today[1], "high": today[2], "low": today[3], "close": today[4]}, "from 5-minute bars", stamp, status)
    snap["prev_ohlc"] = item({"open": prev[1], "high": prev[2], "low": prev[3], "close": prev[4]} if prev else None,
                             "from 5-minute bars", prev[0].isoformat() if prev else None, "observed" if prev else "unavailable")
    tb = {k: [m5[k][i] for i in range(len(m5["t"])) if m5["t"][i].date() == day] for k in m5}

    # ---- timeframes
    d1 = data.get("d1")
    tf = {}
    if d1 and len(d1["c"]) > 60:
        dc = [c for t, c in zip(d1["t"], d1["c"]) if t.date() < day] + [spot]
        weeks = group({"t": d1["t"], "o": d1["o"], "h": d1["h"], "l": d1["l"], "c": d1["c"], "v": d1["v"]},
                      lambda t: t.isocalendar()[:2])
        months = group({"t": d1["t"], "o": d1["o"], "h": d1["h"], "l": d1["l"], "c": d1["c"], "v": d1["v"]},
                       lambda t: (t.year, t.month))
        tf["monthly"] = trend([r[4] for r in months])
        tf["weekly"] = trend([r[4] for r in weeks])
        tf["daily"] = trend(dc)
        dh = [h for t, h in zip(d1["t"], d1["h"]) if t.date() < day]
        dl = [x for t, x in zip(d1["t"], d1["l"]) if t.date() < day]
        datr = ind.atr_series(dh, dl, dc[:-1], 14)[-1]
    else:
        datr = None
    h1 = data.get("h1")
    tf["hourly"] = trend(session(h1)["c"]) if h1 else 0
    m15 = cols(group(m5, lambda t: (t.date(), t.hour, (t.minute // 15)))) if entry_minutes < 15 else m5
    tf["m15"] = trend(m15["c"])
    tf["m5"] = trend(m5["c"])

    # ---- 5-minute indicators (volume from NIFTYBEES on the same bars)
    c, h, l = m5["c"], m5["h"], m5["l"]
    e = {n: last(ind.ema(c, n)) for n in (9, 20, 50, 200)}
    rsi = last(ind.rsi_series(c, 14))
    line, sig_, hist = ind.macd(c)
    hist_now, hist_prev = last(hist), (hist[-2] if len(hist) > 1 else None)
    _, st_dir = ind.supertrend(h, l, c, 10, 3.0)
    atr5 = last(ind.atr_series(h, l, c, 14))
    bb_mid, bb_up, bb_lo, bb_pb, bb_bw = ind.bollinger(c, 20, 2.0)
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    vol = None
    vw = None
    if data.get("etf"):
        et = data["etf"]
        ev = {t: v for t, v in zip(et["t"], et["v"])}
        tv = [ev.get(t, 0) for t in tb["t"]]
        if any(tv):
            vw = ind.vwap(tb["h"], tb["l"], tb["c"], tv)[-1]
            allv = [ev.get(t, 0) for t in m5["t"]]
            vr = ind.volume_ratio(allv, 20)
            vol = last(vr)
    m15_atr = last(ind.atr_series(m15["h"], m15["l"], m15["c"], 14))
    k5 = {"ema": {str(k): round(v, 2) if v else None for k, v in e.items()}, "vwap": round(vw, 2) if vw else None,
          "rsi": round(rsi, 1) if rsi else None, "macd_hist": round(hist_now, 2) if hist_now is not None else None,
          "macd_rising": hist_now is not None and hist_prev is not None and hist_now > hist_prev,
          "supertrend": st_dir[-1], "atr5": round(atr5, 2) if atr5 else None, "atr15": round(m15_atr, 2) if m15_atr else None,
          "atr_daily": round(datr, 1) if datr else None, "bb_pctb": round(last(bb_pb), 2) if last(bb_pb) is not None else None,
          "adx": round(last(adx), 1) if last(adx) else None, "plus_di": round(last(pdi), 1) if last(pdi) else None,
          "minus_di": round(last(mdi), 1) if last(mdi) else None, "rel_volume": round(vol, 2) if vol else None}

    # ---- structure (15-minute swings), levels and today's behaviour
    s15, s_text, hs, ls = structure(m15["h"], m15["l"])
    orh = max(tb["h"][:or_n]) if len(tb["h"]) >= or_n else None
    orl = min(tb["l"][:or_n]) if len(tb["l"]) >= or_n else None
    pdh, pdl, pdc = (prev[2], prev[3], prev[4]) if prev else (None, None, None)
    gap = (today[1] / pdc - 1) * 100 if pdc else None
    gap_filled = None
    if gap is not None and abs(gap) >= 0.2:
        gap_filled = (min(tb["l"]) <= pdc) if gap > 0 else (max(tb["h"]) >= pdc)
    tc, th, tl = tb["c"][or_n:], tb["h"][or_n:], tb["l"][or_n:]
    lv = {"or_high": level_state(tc, th, tl, orh, 1), "or_low": level_state(tc, th, tl, orl, -1),
          "pdh": level_state(tb["c"], tb["h"], tb["l"], pdh, 1), "pdl": level_state(tb["c"], tb["h"], tb["l"], pdl, -1)}
    ms = {"structure": s15, "structure_text": s_text, "swing_highs": [round(x[2], 2) for x in hs],
          "swing_lows": [round(x[2], 2) for x in ls], "pdh": pdh, "pdl": pdl, "pdc": pdc, "or_high": orh, "or_low": orl,
          "gap_pct": round(gap, 2) if gap is not None else None, "gap_filled": gap_filled, "levels": lv}

    # ---- India VIX percentile over a year (a stand-in for IV rank)
    vd = data.get("vixd")
    vix_pct = None
    if vd and vix:
        yr = [x for t, x in zip(vd["t"], vd["c"]) if (day - t.date()).days <= 365]
        if yr:
            vix_pct = round(sum(1 for x in yr if x <= vix) / len(yr), 3)

    # ---- direction: score the direction-dependent parts both ways and keep the stronger
    def part1(side):
        pts, why = 0, []
        for name, w in (("daily", 4), ("hourly", 3), ("weekly", 2), ("monthly", 1)):
            if tf.get(name) == side:
                pts += w
                why.append(name)
        return pts, "agrees on " + (", ".join(why) if why else "no timeframe")

    def part2(side):
        pts, why = 0, []
        if s15 == side:
            pts += 3
            why.append(s_text)
        brk = lv["or_high" if side > 0 else "or_low"]
        pdl_ = lv["pdh" if side > 0 else "pdl"]
        if brk in ("confirmed", "retest"):
            pts += 3 + (1 if brk == "retest" else 0)
            why.append("opening range broken (%s)" % brk)
        if pdl_ in ("confirmed", "retest"):
            pts += 2
            why.append("previous day's %s broken (%s)" % ("high" if side > 0 else "low", pdl_))
        against = lv["or_low" if side > 0 else "or_high"]
        if against in ("failed", "swept") or (lv["pdl" if side > 0 else "pdh"] in ("failed", "swept")):
            pts += 1
            why.append("a failed move the other way (liquidity sweep)")
        if gap is not None and abs(gap) >= 0.2 and ((gap > 0) == (side > 0)) and not gap_filled:
            pts += 1
            why.append("gap held")
        mine = lv["or_high" if side > 0 else "or_low"]
        if mine == "failed":
            pts = max(0, pts - 4)
            why.append("its own breakout failed")
        return min(10, pts), "; ".join(why) or "no structure in this direction"

    def part3(side):
        pts, why = 0, []
        if vw and (spot - vw) * side > 0:
            pts += 3
            why.append("price %s VWAP %.0f" % ("above" if side > 0 else "below", vw))
        if e[9] and e[20] and (e[9] - e[20]) * side > 0:
            pts += 2
            why.append("EMA 9 %s 20" % (">" if side > 0 else "<"))
        if tf["m15"] == side:
            pts += 2
            why.append("15-minute EMA trend")
        if e[200] and (spot - e[200]) * side > 0:
            pts += 3
            why.append("price %s EMA 200" % ("above" if side > 0 else "below"))
        return pts, "; ".join(why) or "VWAP and EMAs do not confirm"

    def part4(side):
        pts, why = 0, []
        if rsi is not None:
            ok = (55 <= rsi <= 72) if side > 0 else (28 <= rsi <= 45)
            if ok:
                pts += 3
                why.append("RSI %.0f" % rsi)
            elif (rsi > 72 and side > 0) or (rsi < 28 and side < 0):
                why.append("RSI %.0f is stretched" % rsi)
        if hist_now is not None and hist_now * side > 0:
            pts += 2
            why.append("MACD histogram %s" % ("positive" if side > 0 else "negative"))
            if (k5["macd_rising"] and side > 0) or (not k5["macd_rising"] and side < 0):
                pts += 1
        if last(adx) and last(adx) > 20 and ((last(pdi) - last(mdi)) * side > 0):
            pts += 2
            why.append("ADX %.0f with %s" % (last(adx), "+DI" if side > 0 else "-DI"))
        if vol and vol >= 1.2:
            pts += 2
            why.append("volume %.1fx" % vol)
        return pts, "; ".join(why) or "no momentum"

    sides = {}
    for side in (1, -1):
        p = [part1(side), part2(side), part3(side), part4(side)]
        sides[side] = (sum(x[0] for x in p), p)
    bull, bear = sides[1][0], sides[-1][0]
    side = 1 if bull > bear else -1
    margin = abs(bull - bear)
    bias = ("Bullish" if side > 0 else "Bearish") if margin >= 8 else "Sideways"

    # ---- the option chain, if it is today's
    ch = data.get("chain") or {}
    chain_today = bool(ch.get("rows")) and str(ch.get("as_of", ""))[:10] == day.isoformat()
    chain_note = None if chain_today else ("no option chain" if not ch.get("rows") else
                                          "the saved chain is from %s, not today: not used" % ch.get("as_of"))
    an = (ch.get("analysis") or {}) if chain_today else {}
    kind = "CE" if side > 0 else "PE"
    exp = optbook.next_expiry(day)
    t_now = t_last + bar
    atm = round(spot / STEP) * STEP
    itm = atm - STEP if kind == "CE" else atm + STEP
    vol_pct = vix or 14.0

    def leg_of(strike):
        if not chain_today:
            return None
        row = next((r for r in ch["rows"] if r.get("strike") == strike), None)
        return (row or {}).get(kind.lower())

    # ---- stop and targets on NIFTY, from the nearest technical level against the trade
    buf = 0.1 * (m15_atr or 20)
    cands = []
    for x in ([vw, orh if side > 0 else orl, pdh if side > 0 else pdl] + [v[2] for v in (ls if side > 0 else hs)]):
        if x is not None and (spot - x) * side > 0:
            cands.append(x)
    stop_lvl = (max(cands) - buf if side > 0 else min(cands) + buf) if cands else spot - side * 1.5 * (m15_atr or 30)
    stop_pts = max(15.0, abs(spot - stop_lvl))
    stop_lvl = spot - side * stop_pts
    wall = an.get("resistance") if side > 0 else an.get("support")
    t1 = spot + side * 2 * stop_pts
    t2 = spot + side * 3 * stop_pts
    if wall and (wall - t1) * side > 0:
        t2 = wall
    move_t1 = abs(t1 - spot)

    # ---- contracts: ATM and one strike in the money
    hold_h = 1.5

    def contract(strike):
        leg = leg_of(strike)
        iv = (leg or {}).get("iv")
        ivp = iv * 100 if iv else vol_pct
        ltp = (leg or {}).get("ltp")
        model = optbook.premium(spot, strike, exp, t_now, ivp, kind)
        prem = ltp if ltp else model
        g = optbook.greeks(spot, strike, exp, t_now, ivp, kind)
        later = t_now + datetime.timedelta(hours=hold_h)
        p_stop = optbook.premium(stop_lvl, strike, exp, later, ivp, kind)
        p_t1 = optbook.premium(t1, strike, exp, later, ivp, kind)
        p_t2 = optbook.premium(t2, strike, exp, later, ivp, kind)
        if ltp:                                        # carry the model's moves onto the observed price
            p_stop, p_t1, p_t2 = (ltp + (x - model) for x in (p_stop, p_t1, p_t2))
        cost = optbook.option_costs(prem, p_t1, lot)["total"]
        loss_lot = (prem - p_stop) * lot + optbook.option_costs(prem, p_stop, lot)["total"]
        gain_lot = (p_t1 - prem) * lot - cost
        bid, ask = (leg or {}).get("bid"), (leg or {}).get("ask")
        spread = (ask - bid) / ((ask + bid) / 2) * 100 if bid and ask else None
        lots = int(risk // loss_lot) if loss_lot > 0 else 0
        return {"strike": strike, "kind": kind, "expiry": exp.isoformat(), "premium": round(prem, 2),
                "premium_source": "observed (chain %s)" % ch.get("as_of") if ltp else "calculated (Black-Scholes, VIX %.2f)" % vol_pct,
                "iv": round(ivp, 2), "iv_source": "observed (chain)" if iv else "assumed = India VIX",
                "greeks": g, "stop_premium": round(p_stop, 2), "t1_premium": round(p_t1, 2), "t2_premium": round(p_t2, 2),
                "loss_per_lot": round(loss_lot, 0), "gain_per_lot_t1": round(gain_lot, 0),
                "rr": round(gain_lot / loss_lot, 2) if loss_lot > 0 else None, "lots": lots,
                "max_risk": round(lots * loss_lot, 0), "costs_per_lot": round(cost, 0), "spread_pct": round(spread, 2) if spread else None,
                "theta_share": round(abs(g["theta"]) / prem, 3) if prem else None}

    cons = [dict(contract(atm), moneyness="ATM"), dict(contract(itm), moneyness="1 strike ITM")]
    pick = max(cons, key=lambda x: ((x["rr"] or 0) >= RR_MIN and x["lots"] > 0, x["rr"] or 0, abs(x["greeks"]["delta"])))
    dte = (exp - day).days

    def part5():
        if not chain_today:
            return 0, "chain unavailable or stale: no chain confirmation"
        pts, why = 0, []
        pcr = an.get("pcr")
        if pcr is not None and ((pcr >= 1.0) if side > 0 else (pcr <= 0.9)):
            pts += 2
            why.append("PCR %.2f" % pcr)
        if wall is None or (wall - t1) * side > 0:
            pts += 3
            why.append("room to the %s wall%s" % ("call" if side > 0 else "put", " at %s" % wall if wall else ""))
        dc_, dp_ = an.get("near_call_oi_change"), an.get("near_put_oi_change")
        if dc_ is not None and dp_ is not None:
            day_up = spot > today[1]
            if side > 0 and dp_ > dc_ and day_up:
                pts += 3
                why.append("put writing while NIFTY rises (short buildup in puts)")
            if side < 0 and dc_ > dp_ and not day_up:
                pts += 3
                why.append("call writing while NIFTY falls (short buildup in calls)")
        mp = an.get("max_pain")
        if mp and (mp - spot) * side > 0:
            pts += 1
            why.append("max pain %s on this side" % mp)
        if pick["spread_pct"] is not None and pick["spread_pct"] <= 2:
            pts += 1
            why.append("spread %.1f%%" % pick["spread_pct"])
        return pts, "; ".join(why) or "the chain does not confirm"

    def part6():
        pts, why = 0, []
        d = abs(pick["greeks"]["delta"])
        if 0.4 <= d <= 0.65:
            pts += 3
            why.append("delta %.2f" % d)
        if pick["theta_share"] is not None and pick["theta_share"] <= 0.08:
            pts += 2
            why.append("theta %.1f%% of premium a day" % (pick["theta_share"] * 100))
        if dte >= 2:
            pts += 2
            why.append("%d days to expiry" % dte)
        if vix_pct is not None and 0.2 <= vix_pct <= 0.8:
            pts += 2
            why.append("VIX at its %d%% 1-year percentile" % round(vix_pct * 100))
        if pick["greeks"]["vega"] <= pick["premium"] * 0.1:
            pts += 1
        return pts, "; ".join(why) or "Greeks or IV unsuitable"

    def part7():
        pts, why = 0, []
        rr = pick["rr"] or 0
        pts += 6 if rr >= RR_PREFER else 4 if rr >= RR_MIN else 2 if rr >= 1 else 0
        why.append("reward/risk %.2f on the premium" % rr)
        if pick["lots"] >= 1:
            pts += 2
            why.append("%d lot(s) would fit Rs %.0f" % (pick["lots"], risk))
        if move_t1 >= MIN_MOVE and (k5["atr_daily"] is None or move_t1 <= 0.8 * k5["atr_daily"]):
            pts += 2
            why.append("target 1 is %.0f NIFTY points away" % move_t1)
        return min(10, pts), "; ".join(why)

    parts = sides[side][1] + [part5(), part6(), part7()]
    names = ["Higher-timeframe trend", "Price action and structure", "VWAP and EMA", "Momentum and volume",
             "Option chain", "Greeks and IV", "Risk-reward"]
    score = sum(p[0] for p in parts)

    # ---- the entry checks; any failure is NO TRADE
    checks = [
        ("Directional bias is clear", bias != "Sideways", "bullish %d vs bearish %d on the first four parts" % (bull, bear)),
        ("Price confirms the setup", parts[1][0] >= 4 and parts[2][0] >= 5, "structure %d/10, VWAP/EMA %d/10" % (parts[1][0], parts[2][0])),
        ("Option chain supports the direction", chain_today and parts[4][0] >= 5, chain_note or "chain %d/10" % parts[4][0]),
        ("Contract liquidity is adequate", chain_today and (pick["spread_pct"] is None or pick["spread_pct"] <= 2),
         "no live bid/ask" if not chain_today else "spread %s%%" % pick["spread_pct"]),
        ("Reward justifies premium and costs", (pick["rr"] or 0) >= RR_MIN and move_t1 >= MIN_MOVE,
         "reward/risk %s, target 1 %.0f points away" % (pick["rr"], move_t1)),
        ("Stop-loss is technically justified", bool(cands), "stop beyond the nearest level" if cands else "no level behind the price: ATR stop"),
        ("Maximum loss within Rs %.0f" % risk, pick["lots"] >= 1, "Rs %.0f a lot" % pick["loss_per_lot"]),
        ("Live data", live, "last bar %s" % stamp),
    ]
    passed = all(x[1] for x in checks)
    if score >= STRONG and passed:
        decision = "BUY " + kind
    else:
        decision = "NO TRADE"
    grade = "strong" if score >= STRONG else "moderate: wait for confirmation" if score >= MODERATE else "no trade"
    conflicts = []
    for n_, a, b in (("daily", tf.get("daily"), side), ("hourly", tf.get("hourly"), side), ("5-minute", tf.get("m5"), side)):
        if a and a != b:
            conflicts.append("%s trend points the other way" % n_)
    if rsi is not None and ((rsi > 72 and side > 0) or (rsi < 28 and side < 0)):
        conflicts.append("RSI %.0f is stretched in the trade's direction" % rsi)
    if lv["or_high" if side > 0 else "or_low"] == "failed":
        conflicts.append("the opening-range breakout in this direction failed")
    risks = ["Option buyers lose premium to time decay (theta %.1f a day per unit)" % pick["greeks"]["theta"],
             "A reversal through %.0f invalidates the setup" % stop_lvl]
    if dte <= 1:
        risks.append("Expiry is %s: gamma and theta are extreme" % ("today" if dte == 0 else "tomorrow"))
    if not live:
        risks.append("Prices are not live; recheck before acting")
    regime = ("trending " + ("up" if tf.get("daily", 0) > 0 else "down") if tf.get("daily") else "range-bound") + \
             (", high volatility" if vix_pct is not None and vix_pct > 0.8 else ", low volatility" if vix_pct is not None and vix_pct < 0.2 else "")
    missing = list(UNAVAILABLE) + ([chain_note] if chain_note else [])
    return {
        "timestamp": now.strftime("%Y-%m-%d %H:%M IST"), "snapshot": snap, "regime": regime, "bias": bias,
        "decision": decision, "grade": grade, "score": score, "parts": [{"name": n, "score": p[0], "why": p[1]} for n, p in zip(names, parts)],
        "bull_bear": [bull, bear], "timeframes": tf, "indicators": k5, "structure": ms, "vix_percentile": vix_pct,
        "chain": {"used": chain_today, "note": chain_note, "pcr": an.get("pcr"), "max_pain": an.get("max_pain"),
                  "call_wall": an.get("resistance"), "put_wall": an.get("support"), "straddle": an.get("straddle"),
                  "atm_iv": an.get("atm_iv"), "source": ch.get("source"), "as_of": ch.get("as_of")},
        "contracts": cons, "pick": pick, "stop_level": round(stop_lvl, 2), "t1_level": round(t1, 2), "t2_level": round(t2, 2),
        "stop_pts": round(stop_pts, 1), "move_t1": round(move_t1, 1), "checks": [{"check": a, "ok": bool(b), "detail": c} for a, b, c in checks],
        "conflicts": conflicts, "risks": risks, "missing": missing, "holding": "intraday, out by 15:15 (no overnight hold planned)",
        "risk_budget": risk, "lot": lot}


# ---------------------------------------------------------------- the report, in the fixed format

def render(r):
    s, p = r["snapshot"], r["pick"]
    f = lambda x: "-" if x is None else ("%.2f" % x if isinstance(x, float) else str(x))
    tag = lambda it: "%s [%s, %s%s]" % (f(it["value"]), it["status"], it["source"] or "no source", ", " + it["as_of"] if it["as_of"] else "")
    trade = r["decision"] != "NO TRADE"
    out = ["MARKET SNAPSHOT",
           "  Timestamp:      %s" % r["timestamp"],
           "  NIFTY spot:     %s" % tag(s["spot"]),
           "  NIFTY futures:  unavailable",
           "  India VIX:      %s  (1-year percentile %s, calculated)" % (tag(s["vix"]), f(r["vix_percentile"])),
           "  Market regime:  %s" % r["regime"],
           "  Overall bias:   %s (bullish %d / bearish %d of 40)" % (r["bias"], r["bull_bear"][0], r["bull_bear"][1]), "",
           "TRADE SETUP",
           "  Decision:       %s" % r["decision"]]
    if True:
        out += ["  %s:" % ("Contract" if trade else "Best candidate (not a trade)"),
                "    Strike:       %s %s (expiry %s)" % (p["strike"], p["kind"], p["expiry"]),
                "    Entry premium:%s  [%s]" % (f(p["premium"]), p["premium_source"]),
                "    Stop-loss:    premium %s  (NIFTY %s)" % (f(p["stop_premium"]), f(r["stop_level"])),
                "    Target 1:     premium %s  (NIFTY %s)" % (f(p["t1_premium"]), f(r["t1_level"])),
                "    Target 2:     premium %s  (NIFTY %s)" % (f(p["t2_premium"]), f(r["t2_level"])),
                "    Holding:      %s" % r["holding"],
                "    Lots:         %d  (lot %d)" % (p["lots"] if trade else 0, r["lot"]),
                "    Max risk:     Rs %s of Rs %.0f (Rs %s a lot, costs included)" % (f(p["max_risk"] if trade else 0), r["risk_budget"], f(p["loss_per_lot"])),
                "    Costs:        about Rs %s a lot per round trip" % f(p["costs_per_lot"]),
                "    Reward/risk:  %s (target 1, on the premium, after costs)" % f(p["rr"]),
                "  ATM against one strike in the money:"]
        for c in r["contracts"]:
            out.append("    %s %s (%s): premium %s, delta %.2f, theta %.2f/day, loss Rs %s a lot, reward/risk %s, %d lot(s)%s" % (
                c["strike"], c["kind"], c["moneyness"], f(c["premium"]), c["greeks"]["delta"], c["greeks"]["theta"], f(c["loss_per_lot"]),
                f(c["rr"]), c["lots"], "  <- chosen" if c is p else ""))
    out += ["", "EVIDENCE"]
    for x in r["parts"]:
        out.append("  %-27s %2d/10  %s" % (x["name"] + ":", x["score"], x["why"]))
    g = p["greeks"]
    out.append("  Greeks (%s):  delta %.2f · gamma %.5f · theta %.2f/day · vega %.2f · IV %.2f%% [%s]" % (
        p["kind"], g["delta"], g["gamma"], g["theta"], g["vega"], p["iv"], p["iv_source"]))
    out.append("  Key invalidation level:     NIFTY %s" % f(r["stop_level"]))
    out += ["", "CONFIDENCE", "  Signal score:   %d / 70 (%s). A research heuristic, not a probability of profit." % (r["score"], r["grade"]),
            "  Entry checks:"]
    for c in r["checks"]:
        out.append("    [%s] %s: %s" % ("x" if c["ok"] else " ", c["check"], c["detail"]))
    out.append("  Missing data:   " + "; ".join(r["missing"]))
    out.append("  Conflicts:      " + ("; ".join(r["conflicts"]) or "none found"))
    out.append("  Key risks:      " + "; ".join(r["risks"]))
    out += ["", "FINAL DECISION"]
    if trade:
        out.append("  %s %s %s: the score is %d/70 and every entry check passes. Exit at the stop or by 15:15." % (
            r["decision"], p["strike"], p["kind"], r["score"]))
    else:
        failed = [c["check"] for c in r["checks"] if not c["ok"]]
        out.append("  NO TRADE – WAIT FOR A BETTER SETUP. Score %d/70 (%s)%s." % (
            r["score"], r["grade"], "; failed: " + ", ".join(failed) if failed else ""))
    out.append("  Not financial advice. Observed = read from the source shown; calculated = worked out here; assumed = stated.")
    return "\n".join(out)


def run(store, folder=None, risk=RISK, lot=LOT, now=None):
    return analyse(gather(store, folder, now), risk, lot, now)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY options buying: one checked recommendation, or NO TRADE.")
    ap.add_argument("cmd", nargs="?", default="now", choices=("now", "backtest"))
    ap.add_argument("--folder", default=".")
    ap.add_argument("--risk", type=float, default=RISK)
    ap.add_argument("--lot", type=int, default=LOT)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "backtest":
            bt = _load("optbacktest")
            r = bt.run(Bars(True), a.risk, a.lot)
            print(json.dumps(r, indent=1) if a.json else bt.render(r))
            return 0
        r = run(Bars(True), a.folder, a.risk, a.lot)
    except (nifty.DataError, OSError, ValueError) as e:
        print("optengine.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1, default=str) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
