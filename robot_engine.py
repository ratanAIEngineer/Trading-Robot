"""The robot: trades one symbol or a whole watchlist in small baskets.

Four times per second:
  1. safety   - daily loss limit across all markets
  2. exits    - each market's basket closes at its profit target, loss limit or time limit
  3. entries  - every market that passes all its checks opens a burst of orders

Every order carries a broker-side stop loss. Lot size follows equity and is
never raised to win back a loss. Only trades with the robot's magic number are
ever touched.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import asdict

from config import data_dir
from feeds import FeedError
from strategy import RANGE_BARS, Settings, allowed_side, apply_settings, m1_trend, plan_orders, stop_distance

LIVE_SECONDS = 60
GROUP = 3                 # the AI bot opens this many positions together
ADD_GAP = 4               # seconds before it may add the next group
QUICK_HOLD = 600          # a quick AI trade that goes nowhere is closed after this many seconds for each 1 of profit it aims for ...
QUICK_HOLD_MAX = 7200     # ... but never later than this
PROTECT_AT = 0.3          # "safe" style: at this share of the risk in profit, the stop moves to the entry


FIRST_SECONDS = 30       # how long the first trade is tried once a market is open with a low spread
FIRST_SPREAD_PCT = 15.0  # the first trade accepts a wider spread than a normal signal
MIN_AGREE = 45           # nonstop trading takes a market from "Best signals now" when its checks agree at least this much
ADD_FROM, ADD_TO = 0.15, 0.6   # a winning group gets its second group between these shares of the way to the target


class Market:
    """What the robot knows about one symbol."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.ticks: deque = deque(maxlen=120)
        self.tick: dict | None = None
        self.changed = 0.0
        self.trend, self.atr, self.trend_time = 0, 0.0, 0.0
        self.info: dict | None = None
        self.tradable = True
        self.shut = False                    # prices still move, but the trading session is over
        self.basket: dict | None = None
        self.cooldown_until = 0.0
        self.gates: list[dict] = []
        self.reason, self.spread_ok = "", False
        self.push, self.event = 0.0, ""      # price speed (-1 to 1) and a news event close to now
        self.net, self.baskets = 0.0, 0
        self.change: float | None = None

    def see(self, tick: dict | None) -> None:
        now, old = time.time(), self.tick
        if tick:
            if old and (old["bid"], old["ask"], old["time"]) != (tick["bid"], tick["ask"], tick["time"]):
                self.changed = now
            self.ticks.append((now, (tick["bid"] + tick["ask"]) / 2))
        self.tick = tick

    @property
    def live(self) -> bool:
        return not self.shut and time.time() - self.changed < LIVE_SECONDS

    def session(self, bars: list[dict]) -> None:
        """Outside its trading hours a broker can still send prices, but it makes no candles from them."""
        self.shut = bool(self.tick and bars and self.tick["time"] - bars[-1]["time"] > 600)

    def move(self, seconds: float) -> float:
        now = time.time()
        window = [p for t, p in self.ticks if now - t <= seconds]
        return window[-1] - window[0] if len(window) > 2 else 0.0


def new_stats() -> dict:
    return {"baskets": 0, "wins": 0, "losses": 0, "net": 0.0}


def market_closed(result: dict) -> bool:
    return "market closed" in str(result.get("error", "")).lower() or "10018" in str(result.get("error", ""))


class Robot:
    def __init__(self, conn, chart, news, log, memory=None):
        self.conn, self.chart, self.news, self.log, self.memory = conn, chart, news, log, memory
        self.s = Settings()
        self.markets: dict[str, Market] = {}
        self.retry: dict = {}  # ticket -> when a refused close may be sent again
        self.running = False
        self.bot = "classic"                 # "classic": trades signals. "ai": trades the plan that NOVA draws
        self.planner, self.plan_gates = None, []
        self.quick = {"style": "safe", "profit": 12.0, "loss": 12.0, "positions": 6}  # AI bot: "safe", "plan" or "quick", money per position for quick, most positions at once
        self.results: deque = deque(maxlen=60)  # its finished trades, given to the AI to learn from
        self.state, self.detail = "IDLE", "Press Start"
        self.focus = ""                      # symbol on the chart, traded alone in "single" scope
        self.next_group = 0.0                # nonstop trading opens the next group from this time on
        self.first = 0.0                     # until this time the first order after Start is tried, without a signal
        self.stages: deque = deque(maxlen=30)  # recent states, so the screen can show even very short ones
        self.problem: dict | None = None     # last order the broker refused
        self.context: dict[int, dict] = {}   # ticket -> why it was opened and closed, for the trade journal
        self.lock = threading.RLock()
        self.stats = new_stats()
        self.losses_in_row = 0
        self.pause_until = 0.0
        self.day: dict = {}
        self.login = None
        self._warned: dict[str, float] = {}
        self._stop = threading.Event()

    # ------------------------------------------------------------ control
    def update(self, changes: dict) -> None:
        with self.lock:
            if "magic" in changes and str(changes["magic"]) != str(self.s.magic) and any(m.basket for m in self.markets.values()):
                raise ValueError("Close the robot's trades before changing the magic number")
            apply_settings(self.s, changes)

    def _stage(self, name: str, detail: str, symbol: str = "") -> None:
        if name != self.state or symbol:
            self.stages.append({"id": time.time_ns(), "name": name, "symbol": symbol, "text": detail})
        self.state, self.detail = name, detail

    def _refused(self, symbol: str, text: str) -> None:
        self.problem = {"time": time.time(), "text": f"{symbol}: {text}"}

    def settings(self) -> dict:
        return asdict(self.s)

    def set_markets(self, symbols: list[str]) -> None:
        with self.lock:
            for name, m in self.markets.items():
                if m.basket and name not in symbols:
                    raise ValueError(f"Close the {name} trades before removing it")
            self.markets = {name: self.markets.get(name) or Market(name) for name in symbols}

    def reset(self, conn) -> None:
        with self.lock:
            self.conn, self.markets, self.day = conn, {}, {}
            self.stats = new_stats()
            self.pause_until, self.losses_in_row, self.problem, self.context = 0.0, 0, None, {}

    def start(self, bot: str = "classic") -> None:
        with self.lock:
            if not self.conn.connected:
                raise ValueError("Not connected to a market")
            if not self.markets:
                raise ValueError("Add at least one market first")
            if not self.conn.algo_allowed():
                raise ValueError("Algo Trading is OFF in MetaTrader 5. Click the 'Algo Trading' button in the MT5 toolbar so it turns green.")
            acct = self.conn.account()
            self._load_day(acct)
            self.login = acct["login"]
            if self.day.get("locked"):
                raise ValueError("Daily loss limit was hit. The robot is locked until tomorrow.")
            self.running, self.losses_in_row, self.pause_until, self.problem = True, 0, 0.0, None
            self.bot, self.plan_gates, self.next_group = bot, [], 0.0
            self.first = 0.0 if acct["is_real"] or bot != "classic" else time.time() + FIRST_SECONDS  # practice accounts only
            self._stage("SCANNING", "Checking the market")
            self.log("INFO", f"Robot started: {'AI Trading' if bot == 'ai' else 'Copy Trading' if bot == 'copy' else self.s.mode} mode, " + ("top traders" if bot == "copy" else f"only {self.focus}" if self.s.scope == "single" or bot == "ai" else f"watchlist of {len(self.markets)}")
                     + f", up to {self.s.burst} positions per symbol and {self.s.max_total} in total, "
                     + (f"{self.s.lot} lot" if self.s.lot_mode == "fixed" and not self.conn.guard else "your fixed lot" if self.s.lot_mode == "fixed" else f"risk {self.s.risk_pct}% for each trade"))

    def stop(self, why: str = "stopped by you") -> None:
        with self.lock:
            if self.running:
                self.log("INFO", f"Robot {why}")
            self.running = False
            self._stage("IDLE", why)

    def close(self, positions: list[dict], why: str) -> list[dict]:
        results = []
        for p in positions:
            if time.time() < self.retry.get(p["ticket"], 0):  # the broker said no a moment ago: do not flood it with the same order
                results.append({"ok": False, "ticket": p["ticket"], "error": "waiting to try again"})
                continue
            r = {**self.conn.close_position(p["ticket"], reason=why), "ticket": p["ticket"]}
            results.append(r)
            if r["ok"]:
                self.context.setdefault(p["ticket"], {})["exit"] = why
                self.log("CLOSE", f"#{p['ticket']} CLOSE {p['side']} {p['volume']} {p['symbol']} @ {r['price']} {r['profit']:+.2f}, reason: {why}")
            elif market_closed(r):
                self.retry[p["ticket"]] = time.time() + 30
                self._warn(f"shut{p['ticket']}", f"#{p['ticket']} {p['symbol']} cannot be closed now, because its market is closed. It closes by itself when the market opens.", 1800)
            else:
                self.retry[p["ticket"]] = time.time() + 5
                self._warn(f"close{p['ticket']}", f"#{p['ticket']} {p['symbol']} did not close: {r['error']}. Trying again every 5 seconds.")
        return results

    def close_all(self, why: str) -> list[dict]:
        with self.lock:
            self.retry.clear()  # you asked for it, so try at once
            return self.close(self.conn.positions(self.s.magic), why)

    # ------------------------------------------------------------ loop
    def run_forever(self) -> None:
        while not self._stop.is_set():
            began = time.time()
            try:
                with self.lock:
                    self.step()
            except FeedError as exc:
                self._warn("feed", f"Waiting for MT5: {exc}")
            except Exception as exc:
                self._warn("crash", f"Cycle error {type(exc).__name__}: {exc}")
            self._stop.wait(max(0.03, 0.25 - (time.time() - began)))

    def shutdown(self) -> None:
        self._stop.set()

    def _warn(self, key: str, text: str, every: float = 60.0) -> None:
        if time.time() - self._warned.get(key, 0) > every:
            self._warned[key] = time.time()
            self.log("WARN", text)

    def step(self) -> None:
        conn = self.conn
        if not conn.connected:
            if self.running:
                self._stage("PAUSED", "Connection lost, waiting")
            return
        positions = conn.positions(self.s.magic)
        by_symbol: dict[str, list[dict]] = {}
        for p in positions:
            by_symbol.setdefault(p["symbol"], []).append(p)
        for name in by_symbol:  # trades left from before a restart
            if name not in self.markets:
                self.markets[name] = Market(name)
        if self.running or positions or any(m.basket for m in self.markets.values()):  # exits continue after Stop
            acct = conn.account()
            if acct is None:
                return
            if self.running and acct["login"] != self.login:
                return self.stop("stopped because the MT5 account changed")
            if self._safety(acct):
                return

        for m in self.markets.values():
            m.see(conn.tick(m.symbol))
            self._exits(m, by_symbol.get(m.symbol, []))
        used = len(positions)
        ready = [] if self.bot != "classic" else [(m, self._check(m, used)) for m in self.markets.values()]
        if self.running and self.bot != "classic":
            self._follow_plan(used)
            self._describe()
        elif self.running:
            if self.s.scope == "single":
                ready = [(m, side) for m, side in ready if m.symbol == self.focus]
            if self.first:
                used += self._first_order([m for m, _ in ready], used)
            for m, side in ready:
                if side and not m.basket:
                    used += self._enter(m, side, "fast momentum" if self.s.mode == "fast" else "careful AI", m.reason, self.s.max_total - used)
            if self.s.nonstop and not acct["is_real"] and not self.first:
                self._keep_going([m for m, _ in ready], used)
            self._describe()
        if not self.running and self.state != "LOCKED":
            self._describe_off()

    def _describe_off(self) -> None:
        """The robot is off. Trades that are still open keep their stop, target and time limit."""
        held = [m for m in self.markets.values() if m.basket]
        text = "The robot is OFF, so it opens no trades. Press Start"
        if held:
            shut = [m.symbol for m in held if m.basket.get("shut")]
            text += f". {sum(len(m.basket['tickets']) for m in held)} older still open in {', '.join(m.symbol for m in held[:3])}" + (f", {shut[0]} closes when its market opens" if shut else "")
        self._stage("IDLE", text)

    def _describe(self) -> None:
        now, live = time.time(), sum(1 for m in self.markets.values() if m.live)
        held = [m for m in self.markets.values() if m.basket and not m.basket.get("shut")]
        if held:
            count, total = sum(len(m.basket["tickets"]) for m in held), sum(m.basket.get("floating", 0) for m in held)
            self._stage("MANAGING", f"{count} of {self.s.max_total} positions open in {', '.join(m.symbol for m in held[:3])}, {total:+.2f}")
        elif self.pause_until > now:
            self._stage("PAUSED", f"Losing streak, trading again in {(self.pause_until - now) / 60:.0f} min")
        elif not live:
            self._stage("WAITING", "All markets are closed. Trading begins by itself when they open")
        elif self.bot == "ai":
            missing = [f"{g['name'].lower()} ({g['text']})" for g in self.plan_gates if not g["ok"]]
            self._stage("SCANNING", f"{self.focus} is waiting for: {', '.join(missing[:2])}" if missing else f"Reading the {self.focus} chart")
        elif self.s.scope == "single":
            m = self.markets.get(self.focus)
            missing = [f"{g['name'].lower()} ({g['text']})" for g in m.gates if not g["ok"]] if m else []
            self._stage("SCANNING", f"{self.focus} is waiting for: {', '.join(missing[:3])}" if missing else f"Watching {self.focus}")
        else:
            cheap = sum(1 for m in self.markets.values() if m.live and m.tradable and m.spread_ok)
            self._stage("SCANNING", f"Watching {live} live markets for a signal" if cheap else f"{live} markets are live, but the spread (the broker's cost) is too high in all of them now. Trades open by themselves when it falls")

    # ------------------------------------------------------------ safety
    def _load_day(self, acct: dict | None) -> None:
        if acct is None:
            raise ValueError("Account information is not available")
        key = f"{acct['server']}:{acct['login']}:{time.strftime('%Y-%m-%d')}"
        if self.day.get("key") == key:
            return
        saved = {}
        if not acct["simulated"]:
            try:
                saved = json.loads((data_dir() / "robot_state.json").read_text())
            except (OSError, ValueError):
                pass
        self.day = saved if saved.get("key") == key else {"key": key, "equity": acct["equity"], "locked": False}
        self._save_day(acct)

    def _save_day(self, acct: dict) -> None:
        if not acct["simulated"]:
            (data_dir() / "robot_state.json").write_text(json.dumps(self.day))

    def _safety(self, acct: dict) -> bool:
        self._load_day(acct)
        floor = self.day["equity"] * (1 - self.s.daily_loss_pct / 100)
        book = self.conn.guard.book(self.conn) if self.conn.guard else None
        if acct["equity"] > floor and not (book and book["locked"]) and not (self.day["locked"] and self.running):
            return False
        if not self.day["locked"]:
            self.day["locked"] = True
            self._save_day(acct)
            self.log("ERROR", f"DAILY LOSS LIMIT of {self.s.daily_loss_pct}% reached, equity {acct['equity']:.2f}. Closing all trades of this robot.")
        self.close_all("daily loss limit")
        self.running = False
        self._stage("LOCKED", "Daily loss limit hit, locked until tomorrow")
        return True

    # ------------------------------------------------------------ exits
    def _exits(self, m: Market, positions: list[dict]) -> None:
        if not positions:
            if m.basket:
                self._settle(m)
            return
        if m.basket is None:
            risk = sum(abs(min(0.0, self.conn.money(p["symbol"], p["side"], p["volume"], p["price_open"], p["sl"]) or 0.0))
                       for p in positions if p["sl"])
            m.basket = {"side": positions[0]["side"], "tickets": [p["ticket"] for p in positions], "opened": time.time(),
                        "risk": risk, "target": None if self.s.tp_points or all(p["tp"] for p in positions) else max(0.01, risk * self.s.tp_ratio)}
            self.log("INFO", f"Managing {len(positions)} {m.symbol} robot trades that were already open")
            if all(p["sl"] for p in positions) and not self.s.sl_points:
                self._fast_exit(m.basket, risk / self.s.sl_atr)
        b = m.basket
        floating = sum(p["profit"] + p["swap"] for p in positions)
        b["floating"] = round(floating, 2)
        gone = [t for t in set(b["tickets"]) - {p["ticket"] for p in positions} if "exit" not in self.context.get(t, {})]
        if gone:  # the broker closed some of them, the others are still open
            self._closed_by_broker([d for d in self.conn.history(24) if d["ticket"] in gone])
        self._trail(m, positions)
        self._protect(m, positions)
        candle = b.get("candle") if self.s.quick_profit else None   # what one usual M1 candle is worth for this group
        if candle and floating >= candle * self.s.quick_profit:
            why = "fast profit"
        elif candle and self.s.quick_loss and floating <= -candle * self.s.quick_loss:
            why = "fast loss cut"
        elif candle and time.time() - b["opened"] >= self.s.quick_hold_sec:
            why = "time limit"
        elif b["target"] is not None and floating >= b["target"]:
            why = "profit target"
        elif b["risk"] and floating <= -b["risk"]:
            why = "loss limit"
        elif time.time() - b["opened"] >= b.get("hold", self.s.max_hold_sec):
            why = "time limit"
        else:
            return
        if all(time.time() < self.retry.get(p["ticket"], 0) for p in positions):
            return  # the broker refused a moment ago, the next try comes soon
        if not b.get("shut"):
            self._stage("CLOSING", f"{m.symbol}: {why}", m.symbol)
        results = self.close(positions, why)
        b["shut"] = any(market_closed(r) for r in results)
        if all(r["ok"] for r in results):
            self._settle(m)

    def _fast_exit(self, basket: dict, candle: float) -> None:
        """Nonstop groups on practice accounts take a small profit at once and cut a loss early. The stop at the broker stays where it is."""
        acct = self.conn.account()
        if self.bot == "classic" and self.s.nonstop and acct and not acct["is_real"] and candle > 0:
            basket["candle"] = basket.get("candle", 0.0) + candle

    def _trail(self, m: Market, positions: list[dict]) -> None:
        """Move the stop behind the price once a trade is far enough in profit."""
        info = m.info or self.conn.symbol_info(m.symbol)
        if not self.s.trail_points or not info:
            return
        distance = max(self.s.trail_points, info["stops_level"] + 2) * info["point"]
        for p in positions:
            sign = 1 if p["side"] == "BUY" else -1
            stop = round(p["price_current"] - sign * distance, info["digits"])
            if (p["price_current"] - p["price_open"]) * sign < distance or (p["sl"] and (stop - p["sl"]) * sign < distance * 0.1):
                continue
            r = self.conn.modify_sl_tp(p["ticket"], stop, p["tp"])
            if r["ok"]:
                self.context.setdefault(p["ticket"], {})["trailed"] = True
                self.log("INFO", f"#{p['ticket']} {p['symbol']} trailing stop moved to {stop}")
            else:
                self._warn(f"trail{p['ticket']}", f"#{p['ticket']} trailing stop not moved: {r['error']}")

    def _protect(self, m: Market, positions: list[dict]) -> None:
        """Fast profit: once a trade has won PROTECT_AT of its risk, its stop goes to the entry, so it can hardly lose any more."""
        info, b = m.info or self.conn.symbol_info(m.symbol), m.basket
        if not b or not b.get("protect") or not info:
            return
        for p in positions:
            sign, risk = 1 if p["side"] == "BUY" else -1, b["protect"]
            stop = round(p["price_open"] + sign * risk * 0.02, info["digits"])
            least = (info["stops_level"] + 2) * info["point"]
            if (p["price_current"] - p["price_open"]) * sign < max(risk * PROTECT_AT, least + risk * 0.02) or p["sl"] and (p["sl"] - p["price_open"]) * sign >= 0:
                continue
            if time.time() < self.retry.get(("stop", p["ticket"]), 0):
                continue
            r = self.conn.modify_sl_tp(p["ticket"], stop, p["tp"])
            self.retry["stop", p["ticket"]] = time.time() + 5
            if r["ok"]:
                self.context.setdefault(p["ticket"], {})["trailed"] = True
                self.log("INFO", f"#{p['ticket']} {p['symbol']} is in profit, stop moved to the entry at {stop}")
            else:
                self._warn(f"protect{p['ticket']}", f"#{p['ticket']} stop not moved to the entry: {r['error']}")

    def _closed_by_broker(self, deals: list[dict]) -> None:
        for d in deals:
            c = self.context.setdefault(d["ticket"], {})
            if "exit" not in c:
                c["exit"] = "trailing stop" if c.get("trailed") else "take profit" if d["profit"] > 0 else "stop loss"
                self.log("CLOSE", f"#{d['ticket']} CLOSE {d['side']} {d['volume']} {d['symbol']} @ {d['price_close']} {d['profit']:+.2f}, reason: {c['exit']} at the broker")

    def _settle(self, m: Market) -> None:
        """Book the finished basket from the real deal history (includes commission)."""
        b = m.basket
        deals = [d for d in self.conn.history(24) if d["ticket"] in b["tickets"]]
        # MT5 can take a moment to publish closing deals; try again next cycle
        first_try = b.setdefault("settling", time.time())
        if len(deals) < len(b["tickets"]) and time.time() - first_try < 4:
            return
        m.basket = None
        self._closed_by_broker(deals)
        net = sum(d["profit"] for d in deals)
        m.net, m.baskets = round(m.net + net, 2), m.baskets + 1
        st = self.stats
        st["baskets"] += 1
        st["net"] = round(st["net"] + net, 2)
        st["wins" if net > 0 else "losses"] += 1
        self.losses_in_row = 0 if net > 0 else self.losses_in_row + 1
        self.log("RESULT", f"{m.symbol} {b['side']} basket {net:+.2f} in {time.time() - b['opened']:.1f}s")
        self._stage("DONE", f"{m.symbol} {net:+.2f}", m.symbol)
        if self.bot == "ai":
            self.results.append({**b.get("note", {"symbol": m.symbol, "side": b["side"]}), "result": round(net, 2), "seconds": round(time.time() - b["opened"])})
            if self.losses_in_row >= 2 and self.planner:
                self.planner.learned()
        m.cooldown_until = time.time() + self.s.cooldown_sec
        if self.s.pause_min and self.losses_in_row >= self.s.max_losses:
            self.pause_until = time.time() + self.s.pause_min * 60
            self.log("WARN", f"{self.losses_in_row} losing baskets in a row. Pausing {self.s.pause_min} minutes.")
            self.losses_in_row = 0

    # ------------------------------------------------------------ signals for manual trading
    def signals(self) -> list[dict]:
        """Every tradable market with a side, entry, stop and target, strongest agreement first.

        The percentage says how much the checks agree right now. It is not a chance of profit.
        """
        s, out = self.s, []
        for m in list(self.markets.values()):
            info, tick = m.info, m.tick
            if not info or not tick or not m.atr or not m.tradable:
                continue
            chart, news = self.chart.view_for(m.symbol), self.news.view_for(m.symbol)
            sign = {"BUY": 1, "SELL": -1}
            votes = [("broken 1-hour range", 30 * m.trend), ("H1/M15 chart", 30 * sign.get(chart["bias"], 0) * chart["confidence"] / 100),
                     ("price speed", 15 * m.push), ("news", 15 * sign.get(news["bias"], 0) * news["confidence"] / 100)]
            total = sum(v for _, v in votes)
            if not total:
                continue
            way = 1 if total > 0 else -1
            price = tick["ask"] if way > 0 else tick["bid"]
            least = (info["stops_level"] + 2) * info["point"]
            away = stop_distance(s, m.atr, tick["spread_price"], least, info["point"])
            goal = max(s.tp_points * info["point"], least) if s.tp_points else max(away * s.tp_ratio, least)
            out.append({
                "symbol": m.symbol, "name": info.get("description", ""), "side": "BUY" if way > 0 else "SELL",
                "percent": round(abs(total) + (10 if m.spread_ok else 0)), "live": m.live, "digits": info["digits"],
                "entry": round(price, info["digits"]), "sl": round(price - way * away, info["digits"]), "tp": round(price + way * goal, info["digits"]),
                "lot": min(info["volume_max"], max(info["volume_min"], s.lot)),
                "agree": [n for n, v in votes if v * way > 0] + (["low spread"] if m.spread_ok else []),
                "against": [n for n, v in votes if v * way < 0] + ([] if m.spread_ok else ["wide spread"]) + ([f"news soon: {m.event}"] if m.event else []),
            })
        return sorted(out, key=lambda x: (not x["live"], -x["percent"], x["symbol"]))

    # ------------------------------------------------------------ entries
    def _refresh_trend(self, m: Market) -> None:
        if time.time() - m.trend_time > 5:
            bars = self.conn.rates(m.symbol, "M1", 400)
            m.session(bars)
            bars = bars[:-1]
            m.trend, m.atr = m1_trend(bars)[-1] if len(bars) > RANGE_BARS else (0, 0.0)
            m.info, m.tradable = self.conn.symbol_info(m.symbol), self.conn.tradable(m.symbol)
            m.change = self.conn.daily_change_pct(m.symbol)
            m.trend_time = time.time()

    def _check(self, m: Market, used: int) -> str | None:
        """Fill m.gates and return the side to trade when every check passes."""
        s, tick, now = self.s, m.tick, time.time()
        if not tick:
            m.gates = [{"name": "MARKET", "ok": False, "text": "no price"}]
            return None
        self._refresh_trend(m)
        view, news = self.chart.view_for(m.symbol), self.news.view_for(m.symbol)
        side, side_text = allowed_side(s, m.trend, view["bias"], view["confidence"])
        event = self.news.blackout(m.symbol, s.news_minutes) if s.news_minutes else ""
        opposed = side and news["bias"] not in ("NEUTRAL", side) and news["confidence"] >= max(70, s.min_confidence)
        spread_pct = tick["spread_price"] / m.atr * 100 if m.atr else 999
        too_wide = s.max_spread_points and tick["spread_points"] > s.max_spread_points
        move, need = m.move(s.momentum_sec), s.momentum_atr * m.atr
        power = round(abs(move) / need * 100) if need else 0
        wait = max(m.cooldown_until, self.pause_until) - now
        checks = [
            ("MARKET", m.tradable and m.live, "broker blocks trading" if not m.tradable else "live" if m.live else "closed"),
            ("TREND", side, side_text),
            ("NEWS", not event and not opposed, event or (f"opposes: {news['bias']}" if opposed else "clear")),
            ("SPREAD", spread_pct <= s.max_spread_pct and not too_wide,
             f"{tick['spread_points']:.0f} points, max {s.max_spread_points}" if too_wide else f"{spread_pct:.0f}% of {s.max_spread_pct:.0f}%" if m.atr else "loading"),
            ("SLOT", not m.basket and wait <= 0 and used < s.max_total,
             "in trade" if m.basket else f"wait {wait:.0f}s" if wait > 0 else f"{used}/{s.max_total} used"),
            ("MOMENTUM", power >= 100 and side == ("BUY" if move > 0 else "SELL"), f"{'up' if move >= 0 else 'down'} {power}%"),
        ]
        m.push, m.event = max(-1.0, min(1.0, move / need)) if need else 0.0, event
        m.spread_ok = bool(m.atr) and not too_wide and spread_pct <= max(FIRST_SPREAD_PCT, s.max_spread_pct)
        m.gates = [{"name": n, "ok": bool(ok), "text": text} for n, ok, text in checks]
        m.reason = f"{side_text}, price moved {power}% of the needed speed, spread {spread_pct:.0f}% of the usual M1 candle"
        return side if all(g["ok"] for g in m.gates) else None

    def _first_order(self, markets: list[Market], used: int) -> int:
        """After Start: trade the chart symbol, or the first market that is open with an acceptable spread."""
        why, tries = "", 0
        if any(m.tradable for m in markets) and not any(m.tradable and m.live and m.spread_ok for m in markets):
            self.first = time.time() + FIRST_SECONDS  # closed, or just opened with a wide spread: keep waiting
        for m in sorted(markets, key=lambda m: m.symbol != self.focus):
            gates = {g["name"]: g for g in m.gates}
            bad = "prices are loading" if not gates else next(
                (f"{n.lower()}: {gates[n]['text']}" for n in ("MARKET", "SPREAD", "SLOT") if not (m.spread_ok if n == "SPREAD" else gates[n]["ok"])), "")
            if bad:
                why = why or f"{m.symbol} {bad}"
                continue
            opened = self._enter(m, "SELL" if m.trend < 0 else "BUY", "start entry",
                                 "first order after Start, to the side where the price left its 1-hour range", self.s.max_total - used)
            if opened:
                self.first, self.problem = 0.0, None
                return opened
            why, tries = self.problem["text"] if self.problem else why, tries + 1
            if tries == 3:
                break
        why = why or "no market in the list"
        if tries == 3 or time.time() > self.first:
            self.first = 0.0
            self.log("WARN", f"No first order: {why}. The robot keeps scanning.")
            self._refused("First order", why)
        else:
            self._refused("Trying to open the first order", why)
        return 0

    def _keep_going(self, markets: list[Market], used: int) -> int:
        """Practice accounts: group after group. A winning group gets one second group, then the best market without a trade is opened.

        A losing group never gets more positions, and the lot never grows after a loss. The risk engine still checks every group."""
        now, s = time.time(), self.s
        if now < self.next_group or used >= s.max_total or self.pause_until > now:
            return 0
        if s.scope == "single":
            markets = [m for m in markets if m.symbol == self.focus]
        for m in markets:
            b = m.basket
            if not b or "levels" not in b or "settling" in b or b.get("added") or b.get("floating", 0) <= 0:
                continue
            sl, tp = b["levels"]
            way = 1 if b["side"] == "BUY" else -1
            price = m.tick["ask"] if way > 0 else m.tick["bid"]
            done = (price - b["fill"]) * way / (abs(tp - b["fill"]) or 1)
            if not (m.live and m.tradable and m.spread_ok) or m.event or m.trend == -way or not ADD_FROM <= done <= ADD_TO:
                continue
            opened = self._enter(m, b["side"], "second group", f"the first group is winning, {done * 100:.0f}% of the way to its target", s.max_total - used,
                                 {"sl": sl, "tp": tp, "hold": b.get("hold", s.max_hold_sec)})
            self.next_group = now + ADD_GAP
            if opened:
                b["added"] = True
                return opened
        keep = s.burst if s.max_total >= 2 * s.burst else 0      # room for one second group
        if used + keep >= s.max_total:
            return 0
        by_name = {m.symbol: m for m in markets}
        for x in self.signals():
            m = by_name.get(x["symbol"])
            if not m or m.basket or not m.live or not m.spread_ok or m.event or m.cooldown_until > now or x["percent"] < MIN_AGREE:
                continue
            opened = self._enter(m, x["side"], "nonstop", f"best signal now, {x['percent']}% agreement: {', '.join(x['agree'])}", s.max_total - keep - used)
            self.next_group = now + ADD_GAP
            return opened
        return 0

    def _quick_lot(self, m: Market) -> float:
        return min(m.info["volume_max"], max(m.info["volume_min"], self.s.lot))

    def _quick_levels(self, m: Market, way: int, price: float) -> tuple[float, float, float]:
        """(stop, target, target distance) so that one trade wins or loses the chosen amount of money."""
        lot = self._quick_lot(m)
        step = price * 0.001
        value = abs(self.conn.money(m.symbol, "BUY", 1.0, price, price + step) or 0.0) / step * lot
        if not value:
            return 0.0, 0.0, 0.0
        least = (m.info["stops_level"] + 2) * m.info["point"]
        win, lose = max(self.quick["profit"] / value, least), max(self.quick["loss"] / value, least)
        return round(price - way * lose, m.info["digits"]), round(price + way * win, m.info["digits"]), win

    @property
    def plan_need(self) -> int:
        """How sure the AI must be. Quick trades need a little less, because the order flow must agree as well."""
        return self.s.min_confidence - (5 if self.quick["style"] == "quick" else 0)

    def _follow_plan(self, used: int) -> int:
        """AI Trading. "quick": small trades again and again in the plan's direction while the order flow agrees.
        "safe": the same as "plan", but the planner draws the target at half the way, and the stop moves to the entry early.
        "plan": one basket per drawing, with exactly the drawn stop and target. The price must reach the drawn entry,
        a candle must turn there in the plan's direction, and the target must still be about as far away as the stop.

        A basket starts with up to GROUP positions. The next group follows only while every check still passes
        and the price has moved in the trade's favour: a losing basket is never made bigger."""
        m, plan, s, now = self.markets.get(self.focus), self.planner.current() if self.planner else None, self.s, time.time()
        if m and now - m.trend_time > 5:
            m.info, m.tradable, m.trend_time = self.conn.symbol_info(m.symbol), self.conn.tradable(m.symbol), now
        if not m or not m.tick or not m.info or not plan:
            self.plan_gates = [{"name": "PLAN", "ok": False, "text": "NOVA is drawing"}]
            return 0
        quick, tick, way = self.quick["style"] == "quick", m.tick, 1 if plan["side"] == "BUY" else -1
        price, risk = tick["ask"] if way > 0 else tick["bid"], abs(plan["entry"] - plan["sl"])
        event = self.news.blackout(m.symbol, s.news_minutes) if s.news_minutes else ""
        wait, alive = max(m.cooldown_until, self.pause_until) - now, plan["status"] in ("WAITING", "ACTIVE")
        flow = self.planner.flow.current(m.symbol)
        push = (flow["now"]["buy"] if way > 0 else 100 - flow["now"]["buy"]) if flow else 0
        need = 55 + min(15, 5 * self.losses_in_row)  # after losses it asks for a clearer push
        b, count = m.basket, len(m.basket["tickets"]) if m.basket else 0
        better = bool(b) and "first" in b and "settling" not in b and b["side"] == plan["side"] and (price - b["first"]) * way > 0
        add = better and count < s.max_total and now - b["last"] >= ADD_GAP
        slot = "free" if not b else f"{count} of {s.max_total} opened" + ("" if count >= s.max_total or better else ", more when it is winning")
        if quick:
            sl, tp, room = self._quick_levels(m, way, price)
            entry = ("ENTRY", (price - plan["sl"]) * way > 0 and (plan["tp"] - price) * way > min(room, risk * 0.5), "inside the plan" if (price - plan["sl"]) * way > 0 and (plan["tp"] - price) * way > min(room, risk * 0.5) else "outside the plan")
            limit = 35
        else:
            sl, tp, room = plan["sl"], plan["tp"], risk
            line, turned, lose = plan.get("drawn", plan["entry"]), bool(plan.get("turn")), (price - plan["sl"]) * way
            risk = abs(line - plan["sl"])
            near = (price - line) * way <= risk * 0.35 and lose > risk * 0.5 and (plan["tp"] - price) * way >= lose * (0.45 if plan.get("half") else 0.9)
            entry = ("ENTRY", near and (add or (turned and not plan["traded"])),
                     "already traded" if plan["traded"] and not b else f"price must reach {line}" if plan["status"] == "WAITING" and not turned
                     else f"a candle must turn at {line}" if not turned else f"at {line}" if near else f"price is too far from {line}")
            limit = 10
        share = tick["spread_price"] / room * 100 if room else 999
        checks = [
            ("MARKET", m.tradable and m.live, "broker blocks trading" if not m.tradable else "live" if m.live else "closed"),
            ("PLAN", alive and plan["confidence"] >= self.plan_need, f"{plan['side']} {plan['confidence']}%, needs {self.plan_need}%" if alive else plan["status"].lower()),
            entry,
            ("FLOW", push >= need and flow and flow["now"]["moves"] >= 4, f"{'buyers' if way > 0 else 'sellers'} {push}%, needs {need}%" if flow else "loading"),
            ("COST", share <= limit, f"spread is {share:.0f}% of the {'profit' if quick else 'stop'}, max {limit}%"),
            ("NEWS", not event, event or "clear"),
            ("SLOT", (add or not b) and wait <= 0 and used < s.max_total, f"wait {wait:.0f}s" if wait > 0 and not b else slot),
        ]
        self.plan_gates = [{"name": n, "ok": bool(ok), "text": text} for n, ok, text in checks]
        if not all(g["ok"] for g in self.plan_gates):
            return 0
        why = f"{plan['side']} plan {plan['confidence']}% ({plan['source']}), {'buyers' if way > 0 else 'sellers'} push {push}%"
        opened = self._enter(m, plan["side"], "AI quick" if quick else "AI plan", why, s.max_total - max(used, count),
                             {"sl": sl, "tp": tp, "hold": min(QUICK_HOLD_MAX, max(QUICK_HOLD, QUICK_HOLD * self.quick["profit"])) if quick else plan["hold"],
                              **({"most": self._quick_lot(m)} if quick else {})})   # with your own amounts the lot follows from them, the risk engine can only refuse it
        if opened:
            plan["traded"] += opened
            if not quick and not b and m.basket.get("fill"):  # from now on the chart shows the real entry
                plan["drawn"], plan["entry"] = plan["entry"], m.basket["fill"]
                plan["ratio"] = round(abs(plan["tp"] - plan["entry"]) / abs(plan["entry"] - plan["sl"]), 2)
            if self.quick["style"] == "safe" and not b:
                m.basket["protect"] = abs(price - sl)
            m.basket.setdefault("first", price)
            m.basket["last"] = time.time()
            if not b:
                m.basket["note"] = {"symbol": m.symbol, "side": plan["side"], "flow": push, "book": flow["book"]["buy"] if flow.get("book") else None, "confidence": plan["confidence"]}
        return opened

    def _enter(self, m: Market, side: str, strategy: str, reason: str, slots: int, plan: dict | None = None) -> int:
        """Open one basket. Returns how many positions were opened."""
        s, info, tick, acct = self.s, m.info, m.tick, self.conn.account()
        if not info or not acct:
            return 0
        began, sign = time.time(), 1 if side == "BUY" else -1
        price, least = tick["ask"] if sign > 0 else tick["bid"], (info["stops_level"] + 2) * info["point"]
        distance = stop_distance(s, m.atr, tick["spread_price"], least, info["point"])
        sl = round(price - sign * distance, info["digits"])
        # the target is kept at the broker as well, so the profit is also taken when this app is closed
        tp = round(price + sign * max(s.tp_points * info["point"] or distance * s.tp_ratio, least), info["digits"])
        if plan:
            sl, tp = plan["sl"], plan["tp"]
        loss = -(self.conn.money(m.symbol, side, 1.0, price, sl) or 0.0)
        margin = self.conn.margin_for(m.symbol, side, 1.0, price) or 0.0
        if self.conn.guard:      # in the app the lot always comes from the risk engine
            deal = self.conn.guard.size(self.conn, m.symbol, side, sl, tp, magic=s.magic, count=max(1, min(s.burst, slots)), most=(plan or {}).get("most"), fee=(plan or {}).get("fee", 0.0), goal=True)
            count, lot, problem = (deal["count"], deal["lot"], deal["why"]) if slots > 0 else (0, 0.0, "position limit reached")
        else:                    # tests with a practice connector only. The MetaTrader 5 connector refuses every order without the engine
            count, lot, problem = plan_orders(s, acct["equity"], acct["margin"], loss, margin,
                                              info["volume_step"], info["volume_min"], info["volume_max"], slots)
        if problem:
            if problem != "position limit reached":
                m.cooldown_until = time.time() + 10
                self._warn(f"size{m.symbol}", f"{m.symbol} entry skipped: {problem}")
                self._refused(m.symbol, problem)
            return 0
        self._stage("SIGNAL FOUND", f"{side} {m.symbol}: {reason}", m.symbol)
        self.log("SIGNAL", f"{side} {m.symbol}: {reason}")
        kind = "paper" if acct["simulated"] else "real" if acct["is_real"] else "demo"
        if self.memory:
            self.log("MEMORY", self.memory.recall(m.symbol, side, kind) or "The memory is still starting, past trades were not checked")
        self._stage("OPENING", f"{count} x {lot} {side} {m.symbol}", m.symbol)
        view, tickets, fill = self.chart.view_for(m.symbol), [], 0.0
        for i in range(count):
            r = self.conn.open_market(m.symbol, side, lot, sl=sl, tp=tp, magic=s.magic, comment=f"{ {'ai': 'NOVA', 'copy': 'COPY', 'champions': 'CHAMPIONS'}.get(self.bot, 'ASTRA')} {i + 1}/{count}")
            if not r["ok"]:
                self.log("ERROR", f"{m.symbol} {side} {lot} order rejected: {r['error']}")
                self._refused(m.symbol, r["error"])
                break
            tickets.append(r["ticket"])
            fill = fill or r["price"]
            self.context[r["ticket"]] = {"strategy": strategy, "name": info.get("description", ""),
                                         "chart": reason if self.bot != "classic" else f"1-hour range broken {'up' if m.trend > 0 else 'down' if m.trend < 0 else 'nowhere'}, usual M1 candle {m.atr:.{info['digits']}f}, "
                                                  f"spread {tick['spread_points']:.0f} points, H1/M15 view {view['bias']} {view['confidence']}%"}
            self.log("ORDER", f"#{r['ticket']} OPEN {side} {r['volume']} {m.symbol} @ {r['price']} SL {sl} TP {tp or 'basket'}, can lose {loss * r['volume']:.2f}, reason: {reason}")
        while len(self.context) > 3000:
            self.context.pop(next(iter(self.context)))
        if not tickets:
            m.cooldown_until = time.time() + 30
            return 0
        risk = loss * lot * len(tickets)
        if m.basket:  # one more group for the same basket
            m.basket["tickets"] += tickets
            m.basket["risk"] += risk
            if m.basket.get("target") is not None:
                m.basket["target"] += max(0.0, self.conn.money(m.symbol, side, lot * len(tickets), fill, tp) or 0.0)
        else:
            m.basket = {"side": side, "tickets": tickets, "opened": time.time(), "risk": risk, "target": None if plan and tp or s.tp_points else risk * s.tp_ratio, "floating": 0.0, "fill": fill}
            if not plan:
                m.basket["levels"] = (sl, tp)
        if plan:
            m.basket["hold"] = plan["hold"]
        self._fast_exit(m.basket, risk * m.atr / (abs(price - sl) or 1))
        if m.basket.get("candle") and s.quick_profit:
            self.log("INFO", f"{m.symbol}: the group closes by itself at about {m.basket['candle'] * s.quick_profit:+.2f}"
                             + (f" or {-m.basket['candle'] * s.quick_loss:+.2f}" if s.quick_loss else "") + f", or after {s.quick_hold_sec / 60:.0f} minutes")
        self._stage("OPEN", f"{len(tickets)} {side} {m.symbol} in {(time.time() - began) * 1000:.0f} ms", m.symbol)
        return len(tickets)
