# How the ASTRA robot works, in simple words

You can paste this whole page into ChatGPT or any other AI and ask: "Is this trading logic good? Where is its edge, and what would you test next?"

## 1. What it is
- A Python program with a web page. It runs only on your own computer.
- It gets live prices from MetaTrader 5 (MT5) and sends its orders to MT5.
- It watches about 41 symbols: gold, silver, currencies, indices and big US stocks.
- It has two modes:
  - **MetaTrader 5:** live prices and real orders on your MT5 account (demo or real).
  - **Paper:** a practice account. It replays real prices that the broker recorded. No order is sent.

## 2. The parts
- **CIPHER** (AI agent) reads the 1-hour and 15-minute charts and says BUY, SELL or NEUTRAL with a confidence.
- **ORACLE** (AI agent) reads news headlines and the economic calendar and does the same.
- **The robot** checks all markets 4 times per second. It opens, watches and closes the trades.
- **The memory** stores every closed trade and the news. It only gives information. It does not decide trades.
- The AI answers are refreshed about every 15 minutes while the robot trades. The robot never waits for the AI. Without an AI key, simple chart rules are used.

## 3. What happens after Start
1. **First group:** on demo and Paper it opens 3 positions right away to the side where the price last left its 1-hour range, if the market is open and the spread is low. On a real account it always waits for a signal.
2. **Scanning:** it looks for the next market that passes all six checks.
3. **Opening:** it opens 3 positions together on that market. While they are winning (15% to 60% of the way to the target) it may open 3 more there, once. It never adds to a losing group.
   **Fast exit (demo and Paper only):** four times a second the robot adds up the result of a whole group. It closes the group as soon as it has really won about 0.3 of a usual M1 candle after the spread, when it has lost 3 candles, or after 15 minutes. The stop loss at the broker stays as a safety net, and the lot does not change. Many small wins and fewer large losses: in a replay of 7 days of real prices about 82% of the groups won, but the total was still a loss.

**Nonstop (demo and Paper only):** when there is a free place it opens the next group in the strongest market of Best signals now, if at least 45% of its checks agree and the spread is at most 15% of the usual M1 candle. It does not wait for a speed signal, so it trades more often and pays the spread more often. That is not a better chance of profit. Settings, Advanced, Trade nonstop = 0 turns it off.
4. **Managing:** it watches the profit or loss.
5. **Closing:** it closes the trades by one of the rules in section 5.
6. It waits 5 seconds on that market and starts again, until you press Stop.

## 4. The six checks before an entry
1. **Market:** it is open and new prices arrive.
2. **Broken range:** no indicators are used. The robot looks at the last 60 one-minute candles. If a candle closed above all of them, the side is BUY. If one closed below all of them, it is SELL. This stays until the other side breaks. If CIPHER clearly says the opposite (60% or more), there is no trade.
3. **News:** no high-impact event within 15 minutes, and ORACLE does not strongly disagree (70% or more).
4. **Spread:** the spread is at most 6% of the usual height of a 1-minute candle (plain average of the last 14).
5. **Free slot:** at most 9 robot positions (3 groups of 3) are open in total.
6. **Speed:** in the last 3 seconds the price moved at least 25% of that height in the trade direction.

All six must be true at the same time.

## 5. When it closes a trade
- **Profit target:** the profit is half of the money at risk. This takes profits early and wins more often, but one loss costs as much as two wins.
- **Stop loss:** the price moves 6 times the usual 1-minute candle against the trade, but never less than 3 spreads. The stop is also placed at the broker.
- **Time limit:** 1 hour has passed. It then closes with a profit or a loss.
- **Trailing stop:** available in Settings, off by default.

## 6. Safety
- The lot is calculated by the shared risk engine, see **Risk control** below. It is never raised after a loss.
- Daily loss limit: 2% of the account, for all robots together. No robot opens a trade before the next day.
- **Emergency close all** closes the robot's trades. Your own trades stay open.
- A real-money account is refused unless you change two values in `.env` and also type LIVE.
- There is no pause after losing trades. You can add one under Settings, Advanced.

## 7. The percentage in "Best signals now"
- It shows how strongly these checks agree: broken 1-hour range (up to 30), CIPHER (30), price speed (15), ORACLE (15) and low spread (10).
- It is **not** the chance of winning.

## 8. Test results on real prices
**The rules used now** (broken 1-hour range, no indicators, target half of the risk), 6 separate weeks of real ticks, smallest lots, start 10,000 USD: about **-54 USD** in total. The three newer weeks made +71, the three older ones -125. The version before it, with moving averages, made about -6 with the same target and +105 with a target as large as the risk. All of these are close to zero and can be luck. The price-only rules were chosen because no indicators were wanted, not because they earned more.

The tables below are about the **earlier version** with moving averages and a target as large as the risk.

Broker: MetaQuotes-Demo. 8 markets (gold, silver, EURUSD, GBPUSD, USDJPY, EURJPY, US500, USTEC), start 10,000 USD, smallest lots, real spread included.

| 7 days ending | Old rules (60 seconds) | New rules (up to 1 hour) |
|---|---|---|
| 31 October 2026 | -1,236.81 (5,558 baskets) | +50.66 (295 trades) |
| 14 November 2026 | -1,301.69 (5,940 baskets) | +158.17 (453 trades) |
| 28 November 2026 | -1,439.84 (3,720 baskets) | +48.82 (244 trades) |
| 24 December 2026 | -1,419.74 (2,355 baskets) | +29.17 (115 trades) |

- The new rules won only 45% to 53% of their trades. Their largest dip was 2.5% of the account.
- The old rules were stopped by the daily loss limit on 15 days. The new rules never were.
- The December week is not independent, because December prices were also used to choose the new rules.
- **Later test on 8 other periods** (October to 29 December 2026, 2,611 trades, same markets and rules): -100.72 USD in total, 3 of 8 periods ended with a profit. So the profit in the table above did not continue.
- **This is not proof of an edge.** Four weeks and about 1,100 trades are few, and a profit this small can be luck.
- Not included: AI and news decisions, commission, overnight fees, and slower or worse fills on a live account.

Ideas that failed on longer history (1-hour candles, 2022 to 2026, and 15-minute candles, 2024 to 2026): breakouts, EMA trends and momentum lost after costs. Trading back to the average looked good on the first markets but lost slightly on 13 others, so it is not used.

## 9. Why the old rules lost, and what changed
- **They paid the spread thousands of times.** The spread limit is now 6% instead of 15%, so expensive moments are skipped.
- **The stop was inside normal noise.** It is now 4 times wider.
- **Wins were much smaller than losses.** The target was then set as large as the stop. It is now half of it, to take profit faster. You can change it in Settings.
- **60 seconds was too short** to earn back the spread. A trade now gets up to 1 hour.
- **Three orders in one market were one big bet.** Now it is one order each in up to three markets.
- One stop loss now costs more per lot than before, because the stop is wider.

## 10. Good questions for a reviewer
- Which entry idea could have an edge larger than the spread?
- Is the result of the new rules large enough to be more than luck?
- Which hours and markets have the lowest cost compared with their movement?
- How can new rules be tested without fitting them to old prices?

No robot can win every trade. Use a demo account until a long test on new prices shows a profit.

## AI Trading (NOVA)

NOVA is a second robot with its own trades. Only one of the three robots can run: starting one stops the other first. Each screen shows only the trades of its own robot and the orders you place there. Trades you open by hand in MT5 are on the first screen. NOVA draws nothing until you press Start AI robot, and it trades only the symbol on the chart.

**It uses no indicators** (no EMA, RSI, MACD or ATR). It looks at:
1. **Structure:** higher highs and lows, or lower highs and lows (points A, B, C ...).
2. **Breaks and sweeps:** the price closed beyond the last high or low, or ran over it and came back.
3. **Zones:** where a strong move began (demand below, supply above).
4. **Order flow:** how much of the price movement buyers or sellers pushed, and the waiting orders in the broker's book.
5. **Its own last trades:** these are given to the AI with each new drawing.

The section "Live data coming into NOVA" shows the price changes, what NOVA reads from them, and exactly what the AI was given and answered.

The AI chooses BUY or SELL and may move the levels. Levels that make no sense are not used.

**Fast profit (start value):** the orders follow the drawing, and the drawing has its target at half of the way. When a trade has won 30% of its risk, its stop loss moves to the entry price, so it can then hardly lose any more. The steps are the same as below.

**Full target:** the same, but with the full target and without moving the stop.
1. The price must reach the drawn entry.
2. A candle must then close beyond the entry in the plan's direction, within 6 candles. If none does, there is no trade and NOVA draws again.
3. The price may not have run too far: at most 35% of the drawn risk from the entry, and the target at least 0.9 times as far away as the stop (0.45 times with Fast profit).
4. The spread may be at most 10% of the drawn risk, the AI must be at least 60% sure, and the order flow must agree.
5. The orders get exactly the drawn stop loss and take profit. The entry line then moves to the real entry price.

**Your amounts (your choice, does not follow the drawn entry):** opens in the plan's direction when that side made at least 55% of the last 30 seconds' movement. It closes at the profit or loss you choose, or after a time limit (10 minutes for each 1 USD of target, at most 2 hours), and then looks for the next trade. The AI must be at least 55% sure. After losses it asks for a stronger push, and after two in a row it draws again.

**Several positions:** you choose how many NOVA may hold at once, 1 to 10. The start value is 6. It opens 3 together, and 3 more only while the first ones are winning and all checks still pass. It never adds to a losing trade and never raises the lot after a loss. Every position has its own stop loss, so 6 positions can lose 6 times as much as one. The shared limit of 9 positions over all robots comes first, and all positions of NOVA in one market share one risk.

**Test of the drawings on real MT5 candles** (EURUSD, GBPUSD, USDJPY and gold on M1, M5 and M15, real spread, price action rules only, about 11,000 drawings that reached their entry). R is the drawn risk of one trade:

| Way to enter | Older 60%, per trade | Newest 40%, per trade |
|---|---|---|
| M1, at once at the drawn entry | -0.12 R | -0.11 R |
| M1, after a candle turned there (used now) | -0.03 R | -0.04 R |
| All timeframes, at once | -0.04 R | -0.07 R |
| All timeframes, after a candle turned | -0.01 R | -0.04 R |

Waiting for the turn loses less, but it does not make a steady profit. On M15 it was not better in the newest part.

**Test of Fast profit** (about 8,400 drawings, real spread, no AI):

| Way to close | Won | Older part, per trade | Newest part, per trade |
|---|---|---|---|
| Full target | 45% | -0.03 R | -0.04 R |
| Fast profit | 72% | -0.03 R | -0.02 R |

Fast profit wins much more often, but it does not earn more in total. 5 and 15 minute charts lost less than the 1 minute chart, so the screen starts on 5 minutes.

**Test of "Your amounts" on 63 trading days of real gold prices, 29 September to 28 December 2026** (0.01 lot, real spread, groups of 3 + 3 positions, price action rules only, because AI answers and the order book are not recorded):

| Win / lose per position | Positions | Won | Result | Loss per 1 USD at risk |
|---|---|---|---|---|
| 1 / 1 USD (old setting) | 107,748 | 42% | -20,507 USD | 0.19 |
| 12 / 12 USD (start value of quick trades) | 8,637 | 49% | -2,961 USD | 0.03 |

Both lost. The larger target loses much less because the spread (about 0.19 USD) is paid far less often. But each position now risks 12 USD, so 6 positions can lose about 72 USD.

790 entry rules were also tried: trend, reversal, order flow, trading hours and ten target sizes. They were chosen on the first 60% of the days and checked on the rest. None made money for BUY and for SELL in both parts. A single line that looks good, for example 12 / 12 with a trend filter in busy hours, was not good in both parts, so it is not used.

Whether the AI and the order book make it better is not known yet. Use a demo account.

## Risk control: one lot calculation for all robots

All four robots, their test orders and every Buy or Sell button use the same risk engine (`risk.py`). MetaTrader 5 gets an order only after the engine said yes, and the connector refuses everything when the engine is missing. So no robot can go around it.

**How the lot is found**

1. Read the equity now. Multiply it with your risk for one trade (0.25%). That is the money that may be lost.
2. Ask MetaTrader 5 what one lot loses from the entry to the stop loss (`order_calc_profit`). Compare it with the tick value. If the two differ by more than 5%, there is no trade.
3. Divide the money by the loss of one lot and round **down** to the broker's step.
4. Make it smaller when another limit is nearer: all open trades together (0.75%), what is left of the daily limit (2%), or the margin. The margin level must stay above 400%.
5. If even the smallest lot loses more than allowed, there is no trade.

Example: 10,000 x 0.25% = 25. If one lot loses 250, the lot is 0.10.

**More rules**

- A robot skips a trade whose target would win less than 1 (your smallest profit target, in account money). The target is kept at the broker too, so the trade closes there by itself.
- One trade gets at most its share of the margin, so that three trades fit next to each other.
- Every robot opens a group of 3 positions together and closes the group together. The group shares the risk of one trade, so 3 positions do not risk more than 1. When the lot is too small to be split, fewer are opened.
- At most 9 positions (3 groups) are open at once, over all robots. Several positions of one robot in one market count as one trade for the risk. They may never lose more than 0.50% together.
- The engine never looks at earlier results. A loss makes the equity smaller, so the next lot can only be the same or smaller. No martingale, no grid.
- A stop loss is never removed or moved further away, not by a robot and not by you on the chart.
- No stop loss, no order. The same when the broker does not give the lot steps, contract size, tick value or margin.
- **Emergency close all** closes the robots' trades and switches the emergency stop on. It stays on, also after a restart, until you press **Release emergency stop**.
- Real money needs three things: the switch in Risk settings (type LIVE), and `APP_ENV=live` and `BROKER_MODE=live` in `.env`.
- Your own trades in MetaTrader 5 (another magic number) are never closed. They are not counted in the robots' risk, but their margin and their effect on the equity are.

**What it can not do.** A stop loss is not a promise. In a news jump or over a weekend the price can jump over it, and the loss is then bigger. Commission is only known where you typed it in (CHAMPIONS). The engine limits losses. It does not make a losing strategy win.

## Copy Trading

The third robot copies real people. It has its own trades and its own magic number (the first robot's number plus 4).

**Where the traders come from:** Hyperliquid, an exchange on which every account and every trade is public. The app reads its public data without a key or an account. Nothing about you is sent there. The orders go only to your own MetaTrader 5.

**Names.** You see the name that a trader chose on the exchange. Most traders choose none. The app never invents one: it then shows what they trade most and the start of their address, for example "NVDA trader b3e4". Click a trader to see their page and to type your own name for them. Traders with a public name are looked at first. For them rule 3 below is softer: at least 2 days of history, and a trade within 14 days.

**A trader's page** shows the profit over 30 days and since the start, the deepest fall, trades won, average win and loss, money in trades compared with the account, and the newest finished trades.

**On / Off** decides who may be copied. The AI suggestions still look at all of them.

**How the 20 traders are chosen,** once a day, out of all public accounts:
1. The account holds at least 50,000 USD.
2. It earned at least 200,000 USD before this month, and earned money in this month too. One lucky month is not enough.
3. It trades at a human pace, at least 5 finished trades, the last one within 7 days.
4. It holds something that your broker offers as well, for example gold, currencies or US stocks.

**When a trade is copied.** All of these must be true:
1. Your broker has the same market, at nearly the same price, and it is open.
2. The price is at most 0.3% away from the trader's own entry. Late copies are not made.
3. The price moved in the direction of the trade during the last 4 hours.
4. The spread is at most 0.15% of the price, and there is no important news.
5. Fewer than 5 copies are open, and this market is not copied yet.

**When it closes.** Copies are **short trades** at first: the stop loss is as far away as the price moved in the last hour (never more than your largest stop), the take profit is equally far, and after 2 hours the copy is closed. It also closes when that trader closes. Only trades that the trader opened in the last 10 minutes are copied by themselves. You can change all of this, or choose **Until the trader closes**: then there is no take profit and the stop is 3% of the price away.

**Test of the short trades** on 74 trades that these traders really opened, with real prices of the broker and the spread. R is the money at risk:

| Way | Won | Average per copy | Without the 3 best |
|---|---|---|---|
| Short: 1-hour range, target 1 x stop, 2 hours | 53% | +0.08 R | +0.03 R |
| Short: same, but target 2 x stop | 47% | -0.07 R | -0.15 R |
| Until the trader closes, stop 3% | 49% | -0.05 R | -0.11 R |

The short way was chosen after 24 variants were compared, so its result looks better than it is. The true average can be anywhere between -0.07 and +0.23 R. This is not proof of profit. The sure gain is the smaller risk: the worst trader's trade fell 12% of the price.

**Two safety choices.** A trader is switched off when their copies have lost more than 1% of your balance (you can change it). "Protect profit" lets the stop loss follow the price once a copy is in profit. It is off at first. In a small test of 14 copies a distance of 2% won more often (64% instead of 43%) but earned less on average (0.95% instead of 1.44%).

**Take it yourself.** Each open trade in an open market of your broker has a Buy or Sell button. It first shows the lot and the most you can lose. Then it makes the same copy as the robot, so it also closes when that trader closes.

**AI suggestion.** At the top of the screen the AI says BUY, SELL or WAIT for the open markets that these traders hold. It gets their open trades, their newest moves, their record and the price of the last hours. When it says BUY or SELL, the button appears by itself. Below 55% it must say WAIT. **Nothing is ordered until you click.** The order gets a stop loss and a take profit, both as far away as the price moved in the last 4 hours, and then closes at one of them. The AI is asked about every 3 minutes, only while the screen is open (AI use is billed by its provider). These suggestions were not tested on past prices. Instead the app checks every suggestion with the real prices that follow: did the target come before the stop? The result is shown under the suggestions. More than half must be right to earn anything.

**A closed market.** When you click Close while a market is closed, the broker refuses. The app keeps your click and closes the trade when the market opens. Click again to keep the trade open.

**What the study of the top traders showed:** most win only 30% to 70% of their trades. They hold from about an hour to several days, often enter with waiting orders and in several steps, and some lost 10% to 47% in a single month. That several of them hold the same side did not predict the next hours (45% to 54% right).

**Test:** traders chosen by their results before the month, then copied during the month, only in markets like those of MT5, cost 0.04%, stop 3%:

| Group | Copies | Won | Average per copy | Without the 3 best |
|---|---|---|---|---|
| Fast accounts, price moved with the trade | 33 | 48% | +0.86% | -0.13% |
| Human pace, price moved with the trade | 37 | 54% | +1.15% | +0.31% |
| Fast accounts, price moved against it | 41 | 32% | -0.61% | -0.85% |
| Human pace, price moved against it | 50 | 38% | -0.51% | -0.88% |

This is one month and 70 copies, and a few big winners made most of the profit. The 0.3% limit and the 7 day rule were not part of this test. It is a hint, not proof. A second, smaller test (14 copies, December 2026) pointed the same way: +4.6% with the price, -1.8% against it, and a loss without the 3 best copies. No test showed a rule that always wins. There can be hours without a copy.

Copy Trading works only with live MetaTrader 5 prices (a demo account is fine). Paper plays old prices, so it refuses there.

## CHAMPIONS

The fourth robot. It has its own screen, settings, trades, log, backtest, paper account and magic number (the first robot's number plus 6). Only one robot runs at a time.

**The idea.** Price is an auction. Sometimes traders push the price beyond an important level, and it does not go on. Then they are trapped on the wrong side. CHAMPIONS waits for that and trades back the other way. No EMA, RSI, MACD or ATR is used.

**All of these must be true before it trades** (closed M5 candles):
1. H1 and M15 structure and the value area agree: value moves up, moves down, or is balanced. When they disagree there is no trade.
2. The price is at a real level: a session high or low, yesterday's high or low, a swing, the edge of the value area, or the Fib zone (0.705 to 0.886).
3. A BUY only in the cheap half of the H1 range, a SELL only in the expensive half. In a balanced market the push must also have gone outside the value area.
4. The level was broken and then taken back.
5. The candle that pushed was big and busy, but the next candles made no progress.
6. The other side closed beyond that candle.
7. The first side tried again and failed.
8. The stop goes behind the failed move, and the next target pays at least 1.5 times the risk after costs.
9. The spread is small enough, no important news is near, and a slot is free.

The screen shows each rule as PASS, FAIL, WAITING or UNAVAILABLE. "11 of 15" counts rules. It is not a chance of profit.

**After Start** it does not open a trade at once. It can wait for hours.

**When it closes:** at the stop, at the target, when a candle closes beyond the failed move, when its own side pushes and fails, or after 24 hours. The stop moves to the entry at 1 R and then behind new swings. It never moves farther away.

**Paper first.** Orders go to its own practice account with live prices, spread and slippage. In its settings you can send them to your MT5 demo account. Real money also needs `CHAMPIONS_LIVE=yes` in `.env`, next to the two live settings and typing LIVE.

**Stand-ins.** MetaTrader 5 does not send real buying and selling volume, footprint or options data. CHAMPIONS says so on the screen. It judges a push by the size of the candle and the number of price changes.

**Test result:** 744 trades in ten markets lost 0.09 R per trade on average, about the same as random entries. See [CHAMPIONS_TEST.md](CHAMPIONS_TEST.md). Use it on Paper only.
