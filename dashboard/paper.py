#!/usr/bin/env python3
"""Paper trading for the NIFTY rules that looked best in the indicator study, with Indian costs taken
off, and a position-size calculator. No orders, no money: a forward test to trust before risking any.

    python3 dashboard/paper.py --folder .               # the ledger, the backtest and today's signals
    python3 dashboard/paper.py --capital 500000 --risk 1 --json

The rules, fixed in code (RULES). Each reads 5-minute NIFTYBEES bars (NIFTY has no volume of its own)
exactly as study.py does, at the 09:45, 10:30, 12:00 and 13:30 decisions; the first decision of the day
with a call opens the day's one trade, in the call's direction, at the close of that 5-minute bar (the
NIFTY index level). Out at the day's close, or at the stop if a 5-minute high or low touches it first.

Why paper first. Over two years of hourly bars no rule predicts NIFTY's close; on the last 60 days of
5-minute bars the trend rules below did, a short sample from one kind of market. A forward test is the
only honest way to find out which, if any, keeps working.
  - The test starts on PAPER_START (config dashboard.paper_start can move it forward). The rules, their
    direction and their stops were fixed before it, so every paper trade is out of sample.
  - Each stop is the 90th percentile of the worst move against the rule's trades before PAPER_START.
  - Yahoo keeps 60 days of 5-minute bars, so finished paper trades are kept in trader/state/paper_nifty.json
    (the one file the dashboard writes; nothing in it can place an order). Trades on days the dashboard
    or this script did not run within 60 days are lost.
  - Several rules are tested at once, so the best of them will look better than it is: wait for 40+
    trades and a t of 2.5 or more before believing any one.
  - Costs: NSE index futures, one lot, a discount broker. STT 0.02% on the sell side, NSE transaction
    charge 0.00173%, SEBI Rs 10 a crore, stamp duty 0.002% on the buy side, Rs 20 brokerage an order,
    GST 18% on brokerage and fees, and 1 point of slippage each way. Check your broker's contract note
    and the current lot size, then set them in config (dashboard.paper_costs, dashboard.lot_size).
Entries use the index level; futures trade at a premium to it but move with it, so the points carry.
Rule-based tooling, not financial advice.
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
    spec = importlib.util.spec_from_file_location("paper_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


study = _load("study")
nifty = study.nifty
IST = study.IST

PAPER_START = datetime.date(2026, 12, 2)
DECISIONS = study.DECISIONS          # 09:45, 10:30, 12:00, 13:30
RULES = (                            # (study rule id, plain name); all followed, none faded
    ("orb", "15-minute opening-range breakout"),
    ("vwap", "Price vs session VWAP"),
    ("ema9_20", "EMA 9 vs EMA 20"),
    ("setup", "Full setup: VWAP, EMA 9/20, RSI 50, ADX 20, volume"),
)
LOT = 65                          # NIFTY futures lot size; set dashboard.lot_size if NSE changes it
COSTS = {"brokerage": 20.0, "stt_sell": 0.0002, "exchange": 0.0000173, "sebi": 0.000001,
         "stamp_buy": 0.00002, "gst": 0.18, "slippage_pts": 1.0}
MARGIN = 0.12                     # rough SPAN + exposure margin on NIFTY futures, a share of the contract
STOP_PCTL = 0.9
CLOSE = datetime.time(15, 30)
LEDGER = ("trader", "state", "paper_nifty.json")


# ---------------------------------------------------------------- costs and size

def round_trip(entry, exit_, qty, side, costs=None):
    """Indian index-futures charges for one round trip, in rupees. side +1 buys first, -1 sells first."""
    c = dict(COSTS, **(costs or {}))
    buy, sell = (entry, exit_) if side > 0 else (exit_, entry)
    bv, sv = buy * qty, sell * qty
    turnover = bv + sv
    brokerage = 2 * c["brokerage"]
    exchange = turnover * c["exchange"]
    sebi = turnover * c["sebi"]
    parts = {"brokerage": brokerage, "stt": sv * c["stt_sell"], "exchange": exchange, "sebi": sebi,
             "stamp": bv * c["stamp_buy"], "gst": (brokerage + exchange + sebi) * c["gst"],
             "slippage": 2 * c["slippage_pts"] * qty}
    parts = {k: round(v, 2) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 2)
    return parts


def size(capital, risk_pct, stop_pts, price, lot=LOT, margin=MARGIN, costs=None, daily_loss_pct=None):
    """Lots to trade so a stopped-out trade, costs included, loses at most risk_pct of capital, and the
    margin fits in the capital. Returns the working so the page can show it."""
    if not capital or capital <= 0 or not price or not stop_pts or stop_pts <= 0:
        return None
    rt = round_trip(price, price - stop_pts, lot, 1, costs)["total"]
    per_lot = stop_pts * lot + rt
    budget = capital * risk_pct / 100.0
    by_risk = int(budget // per_lot)
    margin_lot = price * lot * margin
    by_margin = int(capital // margin_lot)
    lots = max(0, min(by_risk, by_margin))
    out = {"lots": lots, "qty": lots * lot, "lot": lot, "budget": round(budget, 2), "per_lot_risk": round(per_lot, 2),
           "max_loss": round(lots * per_lot, 2), "margin_per_lot": round(margin_lot, 2), "margin_used": round(lots * margin_lot, 2),
           "limited_by": "risk" if by_risk <= by_margin else "margin", "cost_per_lot": round(rt, 2),
           "breakeven_pts": round(rt / lot, 2), "min_capital": round(max(per_lot * 100.0 / risk_pct, margin_lot), 0)}
    if daily_loss_pct:
        lim = capital * daily_loss_pct / 100.0
        out["daily_limit"] = round(lim, 2)
        out["trades_to_limit"] = int(lim // out["max_loss"]) if out["max_loss"] else None
    return out


# ---------------------------------------------------------------- the replay

def replay(etf, idx, rule, now=None, stop=None, states=None, decisions=None, direction=1):
    """One trade a day for a study rule (or, with states, any state series): the signal from 5-minute
    NIFTYBEES (etf), prices from 5-minute NIFTY (idx), matched by bar time. decisions limits the decision
    times; direction -1 fades the calls. Returns trades: date, time, side, entry, exit, how, mae,
    gross_pts, status (open while the session runs)."""
    now = now or datetime.datetime.now(IST)
    days = {}
    for i, t in enumerate(etf["t"]):
        days.setdefault(t.date(), []).append(i)
    if states is None:
        states = study.intraday_rules(etf, 3, "5-minute")[0][rule][2]
    states = [x * direction for x in states]
    decisions = decisions or DECISIONS
    at, nd = {}, {}
    for i, t in enumerate(idx["t"]):
        at[t] = i
        if t.time() < CLOSE:                      # the 15:30 print is not a bar anyone trades in
            nd.setdefault(t.date(), []).append(i)
    out = []
    for d, ids in sorted(days.items()):
        nids = nd.get(d)
        if not nids:
            continue
        pick = None
        for hh, mm in decisions:
            before = [i for i in ids if (etf["t"][i].hour, etf["t"][i].minute) <= (hh, mm)]
            if before and (etf["t"][before[-1]].hour, etf["t"][before[-1]].minute) == (hh, mm) and states[before[-1]]:
                pick = before[-1]
                break
        if pick is None:
            continue
        t0 = etf["t"][pick]
        bar_end = t0 + datetime.timedelta(minutes=5)
        if bar_end > now or t0 not in at:
            continue                                   # the signal bar has not closed yet
        k = at[t0]
        entry, side = idx["c"][k], states[pick]
        after = [i for i in nids if idx["t"][i] > t0]
        mae, exit_, how = 0.0, None, None
        for i in after:
            adverse = (entry - idx["l"][i]) if side > 0 else (idx["h"][i] - entry)
            if stop is not None and adverse >= stop:
                exit_, how, mae = entry - side * stop, "stop", stop
                break
            mae = max(mae, adverse)
        done = d < now.date() or now.time() >= CLOSE
        if exit_ is None:
            exit_, how = (idx["c"][after[-1]] if after else entry), ("close" if done else "open")
        out.append({"date": d.isoformat(), "time": t0.strftime("%H:%M"), "entry_time": bar_end.strftime("%H:%M"),
                    "side": side, "entry": round(entry, 2), "exit": round(exit_, 2), "how": how,
                    "mae": round(mae, 2), "gross_pts": round(side * (exit_ - entry), 2),
                    "status": "open" if how == "open" else "closed"})
    return out


def stop_from(trades, pctl=STOP_PCTL, step=5.0):
    """The stop distance that the worst adverse move stayed inside on pctl of the trades, rounded up."""
    m = sorted(t["mae"] for t in trades)
    if not m:
        return None
    v = m[min(len(m) - 1, int(math.ceil(pctl * len(m))) - 1)]
    return max(step, math.ceil(v / step) * step)


def net(trades, lot=LOT, costs=None):
    for t in trades:
        c = round_trip(t["entry"], t["exit"], lot, t["side"], costs)
        t["cost_rs"] = c["total"]
        t["cost_pts"] = round(c["total"] / lot, 2)
        t["net_pts"] = round(t["gross_pts"] - t["cost_pts"], 2)
        t["net_rs"] = round(t["net_pts"] * lot, 2)
    return trades


def stats(trades, lot=LOT):
    """Win rate, totals, profit factor, max drawdown and a t-statistic, on closed trades, per lot."""
    cl = [t for t in trades if t["status"] == "closed"]
    n = len(cl)
    if not n:
        return {"n": 0}
    xs = [t["net_pts"] for t in cl]
    wins = [x for x in xs if x > 0]
    loss = [x for x in xs if x <= 0]
    mean = sum(xs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    eq, peak, dd, curve = 0.0, 0.0, 0.0, []
    for x in xs:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        curve.append(round(eq, 2))
    lo, hi = study.ind.wilson(len(wins), n)
    return {"n": n, "wins": len(wins), "win_rate": round(len(wins) / n, 4),
            "win_low": round(lo, 4) if lo is not None else None, "win_high": round(hi, 4) if hi is not None else None,
            "gross_pts": round(sum(t["gross_pts"] for t in cl), 2), "cost_pts": round(sum(t["cost_pts"] for t in cl), 2),
            "net_pts": round(sum(xs), 2), "net_rs": round(sum(xs) * lot, 2), "avg_pts": round(mean, 2),
            "avg_gross_pts": round(sum(t["gross_pts"] for t in cl) / n, 2),
            "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
            "avg_loss": round(sum(loss) / len(loss), 2) if loss else None,
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "max_dd_pts": round(dd, 2), "max_dd_rs": round(dd * lot, 2),
            "t": round(mean / (sd / math.sqrt(n)), 2) if n > 1 and sd > 0 else None,
            "stops": sum(1 for t in cl if t["how"] == "stop"), "curve": curve}


def verdict(p):
    """One plain sentence on what a rule's paper record so far allows."""
    if not p.get("n"):
        return "No paper trades yet."
    if p["n"] < 40:
        return "%d paper trade%s: too few to judge." % (p["n"], "" if p["n"] == 1 else "s")
    if p["net_pts"] > 0 and (p.get("t") or 0) >= 2.5:
        return "Profitable after costs over %d trades (t %.2f)." % (p["n"], p["t"])
    if p["net_pts"] > 0:
        return "Ahead after costs over %d trades, but not clearly better than luck (t %s)." % (p["n"], p.get("t"))
    return "Losing after costs over %d trades: the edge has not survived." % p["n"]


def _tune():
    return _load("tune")


def tuned_rules(folder):
    """Settings dashboard/tune.py adopted (trader/state/tuned_params.json), each a paper rule from its start."""
    if not folder:
        return []
    try:
        with open(os.path.join(folder, "trader", "state", "tuned_params.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        return [a for a in doc.get("adopted", []) if isinstance(a, dict) and a.get("id") and a.get("family")]
    except (OSError, ValueError, AttributeError):
        return []


def load_ledger(folder):
    if not folder:
        return None
    try:
        with open(os.path.join(folder, *LEDGER), encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def save_ledger(folder, doc):
    if not folder:
        return
    path = os.path.join(folder, *LEDGER)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1)
        os.replace(tmp, path)
    except OSError:
        pass                                      # a read-only folder: the page still shows the replay


def today_state(trades, stop, now, last_bar):
    """What a rule is doing today: waiting, open (with the stop level), closed, or no trade."""
    tt = [t for t in trades if t["date"] == now.date().isoformat()]
    if tt:
        t = tt[0]
        return {"state": t["status"], "trade": t, "stop_level": round(t["entry"] - t["side"] * stop, 2) if stop else None}
    if now.weekday() >= 5 or last_bar.date() != now.date():
        return {"state": "no_session", "text": "No session today yet (last bar %s)." % last_bar.strftime("%Y-%m-%d %H:%M")}
    if now.time() < datetime.time(9, 50):
        return {"state": "waiting", "text": "Waiting for the 09:45 bar (closes 09:50 IST)."}
    if now.time() < datetime.time(13, 35):
        return {"state": "watching", "text": "No call yet; the last check is the 13:30 bar."}
    return {"state": "none", "text": "No call today: no trade."}


def run(store, folder=None, start=None, now=None, lot=LOT, costs=None, capital=None, risk_pct=1.0, daily_loss_pct=2.0):
    start = start or PAPER_START
    now = now or datetime.datetime.now(IST)
    got = store.bars([("NIFTYBEES", "5m60"), ("^NSEI", "5m60")])
    etf, idx = got.get(("NIFTYBEES", "5m60")), got.get(("^NSEI", "5m60"))
    if not etf or not idx:
        raise nifty.DataError("no 5-minute NIFTY / NIFTYBEES bars from Yahoo")
    s0 = start.isoformat()
    led = load_ledger(folder) or {}
    if led.get("start") != s0:
        led = {"start": s0, "stops": {}, "trades": {}}
    out, changed = [], False
    specs = [(rid, name, None, None, 1, s0) for rid, name in RULES]
    for a in tuned_rules(folder):                     # settings the tuner adopted: each from its own start
        try:
            st = _tune().states(etf, a["family"], a["params"])
        except Exception:
            continue
        specs.append((a["id"], a["name"], st, [DECISIONS[k] for k in a["subset"]], a["direction"], max(s0, a["starts"])))
    for rid, name, st, dec, direction, start_r in specs:
        raw = replay(etf, idx, rid, now, None, st, dec, direction)
        stop = led["stops"].get(rid)
        if stop is None:                              # frozen the first time, from trades before the start
            stop = stop_from([t for t in raw if t["date"] < start_r and t["status"] == "closed"])
            led["stops"][rid] = stop
            changed = True
        trades = net(replay(etf, idx, rid, now, stop, st, dec, direction), lot, costs)
        hist = [t for t in trades if t["date"] < start_r]
        kept = {t["date"]: t for t in led["trades"].get(rid, [])}
        for t in trades:
            if t["date"] >= start_r and t["status"] == "closed" and t["date"] not in kept:
                kept[t["date"]] = t
                changed = True
        paper = sorted(kept.values(), key=lambda t: t["date"])
        led["trades"][rid] = paper
        live = [t for t in trades if t["date"] >= start_r and t["status"] == "open" and t["date"] not in kept]
        paper_all = paper + live
        p = stats(paper_all, lot)
        out.append({"id": rid, "name": name, "stop_pts": stop, "paper": p, "verdict": verdict(p), "start": start_r,
                    "tuned": st is not None,
                    "backtest": dict(stats(hist, lot), **{"from": hist[0]["date"] if hist else None, "to": hist[-1]["date"] if hist else None}),
                    "today": today_state(paper_all, stop, now, idx["t"][-1]),
                    "trades": list(reversed(paper_all))[:30], "recent_backtest": list(reversed(hist))[:8]})
    if changed:
        save_ledger(folder, led)
    price = idx["c"][-1]
    stop0 = next((r["stop_pts"] for r in out if r["stop_pts"]), None)
    sizing = size(capital, risk_pct, stop0, price, lot, MARGIN, costs, daily_loss_pct) if capital and stop0 else None
    n_paper = max((r["paper"].get("n", 0) for r in out), default=0)
    return {"as_of": now.strftime("%Y-%m-%d %H:%M"), "start": s0, "rules": out, "lot": lot, "price": round(price, 2),
            "costs": dict(COSTS, **(costs or {})), "example_cost": round_trip(price, price, lot, 1, costs), "margin": MARGIN,
            "stop_pctl": STOP_PCTL, "default_stop": stop0, "sizing": sizing, "ledger": os.path.join(*LEDGER) if folder else None,
            "verdict": ("No paper trades yet: the test fills in as signals fire. Give it 2-3 months (40+ trades a rule) before judging."
                        if not n_paper else "Paper record: %d day(s) so far. Do not trade money on a rule until it shows 40+ trades, profit after costs, and t of 2.5 or more." % n_paper)}


# ---------------------------------------------------------------- command line

def render(r):
    line = lambda s: ("%d trades, win %.1f%%, net %+.1f pts (Rs %+.0f a lot), avg %+.2f, max drawdown %.1f pts, t %s" % (
        s["n"], s["win_rate"] * 100, s["net_pts"], s["net_rs"], s["avg_pts"], s["max_dd_pts"], s["t"])) if s.get("n") else "no trades"
    out = ["NIFTY paper test from %s (lot %d, NIFTY %s, round trip Rs %.0f = %.1f pts a lot)" % (
        r["start"], r["lot"], r["price"], r["example_cost"]["total"], r["example_cost"]["total"] / r["lot"]), ""]
    for x in r["rules"]:
        b, t = x["backtest"], x["today"]
        out += ["%s (stop %s pts)" % (x["name"], x["stop_pts"]),
                "  paper:    %s" % line(x["paper"]),
                "  backtest: %s  [%s to %s, in sample]" % (line(b), b.get("from"), b.get("to")),
                "  today:    %s" % (t.get("text") or "%s %s at %s, stop %s" % (t["state"], "LONG" if t["trade"]["side"] > 0 else "SHORT", t["trade"]["entry"], t.get("stop_level")))]
    out += ["", r["verdict"]]
    s = r.get("sizing")
    if s:
        out.append("Size at a %s-pt stop: %d lot(s) (limited by %s); a stop-out loses Rs %.0f of a Rs %.0f budget; margin Rs %.0f" % (
            r["default_stop"], s["lots"], s["limited_by"], s["max_loss"], s["budget"], s["margin_used"]))
        if not s["lots"]:
            out.append("One lot needs about Rs %.0f of capital at this risk." % s["min_capital"])
    out.append("Paper only, not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY paper trading with Indian costs, and position sizing.")
    ap.add_argument("--capital", type=float, help="trading capital in rupees, for the size")
    ap.add_argument("--risk", type=float, default=1.0, help="risk per trade, %% of capital (default 1)")
    ap.add_argument("--folder", default=".", help="the project folder that holds trader/ (default .)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(study.Store(True), a.folder, capital=a.capital, risk_pct=a.risk)
    except (nifty.DataError, OSError, ValueError) as e:
        print("paper.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
