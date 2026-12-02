#!/usr/bin/env python3
"""The option version of a NIFTY call: which side (PE or CE), which strike, the target and stop on NIFTY
and on the premium, and the dummy trade's P&L after option costs. Standard library only.

A bearish call (SHORT) is the PUT side: buy the at-the-money PE. A bullish call (LONG) is the CALL side:
buy the at-the-money CE. The strike is NIFTY rounded to the nearest 50; the expiry is the next weekly
NIFTY expiry after the trade day (Tuesday; on a Tuesday, the one a week on, so the option is never bought
on its last day).

Target and stop are set on NIFTY, where the signal is: the stop STOP_PTS against the call, the target
TARGET_R times that in its favour. The option is sold when a 5-minute NIFTY bar touches either (the stop
first if one bar touches both), or at FLAT_BY otherwise. Premium levels are what the option would be
worth with NIFTY at the target or the stop at the time of entry; later they are lower (time decay).

Prices. Free intraday option prices do not exist for a script, so each premium is the Black-Scholes value
from the NIFTY level at that bar, India VIX at that bar as the volatility (it is the market's 30-day
implied volatility of NIFTY options) and the time left to expiry. Real weekly premiums differ, most near
expiry and when the smile is steep, so treat the rupees as an estimate; the side, the strike and the
NIFTY levels are exact. With a Kite token, dashboard/options.py shows the live chain.

Option costs per round trip (NSE, a discount broker): Rs 20 an order, STT 0.1% of the sell premium,
NSE transaction charge 0.03503% of the premium turnover, SEBI Rs 10 a crore, stamp duty 0.003% of the
buy, GST 18% on brokerage and charges, and SLIPPAGE premium points each way. Not financial advice.
"""

import datetime
import importlib.util
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("ob_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


options = _load("options")
IST = options.IST
LOT = 65
STEP = 50
RATE = 0.065
STOP_PTS = 100.0
TARGET_R = 2.0
FLAT_BY = datetime.time(15, 15)
SLIPPAGE = 0.5
COSTS = {"brokerage": 20.0, "stt_sell": 0.001, "exchange": 0.0003503, "sebi": 0.000001, "stamp_buy": 0.00003, "gst": 0.18}


TUESDAY_FROM = datetime.date(2025, 9, 1)     # NSE moved NIFTY's weekly expiry from Thursday to Tuesday


def expiry_weekday(day):
    return 1 if day >= TUESDAY_FROM else 3


def is_expiry_day(day):
    return day.weekday() == expiry_weekday(day)


def next_expiry(day):
    """The next weekly expiry after `day`: Tuesday from September 2025, Thursday before. On an expiry day,
    the following week's, so the option is never bought on its last day. (Exchange holidays that move an
    expiry a day earlier are not modelled.)"""
    wd = expiry_weekday(day)
    ahead = (wd - day.weekday()) % 7 or 7
    nxt = day + datetime.timedelta(days=ahead)
    if expiry_weekday(nxt) != wd:                  # the switch falls inside the week
        ahead = (expiry_weekday(nxt) - day.weekday()) % 7 or 7
        nxt = day + datetime.timedelta(days=ahead)
    return nxt


def greeks(S, K, expiry, t, vol_pct, kind):
    """Black-Scholes delta, gamma, theta (rupees a day) and vega (rupees per 1 point of IV)."""
    T = options.years_to_expiry(expiry.isoformat(), t)
    sig = vol_pct / 100.0
    if T <= 0 or sig <= 0:
        return {"delta": options.delta(S, K, T, RATE, sig, kind), "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    sq = math.sqrt(T)
    d1 = (math.log(S / K) + (RATE + sig * sig / 2) * T) / (sig * sq)
    d2 = d1 - sig * sq
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    gamma = pdf / (S * sig * sq)
    vega = S * pdf * sq / 100.0
    if kind == "CE":
        theta = -S * pdf * sig / (2 * sq) - RATE * K * math.exp(-RATE * T) * options._ncdf(d2)
    else:
        theta = -S * pdf * sig / (2 * sq) + RATE * K * math.exp(-RATE * T) * options._ncdf(-d2)
    return {"delta": round(options.delta(S, K, T, RATE, sig, kind), 4), "gamma": round(gamma, 6),
            "theta": round(theta / 365.0, 2), "vega": round(vega, 2)}


def side_of(call):
    return ("CE", "CALL side (bullish)") if call > 0 else ("PE", "PUT side (bearish)")


def premium(S, K, expiry, t, vix, kind):
    T = options.years_to_expiry(expiry.isoformat(), t)
    return options.bs_price(S, K, T, RATE, vix / 100.0, kind)


def option_costs(buy, sell, qty, c=None):
    c = dict(COSTS, **(c or {}))
    bv, sv = buy * qty, sell * qty
    t = bv + sv
    brk, exc, seb = 2 * c["brokerage"], t * c["exchange"], t * c["sebi"]
    parts = {"brokerage": brk, "stt": sv * c["stt_sell"], "exchange": exc, "sebi": seb, "stamp": bv * c["stamp_buy"],
             "gst": (brk + exc + seb) * c["gst"], "slippage": 2 * SLIPPAGE * qty}
    parts = {k: round(v, 2) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 2)
    return parts


def vix_at(vix, t):
    """India VIX at or before time t (the last known value), from 5-minute bars."""
    if not vix or not vix.get("t"):
        return None
    lo, hi = 0, len(vix["t"])
    while lo < hi:
        mid = (lo + hi) // 2
        if vix["t"][mid] <= t:
            lo = mid + 1
        else:
            hi = mid
    return vix["c"][lo - 1] if lo else vix["c"][0]


def trade(idx, vix, k, call, now, stop=STOP_PTS, target_r=TARGET_R, lot=LOT, minutes=5):
    """The option trade for a call at index bar k (in at that bar's close, `minutes` after it opened)."""
    kind, label = side_of(call)
    bar = datetime.timedelta(minutes=minutes)
    t_in = idx["t"][k] + bar
    S = idx["c"][k]
    K = round(S / STEP) * STEP
    exp = next_expiry(t_in.date())
    v_in = vix_at(vix, idx["t"][k]) or 14.0
    p_in = premium(S, K, exp, t_in, v_in, kind)
    tgt_lvl, stop_lvl = S + call * stop * target_r, S - call * stop
    p_tgt = premium(tgt_lvl, K, exp, t_in, v_in, kind)
    p_stop = premium(stop_lvl, K, exp, t_in, v_in, kind)
    day = idx["t"][k].date()
    flat = datetime.datetime.combine(day, FLAT_BY, IST)
    exit_s, how, t_out = None, None, None
    for i in range(k + 1, len(idx["t"])):
        ti = idx["t"][i]
        if ti.date() != day or ti >= flat:
            break
        end = ti + bar
        if end > now:
            break
        hi, lo = idx["h"][i], idx["l"][i]
        if (call > 0 and lo <= stop_lvl) or (call < 0 and hi >= stop_lvl):
            exit_s, how, t_out = stop_lvl, "stop", end
            break
        if (call > 0 and hi >= tgt_lvl) or (call < 0 and lo <= tgt_lvl):
            exit_s, how, t_out = tgt_lvl, "target", end
            break
        exit_s, t_out = idx["c"][i], end
    done = how is not None or now >= flat or now.date() > day
    if exit_s is None:                                  # nothing after the entry bar yet
        exit_s, t_out = S, t_in
    if how is None:
        how = "flat at %s" % FLAT_BY.strftime("%H:%M") if done else "open"
    v_out = vix_at(vix, t_out - bar) or v_in
    p_out = premium(exit_s, K, exp, t_out, v_out, kind)
    cost = option_costs(p_in, p_out, lot)
    pnl = (p_out - p_in) * lot - cost["total"]
    return {"kind": kind, "side": label, "strike": K, "expiry": exp.isoformat(), "entry_time": t_in.strftime("%H:%M"),
            "nifty_in": round(S, 2), "vix_in": round(v_in, 2), "premium_in": round(p_in, 2),
            "nifty_target": round(tgt_lvl, 2), "nifty_stop": round(stop_lvl, 2),
            "premium_target": round(p_tgt, 2), "premium_stop": round(p_stop, 2),
            "exit_time": t_out.strftime("%H:%M"), "nifty_out": round(exit_s, 2), "premium_out": round(p_out, 2),
            "how": how, "status": "closed" if done else "open", "cost_rs": cost["total"], "pnl_rs": round(pnl, 2),
            "pnl_pts": round(pnl / lot, 2), "direction_right": (exit_s - S) * call > 0, "made_money": pnl > 0,
            "outlay_rs": round(p_in * lot, 2)}


def stats(legs):
    cl = [o for o in legs if o["status"] == "closed"]
    n = len(cl)
    if not n:
        return {"n": 0}
    wins = sum(1 for o in cl if o["made_money"])
    return {"n": n, "wins": wins, "win_rate": round(wins / n, 4), "pnl_rs": round(sum(o["pnl_rs"] for o in cl), 2),
            "targets": sum(1 for o in cl if o["how"] == "target"), "stops": sum(1 for o in cl if o["how"] == "stop"),
            "pe": sum(1 for o in cl if o["kind"] == "PE"), "ce": sum(1 for o in cl if o["kind"] == "CE")}
