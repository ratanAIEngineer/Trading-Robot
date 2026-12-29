"""Web server for ASTRA: REST for actions, one WebSocket for live data.

It only answers on this computer, and rejects requests coming from other
websites, because these routes can place trades.
"""
from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import threading
import time
import zipfile
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agents import LLM, ChartAgent, NewsAgent
from ai_plan import Planner
from champions import ChampionsRobot, schema
from copy_trading import Adviser, CopyRobot
from config import data_dir, env_first, env_settings, live_allowed
from feeds import GROUPS, TF_SECONDS, WATCHLIST, FeedError, PaperConnector, WebMT5Connector, find_symbols
from order_flow import FlowMonitor
from recorded import RecordedConnector
from risk import LIMITS as RISK_LIMITS, RiskEngine
from robot_engine import GROUP, Market, Robot, market_closed
from strategy import LIMITS, Settings, stop_distance
from vector_db import Memory

WEB = Path(__file__).resolve().parent / "web"
ROBOT_NAMES = {"classic": "first robot", "ai": "AI robot", "copy": "copy robot", "champions": "CHAMPIONS robot"}
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


class Backtest:
    """Runs backtest.py as its own low-priority process, so it cannot slow the live robot."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.state: dict = {"running": False, "progress": 0, "text": "", "error": "", "result": None}
        self.lock = threading.Lock()

    def start(self, job: dict) -> None:
        with self.lock:
            if self.state["running"]:
                raise ValueError("A backtest is already running")
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 0
            self.proc = subprocess.Popen([sys.executable, str(WEB.parent / "backtest.py"), "--json"], cwd=WEB.parent, text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
            self.state = {"running": True, "progress": 0, "text": "Starting", "error": "", "result": None}
            self.proc.stdin.write(json.dumps(job) + "\n")
            self.proc.stdin.close()
            threading.Thread(target=self._read, args=(self.proc,), name="backtest", daemon=True).start()

    def _read(self, proc) -> None:
        for line in proc.stdout:
            try:
                self.state.update(json.loads(line))
            except ValueError:
                continue
        proc.wait()
        if not self.state["result"] and not self.state["error"]:
            self.state["error"] = "The backtest was stopped"
        self.state["running"] = False

    def cancel(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def terminal_running() -> bool:
    """Is MetaTrader 5 open? Asked first, because connecting would open a terminal the user has closed."""
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH"], capture_output=True, text=True, errors="ignore",
                             timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "terminal64.exe" in out.lower()


class Desk:
    """Owns the connectors, agents and robot."""

    def __init__(self, paper: bool, balance: float, offline: bool = False):
        self.logs: deque = deque(maxlen=600)
        self._log_id = 0
        self._log_lock = threading.Lock()
        self.echo = False  # app.py turns this on: everything is also printed in the terminal
        self._ranked: tuple[float, list] = (0.0, [])
        self._printed: tuple[float, str] = (0.0, "")
        self.real = WebMT5Connector()
        self.paper = PaperConnector(balance=balance) if offline else RecordedConnector(self.real, balance)
        if offline:
            self.paper.connect()
        self.mode = "paper" if paper else "mt5"
        self.started = time.time()
        self.connecting = False
        self.mt5_error = ""
        self.snapshot: dict = {}
        llm = LLM(lambda text: self.log("WARN", text))
        self.llm = llm
        self.chart = ChartAgent(llm, self.log, self.market)
        self.news = NewsAgent(llm, self.log, self.market)
        self.memory = Memory(self.log)
        self.news.remember = lambda key, text, when: self.memory.save("market_events", key, text, {"time": when})
        self.robot = Robot(self.conn, self.chart, self.news, self.log, self.memory)
        # NOVA: a second robot with its own magic number, so its trades never mix with the first one's
        self.nova = Robot(self.conn, self.chart, self.news, lambda ch, text: self.log(ch, f"NOVA: {text}"), self.memory)
        self.nova.bot, self.flow = "ai", FlowMonitor(self)
        self.planner = self.nova.planner = Planner(llm, self.nova.log, self.nova, self.flow, lambda: self.mode)
        # Copy Trading: the third robot, with its own magic number too
        self.copy = CopyRobot(self.conn, self.chart, self.news, lambda ch, text: self.log(ch, f"COPY: {text}"), self.memory)
        self.copy.save_options = lambda: (data_dir() / "copy.json").write_text(json.dumps(self.copy.options))
        self.adviser = Adviser(llm, self.copy.log, self.copy)
        # CHAMPIONS: the fourth robot, with its own magic number, settings, trade records and practice account
        self.champions = ChampionsRobot(self.conn, self.chart, self.news, lambda ch, text: self.log(ch, f"CHAMPIONS: {text}"), self.memory, balance, lambda: list(self.robot.markets))
        self.champions_test = Backtest()
        # one risk engine for all of them. A connector asks it before every single order
        self.risk = RiskEngine(lambda: data_dir(), self.owners, self.log)
        self.real.guard = self.paper.guard = self.champions.paper.guard = self.risk
        self._risk_seen: tuple[float, dict] = (0.0, {})
        self.bots = {"classic": self.robot, "ai": self.nova, "copy": self.copy, "champions": self.champions}
        self.load_quick()
        self.load_copy()
        self.load_settings()
        self._switching = threading.Lock()  # only one of the robots may run
        self.tests: set[int] = set()  # tickets of broker test orders
        self.journaled: set[tuple] = set()
        self.backtest = Backtest()
        self.focus = env_first("DEFAULT_SYMBOL", "BOT_SYMBOL").upper() or "XAUUSD"  # the symbol on the chart
        self.listed = False  # True once the watchlist of this mode is loaded
        if offline:
            self.load_watchlist()
        self._stop = threading.Event()
        self.waiting: dict[int, dict] = self._load_waiting()  # closes you asked for while the market was closed

    # ---- a close that has to wait until the market opens
    def _load_waiting(self) -> dict:
        try:
            return {int(k): {"symbol": str(v["symbol"]), "mode": v["mode"], "tick": 0, "tried": 0.0} for k, v in json.loads((data_dir() / "closing.json").read_text()).items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _save_waiting(self) -> None:
        (data_dir() / "closing.json").write_text(json.dumps({k: {"symbol": v["symbol"], "mode": v["mode"]} for k, v in self.waiting.items()}))

    def close_later(self, p: dict) -> None:
        self.waiting[p["ticket"]] = {"symbol": p["symbol"], "mode": self.mode, "tick": (self.conn.tick(p["symbol"]) or {}).get("time", 0), "tried": time.time()}
        self._save_waiting()
        self.bot_of(p["magic"]).log("INFO", f"#{p['ticket']} {p['symbol']}: its market is closed now. Your close is saved, and the trade closes by itself when the market opens.")

    def keep_open(self, ticket: int) -> None:
        self.waiting.pop(ticket, None)
        self._save_waiting()

    def close_waiting(self) -> None:
        """Sends a saved close again: soon after new prices arrive, and every 5 minutes in any case."""
        if not self.waiting or not self.conn.connected:
            return
        for ticket, w in list(self.waiting.items()):
            if w["mode"] != self.mode:
                continue
            p = next((p for p in self.conn.positions() if p["ticket"] == ticket), None)
            if not p:
                if self.conn.connected:
                    self.keep_open(ticket)
                continue
            now, tick, idle = time.time(), (self.conn.tick(w["symbol"]) or {}).get("time", 0), time.time() - w["tried"]
            if idle < 30 or (tick == w["tick"] and idle < 300):
                continue
            w.update(tick=tick, tried=now)
            r = self.conn.close_position(ticket, reason="manual")
            if r["ok"]:
                self.keep_open(ticket)
                for bot in self.bots.values():
                    bot.context.setdefault(ticket, {})["exit"] = "closed by you"
                self.bot_of(p["magic"]).log("CLOSE", f"#{ticket} {w['symbol']} closed as you asked, the market is open again {r['profit']:+.2f}")

    @property
    def focus(self) -> str:
        return self.robot.focus

    @focus.setter
    def focus(self, symbol: str) -> None:
        self.robot.focus = self.nova.focus = self.copy.focus = self.champions.focus = symbol
        with self.nova.lock:  # NOVA works on the chart symbol only, and keeps looking after trades it still has
            self.nova.markets = {n: m for n, m in self.nova.markets.items() if m.basket or n == symbol}
            self.nova.markets.setdefault(symbol, Market(symbol))

    def manual_magic(self, bot: str = "classic") -> int:
        """Orders you place yourself carry the next number, so they stay on the dashboard where you placed them."""
        return self.bots.get(bot, self.robot).s.magic + 1

    def start_bot(self, bot: str) -> None:
        """Start one robot. The others are stopped first, so they never trade at the same time.
        Trades it still has keep their stop loss and are looked after until they close."""
        bot = bot if bot in self.bots else "classic"
        with self._switching:
            for name, other in self.bots.items():
                if name != bot:
                    other.stop(f"stopped because the {ROBOT_NAMES[bot]} started")
            self.planner.clear()
            conn = self.bots[bot].conn
            book = self.risk.book(conn) if conn.connected else None
            why = self.risk.closed_for_new({**book, "no_stop": []}) if book else ""
            if why:
                raise ValueError(f"The robot did not start: {why}.")
            self.bots[bot].start(bot)

    # ---- the choices for Copy Trading, kept in data/copy.json
    def load_copy(self) -> None:
        try:
            self.copy.set_options(json.loads((data_dir() / "copy.json").read_text()))
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def set_copy(self, changes: dict) -> dict:
        self.copy.set_options(changes)
        self._share_settings()
        (data_dir() / "copy.json").write_text(json.dumps(self.copy.options))
        return self.copy.options

    # ---- NOVA's own choices, kept in data/ai.json
    def load_quick(self) -> None:
        try:
            self.set_quick(json.loads((data_dir() / "ai.json").read_text()), save=False)
        except (OSError, ValueError):
            pass

    def set_quick(self, changes: dict, save: bool = True) -> None:
        new = {**self.nova.quick, **{k: changes[k] for k in ("style", "profit", "loss", "positions") if k in changes}}
        if new["style"] not in ("safe", "quick", "plan"):
            raise ValueError("Unknown trading style")
        for key in ("profit", "loss"):
            try:
                new[key] = float(new[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number") from None
            if not 0.1 <= new[key] <= 1000:
                raise ValueError(f"{key} must be between 0.10 and 1000")
        try:
            new["positions"] = int(new["positions"])
        except (TypeError, ValueError, OverflowError):
            raise ValueError("positions must be a whole number") from None
        if not 1 <= new["positions"] <= 10:
            raise ValueError("positions must be between 1 and 10")
        if new["style"] != self.nova.quick["style"]:  # the target is drawn at another place
            self.planner.learned()
        self.nova.quick = new
        self._share_settings()
        if save:
            (data_dir() / "ai.json").write_text(json.dumps(new))

    def _share_settings(self) -> None:
        """NOVA uses the same lot, risk and news settings, but never the first robot's signal settings."""
        s, n = self.robot.settings(), self.nova.quick["positions"]
        changes = {**s, "magic": s["magic"] + 2, "scope": "single", "burst": min(GROUP, n), "max_total": n, "tp_points": 0, "sl_points": 0, "trail_points": 0, "cooldown_sec": 2, "max_hold_sec": 3600}
        if any(m.basket for m in self.nova.markets.values()):
            changes.pop("magic")
        self.nova.update(changes)
        changes = {**changes, "magic": s["magic"] + 4, "burst": 1, "max_total": self.copy.options["positions"]}
        if any(m.basket for m in self.copy.markets.values()):
            changes.pop("magic")
        self.copy.update(changes)
        self.champions.share(s["magic"] + 6)
        most = self.risk.settings["max_positions"]
        for bot in self.bots.values():   # lot and limits come from the risk engine, for every robot
            bot.update(self.risk.shared())
        group = self.risk.settings["group"]
        self.robot.update({"max_total": most})
        self.nova.update({"burst": min(group, n), "max_total": min(n, most)})
        self.copy.update({"max_total": min(self.copy.options["positions"] * group, most, 50)})
        self.champions.update({"max_total": min(self.champions.opt["max_total"] * group, most)})

    # ---- the risk engine: the same limits for all robots
    def owners(self) -> dict[int, str]:
        return {b.s.magic + n: name for name, b in self.bots.items() for n in (0, 1)}

    def set_risk(self, changes: dict) -> dict:
        self.risk.update(changes)
        self._share_settings()
        return self.risk.settings

    def planned(self, bot: str) -> dict | None:
        """The trade this robot has in view now, with the lot it would get. None without an idea."""
        r, conn = self.bots[bot], self.bots[bot].conn
        idea, more = None, {}
        if bot == "classic":
            rows = self.signals()
            x = next((x for x in rows if x["symbol"] == self.focus), rows[0] if rows and r.s.scope != "single" else None)
            idea, more = x and (x["symbol"], x["side"], x["sl"], x["tp"]), {"count": r.s.burst}
        elif bot == "ai":
            plan, m = self.planner.current() if r.running else None, r.markets.get(self.focus)
            if plan and m and m.tick and m.info and plan["status"] in ("WAITING", "ACTIVE"):
                sl, tp, more = plan["sl"], plan["tp"], {"count": r.s.burst}
                if r.quick["style"] == "quick":
                    way = 1 if plan["side"] == "BUY" else -1
                    (sl, tp, _), more = r._quick_levels(m, way, m.tick["ask"] if way > 0 else m.tick["bid"]), {"count": r.s.burst, "most": r._quick_lot(m)}
                elif plan["status"] == "WAITING":
                    more["entry"] = plan["entry"]
                idea = (self.focus, plan["side"], sl, tp)
        elif bot == "copy":
            x = next((x for x in list(r.rows) if x["why"] == "copy now" and x.get("sl")), None)
            idea = x and (x["symbol"], x["side"], x["sl"], x["tp"])
        else:
            a = (r.views.get(self.focus) or {}).get("answer")
            if a and a["sides"][a["best"]]["plan"]:
                return r.planned(self.focus, a)
        return self.risk.size(conn, idea[0], idea[1], idea[2], idea[3] or 0.0, magic=r.s.magic, goal=True, **more) if idea else None

    def risk_view(self) -> dict:
        """For the live stream, worked out once a second."""
        if time.time() - self._risk_seen[0] > 1:
            on = self.conn.connected
            own = self.champions.conn is self.champions.paper
            self._risk_seen = (time.time(), {
                "settings": self.risk.settings, "stopped": self.risk.stopped, "main": self.risk.status(self.conn) if on else None, "champions": self.risk.status(self.champions.paper) if on and own else None,
                "next": {name: self.planned(name) for name in self.bots} if on else {}})
        return self._risk_seen[1]

    def bot_of(self, magic: int):
        return next((b for b in (self.nova, self.copy, self.champions) if magic in (b.s.magic, b.s.magic + 1)), self.robot)

    # ---- settings: .env gives the defaults, changes made on the page are kept in data/settings.json
    def load_settings(self) -> None:
        self.robot.update(env_settings())
        try:
            self.robot.update(json.loads((data_dir() / "settings.json").read_text()))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.log("WARN", f"Saved settings were ignored: {exc}")
        self._share_settings()

    def save_settings(self, changes: dict) -> None:
        self.robot.update(changes)
        self._share_settings()
        (data_dir() / "settings.json").write_text(json.dumps(self.robot.settings(), indent=1))

    def reset_settings(self) -> None:
        self.robot.update(vars(Settings()) | env_settings())
        self._share_settings()
        (data_dir() / "settings.json").unlink(missing_ok=True)

    @property
    def conn(self):
        return self.paper if self.mode == "paper" else self.real

    def market(self):
        r = self.robot
        return r.conn, list(r.markets), r.running and any(m.live for m in list(r.markets.values()))

    def load_watchlist(self) -> None:
        conn = self.conn
        wishes = [[n.strip()] for n in env_first("WATCHLIST").split(",") if n.strip()] or WATCHLIST
        found = dict.fromkeys(name for name in (conn.resolve(names) for names in wishes) if name)
        names = [name for name in found if conn.select(name)]
        with self.robot.lock:  # markets with an open trade from before the start stay on the list
            self.robot.set_markets(list(dict.fromkeys(names + [n for n, m in self.robot.markets.items() if m.basket])))
        self.listed = True
        wanted = conn.resolve([self.focus]) or next((s["name"] for s in find_symbols(conn.catalog(), self.focus)[:1]), None)
        if wanted and conn.select(wanted):
            self.focus = wanted
            if wanted not in self.robot.markets:
                self.robot.set_markets([wanted, *self.robot.markets])
        elif self.robot.markets:
            self.log("WARN", f"{self.focus} is not offered by this broker")
            self.focus = next(iter(self.robot.markets))

    def log(self, channel: str, text: str) -> None:
        with self._log_lock:
            self._log_id += 1
            self.logs.append({"id": self._log_id, "t": time.time(), "ch": channel, "text": text})
        if self.echo:
            print(f"{time.strftime('%H:%M:%S')}  {channel:<7} {text}", flush=True)

    def signals(self) -> list[dict]:
        """The ranked list, refreshed every 2 seconds so that it can be read."""
        if time.time() - self._ranked[0] > 2:
            rows = self.robot.signals()[:8]
            for x in rows:
                deal = self.risk.size(self.conn, x["symbol"], x["side"], x["sl"], x["tp"], magic=self.manual_magic())
                x.update(lot=deal["lot"], lose=deal["risk"], why=deal["why"])
            self._ranked = (time.time(), rows)
        return self._ranked[1]

    def _print_profit(self, positions: list[dict], currency: str) -> None:
        """Running profit or loss of the open trades, every 2 seconds while it changes."""
        if not self.echo or not positions or time.time() - self._printed[0] < 2:
            return
        parts = {}
        for p in positions:
            parts.setdefault(f"{p['side']} {p['symbol']}", []).append(p["profit"])
        total = sum(p["profit"] for p in positions)
        text = f"{'PROFIT' if total > 0 else 'LOSS' if total < 0 else 'EVEN':<7} {total:+.2f} {currency}, open: " + ", ".join(f"{len(v)}x {k} {sum(v):+.2f}" for k, v in parts.items())
        if text != self._printed[1]:
            print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)
        self._printed = (time.time(), text)

    def logs_after(self, last: int) -> list[dict]:
        with self._log_lock:
            return [row for row in self.logs if row["id"] > last]

    # ---- lifecycle
    def start(self) -> None:
        self.memory.start()
        self.chart.start()
        self.news.start()
        self.planner.start()
        threading.Thread(target=self._journal, name="journal", daemon=True).start()
        threading.Thread(target=self.robot.run_forever, name="robot", daemon=True).start()
        threading.Thread(target=self.nova.run_forever, name="nova", daemon=True).start()
        threading.Thread(target=self.copy.run_forever, name="copy", daemon=True).start()
        threading.Thread(target=self.champions.run_forever, name="champions", daemon=True).start()
        self.copy.feed.start()
        self.adviser.start()
        self.flow.start()
        threading.Thread(target=self._snapshots, name="snapshots", daemon=True).start()
        threading.Thread(target=self._keep_connected, name="reconnect", daemon=True).start()
        self.log("INFO", "AI: " + (", ".join(self.llm.providers) or "no API key found, agents use rules only"))
        if self.conn.connected:
            self.log("WARN", "Offline practice: these prices are made up, not real")
        else:
            self.connect_mt5()

    def stop(self) -> None:
        self._stop.set()
        self.backtest.cancel()
        self.champions_test.cancel()
        self.champions.shutdown()
        self.robot.shutdown()
        self.nova.shutdown()
        self.copy.shutdown()
        self.copy.feed.stop()
        self.adviser.stop()
        self.flow.stop()
        self.chart.stop()
        self.news.stop()
        self.planner.stop()
        self._journal_once()
        self.memory.stop()
        self.real.shutdown()

    def connect_mt5(self) -> None:
        if self.connecting or self.conn.connected:
            return
        self.connecting = True

        def work():
            self.log("INFO", "Connecting to MetaTrader 5 ...")
            try:
                ok, message = (True, "") if self.real.connected else self.real.connect()
                if ok:
                    self.log("INFO", f"MT5 connected ({'REAL MONEY' if self.real.is_real else 'demo'} account), {len(self.real.catalog())} symbols loaded")
                paper = self.mode == "paper"
                if ok and paper and not self.paper.connected:
                    self.log("INFO", "Loading real recorded prices from MetaTrader 5 ...")
                    self.paper.anchor = [self.focus, *(names[0] for names in WATCHLIST)]
                    ok, message = self.paper.connect()
                if ok:
                    if not self.listed or not self.robot.markets:
                        self.load_watchlist()
                        self.chart.refresh()
                        self.news.refresh()
                    self.mt5_error = ""
                    self.log("INFO", f"{len(self.robot.markets)} symbols on the watchlist")
                    blocked = [name for name in self.robot.markets if not self.conn.tradable(name)]
                    if blocked:
                        self.log("WARN", f"This broker shows prices but blocks trading for: {', '.join(blocked)}")
                    if not self.conn.algo_allowed():
                        self.log("WARN", "Algo Trading is OFF in MT5. Click the 'Algo Trading' button in its toolbar.")
                    if paper:
                        self.log("INFO", f"Paper mode: real {self.focus} prices recorded from {time.strftime('%d %b %H:%M', time.gmtime(self.paper.begin))} (broker time). Orders stay on this computer.")
                else:
                    self.mt5_error = message
                    self.log("ERROR", message)
            except Exception as exc:
                self.mt5_error = f"{type(exc).__name__}: {exc}"
                self.log("ERROR", self.mt5_error)
            finally:
                self.connecting = False

        threading.Thread(target=work, name="mt5-connect", daemon=True).start()

    def _keep_connected(self) -> None:
        while not self._stop.wait(10):
            try:
                self.reconnect_if_lost()
                self.close_waiting()
            except Exception as exc:
                self.robot._warn("reconnect", f"Reconnect: {type(exc).__name__}: {exc}")

    def reconnect_if_lost(self) -> None:
        """MT5 was closed, restarted or updated: connect again. A robot that was on goes on trading."""
        if self.connecting or self.conn.connected:
            return
        if not terminal_running():
            self.mt5_error = "MetaTrader 5 is closed. Open it, and the robot connects again by itself."
            return
        self.real.shutdown()  # drop the dead link first
        self.connect_mt5()

    def switch(self, mode: str) -> None:
        with self.robot.lock, self.nova.lock, self.copy.lock, self.champions.lock:
            if mode == self.mode:
                return
            if self.conn.connected and any(b.conn.positions(b.s.magic) for b in self.bots.values()):
                raise ValueError("Close the robot's open trades before switching")
            for bot in self.bots.values():
                bot.stop("stopped because the mode changed")
            self.mode = mode
            for bot in self.bots.values():
                bot.reset(self.conn)
            self.planner.clear()
            self.focus = self.focus
            self.listed = False
            if self.conn.connected:
                self.load_watchlist()
        self.chart.clear()
        self.news.clear()
        self.log("INFO", f"Switched to {mode.upper()} mode")
        self.mt5_error = ""
        self.connect_mt5()

    # ---- trade journal: every closed trade goes into the memory once
    def _journal(self) -> None:
        while not self._stop.wait(2):
            self._journal_once()

    def _journal_once(self) -> None:
        conn, r = self.conn, self.robot
        try:
            acct = conn.account() if conn.connected else None
            if not acct:
                return
            kind = "paper" if acct["simulated"] else "real" if acct["is_real"] else "demo"
            for d in conn.history(24):
                key = (kind, d["ticket"])
                if key in self.journaled or d["ticket"] in self.tests or not d.get("time_open"):
                    continue
                r = self.bot_of(d["magic"])
                c, mine = r.context.get(d["ticket"], {}), d["magic"] == r.s.magic
                if mine and "exit" not in c and time.time() - self.started > 30 and d["ticket"] in r.context:
                    continue  # the robot is still booking this one
                self.journaled.add(key)
                self.memory.save_trade({
                    "account": kind, "ticket": f"{int(d['time_open'])}-{d['ticket']}", "symbol": d["symbol"], "side": d["side"], "volume": d["volume"],
                    "price_open": d["price_open"], "price_close": d["price_close"], "profit": d["profit"], "time": int(d["time"]),
                    "held": int(d["time"] - d["time_open"]), "strategy": c.get("strategy") or ("robot" if mine else "manual"),
                    "exit": c.get("exit") or "closed", "chart": c.get("chart", ""), "name": c.get("name") or (conn.symbol_info(d["symbol"]) or {}).get("description", "")})
        except Exception as exc:
            r._warn("journal", f"Trade journal: {type(exc).__name__}: {exc}")

    # ---- broker test
    def test_order(self, bot: str = "classic") -> dict:
        """Open and close the smallest possible trade, to check the broker connection without the strategy."""
        conn, symbol, owner = self.conn, self.focus, self.bots.get(bot, self.robot)
        if not conn.algo_allowed():
            raise ValueError("Algo Trading is OFF in MetaTrader 5. Click the 'Algo Trading' button in the MT5 toolbar so it turns green.")
        info, tick = conn.symbol_info(symbol), conn.tick(symbol)
        if not info or not tick:
            raise ValueError(f"{symbol}: no price from the broker. The symbol was not found or its market has never opened.")
        m = self.robot.markets.get(symbol)
        away = max(stop_distance(Settings(), m.atr if m else 0.0, tick["spread_price"], (info["stops_level"] + 2) * info["point"]), tick["bid"] * 0.002)
        began = time.perf_counter()
        r = conn.open_market(symbol, "BUY", info["volume_min"], sl=round(tick["ask"] - away, info["digits"]), magic=self.manual_magic(bot), comment="ASTRA test")
        ms = round((time.perf_counter() - began) * 1000)
        if not r["ok"]:
            owner.log("ERROR", f"Test order on {symbol} rejected after {ms} ms: {r['error']}")
            raise ValueError(f"Test order rejected. {r['error']}")
        self.tests.add(r["ticket"])
        owner.context[r["ticket"]] = {"exit": "test order"}
        owner.log("ORDER", f"#{r['ticket']} TEST BUY {r['volume']} {symbol} @ {r['price']}, filled in {ms} ms, closes by itself in 8 seconds")

        def finish():
            done = conn.close_position(r["ticket"], reason="test")
            if done["ok"]:
                owner.log("CLOSE", f"#{r['ticket']} TEST closed {done['profit']:+.2f}. The broker connection works.")
            elif done["error"] != "position not found":
                owner.log("ERROR", f"#{r['ticket']} test trade did not close: {done['error']}. Close it in the table.")
        timer = threading.Timer(8, finish)
        timer.daemon = True
        timer.start()
        return {"ticket": r["ticket"], "ms": ms, "price": r["price"], "volume": r["volume"], "symbol": symbol}

    # ---- live state
    def _snapshots(self) -> None:
        while not self._stop.is_set():
            try:
                self.snapshot = self._build()
            except FeedError:
                pass
            except Exception as exc:
                self.robot._warn("snapshot", f"Display update failed: {type(exc).__name__}: {exc}")
            self._stop.wait(0.25)

    @staticmethod
    def _bot(r, gates: list[dict]) -> dict:
        return {"running": r.running, "state": r.state, "detail": r.detail, "gates": gates, "stats": r.stats,
                "mode": r.s.mode, "scope": r.s.scope, "lot_mode": r.s.lot_mode, "magic": r.s.magic, "stages": list(r.stages)[-12:], "problem": r.problem,
                "day_equity": r.day.get("equity")}

    def _build(self) -> dict:
        conn, r = self.robot.conn, self.robot
        symbol, focus = self.focus, r.markets.get(self.focus)
        acct = conn.account() if conn.connected else None
        if acct:
            acct = {k: acct[k] for k in ("server", "company", "currency", "balance", "equity", "margin", "margin_free",
                                         "margin_level", "profit", "leverage", "is_real", "simulated")} | {
                "login": "…" + str(acct["login"])[-3:]}
        info = conn.symbol_info(symbol) if acct else None
        positions = conn.positions() if acct else []
        if acct:
            self._print_profit(positions, acct["currency"])

        def view(agent):
            v = agent.view_for(symbol)
            return dict(v, busy=agent.busy, summary=agent.summary, age=round(time.time() - v["time"]) if v["time"] else None)

        def tile(m):
            v = self.chart.view_for(m.symbol)
            return {"symbol": m.symbol, "name": (m.info or {}).get("description", ""), "bid": m.tick["bid"] if m.tick else None, "digits": m.info["digits"] if m.info else 5,
                    "trend": m.trend, "atr": m.atr, "change": m.change, "ai": v["bias"], "live": m.live, "tradable": m.tradable, "net": m.net, "baskets": m.baskets,
                    "ready": sum(g["ok"] for g in m.gates), "side": m.basket["side"] if m.basket else None,
                    "floating": m.basket.get("floating", 0) if m.basket else 0}

        return {
            "mode": self.mode, "connected": bool(acct), "connecting": self.connecting,
            "error": self.mt5_error if not acct else "",
            "recording": {"clock": conn.clock(), "ended": conn.ended} if acct and isinstance(conn, RecordedConnector) else None,
            "algo": conn.algo_allowed() if acct else False,
            "symbol": symbol, "account": acct,
            "info": {k: info[k] for k in ("digits", "point", "volume_min", "volume_max", "volume_step", "contract_size", "description")} if info else None,
            "change": focus.change if focus else conn.daily_change_pct(symbol) if acct else None,
            "tick": conn.tick(symbol) if acct else None,
            "positions": positions, "waiting": [t for t, w in self.waiting.items() if w["mode"] == self.mode], "signals": self.signals() if acct else [],
            "robot": self._bot(r, focus.gates if focus else []), "risk": self.risk_view(), "nova": {**self._bot(self.nova, self.nova.plan_gates if self.nova.running else []), "quick": self.nova.quick},
            "copy": self._bot(self.copy, self.copy.plan_gates if self.copy.running else []),
            "champions": {**self._bot(self.champions, []), "status": self.champions.status(), **self.champions.wallet()},
            "markets": [tile(m) for m in list(r.markets.values())] if acct else [],
            "chart_agent": view(self.chart), "news_agent": view(self.news),
            "events": self.news.upcoming(), "headlines": self.news.headlines[:10],
            "ai": list(self.llm.providers), "memory": self.memory.status(), "live_allowed": live_allowed(),
        }


class ModeIn(BaseModel):
    mode: str


class RobotIn(BaseModel):
    action: str
    confirm: str = ""
    bot: str = "classic"


class SymbolIn(BaseModel):
    symbol: str


class MarketIn(BaseModel):
    symbol: str
    on: bool


class BacktestIn(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=60)
    days: int = Field(ge=1, le=10)
    balance: float = Field(ge=100, le=10_000_000)
    commission: float = Field(0.0, ge=0, le=100)


class ChampionsTestIn(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=12)
    days: int = Field(ge=10, le=330)
    balance: float = Field(ge=100, le=10_000_000)
    existing: bool = False


class AskIn(BaseModel):
    text: str = Field(min_length=2, max_length=500)


class RiskIn(BaseModel):
    changes: dict
    confirm: str = ""


class StopIn(BaseModel):
    on: bool


class PreviewIn(BaseModel):
    symbol: str
    side: str
    sl: float = 0.0
    tp: float = 0.0
    lot: float = 0.0
    bot: str = "classic"


class OrderIn(BaseModel):
    symbol: str
    side: str
    lot: float = 0.0       # 0 = the lot of the risk engine. A smaller one is possible, a bigger one is not
    trader: str = ""       # Copy Trading: whose trade this is, so that it closes together with it
    coin: str = ""
    sl: float = 0.0
    tp: float = 0.0
    confirm: str = ""
    bot: str = "classic"


class BotIn(BaseModel):
    bot: str = "classic"


class TicketIn(BaseModel):
    ticket: int
    cancel: bool = False


class ModifyIn(BaseModel):
    ticket: int
    sl: float = 0.0
    tp: float = 0.0


def create_app(paper: bool = False, balance: float = 10000.0, offline: bool = False) -> FastAPI:
    desk = Desk(paper, balance, offline)

    @asynccontextmanager
    async def lifespan(_app):
        desk.start()
        yield
        await asyncio.to_thread(desk.stop)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.desk = desk

    def trusted(headers) -> bool:
        host = headers.get("host", "")
        origin = headers.get("origin")
        return urlsplit(f"//{host}").hostname in LOCAL_HOSTS and (origin is None or origin == f"http://{host}")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not trusted(request.headers):
            return JSONResponse({"detail": "Only available from this computer"}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; frame-ancestors 'none'")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(ValueError)
    async def bad_value(_request, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(FeedError)
    async def bad_feed(_request, exc):
        return JSONResponse({"detail": str(exc)}, 503)

    def need_account(confirm: str | None = None) -> dict:
        acct = desk.conn.account() if desk.conn.connected else None
        if not acct:
            raise HTTPException(409, "Not connected to a market")
        if confirm is not None and acct["is_real"] and not live_allowed():
            raise HTTPException(403, "This is a REAL MONEY account, but the app is in demo mode. Log in to a demo account, or set APP_ENV=live and BROKER_MODE=live in .env.")
        if confirm is not None and acct["is_real"] and confirm != "LIVE":
            raise HTTPException(428, "This is a REAL MONEY account. Type LIVE to confirm.")
        return acct

    def done(result: dict) -> dict:
        if not result.get("ok"):
            raise HTTPException(400, result.get("error") or "The broker rejected the request")
        return result

    # ---- reads
    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/candles")
    def candles(symbol: str, tf: str = "M1", count: int = 500):
        if tf not in TF_SECONDS:
            raise HTTPException(400, "Unknown timeframe")
        return desk.conn.rates(symbol, tf, max(10, min(count, 2000)))

    @app.get("/api/symbols")
    def symbols(q: str = "", group: str = ""):
        catalog = desk.conn.catalog()
        counts = {g: sum(s["group"] == g for s in catalog) for g in GROUPS}
        found = find_symbols(catalog, q[:40], group)
        return {"all": len(catalog), "groups": {g: n for g, n in counts.items() if n}, "total": len(found),
                "items": [dict(s, on=s["name"] in desk.robot.markets) for s in found[:150]]}

    @app.get("/api/history")
    def history():
        return [dict(d, exit=desk.bot_of(d["magic"]).context.get(d["ticket"], {}).get("exit") or d.get("exit", "")) for d in desk.conn.history(24)][:3000]

    @app.get("/api/settings")
    def get_settings():
        return {"values": desk.robot.settings(), "limits": LIMITS, "central": True}   # lot, risk and daily limit are on the Risk control panel

    @app.get("/api/risk")
    def get_risk():
        return {"settings": desk.risk.settings, "limits": {k: [v[1], v[2]] for k, v in RISK_LIMITS.items()}, "stopped": desk.risk.stopped, "live_allowed": live_allowed()}

    @app.post("/api/risk")
    def set_risk(body: RiskIn):
        if body.changes.get("live") is True and not desk.risk.settings["live"] and body.confirm != "LIVE":
            raise HTTPException(428, "Type LIVE to switch real-money trading on.")
        return desk.set_risk(body.changes)

    @app.post("/api/risk/stop")
    def set_stop(body: StopIn):
        """The emergency stop alone: no new trade by anybody. Open trades keep their stop loss."""
        desk.risk.emergency(body.on)
        if body.on:
            for bot in desk.bots.values():
                bot.stop("stopped by the emergency button")
        desk.log("WARN" if body.on else "INFO", "Emergency stop is on, no new trade is possible" if body.on else "Emergency stop released. Every robot is still off until you start it")
        return {"stopped": desk.risk.stopped}

    @app.post("/api/risk/preview")
    def preview(body: PreviewIn):
        """What an order would look like, before anything is sent."""
        need_account()
        return desk.risk.size(desk.conn, body.symbol, body.side, body.sl, body.tp, magic=desk.manual_magic(body.bot), most=body.lot or None)

    # ---- actions
    @app.post("/api/settings")
    def set_settings(changes: dict):
        desk.save_settings(changes)
        return desk.robot.settings()

    @app.post("/api/settings/reset")
    def reset_settings():
        desk.reset_settings()
        return {"ok": True}

    @app.post("/api/test-order")
    def test_order(body: BotIn = BotIn()):
        acct = need_account()
        if acct["is_real"]:
            raise HTTPException(403, "Test orders are only for demo and paper accounts")
        return desk.test_order(body.bot)

    @app.post("/api/memory/ask")
    def memory_ask(body: AskIn):
        acct = need_account()
        return desk.memory.ask(body.text, "paper" if acct["simulated"] else "real" if acct["is_real"] else "demo")

    @app.post("/api/memory/note")
    def memory_note(body: AskIn):
        if not desk.memory.ready:
            raise HTTPException(503, desk.memory.error or "The memory is still starting")
        desk.memory.save("strategy_notes", f"{time.time()}{body.text}", body.text)
        return {"ok": True}

    @app.post("/api/mode")
    def set_mode(body: ModeIn):
        if body.mode not in ("mt5", "paper"):
            raise HTTPException(400, "Unknown mode")
        desk.switch(body.mode)
        return {"ok": True}

    @app.post("/api/connect")
    def connect():
        desk.connect_mt5()
        return {"ok": True}

    @app.post("/api/robot")
    def robot(body: RobotIn):
        if body.action == "start":
            own_paper = body.bot == "champions" and desk.champions.opt["execution"] == "paper"  # no order leaves this computer
            need_account(None if own_paper else body.confirm)
            if getattr(desk.conn, "ended", False):
                desk.conn.restart()
            desk.start_bot(body.bot)
            if body.bot not in ("ai", "copy", "champions"):
                desk.chart.nudge()
            desk.news.nudge()
        elif body.action == "stop":
            desk.bots.get(body.bot, desk.robot).stop()
            if body.bot == "ai":
                desk.planner.clear()
        elif body.action == "panic":
            desk.risk.emergency(True)   # first, so that nothing new can open while the old trades close
            for bot in desk.bots.values():
                bot.stop("stopped by the emergency button")
            failed = [r for bot in desk.bots.values() for r in bot.close_all("emergency") if not r["ok"]]
            shut = {r["ticket"] for r in failed if market_closed(r)}
            for p in desk.conn.positions() if shut else []:
                if p["ticket"] in shut:
                    desk.close_later(p)
            failed = [r for r in failed if r["ticket"] not in shut]
            if failed:
                raise HTTPException(502, f"{len(failed)} trades did NOT close: {failed[0]['error']}. Close them in MT5 now.")
            return {"ok": True, "waiting": len(shut)}
        else:
            raise HTTPException(400, "Unknown action")
        return {"ok": True}

    @app.post("/api/symbol")
    def set_symbol(body: SymbolIn):
        if not desk.conn.connected or not desk.conn.select(body.symbol):
            raise HTTPException(404, f"{body.symbol} is not available at this broker")
        if desk.robot.s.scope == "single" and body.symbol not in desk.robot.markets:
            with desk.robot.lock:
                desk.robot.set_markets([body.symbol, *desk.robot.markets])
            desk.chart.nudge()
        desk.focus = body.symbol
        return {"ok": True}

    @app.post("/api/market")
    def set_market(body: MarketIn):
        """Add or remove one market from the robot's list."""
        if body.on and not (desk.conn.connected and desk.conn.select(body.symbol)):
            raise HTTPException(404, f"{body.symbol} is not available at this broker")
        with desk.robot.lock:
            names = [n for n in desk.robot.markets if n != body.symbol]
            desk.robot.set_markets(names + [body.symbol] if body.on else names)
        desk.chart.refresh()
        return {"ok": True}

    @app.get("/api/ai/plan")
    def ai_plan(tf: str = "M5"):
        if tf not in TF_SECONDS:
            raise HTTPException(400, "Unknown timeframe")
        return desk.planner.look(tf)

    @app.post("/api/ai/options")
    def ai_options(changes: dict):
        desk.set_quick(changes)
        return desk.nova.quick

    @app.post("/api/ai/redraw")
    def ai_redraw():
        desk.planner.redraw()
        return {"ok": True}

    @app.get("/api/copy")
    def copy_state(watch: bool = False):
        if watch:  # the AI is asked only while the page is really in view
            desk.adviser.watched = time.time()
        return {**desk.copy.look(), "advice": desk.adviser.look()}

    @app.get("/api/copy/trader")
    def copy_trader(id: str):
        try:
            return desk.copy.profile(id)
        except OSError:
            raise HTTPException(502, "The public trader data did not answer. Try again.") from None

    @app.post("/api/copy/options")
    def copy_options(changes: dict):
        return desk.set_copy(changes)

    # ---- CHAMPIONS: everything of its page. Start and stop go through /api/robot, like for the other robots
    @app.get("/api/champions")
    def champions_state():
        return {**desk.champions.look(), "others": [name for name, b in desk.bots.items() if b.running and name != "champions"]}

    @app.get("/api/champions/options")
    def champions_options():
        return {"schema": schema(), "values": desk.champions.opt}

    @app.post("/api/champions/options")
    def champions_set(changes: dict):
        return desk.champions.set_options(changes)

    @app.post("/api/champions/close")
    def champions_close(body: TicketIn):
        need_account()
        return done(desk.champions.close_one(body.ticket))

    @app.post("/api/champions/paper/reset")
    def champions_reset():
        desk.champions.new_paper(desk.champions.paper.first)
        return {"ok": True}

    @app.get("/api/champions/backtest")
    def champions_test_state():
        return desk.champions_test.state

    @app.post("/api/champions/backtest")
    def champions_test_start(body: ChampionsTestIn):
        if len(body.symbols) * body.days > 1500:
            raise HTTPException(400, "That is too much at once. Choose fewer days or fewer markets.")
        desk.champions_test.start({**body.model_dump(), "robot": "champions", "options": {**desk.champions.opt, "lot_mode": "risk", "risk_pct": desk.risk.settings["risk_pct"], "daily_loss_pct": desk.risk.settings["daily_loss_pct"]}, "settings": desk.robot.settings(), "terminal": desk.real.terminal()})
        return {"ok": True}

    @app.post("/api/champions/backtest/cancel")
    def champions_test_cancel():
        desk.champions_test.cancel()
        return {"ok": True}

    @app.get("/api/backtest")
    def backtest_state():
        return desk.backtest.state

    @app.post("/api/backtest")
    def backtest_start(body: BacktestIn):
        if len(body.symbols) * body.days > 200:
            raise HTTPException(400, "That is too much price data at once. Choose fewer days or fewer markets.")
        desk.backtest.start({**body.model_dump(), "settings": desk.robot.settings(), "terminal": desk.real.terminal()})
        return {"ok": True}

    @app.get("/api/backtest/candles")
    def backtest_candles(symbol: str, tf: str = "M1"):
        """The broker's own candles for the tested days."""
        result = desk.backtest.state["result"]
        if not result or tf not in TF_SECONDS or symbol not in {m["symbol"] for m in result["markets"]}:
            raise HTTPException(404, "Run a backtest first")
        return desk.real.candles_between(symbol, tf, result["from"], result["to"])

    @app.get("/api/project.zip")
    def project_zip():
        """This project as one file. Keys, passwords and personal data stay out."""
        folder, buffer = WEB.parent, io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for pattern in ("*.py", "*.md", "requirements.txt", "docker-compose.yml", ".env.example", ".gitignore", ".vscode/launch.json", "web/**/*"):
                for path in sorted(folder.glob(pattern)):
                    if path.is_file():
                        z.write(path, f"astra-gold-robot/{path.relative_to(folder).as_posix()}")
        return Response(buffer.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="astra-gold-robot.zip"'})

    @app.post("/api/backtest/cancel")
    def backtest_cancel():
        desk.backtest.cancel()
        return {"ok": True}

    @app.post("/api/agents/refresh")
    def refresh():
        desk.chart.refresh()
        desk.news.refresh()
        return {"ok": True}

    @app.post("/api/order")
    def order(body: OrderIn):
        need_account(body.confirm)
        side, symbol = body.side.upper(), body.symbol
        tick = desk.conn.tick(symbol)
        if side not in ("BUY", "SELL") or not tick:
            raise HTTPException(400, "No price available")
        price, sign = (tick["ask"], 1) if side == "BUY" else (tick["bid"], -1)
        if body.sl and (price - body.sl) * sign <= 0:
            raise HTTPException(400, "Stop loss is on the wrong side of the price")
        if body.tp and (body.tp - price) * sign <= 0:
            raise HTTPException(400, "Take profit is on the wrong side of the price")
        if not 0 <= body.lot <= 1_000_000:
            raise HTTPException(400, "Invalid lot size")
        if body.bot == "copy" and body.trader:
            return desk.copy.take(body.trader, body.coin, side)
        deal = desk.risk.size(desk.conn, symbol, side, body.sl, body.tp, magic=desk.manual_magic(body.bot), most=body.lot or None)
        if not deal["ok"]:
            raise HTTPException(400, f"Not placed: {deal['why']}")
        result = done(desk.conn.open_market(symbol, side, deal["lot"], sl=body.sl, tp=body.tp, magic=desk.manual_magic(body.bot), comment="ASTRA manual"))
        result = {**result, "risk": deal["risk"]}
        desk.bots.get(body.bot, desk.robot).log("ORDER", f"#{result['ticket']} OPEN {side} {result['volume']} {symbol} @ {result['price']}, can lose {deal['risk']:.2f}, reason: manual order")
        return result

    @app.post("/api/modify")
    def modify(body: ModifyIn):
        need_account()
        result = done(desk.conn.modify_sl_tp(body.ticket, body.sl, body.tp))
        desk.log("INFO", f"#{body.ticket} SL {body.sl or 'none'} TP {body.tp or 'none'}")
        return result

    @app.post("/api/close")
    def close(body: TicketIn):
        need_account()
        position = next((p for p in desk.conn.positions() if p["ticket"] == body.ticket), None)
        if body.cancel:
            desk.keep_open(body.ticket)
            return {"ok": True}
        owner, result = position["magic"] if position else 0, desk.conn.close_position(body.ticket, reason="manual")
        if position and not result.get("ok") and market_closed(result):
            desk.close_later(position)
            return {"ok": True, "waiting": True, "symbol": position["symbol"]}
        done(result)
        desk.keep_open(body.ticket)
        for bot in desk.bots.values():
            bot.context.setdefault(body.ticket, {})["exit"] = "closed by you"
        desk.bot_of(owner).log("CLOSE", f"#{body.ticket} closed by you {result['profit']:+.2f}")
        return result

    # ---- live stream
    @app.websocket("/ws")
    async def stream(ws: WebSocket):
        if not trusted(ws.headers):
            await ws.close(1008)
            return
        await ws.accept()
        tf, last = "M1", 0

        async def listen():
            nonlocal tf
            while True:
                message = await ws.receive_json()
                if isinstance(message, dict) and message.get("tf") in TF_SECONDS:
                    tf = message["tf"]

        listener = asyncio.create_task(listen())
        try:
            while not listener.done():
                snap = desk.snapshot
                if snap:
                    rows = desk.logs_after(last)
                    if rows:
                        last = rows[-1]["id"]
                    bars = await asyncio.to_thread(desk.conn.rates, snap["symbol"], tf, 2) if snap["connected"] else []
                    await ws.send_json({**snap, "bars": bars, "tf": tf, "logs": rows, "now": time.time()})
                await asyncio.sleep(0.25)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            listener.cancel()
            try:
                await listener
            except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError, ValueError):
                pass

    app.mount("/", StaticFiles(directory=WEB), name="web")
    return app
