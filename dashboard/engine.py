#!/usr/bin/env python3
"""The 5-minute NIFTY indicator engine: market data -> indicator calculations -> signal engine.

    python3 dashboard/engine.py              # NIFTY on 5-minute candles: every indicator and the bias

Market data: NIFTY 5-minute candles (Yahoo, last 5 sessions). The index has no volume, so volume-based
readings (VWAP, volume ratio, OBV) weight NIFTY's prices by NIFTYBEES volume on the same candle: the ETF
that tracks NIFTY, a stand-in for the index's own participation.

The formulas (dashboard/indicators.py, each checked against a worked example in the tests):
  EMA       EMA_t = (Price_t - EMA_t-1) x K + EMA_t-1,  K = 2 / (period + 1), seeded with the SMA
  RSI       100 - 100 / (1 + RS),  RS = average gain / average loss, Wilder's smoothing over 14
  VWAP      sum(TP x volume) / sum(volume),  TP = (H + L + C) / 3, reset every session
  MACD      EMA12 - EMA26;  signal = EMA9 of MACD;  histogram = MACD - signal
  Bollinger SMA20 +- 2 sigma (population standard deviation of the 20 closes)
  ATR       TR = max(H - L, |H - PC|, |L - PC|);  ATR_t = (13 x ATR_t-1 + TR_t) / 14
  ADX       +DI, -DI from Wilder-smoothed directional movement; DX = 100 |+DI - -DI| / (+DI + -DI);
            ADX = DX smoothed over 14
  Supertrend (H + L) / 2 +- 3 x ATR10, final bands carried forward until the close crosses them
  Volume    ratio = current volume / average of the previous 20 candles
  OBV       + volume on an up close, - volume on a down close, unchanged on a flat one

The signal engine: eight directional checks (price vs EMA 9, price vs EMA 20, EMA 9 vs EMA 20, price vs
VWAP, RSI vs 50, MACD histogram, Supertrend, +DI vs -DI) vote; ADX, volume ratio, RSI extremes,
Bollinger width, ATR and the clock are risk filters. The "setup" is the one the study replays: above VWAP,
EMA 9 > EMA 20, RSI > 50, ADX > 20, volume ratio above 1 (or the mirror image). Confirmation signals,
not entries; rule-based tooling, not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("engine_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ind = _load("indicators")
nifty = _load("nifty")
IST = nifty.IST
SYMBOL, VOLUME_FROM = "^NSEI", "NIFTYBEES"


def align_volume(nb, eb):
    """NIFTYBEES volume on each NIFTY candle, matched by timestamp (a hash map); 0 where it has none."""
    vol = {t: v for t, v in zip(eb["t"], eb["v"])} if eb else {}
    return [vol.get(t, 0.0) for t in nb["t"]]


def session_only(b):
    """Drop candles that start at or after 15:30 IST: Yahoo adds a closing print with no volume or range."""
    keep = [k for k, t in enumerate(b["t"]) if t.time() < datetime.time(15, 30)]
    return {col: [b[col][k] for k in keep] for col in b}


def compute(nb, eb=None, now=None):
    """Every indicator on the last candle and the signal engine's verdict. nb, eb: bar columns."""
    now = now or datetime.datetime.now(IST)
    nb = session_only(nb)
    h, l, c, t = nb["h"], nb["l"], nb["c"], nb["t"]
    if len(c) < 60:
        raise nifty.DataError("only %d NIFTY 5-minute candles: not enough for the indicators" % len(c))
    v = align_volume(nb, eb)
    have_vol = sum(1 for x in v[-75:] if x > 0) > 10
    i = len(c) - 1
    day = t[i].date()
    ses = [k for k in range(len(c)) if t[k].date() == day]
    e = {n: ind.ema(c, n)[i] for n in (9, 20, 50, 200)}
    rsi = ind.rsi_series(c, 14)[i]
    m, s, hist = ind.macd(c)
    mid, up, lo, pb, bw = ind.bollinger(c, 20, 2.0)
    atr = ind.atr_series(h, l, c, 14)[i]
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    stl, std = ind.supertrend(h, l, c, 10, 3.0)
    vw = ind.vwap([h[k] for k in ses], [l[k] for k in ses], [c[k] for k in ses], [v[k] for k in ses])[-1] if have_vol else None
    vr = ind.volume_ratio(v, 20)[i] if have_vol else None
    ob = ind.obv(c, v)
    obv_slope = ind.slope(ob[-10:]) if have_vol else None
    k_, d_ = ind.stochastic(h, l, c)
    bw_recent = [x for x in bw[-375:] if x is not None]
    squeeze = bool(bw[i] is not None and bw_recent and bw[i] <= min(bw_recent) * 1.1)
    px = c[i]
    r2 = lambda x, n=2: None if x is None else round(x, n)

    rows = []

    def row(key, name, value, signal, kind, detail, formula, vote=0):
        rows.append({"key": key, "name": name, "value": value, "signal": signal, "kind": kind, "detail": detail,
                     "formula": formula, "vote": vote})

    def dirrow(key, name, value, cond, detail, formula, up_txt="Bullish", dn_txt="Bearish"):
        if cond is None:
            row(key, name, value, "No data", "n", detail, formula, 0)
        else:
            row(key, name, value, up_txt if cond > 0 else dn_txt if cond < 0 else "Neutral",
                "g" if cond > 0 else "r" if cond < 0 else "n", detail, formula, cond)
    sg = lambda x: None if x is None else (1 if x > 0 else -1 if x < 0 else 0)
    dirrow("ema9", "EMA 9", r2(e[9]), sg(px - e[9]) if e[9] else None, "price %s EMA 9" % (">" if px > (e[9] or 0) else "<"),
           "EMA_t = (P - EMA_t-1) x 2/10 + EMA_t-1")
    dirrow("ema20", "EMA 20", r2(e[20]), sg(px - e[20]) if e[20] else None, "price %s EMA 20" % (">" if px > (e[20] or 0) else "<"),
           "K = 2/21 = 0.095238")
    dirrow("ema9_20", "EMA 9 vs 20", r2((e[9] or 0) - (e[20] or 0)), sg(e[9] - e[20]) if e[9] and e[20] else None,
           "EMA 9 %s EMA 20" % ("above" if (e[9] or 0) > (e[20] or 0) else "below"), "EMA 9 - EMA 20")
    dirrow("vwap", "VWAP", r2(vw), sg(px - vw) if vw else None,
           "price %s session VWAP" % (">" if vw and px > vw else "<") if vw else "no volume",
           "sum(TP x V) / sum(V), TP = (H+L+C)/3, NIFTYBEES volume")
    dirrow("rsi", "RSI 14", r2(rsi, 1), sg(rsi - 50) if rsi is not None else None,
           "above 70 overbought" if rsi and rsi > 70 else "below 30 oversold" if rsi and rsi < 30 else
           "50-70 positive momentum" if rsi and rsi > 50 else "30-50 negative momentum",
           "100 - 100/(1+RS), Wilder 14", "Positive", "Negative")
    dirrow("macd", "MACD histogram", r2(hist[i]), sg(hist[i]),
           "MACD %s, signal %s" % (r2(m[i]), r2(s[i])), "EMA12 - EMA26; signal EMA9; hist = MACD - signal", "Positive", "Negative")
    dirrow("supertrend", "Supertrend 10, 3", r2(stl[i]), std[i], "green: price above the band" if std[i] == 1 else "red: price below the band",
           "(H+L)/2 +- 3 x ATR10, carried forward", "Green", "Red")
    dirrow("di", "+DI / -DI", "%s / %s" % (r2(pdi[i], 1), r2(mdi[i], 1)), sg(pdi[i] - mdi[i]) if pdi[i] is not None else None,
           "+DI %s -DI" % (">" if (pdi[i] or 0) > (mdi[i] or 0) else "<"), "Wilder-smoothed directional movement / ATR")
    a = adx[i]
    row("adx", "ADX 14", r2(a, 1), "Very strong trend" if a and a > 40 else "Stronger trend" if a and a > 25 else
        "Developing trend" if a and a >= 20 else "Weak trend", "g" if a and a >= 25 else "a" if a and a >= 20 else "n",
        "strength, not direction", "DX = 100 |+DI - -DI| / (+DI + -DI), smoothed 14")
    row("volume", "Volume ratio", r2(vr), "Confirmation" if vr and vr >= 1.5 else "Above average" if vr and vr > 1 else
        "Below average" if vr is not None else "No data", "g" if vr and vr >= 1.5 else "n" if vr and vr > 1 else "a",
        "%sx the previous 20 candles" % r2(vr) if vr is not None else "NIFTYBEES had no volume", "V / avg(V, previous 20)")
    row("obv", "OBV", r2(obv_slope, 0), "Rising" if obv_slope and obv_slope > 0 else "Falling" if obv_slope else "No data",
        "g" if obv_slope and obv_slope > 0 else "r" if obv_slope else "n", "slope of the last 10 candles",
        "+V up close, -V down close")
    row("bb", "Bollinger 20, 2", "%s / %s" % (r2(lo[i]), r2(up[i])), "Squeeze" if squeeze else
        ("Above the upper band" if px > (up[i] or 9e9) else "Below the lower band" if px < (lo[i] or -9e9) else "Inside the bands"),
        "a" if squeeze else "n", "%%B %s, width %s%%" % (r2(pb[i], 2), r2((bw[i] or 0) * 100, 2)), "SMA20 +- 2 sigma")
    row("atr", "ATR 14", r2(atr), "Volatility", "n", "stop distance 1x = %s, 1.5x = %s points" % (r2(atr, 0), r2(atr * 1.5, 0)) if atr else "",
        "ATR_t = (13 x ATR_t-1 + TR_t) / 14")
    row("stoch", "Stochastic 14, 3, 3", "%s / %s" % (r2(k_[i], 1), r2(d_[i], 1)),
        "Overbought" if k_[i] and k_[i] > 80 else "Oversold" if k_[i] and k_[i] < 20 else "Neutral",
        "a" if k_[i] and (k_[i] > 80 or k_[i] < 20) else "n", "%K vs %D", "slow stochastic")
    row("ema_ctx", "EMA 50 / 200", "%s / %s" % (r2(e[50]), r2(e[200])),
        "Above both" if e[200] and px > e[50] > e[200] else "Below both" if e[200] and px < e[50] < e[200] else "Mixed",
        "g" if e[200] and px > e[50] > e[200] else "r" if e[200] and px < e[50] < e[200] else "n",
        "medium and long trend on 5-minute candles", "EMA 50, EMA 200")

    votes = [r["vote"] for r in rows if r["vote"]]
    bull, bear = sum(1 for x in votes if x > 0), sum(1 for x in votes if x < 0)
    score = bull - bear
    bias = ("BULLISH" if score >= 5 else "MILDLY BULLISH" if score >= 3 else "BEARISH" if score <= -5 else
            "MILDLY BEARISH" if score <= -3 else "NEUTRAL")
    setup = 0
    if vw and rsi is not None and a is not None and vr is not None and e[9] and e[20]:
        if a > 20 and vr > 1:
            if px > vw and e[9] > e[20] and rsi > 50:
                setup = 1
            elif px < vw and e[9] < e[20] and rsi < 50:
                setup = -1
    risks = []
    if a is not None and a < 20:
        risks.append("ADX %.1f: a weak trend, trend signals whipsaw" % a)
    if vr is not None and vr < 1:
        risks.append("volume %.2fx: below average, a breakout lacks participation" % vr)
    if rsi is not None and (rsi > 70 or rsi < 30):
        risks.append("RSI %.1f: stretched, a pullback is common" % rsi)
    if squeeze:
        risks.append("Bollinger squeeze: volatility is compressed and often expands next")
    tt = t[i].time()
    live = day == now.date() and now.time() < datetime.time(15, 30)
    if not live:
        risks.append("the market is closed: readings are from the last candle, %s" % t[i].strftime("%Y-%m-%d %H:%M"))
    elif tt < datetime.time(9, 30):
        risks.append("before 09:30: the opening range is still forming")
    elif tt >= datetime.time(14, 30):
        risks.append("after 14:30: little time left for an option buy")
    return {"symbol": SYMBOL, "timeframe": "5m", "candle": t[i].strftime("%Y-%m-%d %H:%M"), "live": live,
            "price": r2(px), "rows": rows, "bull": bull, "bear": bear, "score": score, "bias": bias,
            "setup": setup, "setup_text": "BULLISH SETUP" if setup > 0 else "BEARISH SETUP" if setup < 0 else "NO SETUP",
            "risks": risks, "volume_source": VOLUME_FROM if have_vol else None,
            "stop": {"atr": r2(atr), "long": r2(px - 1.5 * atr) if atr else None, "short": r2(px + 1.5 * atr) if atr else None},
            "spark": [r2(x) for x in c[-75:]], "vwap_line": r2(vw)}


def run(store):
    got = store.bars([(SYMBOL, "5m"), (VOLUME_FROM, "5m")])
    nb = got.get((SYMBOL, "5m"))
    if not nb:
        raise nifty.DataError("no NIFTY 5-minute candles from Yahoo")
    return compute(nb, got.get((VOLUME_FROM, "5m")))


def render(r):
    out = ["NIFTY %s on 5-minute candles (last candle %s)%s" % (r["price"], r["candle"], "" if r["live"] else ", market closed"), ""]
    out.append("%-20s %-20s %-22s %s" % ("Indicator", "Result", "Signal", "Detail"))
    for x in r["rows"]:
        out.append("%-20s %-20s %-22s %s" % (x["name"], x["value"], x["signal"], x["detail"]))
    out += ["", "Bias: %s (%d bullish, %d bearish of 8 directional checks)   %s" % (r["bias"], r["bull"], r["bear"], r["setup_text"])]
    for x in r["risks"]:
        out.append("  risk: " + x)
    if r["stop"]["atr"]:
        out.append("ATR stops (1.5x): long %s, short %s" % (r["stop"]["long"], r["stop"]["short"]))
    out.append("Confirmation signals, not entries. Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NIFTY 5-minute indicator and signal engine.")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = run(nifty.Store(True))
    except (nifty.DataError, OSError, ValueError) as e:
        print("engine.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
