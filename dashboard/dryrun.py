#!/usr/bin/env python3
"""Dry run: every indicator's calls as trades, 1,000+ each, as NIFTY moves and as ATM PE / CE options.
Which indicator is most accurate? Standard library only.

    python3 dashboard/dryrun.py                 # 2 years of hourly bars (the 1,000-trade run)
    python3 dashboard/dryrun.py --tf 5m         # the last 60 days of 5-minute bars, as a cross-check
    python3 dashboard/dryrun.py --last 1000     # each indicator's most recent 1,000 trades
    python3 dashboard/dryrun.py --json

The trades. The eight indicator families of dashboard/tune.py at their usual settings (on hourly bars the
opening range is the first hour), plus a ninth rule, the vote: a call when at least 5 of the 8 agree.
Every decision time with a call is a trade: 10:15, 11:15, 12:15 and 13:15 on hourly bars (in at that
bar's close), 09:45, 10:30, 12:00 and 13:30 on 5-minute bars. So one day can hold up to four trades per
indicator. The usual settings were fixed before any of this data was looked at, so every trade here is
out of sample; nothing was tuned on it.

Each trade is dashboard/optbook.py's: a DOWN call buys the ATM PE (put side), an UP call the ATM CE (call
side); stop 100 NIFTY points against the call, target 200 with it, else out at 15:15. Premiums are
Black-Scholes estimates from NIFTY, India VIX and the time to the weekly expiry, net of option costs.

Accuracy. "Right" = NIFTY at the exit is on the call's side of the entry. 50% is a coin flip; the 95%
interval says how sure that is with this many trades. Calls on the same day share that day's moves, so
the interval is day-clustered: four calls on one day count closer to one than to four. Nine rules are compared, so one of them clearing
50% by a little is expected by luck: a rule counts as clearly better than chance only at z 2.77 or more
(the 5% level shared across the nine). Also shown: how often the
target and the stop were hit, the option win rate and P&L after costs, and the same accuracy in each
half of the period (a real edge holds in both). Not financial advice.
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
    spec = importlib.util.spec_from_file_location("dr_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tune = _load("tune")
optbook = tune.optbook
ind = tune.ind
nifty = tune.nifty
IST = tune.IST

FRAMES = {"1h": {"key": "1h730", "minutes": 60, "decisions": ((10, 15), (11, 15), (12, 15), (13, 15))},
          "5m": {"key": "5m60", "minutes": 5, "decisions": tune.DECISIONS}}
VOTE = 5
Z_NINE = 2.77                 # two-sided 5% shared across 9 rules (Bonferroni): a rule must clear this, not 1.96


def params_for(fam, tf):
    p = dict(tune.DEFAULTS[fam])
    if fam == "orb" and tf == "1h":
        p["bars"] = 1                                 # the first hour is the opening range
    return p


def points(etf, idx, decisions, now):
    """[(day, time, etf bar, idx bar)] for every decision time with a closed bar in both series."""
    at = {t: k for k, t in enumerate(idx["t"])}
    out = []
    for i, t in enumerate(etf["t"]):
        if (t.hour, t.minute) in decisions and t in at and t.date() < now.date():
            out.append((t.date(), "%02d:%02d" % (t.hour, t.minute), i, at[t]))
    return out


def summarize(trades, split_day):
    n = len(trades)
    if not n:
        return {"n": 0}
    right = sum(1 for t in trades if t["direction_right"])
    # calls on one day share that day's moves, so they are not independent: a day-clustered standard
    # error, se = sqrt(sum over days of (right_d - p n_d)^2) / n, not the binomial one
    p = right / n
    per = {}
    for t in trades:
        e = per.setdefault(t["date"], [0, 0])
        e[0] += t["direction_right"]
        e[1] += 1
    se = math.sqrt(sum((r - p * k) ** 2 for r, k in per.values())) / n
    lo, hi = max(0.0, p - 1.96 * se), min(1.0, p + 1.96 * se)
    made = sum(1 for t in trades if t["made_money"])
    pnl = [t["pnl_rs"] for t in trades]
    m = sum(pnl) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in pnl) / (n - 1)) if n > 1 else 0.0
    halves = []
    for part in ([t for t in trades if t["date"] < split_day], [t for t in trades if t["date"] >= split_day]):
        halves.append(round(sum(1 for t in part if t["direction_right"]) / len(part), 4) if part else None)
    z = (p - 0.5) / se if se else None
    return {"n": n, "right": right, "accuracy": round(right / n, 4), "low": round(lo, 4), "high": round(hi, 4),
            "z": round(z, 2) if z is not None else None, "days": len(per), "pe": sum(1 for t in trades if t["kind"] == "PE"), "ce": sum(1 for t in trades if t["kind"] == "CE"),
            "target_rate": round(sum(1 for t in trades if t["how"] == "target") / n, 4),
            "stop_rate": round(sum(1 for t in trades if t["how"] == "stop") / n, 4),
            "option_win_rate": round(made / n, 4), "pnl_rs": round(sum(pnl), 0), "avg_rs": round(m, 1),
            "t": round(m / (sd / math.sqrt(n)), 2) if sd > 0 else None, "first_half": halves[0], "second_half": halves[1],
            "pts": round(sum((t["nifty_out"] - t["nifty_in"]) * (1 if t["kind"] == "CE" else -1) for t in trades) / n, 2)}


def run(store, tf="1h", now=None, last=None):
    now = now or datetime.datetime.now(IST)
    f = FRAMES[tf]
    got = store.bars([("NIFTYBEES", f["key"]), ("^NSEI", f["key"]), ("^INDIAVIX", f["key"])])
    etf, idx, vix = got.get(("NIFTYBEES", f["key"])), got.get(("^NSEI", f["key"])), got.get(("^INDIAVIX", f["key"]))
    if not etf or not idx:
        raise nifty.DataError("no %s NIFTY / NIFTYBEES bars from Yahoo" % tf)
    ctx = tune.Ctx(etf)
    pts = points(etf, idx, f["decisions"], now)
    days = sorted({p[0] for p in pts})
    split_day = days[len(days) // 2].isoformat()
    calls = {}
    for fam in tune.DEFAULTS:
        pr = params_for(fam, tf)
        calls[fam] = {p[2]: tune.state_at(ctx, fam, pr, p[2]) for p in pts}
    calls["vote"] = {}
    for p in pts:
        s = sum(calls[fam][p[2]] for fam in tune.DEFAULTS)
        up = sum(1 for fam in tune.DEFAULTS if calls[fam][p[2]] > 0)
        dn = sum(1 for fam in tune.DEFAULTS if calls[fam][p[2]] < 0)
        calls["vote"][p[2]] = 1 if up >= VOTE else -1 if dn >= VOTE else 0
    rows = []
    for fam, by in calls.items():
        trades = []
        for d, tm, i, k in pts:
            c = by[i]
            if not c:
                continue
            o = optbook.trade(idx, vix, k, c, now, minutes=f["minutes"])
            o.update({"date": d.isoformat(), "time": tm})
            trades.append(o)
        if last:
            trades = trades[-last:]                    # each indicator's most recent `last` trades
        s = summarize(trades, trades[len(trades) // 2]["date"] if last and trades else split_day)
        if trades:
            s.update({"first": trades[0]["date"], "last_day": trades[-1]["date"]})
        rows.append(dict(s, id=fam, name=tune.NAMES.get(fam, "Vote: 5 of the 8 agree"), params=params_for(fam, tf) if fam in tune.DEFAULTS else {"agree": VOTE}))
    rows.sort(key=lambda r: (r.get("low") or 0, r.get("accuracy") or 0), reverse=True)
    return {"as_of": now.strftime("%Y-%m-%d %H:%M"), "tf": tf, "from": days[0].isoformat(), "to": days[-1].isoformat(),
            "days": len(days), "split": split_day, "trades": sum(r["n"] for r in rows), "rows": rows,
            "stop_pts": optbook.STOP_PTS, "target_pts": optbook.STOP_PTS * optbook.TARGET_R}


def render(r):
    pc = lambda x: "-" if x is None else "%.1f%%" % (x * 100)
    out = ["Dry run: %s trades on %s bars, %s to %s (%d days). Stop %d NIFTY points, target %d, else out at 15:15." % (
        "{:,}".format(r["trades"]), r["tf"], r["from"], r["to"], r["days"], r["stop_pts"], r["target_pts"]), "",
        "%-26s %6s %7s %15s %6s %6s %6s %7s %7s %13s %8s %13s" % (
            "Indicator", "Trades", "Right", "95% (by day)", "PE", "CE", "Target", "Stop", "Opt win", "Option P&L", "Avg/lot", "Halves")]
    for x in r["rows"]:
        if not x["n"]:
            continue
        out.append("%-26s %6d %7s %15s %6d %6d %6s %7s %7s %13s %8s %13s" % (
            x["name"][:26], x["n"], pc(x["accuracy"]), "%s-%s" % (pc(x["low"]), pc(x["high"])), x["pe"], x["ce"],
            pc(x["target_rate"]), pc(x["stop_rate"]), pc(x["option_win_rate"]), "Rs {:,.0f}".format(x["pnl_rs"]),
            "%+.0f" % x["avg_rs"], "%s / %s" % (pc(x["first_half"]), pc(x["second_half"]))))
    best = r["rows"][0] if r["rows"] else None
    out.append("")
    if best and best["n"]:
        clear = (best["z"] or 0) >= Z_NINE
        out.append("Most accurate: %s, right on %s of %d trades (95%%: %s to %s, z %s)%s." % (
            best["name"], pc(best["accuracy"]), best["n"], pc(best["low"]), pc(best["high"]), best["z"],
            "; it clears chance even allowing for the 9 rules compared (z %.2f+)" % Z_NINE if clear else
            "; with 9 rules compared that is not clearly better than a coin flip (it needs z %.2f+)" % Z_NINE))
    out.append("Right = NIFTY at the exit on the call's side. Option P&L per lot after costs, from estimated premiums. Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Dry-run every NIFTY indicator as 1,000+ trades, as NIFTY and as options.")
    ap.add_argument("--tf", choices=sorted(FRAMES), default="1h")
    ap.add_argument("--last", type=int, help="score only each indicator's most recent N trades (e.g. 1000)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(tune.study.Store(True), a.tf, last=a.last)
    except (nifty.DataError, OSError, ValueError) as e:
        print("dryrun.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
