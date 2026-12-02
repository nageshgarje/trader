#!/usr/bin/env python3
"""Backtest of dashboard/optengine.py's rules on 2 years of hourly NIFTY, with chronological train,
validation and test periods. Standard library only.

    python3 dashboard/optengine.py backtest
    python3 dashboard/optbacktest.py --json

Splits: training 60%, validation 20%, out-of-sample test 20%, in time order. The report's header says
BACKTEST NOT VALIDATED: with estimated premiums it cannot validate a strategy, only describe the rules.

What is replayed, and what cannot be. The engine is run as it is, on hourly bars (the opening range is
the first hour), at 10:15, 11:15, 12:15 and 13:15, at most one trade a day, sized to the Rs 2,000 risk
budget, out at target 1, the stop or 15:15. Two things the prompt asks for cannot be met with free data,
and the report says so instead of pretending:
  - Historical option chains and premiums are not available to a script. The option-chain part scores 0
    throughout (so the most any setup can score is 60 of 70), the liquidity check is skipped, and every
    premium is a Black-Scholes estimate from NIFTY, India VIX and the time to expiry. Real premiums and
    spreads differ; no result here is evidence about real fills.
  - 15-minute and 5-minute history only reaches back 60 days, so entries use hourly bars.
Because the chain part is missing, the score threshold is chosen on the training period from 30 to 58
(the threshold with the best expectancy and 30+ trades), checked on the validation period, and only then
reported on the test period, which played no part in either choice. The prompt's own bar (60 of 70) is
reported too; without a chain it is out of reach.

Reported per period: trades, win rate, average win and loss, expectancy, profit factor, maximum drawdown,
the longest losing run, and the no-trade baseline (Rs 0). The test period is also split by market regime
(the daily trend, India VIX's 1-year percentile) and by expiry type (expiry day or not: Thursday before
September 2025, Tuesday after). Not financial advice.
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
    spec = importlib.util.spec_from_file_location("obt_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


eng = _load("optengine")
optbook = eng.optbook
nifty = eng.nifty
IST = eng.IST

DECISIONS = ((10, 15), (11, 15), (12, 15), (13, 15))
SPLITS = (0.6, 0.8)                       # train 60%, validation 20%, test the last 20%
THRESHOLDS = list(range(30, 60, 2))
WARM_DAYS = 60
WIN_H, WIN_D = 420, 560                   # bars handed to each analysis (enough for EMA 200 and monthly trend)
SKIP_CHECKS = ("Option chain supports the direction", "Contract liquidity is adequate", "Live data")


def _slice(b, end, n):
    lo = max(0, end - n)
    return {k: b[k][lo:end] for k in b}


def _upto(b, day, n):
    end = 0
    for i, t in enumerate(b["t"]):
        if t.date() <= day:
            end = i + 1
    return _slice(b, end, n)


def simulate(r, idx, vix, k, lot):
    """The trade the analysis at hourly bar k describes: out at target 1, the stop or 15:15."""
    p = r["pick"]
    side = 1 if p["kind"] == "CE" else -1
    exp = datetime.date.fromisoformat(p["expiry"])
    day = idx["t"][k].date()
    flat = datetime.datetime.combine(day, eng.FLAT_BY, IST)
    lvl_out, how, t_out = None, None, idx["t"][k] + datetime.timedelta(hours=1)
    for i in range(k + 1, len(idx["t"])):
        t = idx["t"][i]
        if t.date() != day or t >= flat:
            break
        t_out = t + datetime.timedelta(hours=1)
        if (side > 0 and idx["l"][i] <= r["stop_level"]) or (side < 0 and idx["h"][i] >= r["stop_level"]):
            lvl_out, how = r["stop_level"], "stop"
            break
        if (side > 0 and idx["h"][i] >= r["t1_level"]) or (side < 0 and idx["l"][i] <= r["t1_level"]):
            lvl_out, how = r["t1_level"], "target"
            break
        lvl_out = idx["c"][i]
    if lvl_out is None:
        lvl_out, how = idx["c"][k], "flat"
    how = how or "flat"
    v = optbook.vix_at(vix, t_out - datetime.timedelta(hours=1)) or 14.0
    p_out = optbook.premium(lvl_out, p["strike"], exp, min(t_out, flat), v, p["kind"])
    qty = p["lots"] * lot
    cost = optbook.option_costs(p["premium"], p_out, qty)["total"]
    held = (min(t_out, flat) - (idx["t"][k] + datetime.timedelta(hours=1))).total_seconds() / 60
    return {"exit": round(p_out, 2), "how": how, "held_min": round(max(0.0, held)), "pnl": round((p_out - p["premium"]) * qty - cost, 2),
            "nifty_in": r["snapshot"]["spot"]["value"], "nifty_out": round(lvl_out, 2)}


def metrics(trades):
    n = len(trades)
    if not n:
        return {"trades": 0, "pnl": 0.0, "baseline": 0.0}
    pnl = [t["pnl"] for t in trades]
    wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
    eq = peak = dd = 0.0
    run = worst = 0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        run = run + 1 if x <= 0 else 0
        worst = max(worst, run)
    m = sum(pnl) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in pnl) / (n - 1)) if n > 1 else 0.0
    wr = len(wins) / n
    aw = sum(wins) / len(wins) if wins else 0.0
    al = -sum(losses) / len(losses) if losses else 0.0
    return {"trades": n, "winning": len(wins), "losing": len(losses),
            "expectancy_formula": round(wr * aw - (1 - wr) * al, 0),
            "avg_hold_min": round(sum(t.get("held_min", 0) for t in trades) / n, 0), "t": round(m / (sd / math.sqrt(n)), 2) if sd > 0 else None, "win_rate": round(len(wins) / n, 4), "avg_win": round(sum(wins) / len(wins), 0) if wins else None,
            "avg_loss": round(sum(losses) / len(losses), 0) if losses else None, "expectancy": round(sum(pnl) / n, 0),
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "max_drawdown": round(dd, 0), "max_losing_run": worst, "pnl": round(sum(pnl), 0), "baseline": 0.0,
            "targets": sum(1 for t in trades if t["how"] == "target"), "stops": sum(1 for t in trades if t["how"] == "stop")}


def pick_trades(cands, lo_day, hi_day, threshold):
    """At most one trade a day: the first candidate at or above the threshold that passes the checks."""
    out, seen = [], set()
    for c in cands:
        if not (lo_day <= c["date"] < hi_day) or c["date"] in seen:
            continue
        if c["score"] >= threshold and c["ok"]:
            out.append(c)
            seen.add(c["date"])
    return out


def run(store, risk=eng.RISK, lot=eng.LOT, log=None):
    got = store.bars([("^NSEI", "1h730"), ("NIFTYBEES", "1h730"), ("^INDIAVIX", "1h730"), ("^NSEI", "10y"), ("^INDIAVIX", "10y")])
    idx, etf, vix = got.get(("^NSEI", "1h730")), got.get(("NIFTYBEES", "1h730")), got.get(("^INDIAVIX", "1h730"))
    d1, vixd = got.get(("^NSEI", "10y")), got.get(("^INDIAVIX", "10y"))
    if not idx or not d1:
        raise nifty.DataError("no hourly or daily NIFTY bars from Yahoo")
    idx, etf = eng.session(idx), eng.session(etf) if etf else None
    days = sorted({t.date() for t in idx["t"]})[WARM_DAYS:]
    cands = []
    for n_day, day in enumerate(days):
        for hh, mm in DECISIONS:
            k = next((i for i, t in enumerate(idx["t"]) if t.date() == day and (t.hour, t.minute) == (hh, mm)), None)
            if k is None:
                continue
            now = idx["t"][k] + datetime.timedelta(hours=1)
            data = {"now": now, "m5": _slice(idx, k + 1, WIN_H), "h1": _slice(idx, k + 1, WIN_H),
                    "etf": _upto(etf, day, WIN_H) if etf else None, "vix5": _upto(vix, day, WIN_H) if vix else None,
                    "d1": _upto(d1, day, WIN_D), "vixd": _upto(vixd, day, 400) if vixd else None, "chain": None}
            if data["etf"]:
                keep = [i for i, t in enumerate(data["etf"]["t"]) if t <= idx["t"][k]]
                data["etf"] = {kk: [data["etf"][kk][i] for i in keep] for kk in data["etf"]}
            try:
                r = eng.analyse(data, risk, lot, now, entry_minutes=60)
            except (nifty.DataError, ZeroDivisionError, ValueError, TypeError):
                continue
            ok = all(c["ok"] for c in r["checks"] if c["check"] not in SKIP_CHECKS)
            c = {"date": day.isoformat(), "time": "%02d:%02d" % (hh, mm), "score": r["score"], "ok": ok, "bias": r["bias"],
                 "kind": r["pick"]["kind"], "strike": r["pick"]["strike"], "lots": r["pick"]["lots"],
                 "premium": r["pick"]["premium"], "regime_trend": {1: "up", -1: "down", 0: "range"}[r["timeframes"].get("daily", 0)],
                 "vix_pct": r["vix_percentile"], "expiry_day": optbook.is_expiry_day(day)}
            if ok and r["pick"]["lots"] >= 1:
                c.update(simulate(r, idx, vix, k, lot))
            else:
                c["ok"] = False
            cands.append(c)
        if log and n_day % 100 == 0:
            log("  %s: %d analyses" % (day, len(cands)))
    cut1 = days[int(len(days) * SPLITS[0])].isoformat()
    cut2 = days[int(len(days) * SPLITS[1])].isoformat()
    first, end = days[0].isoformat(), (days[-1] + datetime.timedelta(days=1)).isoformat()
    grid = []
    for th in THRESHOLDS:
        tr = metrics(pick_trades(cands, first, cut1, th))
        va = metrics(pick_trades(cands, cut1, cut2, th))
        grid.append({"threshold": th, "train": tr, "validation": va})
    eligible = [g for g in grid if g["train"]["trades"] >= 30 and g["train"]["expectancy"] > 0]
    chosen = max(eligible, key=lambda g: g["train"]["expectancy"]) if eligible else None
    best_any = max((g for g in grid if g["train"]["trades"] >= 30), key=lambda g: g["train"]["expectancy"], default=None)
    out = {"from": first, "to": days[-1].isoformat(), "periods": {"train": [first, cut1], "validation": [cut1, cut2], "test": [cut2, end]},
           "analyses": len(cands), "grid": grid, "risk": risk, "lot": lot,
           "best_training": {"threshold": best_any["threshold"], "train": best_any["train"],
                             "validation": best_any["validation"],
                             "test": metrics(pick_trades(cands, cut2, end, best_any["threshold"]))} if best_any else None}
    if chosen:
        th = chosen["threshold"]
        test = pick_trades(cands, cut2, end, th)
        out.update({"threshold": th, "train": chosen["train"], "validation": chosen["validation"], "test": metrics(test),
                    "validation_holds": (chosen["validation"].get("expectancy") or 0) > 0,
                    "by_trend": {k: metrics([t for t in test if t["regime_trend"] == k]) for k in ("up", "down", "range")},
                    "by_regime": {"trending": metrics([t for t in test if t["regime_trend"] in ("up", "down")]),
                                  "sideways": metrics([t for t in test if t["regime_trend"] == "range"])},
                    "by_vix": {k: metrics([t for t in test if t["vix_pct"] is not None and lo <= t["vix_pct"] < hi])
                               for k, lo, hi in (("low", 0, 0.33), ("mid", 0.33, 0.67), ("high", 0.67, 1.01))},
                    "by_expiry": {"expiry day": metrics([t for t in test if t["expiry_day"]]),
                                  "other days": metrics([t for t in test if not t["expiry_day"]])},
                    "test_trades": test[-40:]})
    out["prompt_bar"] = {"threshold": eng.STRONG, "test": metrics(pick_trades(cands, cut2, end, eng.STRONG)),
                         "all": metrics(pick_trades(cands, first, end, eng.STRONG))}
    out["max_score_seen"] = max((c["score"] for c in cands), default=None)
    return out


def render(r):
    def line(name, m):
        if not m.get("trades"):
            return "  %-12s no trades (baseline Rs 0)" % name
        small = "  (too few trades to judge)" if m["trades"] < 20 else ""
        return "  %-12s %4d trades · t %5s · win %5.1f%% · avg win Rs %6s · avg loss Rs %6s · expectancy Rs %+5.0f · PF %s · max DD Rs %s · worst run %d · total Rs %+.0f" % (
            name, m["trades"], m["t"], m["win_rate"] * 100, m["avg_win"], m["avg_loss"], m["expectancy"], m["profit_factor"],
            m["max_drawdown"], m["max_losing_run"], m["pnl"]) + small
    pr = r["periods"]
    out = ["BACKTEST NOT VALIDATED: no historical option premiums exist for a script; every rupee below uses estimated premiums.",
           "Backtest of the options engine on hourly NIFTY, %s to %s: %d analyses, risk Rs %.0f a trade, lot %d." % (
        r["from"], r["to"], r["analyses"], r["risk"], r["lot"]),
        "Premiums are Black-Scholes estimates (India VIX); no historical option chain exists for a script, so the chain part",
        "scores 0 and the highest score possible is 60. Highest score seen: %s." % r["max_score_seen"], ""]
    if r.get("threshold") is None:
        out.append("No score threshold made money on the training period (30+ trades needed): the rules have no edge to carry forward.")
        b = r.get("best_training")
        if b:
            out += ["For reference, the least bad threshold, %d:" % b["threshold"],
                    line("Train", b["train"]) + "   [%s to %s]" % tuple(pr["train"]),
                    line("Validation", b["validation"]) + "   [%s to %s]" % tuple(pr["validation"]),
                    line("Test", b["test"]) + "   [%s onward, unseen]" % pr["test"][0]]
        out += ["", "Verdict: NO TRADE. No threshold made money in training, and the later periods sit near zero (t close to 0):",
                "no edge over the no-trade baseline (Rs 0) once costs and time decay are paid."]
    else:
        out += ["Threshold chosen on training data only: %d (best expectancy with 30+ trades)." % r["threshold"],
                line("Train", r["train"]) + "   [%s to %s]" % tuple(pr["train"]),
                line("Validation", r["validation"]) + "   [%s to %s]" % tuple(pr["validation"]),
                line("Test", r["test"]) + "   [%s onward, unseen]" % pr["test"][0], "",
                "Test period by regime:"]
        for k, m in r["by_trend"].items():
            out.append(line("trend " + k, m))
        for k, m in r["by_vix"].items():
            out.append(line("VIX " + k, m))
        for k, m in r["by_expiry"].items():
            out.append(line(k, m))
        t = r["test"]
        holds = t.get("trades", 0) >= 20 and (t.get("t") or 0) >= 2 and r["validation_holds"]
        out += ["", "Verdict: %s (no-trade baseline: Rs 0)." % (
            "an edge on unseen data, t %.2f; premiums are still estimates, so confirm on paper with real fills" % t["t"] if holds else
            "no proven edge on unseen data (it needs 20+ test trades, t of 2 or more, and a profitable validation period). Do not trade it on this evidence")]
    pb = r["prompt_bar"]
    out.append("At the prompt's own bar (60/70): %d trades over the whole period." % pb["all"]["trades"])
    out.append("Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the NIFTY options engine on 2 years of hourly bars.")
    ap.add_argument("--risk", type=float, default=eng.RISK)
    ap.add_argument("--lot", type=int, default=eng.LOT)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(eng.Bars(True), a.risk, a.lot, log=lambda s: print(s, file=sys.stderr, flush=True))
    except (nifty.DataError, OSError, ValueError) as e:
        print("optbacktest.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
