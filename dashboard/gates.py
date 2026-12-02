#!/usr/bin/env python3
"""NIFTY options buying, validated by five mandatory gates. Any failed gate is NO TRADE; a gate that
fails for want of data is NO TRADE – INSUFFICIENT DATA. Standard library only.

    python3 dashboard/gates.py                     # the five gates now and the final trade report
    python3 dashboard/gates.py --json

  Gate 1  No-trade filter: sideways markets, false breakouts and conflicting signals.
  Gate 2  Option premium validation: will the contract's premium, not just NIFTY, pay?
  Gate 3  Expiry and volatility: theta and IV over the actual holding period, three price scenarios
          crossed with three IV scenarios.
  Gate 4  Backtest: needs historical option premiums. None exist for a script, so this gate states
          BACKTEST NOT VALIDATED and fails; the estimated-premium backtest is shown for information.
  Gate 5  Execution: executable bid/ask, depth, every charge, net reward/risk of 2 or more, Rs 2,000 cap.

Gates 2 and 5 need today's chain with live bid, ask and depth, and Gate 2 the contract's own candles: a
Kite Connect token gives both (dashboard/options.py). Without them those gates fail as insufficient data.
Since Gate 4 cannot pass without historical option data, the final answer is NO TRADE until such data
is available; the other gates still run so you can see where a setup stands. Not financial advice; it
places no orders.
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
    spec = importlib.util.spec_from_file_location("gt_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


eng = _load("optengine")
optbook, options, ind, nifty = eng.optbook, eng.options, eng.ind, eng.nifty
IST = eng.IST

RISK, LOT = eng.RISK, eng.LOT
NET_RR = 2.0
MAX_SPREAD_PCT = 2.0
QUOTE_MAX_AGE = 120                       # seconds
IV_SHOCK = 2.0                            # IV scenarios: -2, 0, +2 volatility points
_BT = {}                                  # the day's backtest, computed once


def _finished(b, now, minutes=5):
    keep = [i for i, t in enumerate(b["t"]) if t + datetime.timedelta(minutes=minutes) <= now]
    return {k: [b[k][i] for i in keep] for k in b}


def _crossings(xs, ys):
    s = [1 if x > y else -1 for x, y in zip(xs, ys) if x is not None and y is not None]
    return sum(1 for a, b in zip(s, s[1:]) if a != b)


# ---------------------------------------------------------------- Gate 1

def gate1(data, r, now):
    m5 = _finished(eng.session(data["m5"]), now)
    day = m5["t"][-1].date()
    ti = [i for i, t in enumerate(m5["t"]) if t.date() == day]
    c, h, l = m5["c"], m5["h"], m5["l"]
    atr = r["indicators"]["atr5"] or 10.0
    vw = None
    if data.get("etf"):
        ev = {t: v for t, v in zip(data["etf"]["t"], data["etf"]["v"])}
        vols = [ev.get(m5["t"][i], 0) for i in ti]
        if any(vols):
            vw = ind.vwap([h[i] for i in ti], [l[i] for i in ti], [c[i] for i in ti], vols)
    tc = [c[i] for i in ti]
    n = min(20, len(tc))
    out = {"vwap": None, "reasons": [], "evidence": []}
    if vw and n >= 6:
        vw_d = [x for x in vw]
        cross = _crossings(tc[-n:], vw_d[-n:])
        slopes = {k: round((vw_d[-1] - vw_d[-k]) / atr, 2) if len(vw_d) > k else None for k in (5, 10, 15)}
        dist = round((tc[-1] - vw_d[-1]) / atr, 2)
        flat = slopes[10] is not None and abs(slopes[10]) < 0.15
        out["vwap"] = {"value": round(vw_d[-1], 2), "crossings_20": cross, "slope_atr": slopes, "distance_atr": dist, "flat": flat}
        if cross >= 4 and abs(dist) < 1:
            out["reasons"].append("price crossed VWAP %d times in the last %d candles without continuing" % (cross, n))
        if flat:
            out["reasons"].append("VWAP is nearly flat (%.2f ATR over 10 candles)" % slopes[10])
    else:
        out["reasons"].append("VWAP unavailable (no volume) or too few candles today")
        cross, dist, flat = None, 0.0, False
    e9, e20 = ind.ema(c, 9), ind.ema(c, 20)
    ecross = _crossings(e9[-20:], e20[-20:])
    if ecross >= 3:
        out["reasons"].append("EMA 9 and 20 crossed %d times in 20 candles" % ecross)
    lv = r["structure"]["levels"]
    breakout = any(v in ("confirmed", "retest") for v in lv.values())
    adx = r["indicators"]["adx"]
    if adx is not None and adx < 18 and not breakout:
        out["reasons"].append("ADX %.1f below 18 with no confirmed breakout" % adx)
    rsi = r["indicators"]["rsi"]
    if rsi is not None and 45 <= rsi <= 55:
        out["reasons"].append("RSI %.1f stuck between 45 and 55" % rsi)
    rv = r["indicators"]["rel_volume"]
    if breakout and (rv is None or rv < 1.0):
        out["reasons"].append("volume %s does not confirm the breakout" % (rv if rv is not None else "unknown"))
    side = 1 if r["pick"]["kind"] == "CE" else -1
    tf = r["timeframes"]
    against = [k for k in ("hourly", "m15", "m5") if tf.get(k) and tf.get(k) != side]
    if against:
        out["reasons"].append("timeframes disagree: %s point the other way" % ", ".join(against))
    seg = list(range(max(1, len(c) - 20), len(c)))
    ov = []
    for i in seg:
        span = max(h[i], h[i - 1]) - min(l[i], l[i - 1])
        ov.append(max(0.0, min(h[i], h[i - 1]) - max(l[i], l[i - 1])) / span if span > 0 else 1.0)
    overlap = sum(ov) / len(ov) if ov else None
    path = sum(abs(c[i] - c[i - 1]) for i in seg)
    er = abs(c[-1] - c[seg[0] - 1]) / path if path else 0.0
    if (cross is not None and cross >= 4 and er < 0.3) or (flat and overlap is not None and overlap > 0.6):
        regime = "SIDEWAYS"
    elif er >= 0.4 and (cross is None or cross <= 1) and abs(dist) >= 0.5:
        regime = "TRENDING"
    else:
        regime = "TRANSITIONAL"
    strength = "strong" if adx and adx >= 25 else "moderate" if adx and adx >= 18 else "weak"
    confirm = r["bias"] != "Sideways" and not against
    fail = regime == "SIDEWAYS" or len(out["reasons"]) >= 2 or r["bias"] == "Sideways"
    out.update({"regime": regime, "efficiency": round(er, 2), "overlap": round(overlap, 2) if overlap is not None else None,
                "ema_crossings_20": ecross, "trend_strength": "%s (ADX %s)" % (strength, adx),
                "directional_confirmation": "yes" if confirm else "no", "pass": not fail, "missing": False,
                "rejection": "; ".join(out["reasons"]) if fail else "none (a single weak sign is not enough to reject)"})
    return out


# ---------------------------------------------------------------- Gate 2 and 3: the contract's premium

def scenarios(r, now):
    """Premium per lot at target 1, unchanged and the stop, each with IV -2, 0 and +2 points, at the
    planned exit (15:15 or 2 hours on, whichever is sooner); net of option costs."""
    p = r["pick"]
    exp = datetime.date.fromisoformat(p["expiry"])
    t0 = now
    flat = datetime.datetime.combine(now.date(), eng.FLAT_BY, IST)
    t1 = min(flat, now + datetime.timedelta(hours=2)) if now < flat else now
    spot = r["snapshot"]["spot"]["value"]
    out = []
    for name, S in (("favourable", r["t1_level"]), ("unchanged", spot), ("adverse", r["stop_level"])):
        for dv in (-IV_SHOCK, 0.0, IV_SHOCK):
            prem = optbook.premium(S, p["strike"], exp, t1, max(1.0, p["iv"] + dv), p["kind"])
            model0 = optbook.premium(spot, p["strike"], exp, t0, p["iv"], p["kind"])
            prem = p["premium"] + (prem - model0)
            cost = optbook.option_costs(p["premium"], prem, r["lot"])["total"]
            out.append({"scenario": name, "iv_change": dv, "premium": round(prem, 2),
                        "pnl_lot": round((prem - p["premium"]) * r["lot"] - cost, 0)})
    hold_h = max(0.0, (t1 - t0).total_seconds() / 3600)
    return out, round(hold_h, 2)


def decompose(r, hold_h):
    """Premium change to target 1 by Greek: delta, gamma, theta over the hold, and vega for 0 IV change."""
    p, g = r["pick"], r["pick"]["greeks"]
    dS = r["t1_level"] - r["snapshot"]["spot"]["value"]
    delta, gamma = g["delta"] * dS, 0.5 * g["gamma"] * dS * dS
    theta = g["theta"] * hold_h / 24.0
    return {"move_pts": round(dS, 1), "delta": round(delta, 2), "gamma": round(gamma, 2), "theta": round(theta, 2),
            "vega_per_iv_point": g["vega"], "total": round(delta + gamma + theta, 2)}


def gate2(r, leg, candles, sc, hold_h, chain_live):
    p = r["pick"]
    d = decompose(r, hold_h)
    fav = next(x for x in sc if x["scenario"] == "favourable" and x["iv_change"] == 0)
    adv = next(x for x in sc if x["scenario"] == "adverse" and x["iv_change"] == 0)
    checks, missing = [], []
    if not chain_live or not leg or not leg.get("ltp"):
        missing.append("live LTP, bid/ask, volume and OI for %s %s" % (p["strike"], p["kind"]))
    if not candles:
        missing.append("the contract's premium candles (Kite historical data)")
    if candles and len(candles) >= 5:
        cc = [x[4] for x in candles]
        vv = [x[5] for x in candles]
        pv = ind.vwap([x[2] for x in candles], [x[3] for x in candles], cc, vv)[-1] if any(vv) else None
        checks.append(("Premium structure rising", cc[-1] > cc[-4] and min(x[3] for x in candles[-3:]) >= min(x[3] for x in candles[-6:-3])))
        checks.append(("Premium above its VWAP", pv is not None and cc[-1] > pv))
        avgv = sum(vv[-21:-1]) / max(1, len(vv[-21:-1]))
        checks.append(("Premium breakout on volume", avgv > 0 and vv[-1] >= 1.2 * avgv))
    else:
        for name in ("Premium structure rising", "Premium above its VWAP", "Premium breakout on volume"):
            checks.append((name, None))
    checks.append(("Delta sufficient", abs(p["greeks"]["delta"]) >= 0.4))
    checks.append(("Theta acceptable for the hold", abs(d["theta"]) <= 0.25 * max(1e-9, d["delta"] * (1 if d["delta"] > 0 else -1))))
    vp = r["vix_percentile"]
    checks.append(("IV not elevated (India VIX percentile as a stand-in)", vp is not None and vp <= 0.8))
    checks.append(("Target beats costs", fav["pnl_lot"] > 0))
    ok = all(v is True for _, v in checks) and not missing
    return {"contract": "%s %s, expiry %s" % (p["strike"], p["kind"], p["expiry"]), "entry_premium": p["premium"],
            "premium_source": p["premium_source"], "expected_move": d, "target_premium": fav["premium"],
            "max_premium_loss": round(p["premium"] - adv["premium"], 2), "greeks": p["greeks"],
            "checks": [{"check": n, "ok": v} for n, v in checks], "missing": missing, "pass": ok,
            "insufficient": bool(missing)}


def gate3(r, sc, hold_h, now):
    p = r["pick"]
    exp = datetime.date.fromisoformat(p["expiry"])
    dte = (exp - now.date()).days
    sessions = sum(1 for k in range(1, dte + 1) if (now.date() + datetime.timedelta(days=k)).weekday() < 5)
    cls = "standard" if dte > 5 else "enhanced theta checks" if dte >= 2 else "strict expiry-day controls"
    g = {(x["scenario"], x["iv_change"]): x["pnl_lot"] for x in sc}
    fav_c, unch_c, adv_c = g[("favourable", -IV_SHOCK)], g[("unchanged", -IV_SHOCK)], g[("adverse", -IV_SHOCK)]
    theta_lot = round(p["greeks"]["theta"] * hold_h / 24.0 * r["lot"], 0)
    reasons = []
    if fav_c <= 0:
        reasons.append("even reaching target 1, an IV drop of 2 points leaves no profit")
    elif -min(0, unch_c) > 0.3 * fav_c:
        reasons.append("if NIFTY stalls, theta and an IV drop cost Rs %.0f, over 30%% of the target's Rs %.0f" % (-unch_c, fav_c))
    if dte < 2 and (now.time() >= datetime.time(13, 0) or fav_c < 3 * -min(0, adv_c)):
        reasons.append("strict expiry controls: entries after 13:00 or with reward under 3x the risk are refused")
    elif 2 <= dte <= 5 and abs(theta_lot) > 0.15 * max(1, fav_c):
        reasons.append("theta over the hold is over 15% of the expected gain")
    weekend = now.weekday() == 4
    return {"days_to_expiry": dte, "sessions_to_expiry": sessions, "class": cls, "hold_hours": hold_h,
            "theta_impact_lot": theta_lot, "iv_risk": "IV -2 points at target: Rs %+.0f a lot; unchanged: Rs %+.0f" % (fav_c, unch_c),
            "overnight": "none planned (intraday, out by 15:15)" + ("; it is Friday: a weekend hold would add two days of theta" if weekend else ""),
            "scenarios": sc, "reasons": reasons, "pass": not reasons, "insufficient": False}


# ---------------------------------------------------------------- Gate 4

def gate4(store, risk, lot, run_backtest=True):
    today = datetime.datetime.now(IST).date().isoformat()
    bt = _BT.get(today)
    if bt is None and run_backtest:
        try:
            m = _load("optbacktest")
            bt = m.run(store, risk, lot)
            _BT.clear()
            _BT[today] = bt
        except Exception as e:                     # the gate fails either way
            bt = {"error": str(e)}
    info = None
    if bt and not bt.get("error"):
        b = bt.get("best_training") or {}
        info = {"period": "%s to %s" % (bt["from"], bt["to"]), "threshold": bt.get("threshold") or b.get("threshold"),
                "train": bt.get("train") or b.get("train"), "validation": bt.get("validation") or b.get("validation"),
                "test": bt.get("test") or b.get("test"), "estimated_premiums": True}
    return {"status": "BACKTEST NOT VALIDATED",
            "why": "no historical option premiums, chains, IV or bid/ask are available to a script; the backtest below "
                   "uses Black-Scholes premiums from India VIX and cannot validate the strategy",
            "estimated": info, "pass": False, "insufficient": True}


# ---------------------------------------------------------------- Gate 5

def gate5(r, leg, sc, now, chain_live, risk=RISK, lot=LOT):
    p = r["pick"]
    missing = []
    bid, ask = (leg or {}).get("bid"), (leg or {}).get("ask")
    bq, aq = (leg or {}).get("bid_qty"), (leg or {}).get("ask_qty")
    if not chain_live or not bid or not ask:
        missing.append("executable bid and ask for %s %s" % (p["strike"], p["kind"]))
    if chain_live and (bq is None or aq is None):
        missing.append("bid/ask quantities (market depth)")
    out = {"bid": bid, "ask": ask, "bid_qty": bq, "ask_qty": aq, "missing": missing, "insufficient": bool(missing)}
    if missing:
        out.update({"pass": False, "reasons": ["no executable quotes: LTP is never treated as a fill"]})
        return out
    spread = ask - bid
    mid = (ask + bid) / 2
    spread_pct = spread / mid * 100
    tick = 0.05
    entry = ask + tick                                   # pay the ask, one tick worse
    fav = next(x for x in sc if x["scenario"] == "favourable" and x["iv_change"] == 0)["premium"]
    adv = next(x for x in sc if x["scenario"] == "adverse" and x["iv_change"] == 0)["premium"]
    exit_t = fav - spread / 2 - tick                     # sell into the bid
    exit_s = adv - spread / 2 - tick
    c_t = optbook.option_costs(entry, exit_t, lot)
    c_s = optbook.option_costs(entry, exit_s, lot)
    net_gain = (exit_t - entry) * lot - c_t["total"]
    net_loss = (entry - exit_s) * lot + c_s["total"]
    lots = int(risk // net_loss) if net_loss > 0 else 0
    rr = net_gain / net_loss if net_loss > 0 else None
    reasons = []
    if spread_pct > MAX_SPREAD_PCT:
        reasons.append("spread %.1f%% is wider than %.1f%%" % (spread_pct, MAX_SPREAD_PCT))
    if lots < 1:
        reasons.append("one lot risks Rs %.0f, over Rs %.0f" % (net_loss, risk))
    if (aq or 0) < max(1, lots) * lot or (bq or 0) < max(1, lots) * lot:
        reasons.append("not enough quantity at the best bid/ask for %d lot(s)" % max(1, lots))
    if rr is None or rr < NET_RR:
        reasons.append("net reward/risk %s below 1:%.0f" % ("%.2f" % rr if rr else "-", NET_RR))
    qt = (leg or {}).get("quote_time")
    if qt:
        try:
            age = (now - datetime.datetime.fromisoformat(str(qt)).replace(tzinfo=IST)).total_seconds()
            if age > QUOTE_MAX_AGE:
                reasons.append("the quote is %.0f s old" % age)
        except ValueError:
            pass
    out.update({"spread": round(spread, 2), "spread_pct": round(spread_pct, 2), "entry": round(entry, 2), "exit_target": round(exit_t, 2),
                "exit_stop": round(exit_s, 2), "costs_target": c_t, "costs_stop": c_s, "net_gain_lot": round(net_gain, 0),
                "net_loss_lot": round(net_loss, 0), "lots": lots, "net_rr": round(rr, 2) if rr else None,
                "max_net_loss": round(lots * net_loss, 0), "reasons": reasons, "pass": not reasons})
    return out


# ---------------------------------------------------------------- all five

def evaluate(data, r, leg=None, candles=None, chain_live=False, store=None, now=None, risk=RISK, lot=LOT, run_backtest=True):
    now = now or data["now"]
    g1 = gate1(data, r, now)
    sc, hold_h = scenarios(r, now)
    g2 = gate2(r, leg, candles, sc, hold_h, chain_live)
    g3 = gate3(r, sc, hold_h, now)
    g4 = gate4(store, risk, lot, run_backtest) if store is not None else {
        "status": "BACKTEST NOT VALIDATED", "why": "not run", "estimated": None, "pass": False, "insufficient": True}
    g5 = gate5(r, leg, sc, now, chain_live, risk, lot)
    gates = [("No-trade filter", g1), ("Premium validation", g2), ("Expiry and volatility", g3),
             ("Backtesting validation", g4), ("Execution validation", g5)]
    all_pass = all(g["pass"] for _, g in gates)
    insufficient = any(not g["pass"] and g.get("insufficient") for _, g in gates)
    decision = ("BUY " + r["pick"]["kind"]) if all_pass else "NO TRADE"
    headline = decision if all_pass else ("NO TRADE – INSUFFICIENT DATA" if insufficient else "NO TRADE")
    return {"timestamp": r["timestamp"], "spot": r["snapshot"]["spot"], "vix": r["snapshot"]["vix"], "regime": g1["regime"],
            "bias": r["bias"], "gates": [{"name": n, "pass": g["pass"], "detail": g} for n, g in gates],
            "decision": decision, "headline": headline, "pick": r["pick"], "levels": {"stop": r["stop_level"], "t1": r["t1_level"], "t2": r["t2_level"]},
            "engine_score": r["score"], "lot": lot, "risk": risk}


def run(store, folder=".", risk=RISK, lot=LOT, now=None, run_backtest=True):
    data = eng.gather(store, folder, now)
    now = now or data["now"]
    kite = options.Kite.from_env(folder) if folder else None
    chain_live, leg, cnd = False, None, None
    if kite:
        try:
            doc = options.build("NIFTY", folder, kite=kite, now=now)
            data["chain"] = dict(doc, rows=doc["rows"])
            chain_live = True
        except Exception:
            kite = None
    r = eng.analyse(data, risk, lot, now)
    if chain_live:
        row = next((x for x in data["chain"]["rows"] if x["strike"] == r["pick"]["strike"]), {})
        leg = row.get(r["pick"]["kind"].lower())
        cnd = options.candles(kite, (leg or {}).get("token"), now.date().isoformat())
    out = evaluate(data, r, leg, cnd, chain_live, store, now, risk, lot, run_backtest)
    out["engine"] = r
    return out


# ---------------------------------------------------------------- the report

def render(x):
    f = lambda v: "-" if v is None else ("%.2f" % v if isinstance(v, float) else str(v))
    pf = lambda ok: "PASS" if ok else "FAIL"
    p, lv = x["pick"], x["levels"]
    G = {g["name"]: g for g in x["gates"]}
    g1, g2, g3, g4, g5 = (G[n]["detail"] for n in ("No-trade filter", "Premium validation", "Expiry and volatility",
                                                    "Backtesting validation", "Execution validation"))
    out = ["MARKET CONDITIONS",
           "  Timestamp:         %s" % x["timestamp"],
           "  NIFTY spot:        %s [%s, %s, %s]" % (f(x["spot"]["value"]), x["spot"]["status"], x["spot"]["source"], x["spot"]["as_of"]),
           "  India VIX:         %s [%s]" % (f(x["vix"]["value"]), x["vix"]["status"]),
           "  Market regime:     %s" % x["regime"],
           "  Directional bias:  %s" % x["bias"], "",
           "FIVE-GATE VALIDATION"]
    for g in x["gates"]:
        out.append("  %-24s %s" % (g["name"] + ":", pf(g["pass"]) + (" (insufficient data)" if not g["pass"] and g["detail"].get("insufficient") else "")))
    out += ["", "TRADE RECOMMENDATION", "  Decision:          %s" % x["headline"]]
    trade = x["decision"] != "NO TRADE"
    out += ["  %s %s %s, expiry %s" % ("Contract:" if trade else "Candidate (not a trade):", p["strike"], p["kind"], p["expiry"]),
            "  Entry premium:     %s  [%s]" % (f(g5.get("entry") or p["premium"]), "ask + 1 tick" if g5.get("entry") else p["premium_source"]),
            "  Stop-loss:         NIFTY %s, premium ~%s" % (f(lv["stop"]), f(p["stop_premium"])),
            "  Target 1:          NIFTY %s, premium ~%s" % (f(lv["t1"]), f(p["t1_premium"])),
            "  Target 2:          NIFTY %s, premium ~%s" % (f(lv["t2"]), f(p["t2_premium"])),
            "  Lots:              %s" % (g5.get("lots", 0) if trade else 0),
            "  Holding:           intraday, out by 15:15",
            "  Estimated costs:   Rs %s a lot (target exit)" % f(g5["costs_target"]["total"] if g5.get("costs_target") else p["costs_per_lot"]),
            "  Net reward:        %s" % ("Rs %s a lot" % f(g5["net_gain_lot"]) if g5.get("net_gain_lot") is not None else "not executable without live quotes"),
            "  Maximum risk:      %s" % ("Rs %s" % f(g5["max_net_loss"]) if g5.get("max_net_loss") is not None else "Rs %.0f budget" % x["risk"]),
            "  Net risk/reward:   %s" % f(g5.get("net_rr")), "",
            "EVIDENCE AND RISKS",
            "  Gate 1 (%s): regime %s; VWAP %s; trend strength %s; directional confirmation %s. Rejection: %s." % (
                pf(g1["pass"]), g1["regime"], json.dumps(g1["vwap"]) if g1["vwap"] else "unavailable", g1["trend_strength"],
                g1["directional_confirmation"], g1["rejection"]),
            "  Gate 2 (%s): %s; entry %s; expected move to target 1 (%s pts): delta %+.2f, gamma %+.2f, theta %+.2f -> %+.2f; target premium %s; max premium loss %s." % (
                pf(g2["pass"]), g2["contract"], f(g2["entry_premium"]), g2["expected_move"]["move_pts"], g2["expected_move"]["delta"],
                g2["expected_move"]["gamma"], g2["expected_move"]["theta"], g2["expected_move"]["total"], f(g2["target_premium"]), f(g2["max_premium_loss"]))]
    for c in g2["checks"]:
        out.append("      [%s] %s" % ("x" if c["ok"] else ("?" if c["ok"] is None else " "), c["check"]))
    if g2["missing"]:
        out.append("      missing: " + "; ".join(g2["missing"]))
    out.append("  Gate 3 (%s): %d days to expiry (%d sessions), %s; theta over %.1f h: Rs %s a lot; %s; overnight: %s%s" % (
        pf(g3["pass"]), g3["days_to_expiry"], g3["sessions_to_expiry"], g3["class"], g3["hold_hours"], f(g3["theta_impact_lot"]),
        g3["iv_risk"], g3["overnight"], ("; rejected: " + "; ".join(g3["reasons"])) if g3["reasons"] else ""))
    for s in g3["scenarios"]:
        out.append("      %-10s IV %+.0f: premium %s, Rs %+.0f a lot" % (s["scenario"], s["iv_change"], f(s["premium"]), s["pnl_lot"]))
    out.append("  Gate 4 (FAIL): %s: %s." % (g4["status"], g4["why"]))
    e = g4.get("estimated")
    if e and e.get("test"):
        t = e["test"]
        out.append("      estimated-premium backtest %s, test period: %s trades, win %s, expectancy Rs %s, PF %s, max DD Rs %s" % (
            e["period"], t.get("trades"), f(t.get("win_rate")), f(t.get("expectancy")), f(t.get("profit_factor")), f(t.get("max_drawdown"))))
    out.append("  Gate 5 (%s): bid %s, ask %s, spread %s; %s" % (
        pf(g5["pass"]), f(g5["bid"]), f(g5["ask"]), f(g5.get("spread")), "; ".join(g5.get("reasons") or g5["missing"]) or "all execution checks pass"))
    out += ["", x["headline"] if x["decision"] == "NO TRADE" else "%s: every gate passes." % x["decision"],
            "Protect capital first. Not financial advice; no data, probability or premium here is invented."]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY options buying through five mandatory gates.")
    ap.add_argument("--folder", default=".")
    ap.add_argument("--risk", type=float, default=RISK)
    ap.add_argument("--lot", type=int, default=LOT)
    ap.add_argument("--no-backtest", action="store_true", help="skip running the (informational) backtest for Gate 4")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        x = run(eng.Bars(True), a.folder, a.risk, a.lot, run_backtest=not a.no_backtest)
    except (nifty.DataError, OSError, ValueError) as e:
        print("gates.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(x, indent=1, default=str) if a.json else render(x))
    return 0


if __name__ == "__main__":
    sys.exit(main())
