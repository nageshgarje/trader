#!/usr/bin/env python3
"""Trader dashboard: one page that shows everything the skills wrote to trader/, refreshed live.
Standard library only. Read only: it never approves, places or changes an order, a rule or a file.

    python3 dashboard/dashboard.py serve                 # http://127.0.0.1:8765, refreshes every 15 s
    python3 dashboard/dashboard.py serve --port 9000 --folder path/to/project
    python3 dashboard/dashboard.py snapshot              # writes trader/dashboard.html (no server)
    python3 dashboard/dashboard.py state                 # the same data as JSON

What it shows, for the US (NYSE) and India (NSE) side by side:
  - the market clocks: open or closed, the session, the next open
  - the trade plan (trader/plan.json) with the latest price on a stop-entry-target ladder
  - the Time Machine's odds and verdict (trader/timemachine.json)
  - the proposed orders with trader-risk's verdict and trader-broker's status (READY, WAITING, DONE)
  - the price alerts and which have rung
  - cash and positions per market, valued at the latest price
  - today's decisions from trader-broker's log
  - the scanner's latest hits
  - India: NIFTY 50, NIFTY BANK, SENSEX and INDIA VIX, and each stock's NSE and BSE price side by side
    (config "dashboard": {"india_watch": ["RELIANCE", "TCS"]} or --india RELIANCE,TCS picks the stocks)
  - intraday reads from 5-minute bars: sparkline, VWAP, RSI(14), opening-range position, breadth
  - NIFTY 50 by weight: the heaviest stocks, their BUY / SELL signals, volume, points added or taken,
    a weight heatmap, sector moves, the market sentiment, pivots and the next-move plan, and the tested
    success ratio of every signal (dashboard/nifty.py; config dashboard.nifty false turns it off)
  - the 5-minute engine: EMA 9/20/50/200, VWAP, RSI, MACD, Bollinger, ATR, ADX, Supertrend, volume ratio,
    OBV and Stochastic on NIFTY's 5-minute candles, each with its signal, the bias, the setup and the risk
    filters (dashboard/engine.py; config dashboard.engine false turns it off)
  - the indicator study: EMA, VWAP, ADX, Supertrend, RSI, MACD, Stochastic, Bollinger, ATR, volume, OBV,
    advance-decline and India VIX replayed on NIFTY (10 years daily, 2 years hourly, 60 days 5-minute),
    ranked on unseen data, with today's reading of each and the live call of the most accurate
    (dashboard/study.py; config dashboard.study false turns it off)
  - the paper test: four 5-minute NIFTY rules traded on paper from 2026-12-02, one trade a day each,
    after Indian futures costs, with a position-size calculator (dashboard/paper.py; finished paper
    trades are kept in trader/state/paper_nifty.json, the only file the dashboard writes; config
    dashboard.paper_test false turns it off)
  - levels: target and stop levels from 100,000 simulated NIFTY sessions, with and without the recent
    drift, and the odds of each open paper trade (dashboard/levels.py; config dashboard.levels false)
  - tuning: what dashboard/tune.py watch found, every 30 minutes through the session: each indicator's
    calls today, scored live, and the best of 100,000+ settings judged on unseen days (read from
    trader/state/tuning.json; the tuner runs on its own)
  - the options engine: BUY CE / BUY PE / NO TRADE from a 70-point checklist (trend, structure,
    VWAP/EMA, momentum, chain, Greeks, risk-reward), Rs 2,000 risk, every input stamped observed,
    calculated or unavailable (dashboard/optengine.py; config dashboard.optengine false)
  - the option chain (NIFTY, BANKNIFTY, SENSEX or an F&O stock) with PCR, max pain, OI walls, IV, and
    a rule-based entry signal (BUY CE / BUY PE / WAIT) and HOLD or EXIT for a tracked trade: live from
    Kite Connect when a token is set, else from trader/options.json (dashboard/options.py writes it)

Prices: the latest delayed Yahoo quote for the plan, the orders and the positions, at most once every
30 seconds (--no-quotes to use trader/prices.json only). The server listens on 127.0.0.1 only.
"""

import argparse
import datetime
import html
import importlib.util
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
QUOTE_EVERY = 30          # seconds between quote refreshes
LOCK = threading.Lock()   # the pack's tools keep their market in module state: one reader at a time


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("dash_" + name, os.path.join(ROOT, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alerts = _load("trader-alerts", "alerts")
ticket = _load("trader-broker", "ticket")
_nspec = importlib.util.spec_from_file_location("dash_nifty", os.path.join(HERE, "nifty.py"))
nifty = importlib.util.module_from_spec(_nspec)
_nspec.loader.exec_module(nifty)
_espec = importlib.util.spec_from_file_location("dash_engine", os.path.join(HERE, "engine.py"))
engine = importlib.util.module_from_spec(_espec)
_espec.loader.exec_module(engine)
_sspec = importlib.util.spec_from_file_location("dash_study", os.path.join(HERE, "study.py"))
study = importlib.util.module_from_spec(_sspec)
_sspec.loader.exec_module(study)
_pspec = importlib.util.spec_from_file_location("dash_paper", os.path.join(HERE, "paper.py"))
paper = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(paper)
_lspec = importlib.util.spec_from_file_location("dash_levels", os.path.join(HERE, "levels.py"))
levels = importlib.util.module_from_spec(_lspec)
_lspec.loader.exec_module(levels)
_ospec = importlib.util.spec_from_file_location("dash_optengine", os.path.join(HERE, "optengine.py"))
optengine = importlib.util.module_from_spec(_ospec)
_ospec.loader.exec_module(optengine)
_gspec = importlib.util.spec_from_file_location("dash_gates", os.path.join(HERE, "gates.py"))
gates = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(gates)
_ospec = importlib.util.spec_from_file_location("dash_options", os.path.join(HERE, "options.py"))
options = importlib.util.module_from_spec(_ospec)
_ospec.loader.exec_module(options)
OPTIONS_EVERY = 60        # seconds between option chain refreshes
BARS_EVERY = 60           # seconds between intraday (5-minute bar) refreshes
NIFTY_EVERY = 60          # seconds between NIFTY 50 weight-analysis rebuilds
STUDY_EVERY = 900         # seconds between indicator-study recomputes
LEVELS_EVERY = 300        # seconds between 100,000-path level simulations (about 10 s each, in the background)
PAPER_EVERY = 60          # seconds between paper-trading replays (its 5-minute bars refresh every 120)
ENGINE_EVERY = 30         # seconds between 5-minute engine recomputes (its candles refresh every 60)


def read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def mtime(path):
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return None


class Quotes(object):
    """The latest delayed quotes, fetched at most every QUOTE_EVERY seconds per symbol."""

    def __init__(self, enabled=True):
        self.enabled, self.cache = enabled, {}

    def get(self, symbols, market=None):
        """{SYM: quote}. market=None sorts each symbol into US or NSE; "nse" takes Yahoo symbols as they
        are, so RELIANCE.BO and ^BSESN (BSE) work too."""
        out, want = {}, []
        now = time.time()
        for s in symbols:
            hit = self.cache.get(s)
            if hit and now - hit[0] < QUOTE_EVERY:
                out[s] = hit[1]
            else:
                want.append(s)
        if self.enabled and want:
            for code in ("us", "nse"):
                group = [s for s in want if (market or alerts.market_for(s)) == code]
                if group:
                    for s, q in self._fetch(code, group).items():
                        self.cache[s] = (now, q)
                        out[s] = q
        return out

    @staticmethod
    def _fetch(code, group):
        """A few requests at a time, so a dozen symbols take about as long as two."""
        alerts.use_market(code)
        try:
            def one(s):
                try:
                    return alerts.get_quotes([s], "yahoo", None, pause=0)[0]
                except Exception:          # a quote is a nice-to-have: never break the page
                    return {}
            got = {}
            with ThreadPoolExecutor(max_workers=6) as pool:
                for d in pool.map(one, group):
                    got.update(d)
            return got
        finally:
            alerts.use_market("us")


# India at a glance. Yahoo symbols: ^NSEI NIFTY 50, ^NSEBANK NIFTY BANK, ^BSESN SENSEX, ^INDIAVIX.
# A stock is RELIANCE.NS on NSE and RELIANCE.BO on BSE. Both exchanges trade 9:15 to 15:30 IST.
INDIA_INDEXES = (("^NSEI", "NIFTY 50", "NSE"), ("^NSEBANK", "NIFTY BANK", "NSE"), ("^BSESN", "SENSEX", "BSE"),
                 ("^INDIAVIX", "INDIA VIX", "NSE"))
INDIA_WATCH = ("RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY")
INDIA_MAX = 15


def india_names(cfg, plan, folder, override=None):
    """The stocks for the NSE and BSE table: --india, else config dashboard.india_watch, else a default
    five; plus the plan's stock and the NSE positions. Bare names: RELIANCE, not RELIANCE.NS."""
    def bare(x):
        x = str(x or "").upper().strip()
        for suf in (".NS", ".BO"):
            if x.endswith(suf):
                x = x[:-len(suf)]
        return x
    dash_cfg = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
    if override:
        names, source = [n for n in str(override).split(",")], "--india"
    elif isinstance(dash_cfg.get("india_watch"), list) and dash_cfg["india_watch"]:
        names, source = dash_cfg["india_watch"], "config"
    else:
        names, source = list(INDIA_WATCH), "default"
    sym = str((plan or {}).get("symbol") or "").upper() if isinstance(plan, dict) else ""
    if sym and alerts.market_for(sym, plan.get("market")) == "nse" and not sym.startswith("^") and sym not in alerts.NSE_INDEXES:
        names = [sym] + list(names)
    pf = read(os.path.join(folder, "trader", "portfolio.nse.json")) or {}
    names = list(names) + [p.get("ticker") or p.get("symbol") for p in pf.get("positions") or []]
    out = []
    for n in names:
        n = bare(n)
        if n and not n.startswith("^") and alerts.nse_ticker_ok(n) and n not in out:
            out.append(n)
    return out[:INDIA_MAX], source


def _q(quote, prices, sym):
    """One quote as the page wants it, from a live quote or else trader/prices.json."""
    if quote:
        p, prev = quote["price"], quote.get("prev_close")
        out = {"price": p, "prev_close": prev, "high": quote.get("high"), "low": quote.get("low"),
               "time": quote.get("time"), "source": "live"}
    elif sym in (prices.get("prices") or {}):
        d = (prices.get("detail") or {}).get(sym) or {}
        p, prev = prices["prices"][sym], d.get("prev_close")
        out = {"price": p, "prev_close": prev, "high": None, "low": None,
               "time": d.get("time") or prices.get("as_of"), "source": "trader/prices.json"}
    else:
        return None
    out["change"] = round(p - prev, 2) if prev else None
    out["pct"] = round((p - prev) / prev * 100, 2) if prev else None
    return out


def rsi(closes, n=14):
    """Wilder's RSI of the last close, or None with too few bars."""
    if len(closes) <= n:
        return None
    gains = [max(0.0, b - a) for a, b in zip(closes, closes[1:])]
    losses = [max(0.0, a - b) for a, b in zip(closes, closes[1:])]
    g, l = sum(gains[:n]) / n, sum(losses[:n]) / n
    for x, y in zip(gains[n:], losses[n:]):
        g, l = (g * (n - 1) + x) / n, (l * (n - 1) + y) / n
    return 100.0 if l == 0 else round(100 - 100 / (1 + g / l), 1)


def read_bars(bars):
    """What a day of 5-minute bars says: the path (for a sparkline), VWAP, RSI(14), the day's range,
    the distance from the high, and where the price sits against the 15-minute opening range."""
    if not bars:
        return None
    day = bars[-1][0].date()
    bars = [b for b in bars if b[0].date() == day]
    closes = [b[4] for b in bars]
    vol = sum(b[5] for b in bars)
    vwap = round(sum((b[2] + b[3] + b[4]) / 3 * b[5] for b in bars) / vol, 2) if vol else None
    hi, lo, last = max(b[2] for b in bars), min(b[3] for b in bars), closes[-1]
    step = max(1, -(-len(closes) // 80))
    spark = [round(x, 2) for x in closes[::step]]
    if spark[-1] != round(last, 2):
        spark.append(round(last, 2))
    orng = options.opening_range(bars, day)
    pos = None
    if orng:
        pos = "above" if last > orng["high"] else "below" if last < orng["low"] else "inside"
    return {"spark": spark, "open": round(bars[0][1], 2), "last": round(last, 2), "high": round(hi, 2),
            "low": round(lo, 2), "vwap": vwap, "vs_vwap": None if vwap is None else ("above" if last >= vwap else "below"),
            "rsi": rsi(closes), "from_high_pct": round((last - hi) / hi * 100, 2) if hi else None,
            "or": orng, "or_pos": pos, "bars": len(bars), "last_bar": bars[-1][0].strftime("%H:%M"),
            "date": day.isoformat()}


class Intraday(object):
    """Today's 5-minute bars per Yahoo symbol, read into numbers, at most every BARS_EVERY seconds."""

    def __init__(self, enabled=True, get=None):
        self.enabled, self.get_text, self.cache = enabled, get, {}

    def get(self, symbols):
        now, out, want = time.time(), {}, []
        for s in symbols:
            hit = self.cache.get(s)
            if hit and now - hit[0] < BARS_EVERY:
                out[s] = hit[1]
            elif self.enabled:
                want.append(s)

        def one(s):
            try:
                return s, read_bars(options.yahoo_bars(s, self.get_text)[0])
            except Exception:              # a chart is a nice-to-have: never break the page
                return s, None
        if want:
            with ThreadPoolExecutor(max_workers=6) as pool:
                for s, r in pool.map(one, want):
                    self.cache[s] = (now, r)
                    out[s] = r
        return out


def india(cfg, plan, folder, quotes, prices, override=None, intraday=None):
    """NIFTY, SENSEX and friends, and NSE vs BSE prices for the chosen stocks."""
    dash_cfg = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
    if dash_cfg.get("india") is False and not override:
        return None
    names, source = india_names(cfg, plan, folder, override)
    syms = [i[0] for i in INDIA_INDEXES] + [n + suf for n in names for suf in (".NS", ".BO")]
    live = quotes.get(syms, market="nse")
    days = (intraday or Intraday(False)).get([i[0] for i in INDIA_INDEXES] + [n + ".NS" for n in names])
    indexes = [dict(symbol=s, name=n, exchange=x, quote=_q(live.get(s), prices, s), intraday=days.get(s))
               for s, n, x in INDIA_INDEXES]
    stocks = []
    for n in names:
        nse, bse = _q(live.get(n + ".NS"), prices, n + ".NS"), _q(live.get(n + ".BO"), prices, n + ".BO")
        gap = round(nse["price"] - bse["price"], 2) if nse and bse else None
        stocks.append({"name": n, "nse": nse, "bse": bse, "gap": gap, "intraday": days.get(n + ".NS")})
    moves = [x["nse"]["pct"] for x in stocks if x["nse"] and x["nse"].get("pct") is not None]
    breadth = {"up": sum(1 for m in moves if m > 0), "down": sum(1 for m in moves if m < 0),
               "flat": sum(1 for m in moves if m == 0), "avg_pct": round(sum(moves) / len(moves), 2) if moves else None,
               "above_vwap": sum(1 for x in stocks if (x["intraday"] or {}).get("vs_vwap") == "above"),
               "with_vwap": sum(1 for x in stocks if (x["intraday"] or {}).get("vs_vwap"))}
    return {"indexes": indexes, "stocks": stocks, "breadth": breadth, "source": source, "live": quotes.enabled}


class Chains(object):
    """The option chain the page shows, rebuilt at most every OPTIONS_EVERY seconds. Read only: the OI
    seen first (for OI change) lives in memory, never in a file."""

    def __init__(self, enabled=True):
        self.enabled, self.kite, self.cache, self.base = enabled, None, None, {}

    def get(self, folder, cfg, symbol=None):
        doc = read(os.path.join(folder, "trader", "options.json"))
        oc = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
        sym = symbol or oc.get("symbol") or (doc or {}).get("symbol")
        if not sym:
            return None
        sym = options.underlying(sym)
        n = int(oc.get("strikes") or options.DEFAULTS["strikes"])
        trade = (doc or {}).get("trade") if (doc or {}).get("symbol") == sym else None
        key = (os.path.abspath(folder), sym, json.dumps(trade, sort_keys=True), (doc or {}).get("computed_at"))
        if self.cache and self.cache[0] == key and time.time() - self.cache[1] < OPTIONS_EVERY:
            return self.cache[2]
        out = self._build(folder, cfg, sym, doc, n)
        if trade and out.get("analysis"):
            row = next((r for r in out["rows_all"] if r["strike"] == trade["strike"]), {})
            leg = row.get(trade["side"].lower()) or {}
            out["trade"] = dict(trade, check=options.exit_check(trade, out["spot"], leg.get("ltp")))
        out.pop("rows_all", None)
        self.cache = (key, time.time(), out)
        return out

    def _build(self, folder, cfg, sym, doc, n):
        today = options.now_ist().date().isoformat()
        try:
            kite = options.Kite.from_env(folder) if self.enabled else None
            if kite and (not self.kite or self.kite.token != kite.token):
                self.kite = kite
            same = isinstance(doc, dict) and doc.get("symbol") == sym
            if kite and self.enabled:
                expiry = doc.get("expiry") if same and (doc.get("expiry") or "") >= today else None
                base = self.base.get((sym, expiry, today))
                if base is None and same:
                    base = options.oi_base_for(doc, sym, expiry or doc.get("expiry"), today)[0]
                d = options.build(sym, folder, self.kite, expiry=expiry, cfg=cfg, oi_base=base)
                if (sym, d["expiry"], today) not in self.base:
                    self.base[(sym, d["expiry"], today)] = base or {
                        leg["tradingsymbol"]: leg["oi"] for r in d["rows"] for leg in (r.get("ce"), r.get("pe"))
                        if leg and leg.get("tradingsymbol") and leg.get("oi") is not None}
                live = "kite"
            elif same:
                chain = {k: doc.get(k) for k in ("symbol", "exchange", "source", "expiry", "expiries", "lot", "as_of",
                                                  "prev_close", "rows", "file")}
                chain["spot"] = None if self.enabled else doc.get("spot")
                d = options.build(sym, folder, chain=chain, cfg=cfg) if self.enabled else dict(doc)
                live = "saved"
            else:
                return {"symbol": sym, "error": "no chain for %s yet: set a Kite token or run "
                        "`python3 dashboard/options.py chain %s --csv <NSE download> --write`" % (sym, sym)}
        except (options.OptionsError, alerts.AlertError, OSError, ValueError, KeyError) as e:
            if isinstance(doc, dict) and doc.get("symbol") == sym and doc.get("analysis"):
                d, live = dict(doc), "saved"
                d.setdefault("notes", []).append("could not refresh: %s" % e)
            else:
                return {"symbol": sym, "error": str(e)}
        d["mode"] = live
        d["rows_all"] = d["rows"]
        try:
            d["rows"] = options.window(d, n)
        except (StopIteration, KeyError, TypeError):
            pass
        d.pop("oi_base", None)
        d.pop("trade", None)
        return d


class Refresher(object):
    """Stale-while-refresh: the first call computes and waits; after that an expired value is returned at
    once while one background thread computes the next, so a slow download never holds up the page."""

    def __init__(self, every, wait=True):
        self.every, self.value, self.at, self.busy = every, None, 0.0, False
        self.wait = wait                        # False: even the first value is computed in the background
        self.guard = threading.Lock()

    def get(self, compute):
        if self.value is None and self.wait:
            self.value, self.at = compute(), time.time()
            return self.value
        if self.value is None or time.time() - self.at >= self.every:
            with self.guard:
                start = not self.busy
                self.busy = True
            if start:
                def work():
                    try:
                        self.value, self.at = compute(), time.time()
                    finally:
                        self.busy = False
                threading.Thread(target=work, daemon=True).start()
        return self.value


class Nifty(object):
    """The NIFTY 50 weight analysis, rebuilt at most every NIFTY_EVERY seconds (the bars have their own
    cache, so a rebuild between bar refreshes is cheap). Off with --no-quotes or config dashboard.nifty false."""

    def __init__(self, enabled=True, get=None):
        self.enabled = enabled
        self.store = nifty.Store(enabled, get)
        self.ref = Refresher(NIFTY_EVERY)

    def compute(self):
        try:
            return nifty.analyse(nifty.load_weights(), self.store)
        except Exception as e:                      # never break the page
            return {"error": "%s: %s" % (type(e).__name__, e)}

    def get(self, cfg):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("nifty") is False:
            return None
        return self.ref.get(self.compute)


class Engine(object):
    """The 5-minute NIFTY indicator engine; its candles share the NIFTY 50 cache (refreshed every 60 s)."""

    def __init__(self, enabled=True, store=None):
        self.enabled, self.store = enabled, store or nifty.Store(enabled)
        self.ref = Refresher(ENGINE_EVERY)

    def compute(self):
        try:
            return engine.run(self.store)
        except Exception as e:                      # never break the page
            return {"error": "%s: %s" % (type(e).__name__, e)}

    def get(self, cfg):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("engine") is False:
            return None
        return self.ref.get(self.compute)


class Study(object):
    """The indicator study, recomputed at most every STUDY_EVERY seconds (its bars refresh hourly or so)."""

    def __init__(self, enabled=True, get=None, nifty50=None):
        self.enabled, self.store, self.n50 = enabled, study.Store(enabled, get), nifty50
        self.ref = Refresher(STUDY_EVERY)

    def get(self, cfg):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("study") is False:
            return None
        return self.ref.get(self.compute)

    def compute(self):
        try:
            res = study.run(self.store, self.n50.store if self.n50 else None, nifty.load_weights() if self.n50 else None)
            slim = lambda x: {k: x[k] for k in ("id", "group", "text", "horizon", "dir", "edge", "now", "raw_now")} | {
                "all": {k: x["all"].get(k) for k in ("ratio", "n", "balanced", "t")},
                "test": {k: x["test"].get(k) for k in ("ratio", "n", "base", "balanced", "spread", "t", "low", "high", "clusters")}}
            by = {x["id"] + ":" + x["horizon"]: x for x in res["rows"]}
            res = dict(res, rows=[slim(by[k]) for k in res["ranked"]] +
                       [slim(x) for x in res["rows"] if x["id"] + ":" + x["horizon"] not in set(res["ranked"])],
                       best=slim(res["best"]) if res["best"] else None, edges=[slim(x) for x in res["edges"]])
        except Exception as e:                      # never break the page
            res = {"error": "%s: %s" % (type(e).__name__, e)}
        return res


class PaperBars(study.Store):
    """60 days of 5-minute bars, refreshed every two minutes so today's paper signals are current."""
    SPEC = dict(study.Store.SPEC, **{"5m60": ("60d", "5m", 120)})


class Paper(object):
    """The NIFTY paper test (dashboard/paper.py), replayed at most every PAPER_EVERY seconds. It keeps
    finished paper trades in trader/state/paper_nifty.json. Off with config dashboard.paper_test false."""

    def __init__(self, enabled=True, get=None):
        self.enabled, self.store = enabled, PaperBars(enabled, get)
        self.ref = Refresher(PAPER_EVERY)
        self.args = None

    def get(self, cfg, folder):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("paper_test") is False:
            return None
        start = None
        try:
            start = datetime.date.fromisoformat(str(dc["paper_start"])) if dc.get("paper_start") else None
        except ValueError:
            pass
        self.args = (folder, start, int(dc.get("lot_size") or paper.LOT),
                     dc.get("paper_costs") if isinstance(dc.get("paper_costs"), dict) else None)
        return self.ref.get(self.compute)

    def compute(self):
        folder, start, lot, costs = self.args
        try:
            return paper.run(self.store, folder, start, lot=lot, costs=costs)
        except Exception as e:                      # never break the page
            return {"error": "%s: %s" % (type(e).__name__, e)}


class OptEngine(object):
    """The options engine through the five mandatory gates (dashboard/gates.py), every 60 seconds in the
    background; the gate-4 backtest runs once a day.
    Off with config dashboard.optengine false; risk from dashboard.option_risk (default Rs 2,000)."""

    def __init__(self, enabled=True, store=None, wait=False):
        self.enabled, self.store = enabled, store or PaperBars(enabled)
        self.ref = Refresher(60, wait=wait)
        self.args = None

    def get(self, cfg, folder):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("optengine") is False:
            return None
        self.args = (folder, float(dc.get("option_risk") or optengine.RISK), int(dc.get("lot_size") or optengine.LOT))
        return self.ref.get(self.compute) or {"pending": True}

    def compute(self):
        folder, risk, lot = self.args
        try:
            x = gates.run(self.store, folder, risk, lot)     # the engine's analysis, then the five gates
            x["text"] = gates.render(x)
            return x
        except Exception as e:                      # never break the page
            return {"error": "%s: %s" % (type(e).__name__, e)}


class Levels(object):
    """Target and stop levels from 100,000 simulated NIFTY sessions (dashboard/levels.py), and the odds of
    each open paper trade from its own entry and stop. Computed in the background every LEVELS_EVERY
    seconds; the page shows "simulating" until the first run is done. Off with dashboard.levels false."""

    def __init__(self, enabled=True, store=None, papers=None, paths=None, wait=False):
        self.enabled, self.store, self.papers = enabled, store or PaperBars(enabled), papers
        self.paths = paths or levels.PATHS
        self.ref = Refresher(LEVELS_EVERY, wait=wait)       # the server never waits; state and snapshot do

    def get(self, cfg):
        dc = cfg.get("dashboard") if isinstance(cfg.get("dashboard"), dict) else {}
        if not self.enabled or dc.get("levels") is False:
            return None
        return self.ref.get(self.compute) or {"pending": True, "paths": self.paths}

    def compute(self):
        try:
            r = levels.run(self.store, self.paths)
            r.pop("plans_all", None)
            trades = []
            pt = self.papers.ref.value if self.papers else None
            for rule in (pt or {}).get("rules") or []:
                t = (rule.get("today") or {}).get("trade")
                if t and t.get("status") == "open" and rule.get("stop_pts"):
                    o = levels.run(self.store, self.paths, entry=t["exit"], side="long" if t["side"] > 0 else "short",
                                   stops=(float(rule["stop_pts"]),))
                    trades.append({"rule": rule["name"], "entry": t["entry"], "now": t["exit"], "side": t["side"],
                                   "stop": round(t["entry"] - t["side"] * rule["stop_pts"], 2), "plans": o["plans"]})
            r["open_trades"] = trades
            return r
        except Exception as e:                      # never break the page
            return {"error": "%s: %s" % (type(e).__name__, e)}


def clocks():
    out = []
    for code in ("us", "nse"):
        alerts.use_market(code)
        try:
            st = alerts.market_status(alerts.parse_now(None))
        finally:
            alerts.use_market("us")
        out.append({"code": code, "exchange": "NYSE" if code == "us" else "NSE",
                    "place": "New York" if code == "us" else "India (IST) · BSE same hours", "now": st["now_new_york"],
                    "date": st["date"], "open": st["open"], "reason": st["reason"], "opens": st.get("opens"),
                    "closes": st.get("closes"), "next_open": st.get("next_open"),
                    "early_close": st.get("early_close")})
    return out


def order_rows(folder, orders_doc, risk, cfg, now=None):
    """Each proposed order with trader-risk's verdict and trader-broker's status, in its market."""
    orders = (orders_doc or {}).get("orders") or []
    if not orders:
        return [], None
    first = orders[0] if isinstance(orders[0], dict) else {}
    code = alerts.market_for(first.get("symbol"), (orders_doc or {}).get("market") or first.get("market"))
    ticket.use_market(code)
    try:
        state_path = ticket.market_path(os.path.join("trader", "state", "broker.json"))
        state = read(os.path.join(folder, state_path)) or {"orders": []}
        today = ticket.to_eastern(ticket.parse_now(now)).date().isoformat()
        rows = []
        for i, o in enumerate(orders, 1):
            ready, label, rv = ticket.status_of(o, risk, state, today, orders)
            tool, args = ticket.tool_of(o)
            rows.append({"index": i, "plain": ticket.localize(ticket.plain(o)), "symbol": o.get("symbol"),
                         "side": o.get("side"), "ready": ready, "status": ticket.localize(label),
                         "verdict": (rv or {}).get("verdict"), "reasons": (rv or {}).get("reasons") or [],
                         "warnings": (rv or {}).get("warnings") or [], "tool": tool, "tool_input": args,
                         "why": ticket.localize(o.get("why") or "")})
    finally:
        ticket.use_market("us")
    return rows, code


def portfolio_rows(folder, quotes):
    out = []
    for code, name in (("us", "portfolio.json"), ("nse", "portfolio.nse.json")):
        pf = read(os.path.join(folder, "trader", name))
        if not isinstance(pf, dict):
            continue
        pos = []
        for p in pf.get("positions") or []:
            sym = str(p.get("ticker") or p.get("symbol") or "").upper()
            shares = float(p.get("shares") or 0)
            if not sym or abs(shares) < 1e-9:
                continue
            cost = sum(float(l.get("cost") or 0) for l in p.get("lots") or []) or None
            q = quotes.get(sym)
            last = q["price"] if q else None
            value = round(last * shares, 2) if last is not None else None
            pos.append({"symbol": sym, "shares": shares, "cost": cost, "last": last, "value": value,
                        "pnl": round(value - cost, 2) if value is not None and cost else None})
        out.append({"market": code, "file": "trader/" + name, "cash": pf.get("cash"), "positions": pos,
                    "currency": "INR" if code == "nse" else "USD"})
    return out


def broker_log(folder, now=None):
    out = []
    for code, name in (("us", "broker.json"), ("nse", "broker.nse.json")):
        st = read(os.path.join(folder, "trader", "state", name)) or {}
        recs = st.get("orders") or []
        if not recs:
            continue
        ticket.use_market(code)
        try:
            today = ticket.to_eastern(ticket.parse_now(now)).date().isoformat()
        finally:
            ticket.use_market("us")
        for r in recs:
            if ticket.rec_day(r) == today:
                plain = r.get("plain") or "%s %s %s" % (r.get("side"), r.get("qty"), r.get("symbol"))
                if code == "nse":                      # the log stores the words as written, in dollars
                    plain = plain.replace("$", "\u20b9")
                out.append({"market": code, "at": r.get("at"), "status": r.get("status"), "plain": plain,
                            "reply": r.get("reply"), "max_loss": r.get("max_loss"),
                            "broker_order_id": r.get("broker_order_id"), "note": r.get("note")})
    return out


def state(folder, quotes, india_list=None, chains=None, intraday=None, now=None, nifty50=None, studies=None,
          engines=None, papers=None, sims=None, opteng=None):
    """Everything the page shows, as one JSON object. now (an ISO time, for tests) stands in for the clock
    when deciding which orders and log lines are today's."""
    t = lambda *p: os.path.join(folder, "trader", *p)
    cfg = read(t("config.json")) or {}
    plan = read(t("plan.json"))
    entry = read(t("entry.json"))
    tm = read(t("timemachine.json"))
    orders_doc = read(t("orders.json"))
    risk = read(t("state", "risk.json"))
    rules_doc = read(t("alerts.json")) or {}
    rung = (read(t("state", "alerts.json")) or {}).get("rung") or {}
    watch = read(t("watchlist.json"))
    prices = read(t("prices.json")) or {}
    with LOCK:
        orders, orders_market = order_rows(folder, orders_doc, risk, cfg, now)
        wanted = []
        if isinstance(plan, dict) and plan.get("symbol"):
            wanted.append(str(plan["symbol"]).upper())
        wanted += [str(o["symbol"]).upper() for o in orders if o.get("symbol")]
        for code, name in (("us", "portfolio.json"), ("nse", "portfolio.nse.json")):
            pf = read(t(name)) or {}
            wanted += [str(p.get("ticker") or p.get("symbol") or "").upper() for p in pf.get("positions") or []]
        wanted = [s for i, s in enumerate(wanted) if s and s not in wanted[:i]]
        live = quotes.get(wanted)
        q = {}
        for s in wanted:                        # live quote first, else what trader-alerts last wrote
            if s in live:
                q[s] = {"price": live[s]["price"], "prev_close": live[s].get("prev_close"),
                        "time": live[s].get("time"), "source": "live"}
            elif s in (prices.get("prices") or {}):
                d = (prices.get("detail") or {}).get(s) or {}
                q[s] = {"price": prices["prices"][s], "prev_close": d.get("prev_close"),
                        "time": d.get("time") or prices.get("as_of"), "source": "trader/prices.json"}
        portfolios = portfolio_rows(folder, q)
        log = broker_log(folder, now)
        mk = clocks()
        ind = india(cfg, plan, folder, quotes, prices, india_list, intraday)
        n50 = nifty50.get(cfg) if nifty50 else None
        stu = studies.get(cfg) if studies else None
        eng = engines.get(cfg) if engines else None
        pap = papers.get(cfg, folder) if papers else None
        lev = sims.get(cfg) if sims else None
        oe = opteng.get(cfg, folder) if opteng else None
        try:
            opt = (chains or Chains(quotes.enabled)).get(folder, cfg)
        except Exception as e:                  # the chain is a nice-to-have: never break the page
            opt = {"error": "%s: %s" % (type(e).__name__, e)}
    plan_out = None
    if isinstance(plan, dict) and plan.get("symbol"):
        sym = str(plan["symbol"]).upper()
        plan_out = dict(plan, market=plan.get("market") or alerts.market_for(sym),
                        quote=q.get(sym), file_time=mtime(t("plan.json")))
    tm_out = None
    if isinstance(tm, dict) and tm.get("mc"):
        m, h = tm["mc"], tm.get("history") or {}
        tm_out = {"symbol": (tm.get("plan") or {}).get("symbol"), "date": (tm.get("plan") or {}).get("date"),
                  "market": tm.get("market") or "us", "verdict": tm.get("verdict"),
                  "notes": tm.get("verdict_notes") or [], "p_target": m.get("p_target"), "p_stop": m.get("p_stop"),
                  "p_neither": m.get("p_neither"), "p_green": m.get("p_green"), "median": m.get("median_close"),
                  "p5": m.get("p5_close"), "p95": m.get("p95_close"), "avg_R": m.get("avg_R"), "seed": m.get("seed"),
                  "replays": m.get("replays"), "until": m.get("until"), "sessions": m.get("pool_sessions"),
                  "hist": m.get("hist"), "history": {k: h.get(k) for k in ("sessions", "triggered", "target",
                                                                             "stop", "close", "avg_R")}}
    rules = []
    for r in rules_doc.get("rules") or []:
        rid = r.get("id") or "%s-%s" % (r.get("symbol", "market"), r.get("type"))
        rules.append({"id": rid, "symbol": r.get("symbol"), "type": r.get("type"), "price": r.get("price"),
                      "at": r.get("at"), "pct": r.get("pct"), "date": r.get("date"), "note": r.get("note"),
                      "market": alerts.market_for(r.get("symbol"), r.get("market")), "rung": rung.get(rid)})
    hits = []
    if isinstance(watch, dict):
        for h in (watch.get("hits") or [])[:30]:
            hits.append({k: h.get(k) for k in ("symbol", "setups", "price", "at", "or_high", "or_low", "pct_over",
                                               "close_date", "rsi", "volume") if h.get(k) is not None})
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "folder": os.path.abspath(folder),
        "paper": bool(cfg.get("paper", True)),
        "markets": mk,
        "plan": plan_out,
        "entry": entry if isinstance(entry, dict) else None,
        "timemachine": tm_out,
        "orders": orders, "orders_market": orders_market,
        "risk": {"checked_at": (risk or {}).get("checked_at"), "pass": (risk or {}).get("pass"),
                 "block": (risk or {}).get("block"), "warnings": (risk or {}).get("warnings") or [],
                 "today": (risk or {}).get("today"), "market": (risk or {}).get("market")} if risk else None,
        "alerts": rules,
        "portfolios": portfolios,
        "log": log,
        "watchlist": {"mode": watch.get("mode"), "market": watch.get("market") or "us",
                      "created_at": watch.get("created_at"), "count": len(watch.get("hits") or []), "hits": hits}
        if isinstance(watch, dict) else None,
        "quotes": q,
        "india": ind,
        "options": opt,
        "nifty50": n50,
        "study": stu,
        "engine": eng,
        "paper_test": pap,
        "levels": lev,
        "optengine": oe,
        "tuning": tuning_out(read(t("state", "tuning.json")), read(t("state", "tuned_params.json")), mtime(t("state", "tuning.json"))),
    }


def tuning_out(doc, tuned, at):
    """What dashboard/tune.py last found (it runs on its own: tune.py watch), for the page."""
    if not isinstance(doc, dict) or not isinstance(doc.get("latest"), dict):
        return None
    return {"latest": doc["latest"], "runs": (doc.get("runs") or [])[-20:], "runs_today": len(doc.get("runs") or []), "file_time": at,
            "adopted": (tuned or {}).get("adopted", []) if isinstance(tuned, dict) else []}


def page(snapshot=None):
    """The page. With snapshot (a state dict) the data is baked in and the page does not poll."""
    with open(os.path.join(HERE, "dashboard.html"), encoding="utf-8") as fh:
        text = fh.read()
    data = "null" if snapshot is None else json.dumps(snapshot).replace("</", "<\\/")
    return text.replace("/*__SNAPSHOT__*/null", data)


def make_handler(folder, quotes, india_list=None, chains=None):
    chains = chains or Chains(quotes.enabled)
    intraday = Intraday(quotes.enabled)
    nifty50 = Nifty(quotes.enabled)
    studies = Study(quotes.enabled, nifty50=nifty50)
    engines = Engine(quotes.enabled, nifty50.store)
    papers = Paper(quotes.enabled)
    sims = Levels(quotes.enabled, papers.store, papers)
    opteng = OptEngine(quotes.enabled, papers.store)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, page(), "text/html; charset=utf-8")
            elif path == "/api/state":
                try:
                    self._send(200, json.dumps(state(folder, quotes, india_list, chains, intraday, None, nifty50, studies, engines, papers, sims, opteng)), "application/json")
                except Exception as e:            # show the problem on the page, keep serving
                    self._send(500, json.dumps({"error": "%s: %s" % (type(e).__name__, e)}), "application/json")
            else:
                self._send(404, "not found", "text/plain")

        def log_message(self, fmt, *args):
            pass

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(description="Trader dashboard: everything in trader/, live and read only.")
    sub = ap.add_subparsers(dest="cmd")
    for name, helptext in (("serve", "serve the live page on 127.0.0.1"), ("snapshot", "write one static page"),
                           ("state", "print the data as JSON")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--folder", default=".", help="the project folder that holds trader/ (default .)")
        p.add_argument("--no-quotes", action="store_true", help="no live quotes: trader/prices.json only")
        if name == "serve":
            p.add_argument("--port", type=int, default=8765)
        p.add_argument("--india", metavar="RELIANCE,TCS", help="the stocks for the NSE and BSE table "
                       "(default: config dashboard.india_watch, else five large ones)")
        if name == "snapshot":
            p.add_argument("--out", default="trader/dashboard.html")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    if not os.path.isdir(os.path.join(a.folder, "trader")):
        print("dashboard.py: no trader/ folder in %s yet: run a skill first (or pass --folder)"
              % os.path.abspath(a.folder), file=sys.stderr)
        return 1
    quotes = Quotes(not a.no_quotes)
    if a.cmd == "state":
        pp = Paper(quotes.enabled)
        print(json.dumps(state(a.folder, quotes, a.india, None, Intraday(quotes.enabled), None, Nifty(quotes.enabled), Study(quotes.enabled),
                                    Engine(quotes.enabled), pp, Levels(quotes.enabled, pp.store, pp, wait=True)), indent=2))
        return 0
    if a.cmd == "snapshot":
        out = a.out if os.path.isabs(a.out) else os.path.join(a.folder, a.out)
        with open(out, "w", encoding="utf-8") as fh:
            pp = Paper(quotes.enabled)
            fh.write(page(state(a.folder, quotes, a.india, None, Intraday(quotes.enabled), None, Nifty(quotes.enabled), Study(quotes.enabled),
                                    Engine(quotes.enabled), pp, Levels(quotes.enabled, pp.store, pp, wait=True))))
        print("Wrote %s. Open it in a browser; it shows the data as of now and does not refresh." % out)
        return 0
    server = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(a.folder, quotes, a.india))
    print("Trader dashboard on http://127.0.0.1:%d (it places no orders; refreshes every 15 s). Ctrl+C stops it." % a.port)
    print("Reading %s" % html.escape(os.path.abspath(os.path.join(a.folder, "trader"))), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
