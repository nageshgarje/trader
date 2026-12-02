#!/usr/bin/env python3
"""Every indicator rule as a trading account: Rs 10 lakh, NIFTY futures, Indian costs, a stop, and three
exits (the close, a 1R target, a 2R target), on all the history Yahoo gives a script.

    python3 dashboard/backtest.py                       # Rs 10,00,000, one lot a trade
    python3 dashboard/backtest.py --capital 1000000 --risk 2   # size by risk instead (compounding)
    python3 dashboard/backtest.py --json

The data and the trades:
  daily   10 years of NIFTY (^NSEI). A rule's call at a close is a trade from that close to the next one:
          the next day's open, high and low decide a gap through, or a touch of, the stop or target.
  hourly  2 years. The first call at 10:15, 11:15, 12:15 or 13:15 (signals from NIFTYBEES bars, prices
          from the NIFTY index at the same time), held to the day's close.
  5-min   60 days. The first call at 09:45, 10:30, 12:00 or 13:30, held to the close.
Each rule takes at most one trade a day.

No hindsight. On each rule's first 60% of trades: its direction (follow it, or fade it when following
lost points) and its stop (the 90th percentile of the worst move against those trades). The money
columns are the last 40%, which set nothing, with a fresh Rs 10 lakh. When a bar touches both the stop
and the target, the stop is assumed to come first.

Costs are dashboard/paper.py's (STT, NSE charge, SEBI, stamp, Rs 20 an order, GST, 1 point of slippage
each way). One lot is 65 throughout: NIFTY's lot was 25 to 75 in earlier years, so older rupee figures
are scaled to today's lot. Overnight trades pay no rollover or funding here. Not financial advice.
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
    spec = importlib.util.spec_from_file_location("bt_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


paper = _load("paper")
study = paper.study
nifty = study.nifty
IST = study.IST

CAPITAL = 1000000.0
SPLIT = 0.6
EXITS = (("close", None), ("1R", 1.0), ("2R", 2.0))
H_DECISIONS = ((10, 15), (11, 15), (12, 15), (13, 15))


# ---------------------------------------------------------------- trades

def _walk(side, entry, bars, stop, target, gap=False):
    """Walk bars (o, h, l, c tuples) after the entry. Returns (exit, how, mae). The stop is checked
    before the target inside a bar; with gap, a bar that opens beyond either exits at its open."""
    mae = 0.0
    for o, h, l, c in bars:
        if gap and stop is not None and side * (o - entry) <= -stop:
            return o, "stop", max(mae, -side * (o - entry))
        if gap and target is not None and side * (o - entry) >= target:
            return o, "target", mae
        adverse = (entry - l) if side > 0 else (h - entry)
        if stop is not None and adverse >= stop:
            return entry - side * stop, "stop", stop
        mae = max(mae, adverse)
        fav = (h - entry) if side > 0 else (entry - l)
        if target is not None and fav >= target:
            return entry + side * target, "target", mae
    last = bars[-1][3] if bars else entry
    return last, "close", mae


def intraday_trades(etf, idx, states, decisions, minutes, mult=1, stop=None, target=None):
    """One trade a day: the first decision bar with a call, in at the index's close of that bar."""
    at, nd = {}, {}
    for i, t in enumerate(idx["t"]):
        at[t] = i
        if t.time() < paper.CLOSE:
            nd.setdefault(t.date(), []).append(i)
    days = {}
    for i, t in enumerate(etf["t"]):
        days.setdefault(t.date(), []).append(i)
    out = []
    for d, ids in sorted(days.items()):
        nids = nd.get(d)
        if not nids:
            continue
        pick = None
        for hh, mm in decisions:
            hit = [i for i in ids if (etf["t"][i].hour, etf["t"][i].minute) == (hh, mm)]
            if hit and states[hit[0]]:
                pick = hit[0]
                break
        if pick is None or etf["t"][pick] not in at:
            continue
        k = at[etf["t"][pick]]
        after = [(idx["o"][i], idx["h"][i], idx["l"][i], idx["c"][i]) for i in nids if idx["t"][i] > idx["t"][k]]
        if not after:
            continue
        side = states[pick] * mult
        entry = idx["c"][k]
        ex, how, mae = _walk(side, entry, after, stop, target)
        out.append({"date": d.isoformat(), "side": side, "entry": entry, "exit": ex, "how": how, "mae": mae,
                    "gross_pts": side * (ex - entry)})
    return out


def daily_trades(b, states, mult=1, stop=None, target=None, warm=210):
    """A call at a close, out at the next close (or the stop / target on the next day's bar)."""
    out = []
    for i in range(warm, len(b["c"]) - 1):
        if not states[i]:
            continue
        side = states[i] * mult
        entry = b["c"][i]
        nxt = [(b["o"][i + 1], b["h"][i + 1], b["l"][i + 1], b["c"][i + 1])]
        ex, how, mae = _walk(side, entry, nxt, stop, target, gap=True)
        out.append({"date": b["t"][i].date().isoformat(), "side": side, "entry": entry, "exit": ex, "how": how,
                    "mae": mae, "gross_pts": side * (ex - entry)})
    return out


# ---------------------------------------------------------------- the account

def account(trades, capital=CAPITAL, lot=paper.LOT, risk_pct=None, stop=None, costs=None):
    """Run the trades through an account. risk_pct None trades one lot; else lots are sized by risk
    each trade (compounding). A trade the account cannot afford is skipped; below one lot's margin the
    account stops (ruin)."""
    eq, peak, dd, curve = capital, capital, 0.0, []
    taken = skipped = wins = targets = stops = 0
    lots_seen, pnls = [], []
    ruined = False
    for t in trades:
        margin_lot = t["entry"] * lot * paper.MARGIN
        if eq < margin_lot:
            ruined = True
            break
        if risk_pct:
            s = paper.size(eq, risk_pct, stop, t["entry"], lot, paper.MARGIN, costs)
            lots = s["lots"] if s else 0
        else:
            lots = 1
        if not lots:
            skipped += 1
            continue
        c = paper.round_trip(t["entry"], t["exit"], lots * lot, t["side"], costs)["total"]
        pnl = t["gross_pts"] * lots * lot - c
        eq += pnl
        pnls.append(pnl)
        taken += 1
        wins += pnl > 0
        targets += t["how"] == "target"
        stops += t["how"] == "stop"
        lots_seen.append(lots)
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak)
        curve.append([t["date"], round(eq)])
    days = None
    if trades:
        d0 = datetime.date.fromisoformat(trades[0]["date"])
        d1 = datetime.date.fromisoformat(trades[-1]["date"])
        days = max(1, (d1 - d0).days)
    ret = eq / capital - 1
    tstat = None
    if len(pnls) > 2:
        m = sum(pnls) / len(pnls)
        sd = math.sqrt(sum((x - m) ** 2 for x in pnls) / (len(pnls) - 1))
        tstat = round(m / (sd / math.sqrt(len(pnls))), 2) if sd else None
    yearly = ((eq / capital) ** (365.25 / days) - 1) if days and eq > 0 and days >= 180 else None
    return {"start": capital, "end": round(eq, 2), "pnl": round(eq - capital, 2), "return": round(ret, 4),
            "per_year": round(yearly, 4) if yearly is not None else None, "max_dd": round(dd, 4), "t": tstat,
            "trades": taken, "skipped": skipped, "win_rate": round(wins / taken, 4) if taken else None,
            "target_rate": round(targets / taken, 4) if taken else None, "stop_rate": round(stops / taken, 4) if taken else None,
            "lots": [min(lots_seen), max(lots_seen)] if lots_seen else None, "ruined": ruined,
            "from": trades[0]["date"] if trades else None, "to": trades[-1]["date"] if trades else None,
            "curve": curve}


def test_rule(make, capital=CAPITAL, risk_pct=None, lot=paper.LOT, costs=None):
    """make(mult, stop, target) -> trades. Direction and stop from the first 60%, money on the rest."""
    raw = make(1, None, None)
    if len(raw) < 10:
        return None
    cut = int(len(raw) * SPLIT)
    cut_date = raw[cut]["date"]
    mult = 1 if sum(t["gross_pts"] for t in raw[:cut]) >= 0 else -1
    train = make(mult, None, None)[:cut]
    stop = paper.stop_from(train)
    out = {"dir": mult, "stop": stop, "split": cut_date, "exits": {}}
    for name, r in EXITS:
        tr = make(mult, stop, stop * r if r else None)
        seen = [t for t in tr if t["date"] < cut_date]
        unseen = [t for t in tr if t["date"] >= cut_date]
        out["exits"][name] = {"train": account(seen, capital, lot, risk_pct, stop, costs),
                              "unseen": account(unseen, capital, lot, risk_pct, stop, costs)}
    # the exit is chosen on the first 60% too: choosing it on the unseen part would be hindsight
    best = max(out["exits"], key=lambda k: out["exits"][k]["train"]["pnl"])
    out["best_exit"] = best
    out["result"] = out["exits"][best]["unseen"]
    out["risk_per_trade"] = round((stop * lot + paper.round_trip(raw[-1]["entry"], raw[-1]["entry"], lot, 1, costs)["total"]) / capital, 4)
    return out


def hold(nb, since, capital=CAPITAL, lot=paper.LOT, costs=None):
    """The yardstick: buy one lot at the close on since and hold it to the last close (no rollover costs)."""
    i = next((k for k, t in enumerate(nb["t"]) if t.date().isoformat() >= since), None)
    if i is None:
        return None
    e, x = nb["c"][i], nb["c"][-1]
    pnl = (x - e) * lot - paper.round_trip(e, x, lot, 1, costs)["total"]
    days = max(1, (nb["t"][-1].date() - nb["t"][i].date()).days)
    return {"from": nb["t"][i].date().isoformat(), "to": nb["t"][-1].date().isoformat(), "entry": round(e, 2), "exit": round(x, 2),
            "pnl": round(pnl, 2), "return": round(pnl / capital, 4),
            "per_year": round((1 + pnl / capital) ** (365.25 / days) - 1, 4) if days >= 180 else None}


def run(store, capital=CAPITAL, risk_pct=None, lot=paper.LOT, costs=None):
    got = store.bars([("^NSEI", "10y"), ("^INDIAVIX", "10y"), ("NIFTYBEES", "10y"), ("NIFTYBEES", "5m60"),
                      ("NIFTYBEES", "1h730"), ("^NSEI", "5m60"), ("^NSEI", "1h730")])
    nb = got.get(("^NSEI", "10y"))
    if not nb:
        raise nifty.DataError("no NIFTY history from Yahoo")
    rows = []
    _, _, drules = study.study_daily(nb, got.get(("^INDIAVIX", "10y")), got.get(("NIFTYBEES", "10y")))
    for rid, (group, text, states) in drules.items():
        r = test_rule(lambda m, s, t, st=states: daily_trades(nb, st, m, s, t), capital, risk_pct, lot, costs)
        if r:
            rows.append(dict(r, id=rid, tf="daily", text=text, group=group))
    for tf, key, or_bars, label, dec, mins in (("hourly", "1h730", 1, "hourly", H_DECISIONS, 60),
                                               ("5-min", "5m60", 3, "5-minute", study.DECISIONS, 5)):
        etf, idx = got.get(("NIFTYBEES", key)), got.get(("^NSEI", key))
        if not etf or not idx:
            continue
        rules, _ = study.intraday_rules(etf, or_bars, label)
        for rid, (group, text, states) in rules.items():
            r = test_rule(lambda m, s, t, st=states, e=etf, x=idx, d=dec, mm=mins: intraday_trades(e, x, st, d, mm, m, s, t),
                          capital, risk_pct, lot, costs)
            if r:
                rows.append(dict(r, id=rid, tf=tf, text=text, group=group))
    rows.sort(key=lambda x: x["result"]["pnl"], reverse=True)
    winners = [x for x in rows if x["result"]["pnl"] > 0]
    bench = {}
    for tf in ("daily", "hourly", "5-min"):
        ds = sorted(x["split"] for x in rows if x["tf"] == tf)
        if ds:
            bench[tf] = hold(nb, ds[len(ds) // 2], capital, lot, costs)
    return {"as_of": datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M"), "capital": capital,
            "sizing": "risk %.1f%% a trade, compounding" % risk_pct if risk_pct else "one lot a trade",
            "lot": lot, "rows": rows, "tested": len(rows), "profitable_unseen": len(winners),
            "significant": len([x for x in winners if (x["result"]["t"] or 0) >= 2]), "benchmark": bench}


# ---------------------------------------------------------------- output

def rs(x):
    s = "-" if x < 0 else "+"
    x = abs(x)
    if x >= 1e5:
        return "%sRs %.2fL" % (s, x / 1e5)
    return "%sRs %.0fk" % (s, x / 1e3)


def render(r):
    out = ["Rs %s account per rule, %s, NIFTY futures lot %d, Indian costs." % ("{:,.0f}".format(r["capital"]), r["sizing"], r["lot"]),
           "Direction, stop and exit were all chosen on each rule's first 60% of trades; the money is the last 40%, unseen.", ""]
    out.append("%-7s %-50s %-4s %5s %-6s %5s %11s %7s %7s %5s %5s %6s %6s  %s" % (
        "TF", "Rule", "Dir", "Stop", "Exit", "Trades", "P&L", "Return", "a year", "Win", "Tgt", "MaxDD", "t", "Unseen from"))
    for x in r["rows"]:
        u = x["result"]
        out.append("%-7s %-50s %-4s %5.0f %-6s %5d %11s %6.1f%% %7s %4.0f%% %4s %5.1f%% %6s  %s" % (
            x["tf"], x["text"][:50], "fade" if x["dir"] < 0 else "", x["stop"], x["best_exit"], u["trades"], rs(u["pnl"]),
            u["return"] * 100, ("%.1f%%" % (u["per_year"] * 100)) if u["per_year"] is not None else "-",
            (u["win_rate"] or 0) * 100, ("%.0f%%" % (u["target_rate"] * 100)) if x["best_exit"] != "close" else "-",
            u["max_dd"] * 100, u["t"] if u["t"] is not None else "-", u["from"]))
    out.append("")
    for tf, b in r["benchmark"].items():
        if b:
            out.append("Yardstick (%s period): buy 1 lot on %s at %.0f, hold to %s at %.0f: %s (%.1f%%%s)" % (
                tf, b["from"], b["entry"], b["to"], b["exit"], rs(b["pnl"]), b["return"] * 100,
                ", %.1f%% a year" % (b["per_year"] * 100) if b["per_year"] is not None else ""))
    out += ["%d of %d rules made money on unseen data; %d of those with t of 2 or more." % (
        r["profitable_unseen"], r["tested"], r["significant"]), "Backtest, not a forecast, not financial advice."]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Every NIFTY indicator rule as a Rs 10 lakh futures account.")
    ap.add_argument("--capital", type=float, default=CAPITAL)
    ap.add_argument("--risk", type=float, help="size by risk %% a trade (compounding) instead of one lot")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(study.Store(True), a.capital, a.risk)
    except (nifty.DataError, OSError, ValueError) as e:
        print("backtest.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
