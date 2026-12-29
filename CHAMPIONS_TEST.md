# CHAMPIONS: test on real past candles

**Result: the rules do not make money.** Over 744 trades CHAMPIONS lost 0.09 R per trade on average. Random entries with the same stops and targets lost 0.085 R. So the entry rules were not better than chance. Keep it on Paper.

R means the money risked in one trade. -0.09 R is a loss of 9 for every 100 risked.

## The test

- Real M5, M15 and H1 candles from MetaTrader 5 (MetaQuotes demo), 2 February to 29 December 2026, ten markets.
- Each decision used only closed candles. The order was filled at the next candle.
- Spread and slippage (half a spread per market fill) are included. Commission and overnight fees are not, so real results would be worse.
- When one candle touched both stop and target, the stop counted.

## Standard settings

| | Trades | Won | Average | True average may be | Profit factor |
|---|---|---|---|---|---|
| All ten markets | 744 | 35.8% | -0.091 R | -0.153 to -0.029 R | 0.77 |
| First 60% of the time | 427 | 33.3% | -0.123 R | -0.204 to -0.042 R | 0.70 |
| Last 40% of the time | 317 | 39.1% | -0.047 R | -0.143 to +0.048 R | 0.87 |
| Walk-forward (settings chosen only on older trades) | 384 | 34.9% | -0.116 R | -0.204 to -0.028 R | 0.72 |
| Random entries, same stops and targets | - | - | -0.085 R | - | - |

Without spread and slippage the average would still be about -0.03 R. Lower costs alone would not repair it.

## Each market

| Market | Trades | Won | Average | True average may be |
|---|---|---|---|---|
| XAUUSD | 85 | 48.2% | +0.195 R | -0.005 to +0.395 R |
| TSLA | 12 | 41.7% | +0.410 R | -0.227 to +1.047 R |
| US500 | 75 | 36.0% | -0.042 R | -0.260 to +0.176 R |
| GBPUSD | 114 | 34.2% | -0.047 R | -0.214 to +0.120 R |
| DE40 | 80 | 38.8% | -0.083 R | -0.255 to +0.090 R |
| AAPL | 12 | 41.7% | -0.104 R | -0.538 to +0.331 R |
| USTEC | 74 | 35.1% | -0.159 R | -0.322 to +0.004 R |
| EURUSD | 94 | 27.7% | -0.169 R | -0.344 to +0.007 R |
| USDJPY | 110 | 33.6% | -0.209 R | -0.360 to -0.059 R |
| XAGUSD | 88 | 33.0% | -0.250 R | -0.409 to -0.092 R |

Gold looks good, but it is the best of ten markets, and one of ten often looks good by luck. Its range still includes zero. It would have to be shown on new trades.

## Other settings

Eight sets of settings were tried. All lost on average.

| Settings | Trades | Average |
|---|---|---|
| Trend only, no balanced markets | 96 | -0.034 R |
| Bigger push needed (85%) | 530 | -0.060 R |
| Smaller push is enough (55%) | 927 | -0.076 R |
| Shorter window (24 candles) | 659 | -0.088 R |
| Standard | 744 | -0.091 R |
| Farther target (2 to 3 R) | 703 | -0.110 R |
| Stop never moved, no early exit | 715 | -0.113 R |
| Fib zone needed | 189 | -0.117 R |

## Compared with the first robot

Same seven markets, 21 September to 24 December 2026. The first robot's trades come from the earlier audit (tick prices), so its costs were counted a little differently.

| | Trades | Won | Average | True average may be |
|---|---|---|---|---|
| CHAMPIONS | 184 | 41.8% | -0.006 R | -0.137 to +0.125 R |
| First robot | 2,862 | 59.7% | +0.003 R | -0.022 to +0.029 R |

Neither shows a profit that is more than luck.

## What could not be tested or built

| Part of the strategy | State |
|---|---|
| Value area and point of control | Built. Stocks use real exchange volume. All other markets use time at price, because the broker sends no real volume. |
| Aggression | Stand-in: candle size and number of price changes. It is not real buying and selling volume. |
| Real delta, footprint, bid and ask volume | Not available from MetaTrader 5. Not shown, not used. |
| Options positions, gamma | Not available. Not shown, not used. |
| Order book | Your broker sends one only for a few markets and there is no history, so it is not one of the rules. |
| M1 confirmation, news pause | Work live. Not part of this test. |

## Repeat it

```powershell
.venv\Scripts\python.exe champions_backtest.py XAUUSD EURUSD US500 --days 330
```
```powershell
.venv\Scripts\python.exe champions_backtest.py XAUUSD EURUSD US500 --days 330 --walk-forward
```
