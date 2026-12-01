"""Indicators and the algorithms behind them. Standard library only; every function is pure and tested.

Each calculation uses the data structure that makes it cheap, so a 50-stock refresh stays fast:

  sliding window sum   sma, rolling_mean          O(n): add the new value, drop the one leaving the window
  recurrence           ema, wilder                O(n), O(1) memory per step
  monotonic deque      rolling_max, rolling_min   O(n) amortised: each index enters and leaves the deque once
  prefix sums          vwap                       O(n) for every bar's VWAP, O(1) for any range
  Welford's method     Welford                    one pass, numerically stable mean and variance
  binary search        value_at_or_before         O(log n) lookup in a sorted time series (bisect)
  heap                 top_k                      O(n log k) for the k largest without sorting everything
  least squares        slope                      O(n) closed form, no matrix
  Wilson score         wilson                     a success ratio's 95% interval that is honest for small n
  squarified treemap   squarify                   Bruls, Huizing and van Wijk (2000): near-square tiles by weight

The classic indicators, each O(n) over a bar series (None while warming up):
  macd (12, 26, 9)   adx with +DI / -DI (14)   supertrend (10, 3)   stochastic (14, 3, 3)
  bollinger (20, 2) with %B and bandwidth (rolling sums of x and x squared)   obv   crosses
"""

import bisect
import heapq
import math
from collections import deque


# ---------------------------------------------------------------- moving averages

def sma(values, n):
    """Simple moving average; None until n values are in. Sliding window sum: O(len(values))."""
    out, total = [], 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        out.append(total / n if i >= n - 1 else None)
    return out


def ema(values, n):
    """Exponential moving average seeded with the SMA of the first n values; None before that."""
    if n <= 0:
        raise ValueError("n must be positive")
    out, k, prev = [], 2.0 / (n + 1), None
    for i, v in enumerate(values):
        if i < n - 1:
            out.append(None)
            continue
        prev = sum(values[:n]) / n if i == n - 1 else v * k + prev * (1 - k)
        out.append(prev)
    return out


def wilder(values, n):
    """Wilder's smoothing (the RSI and ATR average): seed with the mean, then prev + (x - prev) / n."""
    out, prev = [], None
    for i, v in enumerate(values):
        if i < n - 1:
            out.append(None)
            continue
        prev = sum(values[:n]) / n if i == n - 1 else prev + (v - prev) / n
        out.append(prev)
    return out


def rsi_series(closes, n=14):
    """RSI for every close; None for the first n."""
    if len(closes) <= n:
        return [None] * len(closes)
    gains = [max(0.0, b - a) for a, b in zip(closes, closes[1:])]
    losses = [max(0.0, a - b) for a, b in zip(closes, closes[1:])]
    ag, al = wilder(gains, n), wilder(losses, n)
    out = [None]
    for g, l in zip(ag, al):
        out.append(None if g is None else (100.0 if l == 0 else 100 - 100 / (1 + g / l)))
    return out


def true_ranges(highs, lows, closes):
    out = []
    for i, (h, l) in enumerate(zip(highs, lows)):
        out.append(h - l if i == 0 else max(h - l, abs(h - closes[i - 1]), abs(l - closes[i - 1])))
    return out


def atr_series(highs, lows, closes, n=14):
    return wilder(true_ranges(highs, lows, closes), n)


# ---------------------------------------------------------------- windows

def _rolling_extreme(values, n, better):
    """Monotonic deque of indexes whose values only get worse front to back: the front is the extreme."""
    out, dq = [], deque()
    for i, v in enumerate(values):
        while dq and not better(values[dq[-1]], v):
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        out.append(values[dq[0]] if i >= n - 1 else None)
    return out


def rolling_max(values, n):
    return _rolling_extreme(values, n, lambda a, b: a > b)


def rolling_min(values, n):
    return _rolling_extreme(values, n, lambda a, b: a < b)


def rolling_mean(values, n):
    return sma(values, n)


def vwap(highs, lows, closes, volumes):
    """VWAP after every bar from prefix sums of price x volume and volume; None while volume is zero."""
    out, pv, vol = [], 0.0, 0.0
    for h, l, c, v in zip(highs, lows, closes, volumes):
        pv += (h + l + c) / 3.0 * (v or 0)
        vol += v or 0
        out.append(pv / vol if vol else None)
    return out


class Welford(object):
    """Running mean and variance in one pass (Welford 1962); push values, read mean, var, std."""

    def __init__(self):
        self.n, self.mean, self._m2 = 0, 0.0, 0.0

    def push(self, x):
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self._m2 += d * (x - self.mean)

    @property
    def var(self):
        return self._m2 / (self.n - 1) if self.n > 1 else 0.0

    @property
    def std(self):
        return math.sqrt(self.var)


# ---------------------------------------------------------------- search, ranking, fitting

def value_at_or_before(times, values, t):
    """Binary search a sorted time list: the value at the last time <= t, or None."""
    i = bisect.bisect_right(times, t) - 1
    return values[i] if i >= 0 else None


def top_k(items, k, key):
    """The k largest by key, biggest first. A heap: O(n log k)."""
    return heapq.nlargest(k, items, key=key)


def slope(values):
    """Least-squares slope per step, from the closed form; 0 for fewer than two points."""
    n = len(values)
    if n < 2:
        return 0.0
    mx = (n - 1) / 2.0
    my = sum(values) / n
    num = sum((i - mx) * (v - my) for i, v in enumerate(values))
    den = sum((i - mx) ** 2 for i in range(n))
    return num / den


def pivots(high, low, close):
    """Classic floor-trader pivots from one session's high, low and close."""
    p = (high + low + close) / 3.0
    return {"P": p, "R1": 2 * p - low, "S1": 2 * p - high, "R2": p + (high - low), "S2": p - (high - low),
            "R3": high + 2 * (p - low), "S3": low - 2 * (high - p)}


def wilson(successes, n, z=1.96):
    """Wilson score interval for a success ratio: (low, high), or (None, None) with no trials."""
    if n <= 0:
        return None, None
    p = successes / float(n)
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


# ---------------------------------------------------------------- treemap

def squarify(weights, x=0.0, y=0.0, w=100.0, h=100.0):
    """Squarified treemap: rectangles (x, y, w, h) for weights sorted large to small, in that order.
    Rows are grown while the worst aspect ratio improves, then laid along the shorter side."""
    items = [float(v) for v in weights]
    total = sum(items)
    if not items or total <= 0:
        return []
    scale = w * h / total
    areas = [v * scale for v in items]
    rects = []

    def worst(row, side):
        s = sum(row)
        if s <= 0:
            return float("inf")
        return max(max(side * side * r / (s * s), (s * s) / (side * side * r)) for r in row if r > 0)

    def lay(row, x, y, w, h):
        s = sum(row)
        if w >= h:                       # a column on the left
            cw = s / h if h else 0
            yy = y
            for r in row:
                rh = r / cw if cw else 0
                rects.append((x, yy, cw, rh))
                yy += rh
            return x + cw, y, w - cw, h
        rh = s / w if w else 0           # a row on top
        xx = x
        for r in row:
            rw = r / rh if rh else 0
            rects.append((xx, y, rw, rh))
            xx += rw
        return x, y + rh, w, h - rh

    row = []
    i = 0
    while i < len(areas):
        side = min(w, h)
        a = areas[i]
        if not row or worst(row + [a], side) <= worst(row, side):
            row.append(a)
            i += 1
        else:
            x, y, w, h = lay(row, x, y, w, h)
            row = []
    if row:
        lay(row, x, y, w, h)
    return rects


# ---------------------------------------------------------------- classic indicators

def _sub(a, b):
    return [None if x is None or y is None else x - y for x, y in zip(a, b)]


def _ema_opt(values, n):
    """EMA over a series that starts with None: computed on the defined tail, padded back."""
    first = next((i for i, v in enumerate(values) if v is not None), len(values))
    tail = ema(values[first:], n) if len(values) - first >= n else [None] * (len(values) - first)
    return [None] * first + tail


def macd(closes, fast=12, slow=26, signal=9):
    """(macd line, signal line, histogram)."""
    line = _sub(ema(closes, fast), ema(closes, slow))
    sig = _ema_opt(line, signal)
    return line, sig, _sub(line, sig)


def adx(highs, lows, closes, n=14):
    """Wilder's ADX with +DI and -DI: (adx, plus_di, minus_di)."""
    up = [0.0] + [max(0.0, highs[i] - highs[i - 1]) if highs[i] - highs[i - 1] > lows[i - 1] - lows[i] else 0.0
                  for i in range(1, len(highs))]
    dn = [0.0] + [max(0.0, lows[i - 1] - lows[i]) if lows[i - 1] - lows[i] > highs[i] - highs[i - 1] else 0.0
                  for i in range(1, len(highs))]
    tr = true_ranges(highs, lows, closes)
    s_tr, s_up, s_dn = wilder(tr[1:], n), wilder(up[1:], n), wilder(dn[1:], n)
    pdi, mdi, dx = [None], [None], [None]
    for t, u, d in zip(s_tr, s_up, s_dn):
        if t is None or t == 0:
            pdi.append(None), mdi.append(None), dx.append(None)
            continue
        p, m = 100 * u / t, 100 * d / t
        pdi.append(p), mdi.append(m), dx.append(100 * abs(p - m) / (p + m) if p + m else 0.0)
    return _wilder_opt(dx, n), pdi, mdi


def _wilder_opt(values, n):
    first = next((i for i, v in enumerate(values) if v is not None), len(values))
    tail = wilder(values[first:], n) if len(values) - first >= n else [None] * (len(values) - first)
    return [None] * first + tail


def supertrend(highs, lows, closes, n=10, mult=3.0):
    """(line, direction): direction +1 while the close holds above the lower band, -1 below the upper."""
    atr = atr_series(highs, lows, closes, n)
    line, dirs = [], []
    fu = fl = None
    d = 1
    for i, a in enumerate(atr):
        if a is None:
            line.append(None), dirs.append(None)
            continue
        mid = (highs[i] + lows[i]) / 2.0
        bu, bl = mid + mult * a, mid - mult * a
        if fu is None:
            fu, fl = bu, bl
        else:
            fu = bu if bu < fu or closes[i - 1] > fu else fu
            fl = bl if bl > fl or closes[i - 1] < fl else fl
        if d == 1 and closes[i] < fl:
            d = -1
        elif d == -1 and closes[i] > fu:
            d = 1
        line.append(fl if d == 1 else fu)
        dirs.append(d)
    return line, dirs


def stochastic(highs, lows, closes, k=14, d=3, smooth=3):
    """Slow stochastic: (%K, %D), from rolling highs and lows (monotonic deques)."""
    hh, ll = rolling_max(highs, k), rolling_min(lows, k)
    raw = [None if h is None else (50.0 if h == l else 100.0 * (c - l) / (h - l)) for h, l, c in zip(hh, ll, closes)]
    kk = _sma_opt(raw, smooth)
    return kk, _sma_opt(kk, d)


def _sma_opt(values, n):
    first = next((i for i, v in enumerate(values) if v is not None), len(values))
    tail = sma(values[first:], n) if len(values) - first >= n else [None] * (len(values) - first)
    return [None] * first + tail


def rolling_std(values, n):
    """Population standard deviation over a window from running sums of x and x squared: O(n)."""
    out, s, q = [], 0.0, 0.0
    for i, v in enumerate(values):
        s += v
        q += v * v
        if i >= n:
            s -= values[i - n]
            q -= values[i - n] ** 2
        out.append(math.sqrt(max(0.0, q / n - (s / n) ** 2)) if i >= n - 1 else None)
    return out


def bollinger(closes, n=20, k=2.0):
    """(middle, upper, lower, %B, bandwidth)."""
    mid, sd = sma(closes, n), rolling_std(closes, n)
    up = [None if m is None else m + k * s for m, s in zip(mid, sd)]
    lo = [None if m is None else m - k * s for m, s in zip(mid, sd)]
    pb = [None if u is None or u == l else (c - l) / (u - l) for c, u, l in zip(closes, up, lo)]
    bw = [None if m is None or m == 0 else (u - l) / m for m, u, l in zip(mid, up, lo)]
    return mid, up, lo, pb, bw


def obv(closes, volumes):
    out, run = [], 0.0
    for i, (c, v) in enumerate(zip(closes, volumes)):
        if i:
            run += v if c > closes[i - 1] else -v if c < closes[i - 1] else 0.0
        out.append(run)
    return out


def crosses(a, b):
    """+1 where a crosses above b on this bar, -1 below, else 0."""
    out = [0]
    for i in range(1, len(a)):
        if None in (a[i], b[i], a[i - 1], b[i - 1]):
            out.append(0)
        elif a[i - 1] <= b[i - 1] and a[i] > b[i]:
            out.append(1)
        elif a[i - 1] >= b[i - 1] and a[i] < b[i]:
            out.append(-1)
        else:
            out.append(0)
    return out


def volume_ratio(volumes, n=20):
    """Current volume / the average of the previous n candles (the current one is not in the average)."""
    avg = sma(volumes, n)
    return [None] + [None if a is None or a == 0 else v / a for v, a in zip(volumes[1:], avg[:-1])]
