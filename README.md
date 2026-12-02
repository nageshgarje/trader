# The Day Trader skill

11 Claude skills for day trading: scan thousands of charts, track breaking news, time every entry and exit, and replay every outcome before you risk a dollar.

Free, MIT, no signup, no API key. The tools are plain Python that read free
public data: Yahoo Finance charts, Nasdaq Trader's symbol lists, SEC EDGAR
and the House Clerk.

One scans thousands of charts for setups. Another tracks breaking news on
every stock you watch. One watches a setup bar by bar and tells you the moment
to get in, and another sets your stop and your target before you do. And the
craziest one is the Time Machine: before you risk a dollar, it replays the
rest of the session 10,000 times from the stock's own recent bars, plus every
past day the same setup fired, and tells you the honest odds.

And no trade goes through until you say yes. Nothing in this pack can place
an order on its own. Paper trading is the default.

> **Looking for the original Trader skill?** Copy an investor's 13F, the
> stock screener, tax lots and rebalancing live in
> [github.com/Jakeschincariol/trader-skill](https://github.com/Jakeschincariol/trader-skill).
> This repo is its day-trading sequel: the Trader skill v2.

## Install

Paste this into Claude:

```
https://github.com/Jakeschincariol/day-trader-skill

install skill
```

Or as a plugin, in Claude Code:

```
/plugin marketplace add Jakeschincariol/day-trader-skill
/plugin install day-trader-skill@day-trader-skill
```

Claude Code namespaces plugin skills, so installed as a plugin they show up as
`/day-trader-skill:trader-scanner` and so on. Copy the folders instead if you want
plain `/trader-scanner`:

```bash
git clone https://github.com/Jakeschincariol/day-trader-skill.git
cp -r day-trader-skill/trader-* ~/.claude/skills/
```

Project-local instead of global: copy the same folders into your repo's
`.claude/skills/`. No Claude Code at all? Paste any single `SKILL.md` at the
top of a chat and it runs as a mode. You lose the Python tools, but the method
works.

The tools need Python 3.8 or newer. Nothing to pip install. The SEC tools
(news filings, the analyst) ask you to identify yourself: put your name and
email in `trader/config.json` (`"sec_user_agent": "Your Name you@example.com"`)
or in the `SEC_USER_AGENT` environment variable.

## The eleven

| command | job | what it does |
| --- | --- | --- |
| `/trader-scanner` | Chart Scanner | Scans thousands of charts for setups: opening-range breakouts, flags, oversold bounces. |
| `/trader-news` | News Monitor | Tracks breaking news on every stock you watch and flags what moves it. |
| `/trader-entry` | Entry Timer | Watches a setup bar by bar and tells you the moment to get in. |
| `/trader-exit` | Exit Planner | Sets your stop and your target before you enter, so you know when to get out. |
| `/trader-timemachine` | Time Machine | Replays every possible outcome of a trade before you risk a dollar: 10,000 simulated sessions plus every past time the setup fired. |
| `/trader-risk` | Risk Manager | Checks every trade against your limits and stops anything over them. |
| `/trader-budget` | Budget Manager | Sizes every position to your budget and your max loss per trade. |
| `/trader-broker` | Order Executor | Sends approved orders to your broker, paper trading by default, never without your yes. |
| `/trader-alerts` | Price Alerts | Rings when a price, a stop or the opening bell hits. |
| `/trader-analyst` | Earnings Analyst | Reads earnings reports and sums up what changed. |
| `/trader-pelosi` | Pelosi Tracker | Reads Congress's stock-trade disclosures the minute they are filed. |

## How to use it

Everything lands in a `trader/` folder in your project, and each skill reads
what the last one wrote:

```
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker   (one trade)
alerts: stop, target, flat by the close                                       (while it is open)
news / analyst / pelosi                                                        (on a schedule)
```

An example, the trade in the reel: Tesla, Monday October 19 2026, real data.

1. **`/trader-scanner`** at 10:15 AM ET: of the 231 charts in the reel's
   scan, 42 had closed above their 15-minute opening range. TSLA is one: range 354.47 to 362.18,
   the 10:10 candle closed at 364.18, 0.55 % over the top.
2. **`/trader-news`**: the morning's TSLA headlines, in New York time
   ("Tesla-SpaceX Merger Mania Strikes Wall Street Ahead of Earnings", 8:04,
   tagged earnings and deal). Tesla reports this week: a day trade is out
   before the close, so it is not exposed to the report.
3. **`/trader-entry`** watched TSLA bar by bar. At 10:12 it said waiting (the
   10:10 bar was still forming). At 10:15 it said triggered: the first
   5-minute close above the range, 364.18.
4. **`/trader-exit`** set the plan before the entry: stop at the range's
   midpoint, 358.32, so 5.86 a share at risk; target one times that risk,
   370.04; flat by 3:55 PM either way.
5. **`/trader-timemachine`** replayed the rest of the day 10,000 times, each
   5-minute candle drawn from TSLA's own candles at that time of day over the
   previous 59 sessions (seed 19, so anyone can repeat it): target first
   29.4 %, stop first 25.5 %, still open at the close 45.1 %. It also re-ran
   the same rule on those 59 real sessions: it fired 33 times, 13 hit the
   target, 15 the stop, 5 neither. Its verdict: close to a coin flip. That is
   the point of looking before you risk a dollar.
6. **`/trader-budget`** with a $5,000 account and a $50 max loss per trade:
   50 / 5.86 = 8 shares ($2,913.44). If the stop fills at 358.32, the loss is
   $46.88. It writes one bracket order: buy 8 TSLA, stop-loss 358.32,
   take-profit 370.04.
7. **`/trader-risk`** checks it against your limits: the max loss, the daily
   loss limit, trades per day, reward to risk, the entry window, position
   size and cash. PASS or BLOCK, with the reason.
8. **`/trader-broker`** shows you the ticket in plain words. You type yes for
   that exact order. Claude calls your brokerage connector (Alpaca's MCP
   server, paper account by default), and Claude's own "Allow once / Deny"
   card asks you one more time.
9. **`/trader-alerts`** rings on the stop, the target and at 3:55 PM to
   flatten whatever is still open.

## India: NSE (NIFTY, Reliance and the NIFTY 500)

Every skill also works on India's National Stock Exchange. An NSE ticker
(`RELIANCE.NS`, `NIFTY`, `BANKNIFTY`) switches it on by itself, or pass
`--market nse`, or put `"market": "nse"` in `trader/config.json`.

```bash
python3 trader-scanner/scan.py universe --market nse      # the NIFTY 500
python3 trader-scanner/scan.py orb --market nse           # 9:15-9:30 IST range breakouts
python3 trader-entry/entry.py check RELIANCE.NS --write
python3 trader-exit/exit.py plan --write                  # stop and target on NSE's tick size
python3 trader-timemachine/timemachine.py run --write     # replays to 15:15 IST
python3 trader-budget/size.py --write                     # rupees: the buy and its SL-M stop
python3 trader-risk/check.py
python3 trader-broker/ticket.py show                      # Zerodha Kite tickets
python3 trader-alerts/alerts.py add --from-plan
python3 trader-news/news.py --tickers RELIANCE.NS         # Google News, India edition
python3 trader-analyst/facts.py RELIANCE.NS               # Yahoo's quarterly figures, Rs crore
```

What changes for NSE:

- **Clock and calendar**: IST (no daylight saving), 9:15 to 15:30, entries
  9:30 to 15:00, flat by 15:15 (before the broker's intraday square-off), and
  NSE's 2026 holiday list (circular NSE/CMTR/71775). Indian holidays follow the
  lunar calendar, so other years need NSE's next circular.
- **Money**: an `"nse"` block in `trader/config.json` holds the rupee budget
  and limits (see `trader-budget/config.example.json`). The top-level dollar
  budget is never read as rupees. NSE keeps its own account and log
  (`trader/portfolio.nse.json`, `trader/state/broker.nse.json`).
- **Orders**: Zerodha has no bracket orders. trader-budget writes an intraday
  (MIS) buy and its SL-M stop as two orders; the stop goes in once the buy
  fills, and the target is an alert. trader-broker builds tickets for Zerodha's
  own Kite MCP server, which you run yourself with your Kite Connect keys (the
  hosted one cannot place orders). **Zerodha has no paper account**, so
  `"paper": true` means tickets and simulated fills only: nothing is sent.
- **Data**: Yahoo for bars and quotes, NSE's NIFTY 500 list for the scanner (a
  dated snapshot ships with it, since NSE often refuses scripts), Google News
  India for headlines, Yahoo's quarterly figures for earnings (unofficial:
  check the company's results on nseindia.com). The Pelosi tracker is US only.
- **Indexes**: NIFTY and BANKNIFTY work for signals and prints in points, but an
  index cannot be bought: trade NIFTYBEES.NS or a future.

## The dashboard

One page that shows everything the skills wrote to `trader/`, for the US and
NSE side by side, refreshed every 15 seconds:

```bash
python3 dashboard/dashboard.py serve        # then open http://127.0.0.1:8765
python3 dashboard/dashboard.py snapshot     # or one static page: trader/dashboard.html
```

It shows:

- the NYSE and NSE clocks
- India at a glance: NIFTY 50, NIFTY BANK, SENSEX (BSE) and INDIA VIX, and
  each of your stocks priced on NSE and on BSE side by side. Pick the stocks
  with `"dashboard": {"india_watch": ["RELIANCE", "TCS", "SBIN"]}` in
  `trader/config.json` or `--india RELIANCE,TCS`. Your plan's stock and your NSE
  positions are added on their own. BSE is for comparison: the skills trade on NSE
- intraday reads from 5-minute bars for each index and stock:
  - a sparkline against the previous close
  - VWAP and RSI(14)
  - where the price sits against the 15-minute opening range
  - the distance from the day's high
  - breadth: how many of your stocks are up, and how many are above VWAP
- the trade plan, with the latest price on a stop, entry and target ladder
- the Time Machine's odds and verdict
- every proposed order, with trader-risk's verdict and trader-broker's status
  (READY, WAITING, DONE)
- the alerts and which have rung
- cash and positions per market with P&L
- today's decisions
- the latest scan

The page behaves like this:

- **Refresh:** it updates every 15 seconds, with a countdown ring, a Pause
  button, and a Live or Offline indicator.
- **Smarter redraws:** only the sections whose data changed are redrawn, so an
  open order's details and your scroll position stay put.
- **Motion:** numbers count to their new value and flash green or red, bars and
  markers glide, and charts draw in.
- **Notices:** a pop-up notice appears when an option signal turns BUY, a
  tracked trade says EXIT, an alert rings, a market opens or closes, or an
  order becomes READY.
- **Navigation:** a section bar follows your scroll.
- **Reduced motion:** all motion turns off when your system asks for reduced
  motion.

It is read only: it listens on 127.0.0.1, has no way to approve or place
anything, and never writes a file. Quotes are delayed Yahoo prices for the
plan, the orders and the positions, at most every 30 seconds (`--no-quotes`
uses `trader/prices.json` only). Run it from the project folder that holds
`trader/`, or pass `--folder`.

### NIFTY 50 by weight: signals, sentiment, next move, success ratio

`dashboard/nifty.py` reads the 50 stocks by how much each moves the index, and
the dashboard shows the result in its own section:

```bash
python3 dashboard/nifty.py weights            # the 50 by weight, heaviest first
python3 dashboard/nifty.py analyse            # sentiment, BUY/SELL signals, volume, pivots, next move
python3 dashboard/nifty.py backtest           # the success ratio of every signal
python3 dashboard/nifty.py refresh-weights    # re-estimate the weights NSE does not publish
```

**Weights.** These come from `dashboard/data/nifty50.json`, which holds NSE's
50 constituents.

- **Official:** the top 10 weights and the 15 sector totals are NSE's own, from
  the NIFTY 50 factsheet dated 30 November 2026.
- **Estimated:** NSE does not publish the other 40. Each sector's remaining
  official weight is split between its stocks by market cap. No estimate may
  exceed the official #10 weight, and any excess is shared out (water-filling).
- **Between factsheets:** every weight drifts with its price.

**The model.** It is the same model live and in the backtest, so the success
ratio describes what you see.

- **Stock scores:** each stock scores −4 to +4 from four daily-bar checks:
  - trend (EMA20 and EMA50)
  - RSI(14)
  - where it closed in the day's range
  - volume against its 20-day average

  It is a BUY at +3 or more, and a SELL at −3 or less.
- **Index sentiment:** a weighted blend of three inputs, labelled from BULLISH
  to BEARISH:
  - the stock scores, by weight (60%)
  - NIFTY's own trend (30%)
  - India VIX (10%)
- **Intraday confirmation** (shown only, not scored): VWAP, the 15-minute
  opening range, and volume against the same time of day.

**Next move.** The plan uses classic pivots and the ATR range: a trigger, a
stop and a target. It also says plainly when the bias behind it has no tested
edge.

**Success ratio.** Every session of the last year is replayed using only what
was known at its close, then checked against the next close.

- **Honest odds:** each ratio comes with a 95% Wilson interval and the base
  rate it has to beat.
- **Next-session call:** chosen by walk-forward validation. Twenty rules (each
  signal, followed or faded) are ranked on the first 60% of sessions. The
  winner must then beat the base rate on the 40% it never saw. If it fails,
  the dashboard shows **NO CALL**.
- **Opening-range breakout:** replayed on NIFTY's last 60 days of 5-minute bars.

At the time of writing, the sentiment label was right 47.7% of the time as a
next-day call, against a base rate of 51%. The rule that won the training
sessions fell to 45.6% on unseen ones. In other words, there was no reliable
edge, and the dashboard says so.

**Algorithms.** `dashboard/indicators.py` holds the calculations, each built on
an efficient structure:

- sliding-window sums for moving averages
- monotonic deques for rolling highs and lows
- prefix sums for VWAP
- Welford's one-pass variance
- binary search for time-of-day volume
- a heap for the top movers
- least squares for trend slope
- Wilson intervals for success ratios
- a squarified treemap for the weight heatmap

Each one is tested against a slow, obviously correct version.

### The 5-minute engine and the indicator study

```bash
python3 dashboard/engine.py     # NIFTY on 5-minute candles: every indicator, its signal, the bias, the risk filters
python3 dashboard/study.py      # every indicator replayed on NIFTY, ranked on data it was not tuned on
```

**The engine.** Every indicator recalculates on each new 5-minute NIFTY candle:

- **Trend:** EMA 9, 20, 50 and 200, Supertrend (10, 3), ADX with +DI and −DI
- **Momentum:** RSI(14), MACD (12, 26, 9), Stochastic
- **Volatility:** Bollinger Bands (20, 2σ), ATR(14)
- **Volume:** session VWAP, the volume ratio against the previous 20 candles, OBV

The formulas are the standard ones: EMA uses K = 2/(n+1), RSI and ATR use
Wilder's smoothing, and VWAP uses the typical price. Each formula is checked in
the tests against a worked example.

- **Volume source:** NIFTY has no volume of its own, so VWAP, the volume ratio
  and OBV use NIFTYBEES volume on the same candles.
- **Bias:** eight directional checks vote to set the bias.
- **The setup:** price above VWAP, EMA 9 above 20, RSI above 50, ADX above 20
  and volume above average (or the mirror image for bearish).
- **Risk filters:** weak ADX, thin volume, RSI extremes, a Bollinger squeeze,
  and the clock.
- **Stops:** ATR gives the stop distances.

**The study.** It replays 63 rules on three kinds of history:

- 10 years of daily NIFTY bars, called 1 and 2 sessions ahead
- 2 years of hourly bars, called to that day's close
- 60 days of 5-minute bars, called to that day's close

Intraday signals read NIFTYBEES bars (for their volume), but the outcome is
NIFTY's own move, matched by bar time. Scoring the ETF's own price instead
flatters fade rules: NIFTYBEES drifts away from the index during the day and
back again, a move no NIFTY trade can capture.

The rules cover EMAs, VWAP, ADX, Supertrend, RSI, MACD, Stochastic, Bollinger
Bands, volume, OBV, the advance-decline ratio, India VIX and the recommended
setup.

- **Walk-forward:** each rule's direction (follow or fade) is set on the first
  60% of its history. It is scored only on the last 40%.
- **What is reported:**
  - **Balanced accuracy:** 50% means no skill. A rule that always says "up" in a
    rising market scores 50% here, however high its hit ratio looks.
  - **Return spread with Welch's t:** for intraday rules, t is computed over
    days, not calls.
- **What counts as an edge:** t of 2 or more and balanced accuracy above 52%,
  on unseen data only.

**Findings on data to 1 December 2026:**

- **Next 1–2 days:** no daily indicator has an edge. The best was the MACD
  histogram, at t 1.8.
- **Hourly, over two years:** no rule predicts NIFTY's close. An earlier
  version of the study scored the ETF's price and found a 53.8% "fade the
  setup" edge; on NIFTY itself it is gone.
- **5-minute, last 60 days:** trend-following rules (EMA 9/20, RSI 50, the
  15-minute opening-range breakout) cleared t 2, on about 24 unseen days of
  one kind of market. That is too little to trade on, so they go to the paper
  test below.
- **Cannot be replayed:** PCR, OI, max pain and the Greeks have no free history,
  so they are shown live only.

### Paper test and position size

```bash
python3 dashboard/paper.py --folder . --capital 2000000 --risk 1
```

Four 5-minute rules are traded on paper, one NIFTY futures lot each, from
2 December 2026: the opening-range breakout, price against VWAP, EMA 9 against
EMA 20, and the full setup.

- **One trade a day per rule:** in at the first call at 09:45, 10:30, 12:00 or
  13:30, at that 5-minute bar's close. Out at the close, or at the stop.
- **Fixed before the start:** the rules, their direction and their stops (the
  90th percentile of the worst move against each rule's earlier trades). Every
  paper trade is out of sample.
- **Indian costs taken off every trade:** STT 0.02% on the sell side, the NSE
  transaction charge, the SEBI fee, stamp duty, ₹20 brokerage an order, GST,
  and 1 point of slippage each way. About ₹620, or 9.5 points, a round trip
  per lot. Override them with `"dashboard": {"paper_costs": {...}, "lot_size": 65}`.
- **The ledger:** finished paper trades are kept in
  `trader/state/paper_nifty.json`, because Yahoo only keeps 60 days of
  5-minute bars. It is the only file the dashboard writes, and nothing in it
  places an order.
- **When to believe it:** 40+ trades for a rule, profit after costs, and t of
  2.5 or more (higher than 2, because four rules are tested at once).

**Every rule as a ₹10 lakh account:**

```bash
python3 dashboard/backtest.py                  # one lot a trade
python3 dashboard/backtest.py --risk 2         # or size by risk, compounding
```

It runs all 39 rules (10 years of daily bars, 2 years of hourly, 60 days of
5-minute) through a NIFTY futures account with Indian costs and a stop. It
tries three exits: the close, a target of 1× the stop, and a target of 2× the
stop.

- **No hindsight:** each rule's direction, stop and exit are chosen on its
  first 60% of trades. The ₹ figures are the last 40% only.
- **What is reported:** P&L, return a year, win rate, target-hit rate, maximum
  drawdown and t.
- **The yardstick:** buying one lot and holding it over the same period.

On data to 30 November 2026, 16 of 39 rules made money on unseen data. Only
one had t of 2 or more: the 6-month Bollinger squeeze, with 19 trades, which is
about what luck gives across 39 rules. None beat holding one lot: ₹5.89 lakh
(13.4% a year) from March 2023, against ₹1.53 lakh for the best rule.

**Target and stop levels from 100,000 simulations:**

```bash
python3 dashboard/levels.py                               # from the last price
python3 dashboard/levels.py --side long --entry 25900 --stop 175
```

It simulates 100,000 NIFTY sessions from the last 60 days of 5-minute bars
(the Time Machine's method). Each session is the rest of today, or the next
full session when the market is shut. From those it reports:

- **The range:** where the close, the session high and the session low land
  (5th to 95th percentile), and the chance of touching each level.
- **Every stop and target:** stops of 50, 100 and 175 points, targets of 1R,
  1.5R, 2R and 3R, long and short. For each, the chance the target or the stop
  comes first, and the expected points after costs.
- **Two runs:** one with the 60 days as they were, and one with each time
  slot's drift taken out. A level that only pays with the drift kept depends
  on the recent trend carrying on.

A bar that touches both the stop and the target counts as the stop. An
opening gap past a level fills at the open. With 100,000 paths, each
probability is within ±0.16 percentage points. The dashboard's Levels section
reruns it every 5 minutes in the background, and runs it again from the entry
and stop of each open paper trade.

On 1 December 2026, with the drift taken out, no stop and target made money
after costs (the best was −2.6 points a trade). The levels give odds, not an
edge.

**Indicators today, and tuning:**

```bash
python3 dashboard/tune.py                        # one search, printed
python3 dashboard/tune.py watch --folder .       # all day: every 30 minutes, 09:15 to the close
python3 dashboard/tune.py watch --every 60       # or a full search every minute
```

It checks whether each 5-minute indicator is calling the day right, and
searches for better settings. Eight families are covered: EMA, RSI, VWAP, the
opening-range breakout, Supertrend, ADX/DI, MACD and the full setup. About
3,400 settings are tried, each at any of the 15 combinations of the 09:45,
10:30, 12:00 and 13:30 decision times, followed or faded. That makes 102,900
trials, which take about 3 seconds.

- **No hindsight:** each indicator's setting, decision times and direction are
  picked on the first 60% of the 60 days and judged only on the last 40%. The
  best of 100,000 trials always looks good on the data it was picked from.
- **Adoption bar:** a setting is adopted only if, on the unseen days, its t is
  2.5 or more, its balanced accuracy is at least 53%, it makes money after
  costs, it made 20 or more calls on 10 or more days, and it beats the usual
  setting. Adopted settings go to `trader/state/tuned_params.json` and join
  the paper test from the next session. Nothing is adopted on one day alone.
- **Today, live:** every indicator's calls today are scored against NIFTY's
  move from the call to now, or to the close once the day ends. One day is a
  handful of calls, so it decides nothing.

The dashboard's Tuning section reads `trader/state/tuning.json`, which the
watcher writes. On 2 December 2026 before the open, no indicator's tuned
setting cleared the bar. Most did no better than their usual setting after
costs, or fell short of t 2.5.

**Dry run: 1,000+ trades per indicator:**

```bash
python3 dashboard/dryrun.py                 # 2 years of hourly bars: about 20,000 trades
python3 dashboard/dryrun.py --tf 5m         # the last 60 days of 5-minute bars
```

Every call of every indicator at its usual setting becomes a trade, as a NIFTY
move and as an ATM PE or CE. That covers the eight tuner indicators plus a
vote of 5 of the 8. Each trade has a stop of 100 points and a target of 200,
and is otherwise closed at 15:15. A call is right when NIFTY at the exit is on
its side.

- **Intervals by day:** confidence intervals are day-clustered, because calls
  on the same day share its moves.
- **Corrected for nine rules:** a rule counts as better than chance only at
  z ≥ 2.77, the 5% level shared across all nine rules (Bonferroni).

On data to 1 December 2026, the opening-range breakout ranked first on both
runs:

- **2 years of hourly bars:** 52.6% right over 1,419 trades (z 1.35). That
  isn't clearly better than chance, and no other indicator beat 51%.
- **Last 60 days of 5-minute bars:** 65.1% right over 149 trades (z 2.85).
  That clears the bar, but these days fall in a strong rally.

Option P&L from the estimated premiums can be positive even when a rule is
right only 50% of the time, so judge accuracy, not those rupees.

The **position-size calculator** on the dashboard takes your capital, the risk
per trade, the stop and a daily loss limit. It returns the lots that keep a
stopped-out trade, costs included, within your risk and the margin within your
capital. At a 175-point stop, one NIFTY lot risks about ₹12,000, so 1% risk
needs about ₹12 lakh of capital. Below that it shows 0 lots and says so.

### Options engine: BUY CE, BUY PE or NO TRADE

```bash
python3 dashboard/optengine.py                 # the recommendation now, in the fixed report format
python3 dashboard/optengine.py backtest        # the same rules on 2 years of hourly NIFTY
```

The engine follows a fixed checklist for buying NIFTY options:

- **Trading profile:** buying only, intraday (out by 15:15), at most ₹2,000
  lost per trade including costs, a first target at least 20 NIFTY points
  away, and reward at least 1.5× the risk on the premium (2× preferred).
- **What it analyses:** the monthly, weekly, daily and 1-hour trend; the
  15-minute structure (swings, previous day's high and low, opening range,
  breakouts, retests, failed breakouts, gaps); and the 5-minute entry
  indicators (EMA 9/20/50/200, VWAP, RSI, MACD, Supertrend, ATR, Bollinger,
  ADX, relative volume).
- **The option side:** the option chain, and a comparison of the ATM contract
  with one strike in the money using delta, gamma, theta and vega.
- **The score:** seven parts, each 0 to 10: trend, structure, VWAP and EMA,
  momentum and volume, option chain, Greeks and IV, and risk-reward. A trade
  needs 60 of 70 and every entry check passing; otherwise the answer is
  **NO TRADE – WAIT FOR A BETTER SETUP**. The score is a research heuristic,
  not a probability of profit.
- **Labelled inputs:** every input is marked observed (with its source and
  time), calculated, assumed or unavailable.

**What free data cannot give:**

- NIFTY futures prices, FII/DII flows, global cues and the event calendar, and
  an IV rank. India VIX's 1-year percentile stands in for the IV rank and is
  labelled as such.
- A same-day option chain, without a Kite token. Without one, the chain part
  scores 0 and the chain and liquidity checks fail, so the engine says NO
  TRADE.

**The backtest** uses chronological train, validation and test periods.
Historical option chains are not available to a script, so every premium is a
Black-Scholes estimate and the chain part scores 0. It reports win rate,
average win and loss, expectancy, profit factor, maximum drawdown, the longest
losing run and the no-trade baseline. It also splits results by trend, by India
VIX level and by expiry day (Thursday before September 2025, Tuesday after).

On data to 2 December 2026, no score threshold made money in training. The
validation and test periods sat near zero (t 0.16 and 0.09). The engine shows
no edge, so the answer is NO TRADE.

### Five-gate validation (mandatory)

```bash
python3 dashboard/gates.py                     # the five gates now and the final trade report
```

Every options trade must pass five gates; one failure means NO TRADE, and a
high score never overrides a failed gate.

1. **No-trade filter:** checks how often price crossed VWAP in the last 20
   candles, VWAP slope and distance in ATR units, how often EMA 9 and EMA 20
   crossed, ADX below 18, RSI stuck between 45 and 55, whether volume confirms
   a breakout, timeframe conflicts, candle overlap and directional efficiency.
   It labels the market TRENDING, SIDEWAYS or TRANSITIONAL, and rejects only on
   combined evidence, never on a single sign.
2. **Premium validation:** checks the contract's own candles (structure,
   premium VWAP, volume), delta, theta over the planned hold, IV, and target
   profit after costs. It also splits the expected premium move into delta,
   gamma and theta parts.
3. **Expiry and volatility:** prices the trade at target 1, unchanged and at
   the stop, each with IV down 2 points, unchanged and up 2 points. Checks
   tighten as expiry nears: standard above 5 days, enhanced at 2–5 days, strict
   at 0–1 day. It also covers overnight and weekend exposure.
4. **Backtest:** needs historical option premiums. No free source has them, so
   this gate states **BACKTEST NOT VALIDATED** and fails. The
   estimated-premium backtest (training 60%, validation 20%, out-of-sample 20%)
   is shown for information only.
5. **Execution:** buys at the ask and sells at the bid, never at LTP. It
   requires enough quantity at the best bid and ask, a spread of 2% or less, a
   fresh quote and net reward/risk of at least 1:2 after every charge. Lots =
   floor(₹2,000 ÷ all-in loss per lot).

Gates 2 and 5 need a live chain with bid, ask and depth, plus the contract's
candles, from Kite Connect. Without them the answer is **NO TRADE –
INSUFFICIENT DATA**. Until historical option premiums are available, Gate 4
keeps every answer at NO TRADE. The other gates still run, so you can see where
a setup stands.

### Option chain and signals (NSE and BSE options)

`dashboard/options.py` reads an option chain for NIFTY, BANKNIFTY, FINNIFTY,
MIDCPNIFTY, SENSEX (BSE) or any F&O stock. It works out the put-call ratio, max
pain, the call and put OI walls (resistance and support), the OI added near the
money, the ATM implied volatility and the straddle's expected move. It then gives
a rule-based entry signal: BUY CE, BUY PE, WAIT or NO TRADE. The dashboard shows
all of it, and shows HOLD or EXIT for a trade you track.

```bash
# live, with Zerodha Kite Connect (the same app keys as the Kite MCP; its market data is a paid plan)
export KITE_API_KEY=... KITE_API_SECRET=...
python3 dashboard/options.py login                          # open the link, log in, copy request_token
python3 dashboard/options.py login --request-token XXXX     # saves today's token in trader/state/
python3 dashboard/options.py chain NIFTY --write            # chain + signal -> trader/options.json

# no Kite: download the CSV from nseindia.com's option chain page
python3 dashboard/options.py chain NIFTY --csv option-chain-ED-NIFTY-24-Nov-2026.csv --lot 75 --write

python3 dashboard/options.py track        # follow the BUY signal you took: the dashboard shows HOLD / EXIT
python3 dashboard/options.py untrack
```

The entry signal needs three things:

1. The price closes outside the 15-minute opening range (09:15 to 09:30 IST).
2. The chain agrees. Of the breakout, the put-call ratio and the OI change, at
   least two must point the same way.
3. The next OI wall is at least 1.5R away.

New entries are allowed from 09:30 to 14:30 IST.

- **The option:** it names the ATM option.
- **Exit levels:** the stop is the opening-range midpoint, and the target is the
  OI wall or 2R. They are given both as underlying levels and as premiums,
  where the premiums are delta estimates.
- **Size:** the number of lots comes from the "nse" max loss.
- **Time exit:** flat by 15:15 IST.

With a Kite token the dashboard refreshes the chain every 60 seconds. Without
one, it re-reads the saved chain against the latest delayed spot. NSE's own
website refuses scripts, so the tool never fetches it. Keep `trader/state/` out
of git, because it holds the day's Kite token.

These signals are tooling, not advice. Option buyers often lose the whole
premium, and a delta estimate is off when volatility moves.

## The tools

All standard-library Python. The data tools read public endpoints and are
polite about it.

```bash
python3 trader-scanner/scan.py universe                                # ~5,900 US stocks, Nasdaq Trader
python3 trader-scanner/scan.py daily                                   # pre-market setups, whole universe
python3 trader-scanner/scan.py orb --at 10:15                          # opening-range breakouts so far
python3 trader-news/news.py --tickers TSLA --hours 12                  # headlines, 8-Ks, today's move
python3 trader-entry/entry.py check TSLA --setup orb                   # waiting / triggered / expired
python3 trader-entry/entry.py watch TSLA --every 30                    # bar by bar until it triggers
python3 trader-exit/exit.py plan --stop or-mid --target 1R --write     # -> trader/plan.json
python3 trader-timemachine/timemachine.py run --write                  # 10,000 replays + the history
python3 trader-budget/size.py --write                                  # -> trader/orders.json
python3 trader-risk/check.py                                           # PASS / BLOCK per order
python3 trader-broker/ticket.py show                                   # the tickets, READY or not
python3 trader-alerts/alerts.py add --from-plan                        # stop, target, flat by close
python3 trader-alerts/alerts.py check                                  # rings what hit, once
python3 trader-analyst/facts.py TSLA                                   # quarters, growth, EPS
python3 trader-pelosi/ptr.py index --member pelosi                     # her PTRs this year
```

```bash
python3 -m unittest discover -s tests -v
```

The tests run offline, on fixtures cut from real data: TSLA's 5-minute bars
for the 60 days to October 19 2026, the 10:15 AM opening-range scan, Yahoo's
TSLA headlines that morning, the House Clerk's 2026 index, real PTR text and
real XBRL facts. They reproduce every number in the example above.

## Fine print

**Not financial advice.** This is software that reads public data and does
arithmetic. It does not know your situation and it cannot see the future.
Most people who day trade lose money. You can lose money. Decide for
yourself, and talk to a licensed professional if you need advice.

**No trade goes through until you say yes.** Only `/trader-broker` can lead to
an order, and only after `/trader-risk` passes that exact order and you type
yes for it in the chat. Set your brokerage tool to "Needs approval" in Claude
(Customize, Connectors, tool permissions), never "Always allow", so Claude's
own "Allow once / Deny" card is a second check. No options, margin, short
selling or leverage unless you turn them on.

**Paper first.** `"paper": true` is the default in `config.example.json`, and
Alpaca's MCP server defaults to its paper account. Keys live in environment
variables, never in the chat.

**The Time Machine is a simulation, not a prediction.** It is built from the
stock's own last 60 days of 5-minute bars. The future can do things those 60
days never did: an earnings report, a halt, a headline. Treat its odds as a
reality check, never as a promise.

**A stop is a plan, not a guarantee.** In a fast market or across a gap, a
stop order can fill well past its price. The max loss shown is the loss at
the stop price.

**The data is free and unofficial.** Yahoo Finance's chart endpoint is not an
official API: it can lag, change or rate-limit you. The scanner and the entry
timer read 1-minute or 5-minute bars, not every tick. Check anything that
matters against your broker before you act on it.

**Day-trading rules.** FINRA removed the $25,000 pattern-day-trader minimum
on June 4, 2026 (Regulatory Notice 26-10), and brokers may phase the change
in until October 20, 2027, so yours may still apply the old rule. If it does,
set `"pdt_guard": true` and `/trader-risk` counts your day trades.

**Congress's trades are public, not inside information.** Members must disclose
trades over $1,000 within 45 days (the STOCK Act). The Pelosi skill reads those
public filings the minute they post.

**Taxes.** Day-trading gains are short-term gains, and frequent trading makes
wash sales likely. Nothing here is tax advice.

## Files

```
trader-scanner/     SKILL.md, scan.py, nse/ (NIFTY 500 snapshot)
trader-news/        SKILL.md, news.py
trader-entry/       SKILL.md, entry.py
trader-exit/        SKILL.md, exit.py
trader-timemachine/ SKILL.md, timemachine.py
trader-risk/        SKILL.md, check.py
trader-budget/      SKILL.md, size.py, config.example.json, targets.example.json
trader-broker/      SKILL.md, ticket.py, claude_desktop_config.example.json
trader-alerts/      SKILL.md, alerts.py, alerts.example.json
trader-analyst/     SKILL.md, facts.py, metrics.example.json
trader-pelosi/      SKILL.md, ptr.py
dashboard/          dashboard.py, dashboard.html (the read-only dashboard), options.py (option chain),
                    nifty.py + indicators.py + data/nifty50.json (NIFTY 50 by weight),
                    engine.py (5-minute indicators), study.py (the indicator study)
tests/              unittest suite + offline fixtures
```

MIT. Made by [Jake Schincariol](https://opusjake.ai).
