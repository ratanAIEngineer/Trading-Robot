# ASTRA trading robot

A web app that trades any symbol of your MetaTrader 5 account: forex, metals, crypto, indices, energies and stocks.
It runs only on your own computer, at http://127.0.0.1:5000.

> **Read this first.** No robot wins every trade. In our backtests on real tick prices, none of the
> four robots made a steady profit. The first robot's rules lost about 54 USD on 10,000 USD in six separate weeks. Commission and overnight fees are left out. Use a demo account, and use the Backtest button.

The full logic in simple words, with test results, is in [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

## Setup

You need Windows, Python 3.11 to 3.13 (64-bit), MetaTrader 5, VS Code with the Python extension, and about 2 GB of free disk space.

**1. Install in VS Code.** Unzip, choose **File > Open Folder**, open the `astra-gold-robot` folder, then **Terminal > New Terminal**:

```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**2. Fill in .env.** Every line is explained inside the file.

```powershell
Copy-Item .env.example .env
```

**3. Start Qdrant (optional).** With Docker Desktop installed:

```powershell
docker compose up -d
```

Without Docker, skip this step. The app then runs Qdrant built in and keeps its data in `data/qdrant`.

**4. Run the app.** The page opens by itself. Stop it with Ctrl+C.

```powershell
.venv\Scripts\python.exe app.py
```

Add `--paper` for a practice account. It plays back real prices recorded by your broker, so it also works at the weekend. MetaTrader 5 must be open. F5 in VS Code works too.

**5. Connect an MT5 demo account.** Open MetaTrader 5, log in to a **demo** account, and click **Algo Trading** in its toolbar so it turns green.
The app uses the open account, or the one in `.env`.

**6. Place test order.** It buys the smallest lot of the symbol on the chart, shows how many milliseconds that took, and closes after 8 seconds.
If the broker refuses, you see the exact MT5 error.

**7. Start robot.** The robot is off after every start of the app, until you press this button. On demo and paper accounts it opens its first group of 3 right away if the market is open, the spread is low enough and there is enough margin, and then goes on group after group.
Otherwise the reason appears at the top and in the Activity log. When the market is closed, Start offers to trade on Paper right away. On a real account the robot always waits for a signal.

## The page

| Part | What it does |
|---|---|
| Market picker | Click the market name to open a small list with live prices, or type to search every symbol of your broker. The star adds a market to your list or removes it. Next to it: live price, change today, buy price and spread. Below: balance, equity and profit or loss in big live numbers. |
| This market / My list | Trade only the market on the chart, or scan every market in your list and take the first valid signal. |
| Chart | 2D with drawing tools, or 3D with Rotate, zoom and Reset. Shows entries, exits and the current P/L line. |
| CIPHER and ORACLE | AI agents for the chart (H1 and M15) and the news. |
| AI Trading (button at the top) | Opens the bold purple, blue and green screen of the second robot, NOVA. After Start AI robot it reads price action and order flow (no indicators), draws a plan and trades it with the drawn entry, stop loss and take profit (or with your own amounts, if you choose that). Tests without the AI lost money, see HOW_IT_WORKS.md. |
| Copy Trading (button at the top) | Opens the screen of the third robot. It shows 20 real top traders with public accounts, their names, results and open trades, AI suggestions with a Buy or Sell button, and copies their new trades to MetaTrader 5. Needs live MT5 prices, not Paper. |
| CHAMPIONS (button at the top) | Opens the screen of the fourth robot. It trades failed auctions and trapped traders on closed M5 candles, only when all needed rules have passed. It has its own paper account, trades, settings, log and backtest. Real money is off. See CHAMPIONS_TEST.md. |
| Risk control (every dashboard) | The account now, the open risk, what is left of the daily limit, and the next trade in view with its calculated lot and the most it can lose. **Risk settings** changes the limits for all robots at once. |
| Buy or Sell buttons | First show lot, entry, stop, target, possible loss and margin. Nothing is sent before you press **Place**. |
| Best signals now | Ranks your list by how strongly the robot's checks agree, with side, entry, stop loss, take profit and lot, for orders you place yourself. The percentage is not a chance of profit. |
| Profit/loss box | Appears and fades again with the live result while a trade is open. |
| Terminal | Prints everything the app does, and the running profit or loss every 2 seconds while a trade is open. |
| Backtest | Replays real past ticks with your current settings. Shows every trade on the broker's candles, the reason it closed, the spread cost, and a CSV download. |
| Memory | Ask about past trades, for example "which strategy works best on Tesla?", or save your own notes. |
| Emergency close all | Stops all robots and closes their trades. Trades you opened stay open. |

## How it trades

It checks every market four times a second. No indicators are used. A speed entry needs six checks: market open, broken 1-hour range, no important news, spread, free slot, speed. On demo and paper accounts it also trades nonstop: it takes the strongest market from Best signals now without waiting for speed. Switch this off under Settings, Advanced (Trade nonstop).
It opens 3 positions together, opens 3 more only while the first 3 are winning, and closes the group at the profit target, the stop, or after 1 hour. Then the next group follows. All of this can be changed in Settings.
How many positions may be open at once, over all robots together, is set in **Risk settings** (9 at first, opened in groups of 3). A group of positions shares one risk, so more positions make each lot smaller.

Safety: every order has a stop loss at the broker, and its lot is calculated from the money you allow to lose. The lot is never raised after a loss. At the daily loss limit no robot opens a trade before tomorrow. You can add a pause after losses under Settings, Advanced.
A real account is refused unless `.env` has both `APP_ENV=live` and `BROKER_MODE=live`, and you must also type LIVE.

## Problems

| Message | What to do |
|---|---|
| Algo Trading is OFF | Click **Algo Trading** in the MT5 toolbar. |
| MT5 error 10018: Market closed | Wait until this market opens, or use Paper. |
| MT5 error 10014: Invalid volume | The broker changed its lot rules. Restart the app, so that it reads them again. |
| Risk control: ... | The shared risk engine refused the order. The text says which limit. See **Risk settings**. |
| MT5 error 10019: Not enough money | Close other trades in MetaTrader 5, or lower the risk in Risk settings. |
| Market closed or view only on a tile | Your broker shows prices but takes no orders now, or never for this symbol. |
| Symbol not found | Your broker does not offer it. Indian stocks, for example, need a broker that lists them. |
| Memory is still starting | The first start downloads the free language model. Trades made meanwhile are saved afterwards. |

## Files

| File | Purpose |
|---|---|
| `app.py` | Starts everything |
| `config.py` | Reads and checks `.env` |
| `mt5_connector.py`, `feeds.py` | MetaTrader 5 connection, all symbols, name matching, practice market |
| `risk.py`, `web/risk.js` | The one risk engine for all robots and manual orders, and its panel |
| `risk_check.py` | Shows the calculation with your broker's real figures. It only reads: `.venv\Scripts\python.exe risk_check.py` |
| `strategy.py`, `trading_math.py` | Settings, entry rules and stop calculation |
| `indicators.py` | Old file, no longer used by any robot |
| `copy_trading.py`, `web/copy.js` | Copy Trading: finds the top traders, reads their positions, copies them |
| `champions_strategy.py`, `champions.py` | CHAMPIONS: the rules, and the robot with its own paper account |
| `champions_backtest.py`, `web/champions.js` | CHAMPIONS: test on past candles, and its screen |
| `robot_engine.py` | The robot: first order, entries, trailing stop, exits, safety |
| `web/crew.js`, `web/orb3d.js` | The five moving helpers and the 3D AI ball |
| `ai_plan.py` | NOVA: price action, zones and the drawn plan |
| `order_flow.py` | Buyers and sellers from ticks and the broker's order book |
| `vector_db.py` | Memory with Qdrant |
| `agents.py`, `claude_ai.py` | CIPHER and ORACLE |
| `backtest.py` | Backtest on real ticks |
| `recorded.py` | Paper mode: practice account on real recorded prices |
| `simulated_mt5.py` | Practice order engine. Its made-up prices are used only by the tests and `app.py --offline` |
| `ui_main.py`, `web/` | Web server and page |
| `test_robot.py`, `test_champions.py`, `test_risk.py` | Tests: `.venv\Scripts\python.exe test_robot.py`, and the same with the other two |
| `docker-compose.yml` | Qdrant server |

Claude can also be used without a key after `ant auth login`   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
AI use through an API key is billed by its provider. Claude Opus 5.6 needs 30-day data retention.
