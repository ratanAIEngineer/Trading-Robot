"""CHAMPIONS: the fourth robot. Its rules are in champions_strategy.py.

It reuses the loop, safety limits, order sizing and order sending of robot_engine.Robot, and adds
  - its own settings (data/champions.json) and its own magic number
  - its own practice account on the prices of this moment (data/champions_paper.json). This is where it trades unless you choose MT5
  - its own trade records with the reason, stop, risk and result of every trade (data/champions_trades.json)
There is no first trade after Start: without a complete setup it only watches.
"""
from __future__ import annotations

import json
import time
from collections import deque

import numpy as np

from champions_strategy import CHECKS, NEED, OPTIONS, Tape, clean_options, defaults, evaluate, manage
from config import data_dir, env_first, live_allowed
from feeds import PaperConnector
from robot_engine import Market, Robot

MODEL_DAYS = 30            # how far back a trade that ended while the app was off is searched
CENTRAL = ("lot_mode", "lot", "risk_pct", "daily_loss_pct")   # these come from the shared risk engine now, risk.py
PER_STEP = 2               # markets read from the broker in one step, so that orders never wait
TOLD = {"PASS": "yes", "FAIL": "no", "WAITING": "waiting", "UNAVAILABLE": "no data"}


def real_money_allowed() -> bool:
    """Real money needs the app's own two switches and a third one only for CHAMPIONS. All of them are off by default."""
    return live_allowed() and env_first("CHAMPIONS_LIVE").lower() in ("yes", "true", "1")


def read_json(name: str, empty):
    try:
        found = json.loads((data_dir() / name).read_text())
        return found if isinstance(found, type(empty)) else empty
    except (OSError, ValueError):
        return empty


def write_json(name: str, value) -> None:
    """First a new file, then a swap, so that a crash never leaves half a file."""
    path = data_dir() / name
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(value))
    fresh.replace(path)


class ChampionsPaper(PaperConnector):
    """A practice account for CHAMPIONS alone. Prices, candles and contract values come from the connection of the app, orders stay here."""

    backend = "CHAMPIONS PAPER"

    def __init__(self, source, balance: float, costs):
        self.source, self.costs = source, costs     # source(): the app's connection now. costs(): (commission per lot, slippage in spreads)
        self._values: dict[str, dict] = {}
        super().__init__(balance=balance)
        self.first = float(balance)
        self._next_ticket = int(time.time())
        saved = read_json("champions_paper.json", {})
        try:
            self._balance, self.first = float(saved["balance"]), float(saved["first"])
            self._positions = {int(p["ticket"]): p for p in saved["positions"]}
            self._closed = list(saved["closed"])
        except (KeyError, TypeError, ValueError):
            pass

    @property
    def connected(self) -> bool:
        return bool(self.source().connected)

    @connected.setter
    def connected(self, _value) -> None:
        pass   # it is connected exactly when the app is

    def save(self) -> None:
        write_json("champions_paper.json", {"balance": self._balance, "first": self.first, "positions": list(self._positions.values()), "closed": self._closed[-1000:]})

    def fresh_start(self, balance: float) -> None:
        with self._lock:
            self._positions.clear()
            self._closed.clear()
            self._balance = self.first = float(balance)
            self.save()

    # ---- everything about the market is asked from the real connection
    def _spec(self, symbol: str) -> dict:
        at, spec = self._values.get(symbol, (0.0, None))
        if spec is None or time.time() - at > 60:
            src = self.source()
            info, tick = src.symbol_info(symbol), src.tick(symbol)
            if not info or not tick:
                if spec:
                    return spec
                raise ValueError(f"{symbol} has no prices")
            price = tick["ask"] or tick["bid"]
            value = src.money(symbol, "BUY", 100.0, price, price * 1.001)   # 100 lots, because the answer is rounded to cents
            spec = {**info, "contract": value / (price * 0.1) if value else info["contract_size"], "margin": src.margin_for(symbol, "BUY", 1.0, price) or price * info["contract_size"] / self._leverage}
            self._values[symbol] = (time.time(), spec)
        return spec

    def _quote(self, symbol: str) -> dict | None:
        return self.source().tick(symbol)

    def _sync(self, symbol: str | None = None) -> None:
        for name in {p["symbol"] for p in self._positions.values()}:
            tick = self._quote(name)
            # recorded prices of an earlier hour must never touch a trade that was opened later
            if tick and tick["time"] >= max(p["time"] for p in self._positions.values() if p["symbol"] == name):
                self._mark(name)

    def _margin(self, symbol: str, volume: float, price: float) -> float:
        return self._spec(symbol)["margin"] * volume

    def clock(self) -> float:
        ask = getattr(self.source(), "clock", None)
        return ask() if ask else getattr(self, "_seen", 0.0) or time.time()

    def symbol_info(self, symbol: str) -> dict | None:
        try:
            return dict(self._spec(symbol))
        except ValueError:
            return None

    def tick(self, symbol: str) -> dict | None:
        found = self._quote(symbol) if self.connected else None
        if found and found["time"]:
            self._seen = max(getattr(self, "_seen", 0.0), float(found["time"]))   # broker clock
        return found

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        return self.source().rates(symbol, timeframe, count)

    def algo_allowed(self) -> bool:
        return True

    def positions(self, magic: int | None = None) -> list[dict]:
        return super().positions()   # only CHAMPIONS trades here, so a changed magic number must not hide them

    def tradable(self, symbol: str) -> bool:
        return self.source().tradable(symbol)

    def account(self) -> dict | None:
        acct = super().account()
        return dict(acct, server="CHAMPIONS paper", company="Practice account", login=1) if acct else None

    def daily_change_pct(self, symbol: str) -> float | None:
        return self.source().daily_change_pct(symbol)

    # ---- orders: filled with slippage and commission, so practice is not better than reality
    def open_market(self, symbol, side, volume, sl=0.0, tp=0.0, magic=0, comment="", deviation=25) -> dict:
        with self._lock:
            r = super().open_market(symbol, side, volume, sl=sl, tp=tp, magic=magic, comment=comment)
            if r["ok"]:
                fee, slip = self.costs()
                p, tick, sign = self._positions[r["ticket"]], self._quote(symbol), 1 if side == "BUY" else -1
                p["price_open"] = r["price"] = round(p["price_open"] + sign * slip * tick["spread_price"], self._spec(symbol)["digits"])
                p["time"], p["swap"] = int(tick["time"]), -round(fee * p["volume"], 2)
                self.save()
            return r

    def _close_at(self, pos: dict, price: float, reason: str) -> dict:
        tick = self._quote(pos["symbol"])
        if reason != "TP" and tick:
            price = round(price - (1 if pos["side"] == "BUY" else -1) * self.costs()[1] * tick["spread_price"], self._spec(pos["symbol"])["digits"])
        result = super()._close_at(pos, price, reason)
        if tick:
            self._closed[-1]["time"] = int(tick["time"])
        self._closed[-1]["exit"] = {"SL": "stop loss", "TP": "take profit"}.get(reason, reason)
        self.save()
        return result

    def modify_sl_tp(self, ticket: int, sl: float, tp: float | None = None) -> dict:
        with self._lock:
            r = super().modify_sl_tp(ticket, sl, tp)
            if r["ok"]:
                self.save()
            return r


class ChampionsRobot(Robot):
    def __init__(self, conn, chart, news, log, memory=None, balance: float = 10000.0, universe=lambda: []):
        self.opt = defaults()
        self.outer = conn
        self.paper = ChampionsPaper(lambda: self.outer, balance, lambda: (self.opt["commission"], self.opt["slippage"]))
        super().__init__(conn, chart, news, log, memory)
        self.bot, self.universe = "champions", universe
        self.views: dict[str, dict] = {}       # symbol -> candles read and the newest answer
        self.shift: tuple[float, float] = (0.0, 7200.0)
        saved = read_json("champions_trades.json", {})
        self.records: dict[str, dict] = saved.get("open") if isinstance(saved.get("open"), dict) else {}
        self.closed: list[dict] = saved.get("closed") if isinstance(saved.get("closed"), list) else []
        self.signals_seen: deque = deque(saved.get("signals") if isinstance(saved.get("signals"), list) else [], maxlen=200)
        self.used = {r["key"] for r in [*self.records.values(), *self.closed[-500:]]}
        self.checked = 0.0
        try:
            self.opt = clean_options(self.opt, read_json("champions.json", {}))
        except ValueError:
            log("WARN", "Saved settings were not valid, the standard ones are used")

    # ---- which account
    @property
    def conn(self):
        return self.paper if self.opt["execution"] == "paper" else self.outer

    @conn.setter
    def conn(self, value) -> None:
        self.outer = value

    def account_key(self, acct: dict | None = None) -> str:
        acct = acct or (self.conn.account() if self.conn.connected else None)
        return "" if not acct else "paper" if acct["server"] == "CHAMPIONS paper" else f"{acct['server']}:{acct['login']}"

    def save_records(self) -> None:
        self.closed = self.closed[-2000:]
        write_json("champions_trades.json", {"open": self.records, "closed": self.closed, "signals": list(self.signals_seen)})

    # ---- settings
    def set_options(self, changes: dict, save: bool = True) -> dict:
        with self.lock:
            new = clean_options(self.opt, changes)
            if new["execution"] != self.opt["execution"]:
                if self.running:
                    raise ValueError("Stop CHAMPIONS before you change where its orders go")
                if self.conn.connected and self.conn.positions(self.s.magic):
                    raise ValueError("Close the open CHAMPIONS trades before you change where its orders go")
                self.markets, self.day = {}, {}
            self.opt = new
            self.share()
            if save:
                write_json("champions.json", self.opt)
            return self.opt

    def share(self, magic: int | None = None) -> None:
        """The part of the settings that the shared loop needs. Nothing is taken from the other robots."""
        o = self.opt
        changes = {"lot_mode": o["lot_mode"], "lot": o["lot"], "risk_pct": o["risk_pct"], "burst": 1, "max_total": o["max_total"], "daily_loss_pct": o["daily_loss_pct"], "max_losses": o["max_losses"],
                   "pause_min": o["pause_min"], "news_minutes": o["news_minutes"], "cooldown_sec": 0, "tp_points": 0, "sl_points": 0, "trail_points": 0, "scope": "single"}
        if self.paper.guard:   # lot and limits are the same for all robots
            changes.update(self.paper.guard.shared())
        if magic and not any(m.basket for m in self.markets.values()):
            changes["magic"] = magic
        self.update(changes)

    # ---- start and stop
    def start(self, bot: str = "champions") -> None:
        with self.lock:
            if not self.conn.connected:
                raise ValueError("Not connected to MetaTrader 5, so there are no prices")
            acct = self.conn.account()
            if acct and acct["is_real"] and not real_money_allowed():
                raise ValueError("CHAMPIONS does not trade real money. Use Paper or a demo account. Its real-money switch is CHAMPIONS_LIVE in .env and it is off.")
            if not self.conn.algo_allowed():
                raise ValueError("Algo Trading is OFF in MetaTrader 5. Click the 'Algo Trading' button in the MT5 toolbar so it turns green.")
            self._load_day(acct)
            if self.day.get("locked"):
                raise ValueError("Daily loss limit was hit. CHAMPIONS is locked until tomorrow.")
            self.login, self.running, self.losses_in_row, self.pause_until, self.problem, self.first = acct["login"], True, 0, 0.0, None, 0.0
            self._stage("SCANNING", "Reading the market")
            self._markets()
            where = "its own paper account" if self.conn is self.paper else "the paper account of the app" if acct["simulated"] else "MetaTrader 5, REAL MONEY" if acct["is_real"] else "the MetaTrader 5 demo account"
            self.log("INFO", f"CHAMPIONS started on {where}, {'only ' + self.focus if self.opt['scope'] == 'single' else str(len(self.markets)) + ' markets'}. No trade is opened before every rule has passed.")

    def reset(self, conn) -> None:
        super().reset(conn)
        self.views.clear()

    def _markets(self) -> None:
        names = [self.focus] if self.opt["scope"] == "single" or not self.running else list(dict.fromkeys([self.focus, *self.universe()]))
        for name in names:
            if name and name not in self.markets:
                self.markets[name] = Market(name)
        self.markets = {n: m for n, m in self.markets.items() if n in names or m.basket}

    # ---- reading one market
    def _clock_shift(self, tick: dict) -> float:
        """Broker clock minus UTC, for the session times."""
        if hasattr(self.outer, "ended"):
            return 7200.0       # recorded prices: the clock is in the past
        found = round((tick["time"] - time.time()) / 1800) * 1800
        if abs(found) <= 14 * 3600 and time.time() - tick["time"] + found < 900:
            self.shift = (time.time(), float(found)) if found >= self.shift[1] or time.time() - self.shift[0] > 7200 else self.shift
        return self.shift[1]

    def view(self, m: Market, force: bool = False) -> dict | None:
        """The candles of a market. Read again when a new M5 candle can have closed."""
        v, now, tick = self.views.get(m.symbol), time.time(), m.tick
        if not tick:
            return v
        slot = int(tick["time"] // 300)
        if v and not force and v["slot"] == slot and (v["fresh"] or now - v["at"] < 5):
            return v
        got = {tf: self.conn.rates(m.symbol, tf, n) for tf, n in NEED.items()}
        for tf, sec in (("M5", 300), ("M15", 900), ("H1", 3600)):
            bars = got[tf]
            while bars and bars[-1]["time"] + sec > tick["time"]:    # still open
                bars.pop()
        if min(len(got["M5"]), len(got["M15"]), len(got["H1"])) < 70:
            self.views[m.symbol] = {"slot": slot, "at": now, "fresh": False, "tape": None, "answer": None, "error": "not enough candles yet"}
            return self.views[m.symbol]
        real, volumes = None, getattr(self.outer, "exchange_volume", None)
        if volumes:
            known = volumes(m.symbol, NEED["M5"])
            real = np.array([known.get(b["time"], 0) for b in got["M5"]], dtype=float) if known else None
        tape = Tape(got["M5"], got["M15"], got["H1"], self._clock_shift(tick), real)
        late = tick["time"] - got["M5"][-1]["time"] - 300
        self.views[m.symbol] = {"slot": slot, "at": now, "fresh": late < 300, "late": late, "tape": tape, "i": tape.n - 1, "answer": None, "error": "", "judged": 0.0}
        m.session(got["M5"][-1:] if late > 1800 else [])
        return self.views[m.symbol]

    def answer(self, m: Market) -> dict | None:
        """What the rules say now, with the price and spread of this moment."""
        v = self.view(m)
        if not v or not v["tape"] or not m.tick:
            return None
        o, info = self.opt, m.info or self.conn.symbol_info(m.symbol)
        value = abs(self.conn.money(m.symbol, "BUY", 1.0, m.tick["bid"], m.tick["bid"] * 1.001) or 0.0) / (m.tick["bid"] * 0.001) if o["commission"] else 0.0
        m1 = None
        if o["m1_confirm"]:
            m1 = [b for b in self.conn.rates(m.symbol, "M1", 6) if b["time"] + 60 <= m.tick["time"]]
        found = evaluate(v["tape"], v["i"], o, max(m.tick["spread_price"], info["point"] if info else 0.0), (m.tick["bid"], m.tick["ask"]), o["commission"] / value if value else 0.0, m1)
        v["answer"], v["judged"] = found, time.time()
        if found:
            self._remember(m, found)
        return found

    def _remember(self, m: Market, a: dict) -> None:
        """The signal history: a new line when the story of a sweep changes."""
        s = a["sides"][a["best"]]
        if not s["level"] or s["sweep"] == "waiting":
            return
        checks = {c["key"]: c for c in s["checks"]}
        bad = next((c for c in s["checks"] if c["status"] == "FAIL" and c["key"] != "entry" and c["needed"]), None)
        what = "setup complete" if s["ready"] else "rejected" if bad else "shift of dominance" if checks["shift"]["status"] == "PASS" else "sweep"
        why = f"{bad['name']}: {bad['text']}" if bad else checks["entry"]["text"] if s["ready"] else checks["shift" if what == "shift of dominance" else "sweep"]["text"]
        tag = f"{m.symbol}|{s['side']}|{s['key']:.0f}|{what}|{bad['key'] if bad else ''}"
        if any(x["tag"] == tag for x in self.signals_seen):
            return
        self.signals_seen.appendleft({"tag": tag, "time": a["time"], "symbol": m.symbol, "side": s["side"], "what": what, "why": why, "env": a["env"], "passed": s["passed"]})
        if self.running and what != "sweep":
            self.log("SIGNAL" if s["ready"] else "INFO", f"{m.symbol} {s['side']} {what}: {why}")

    # ---- the loop
    def step(self) -> None:
        if self.conn.connected:
            self._markets()
        super().step()
        if self.conn.connected and time.time() - self.checked > 20:
            self.checked = time.time()
            self._find_lost()

    def _follow_plan(self, used: int) -> int:
        now, read, opened = time.time(), 0, 0
        acct = None
        for m in sorted(self.markets.values(), key=lambda m: m.symbol != self.focus):
            if not m.tick:
                continue
            if now - m.trend_time > 5:
                m.info, m.tradable, m.trend_time = self.conn.symbol_info(m.symbol), self.conn.tradable(m.symbol), now
            v = self.views.get(m.symbol)
            stale = not v or v["slot"] != int(m.tick["time"] // 300) or not v["fresh"] and now - v["at"] > 5
            if stale and read >= PER_STEP:
                continue
            read += stale
            last = (v or {}).get("answer")
            if not stale and last and now - v["judged"] < (1.0 if m.symbol == self.focus or last["sides"][last["best"]]["passed"] >= 10 else 60.0):
                continue
            a = self.answer(m)
            if not a or a["decision"] == "NO TRADE" or m.basket:
                continue
            s = a["sides"][a["decision"]]
            why = self.blocked(m, s, used + opened)
            self.views[m.symbol]["blocked"] = why
            if why:
                self._warn(f"block{m.symbol}{s['key']}{why[:12]}", f"{m.symbol} {s['side']} setup is complete, but no order: {why}", 300)
                continue
            acct = acct or self.conn.account()
            opened += self._open(m, a, s, acct, used + opened)
        return opened

    def key(self, symbol: str, s: dict) -> str:
        return f"{symbol}|{s['side']}|{s['key']:.0f}"

    def blocked(self, m: Market, s: dict, used: int) -> str:
        """Why a complete setup is not traded: things that have nothing to do with the chart."""
        now, v = time.time(), self.views[m.symbol]
        event = self.news.blackout(m.symbol, self.s.news_minutes) if self.s.news_minutes and self.news else ""
        return ("this sweep was traded already" if self.key(m.symbol, s) in self.used else
                "the broker blocks trading here" if not m.tradable else "the market is closed" if not m.live else
                f"the newest candle is {v['late'] / 60:.0f} minutes late" if not v["fresh"] else
                f"news: {event}" if event else f"pause after losses, {(self.pause_until - now) / 60:.0f} min left" if self.pause_until > now else
                f"{used} of {self.s.max_total} positions are open" if used >= self.s.max_total else "wait a moment after a refused order" if m.cooldown_until > now else "")

    def _open(self, m: Market, a: dict, s: dict, acct: dict, used: int = 0) -> int:
        d, plan = m.info["digits"], s["plan"]
        sl, tp = round(plan["sl"], d), round(plan["tp"], d)
        reason = f"{s['level']['name']} swept and reclaimed, second attempt failed, {a['env'].lower()}"
        if not self._enter(m, s["side"], "CHAMPIONS", reason, self.s.max_total - used, {"sl": sl, "tp": tp, "hold": float("inf"), "fee": self.opt["commission"]}):
            return 0
        self.used.add(self.key(m.symbol, s))
        tickets = list(m.basket["tickets"])
        for ticket in tickets:
            self._record(m, a, s, acct, ticket, sl, tp, reason)
        m.basket["risk"] = sum(self.records[str(t)]["risk"] for t in tickets) * 1.3   # the stop at the broker ends the trade. This is only the net below it
        self.save_records()
        return len(tickets)

    def _record(self, m: Market, a: dict, s: dict, acct: dict, ticket: int, sl: float, tp: float, reason: str) -> None:
        d, plan = m.info["digits"], s["plan"]
        p = next((p for p in self.conn.positions(self.s.magic) if p["ticket"] == ticket), None)
        entry, lot = (p["price_open"], p["volume"]) if p else (m.basket["fill"], self.s.lot)
        money = lambda to: abs(self.conn.money(m.symbol, s["side"], lot, entry, to) or 0.0)  # noqa: E731
        fee, spread = self.opt["commission"] * lot, m.tick["spread_price"]
        self.records[str(ticket)] = {
            "ticket": ticket, "symbol": m.symbol, "side": s["side"], "lot": lot, "digits": d, "entry": entry, "first_sl": sl, "sl": sl, "tp": tp, "extreme": s["extreme"], "goal": plan["goal"], "key": self.key(m.symbol, s),
            "opened": float(p["time"] if p else m.tick["time"]), "reason": reason, "env": a["env"], "checks": [c["text"] for c in s["checks"] if c["status"] == "PASS"], "risk": round(money(sl) + fee, 2), "reward": round(money(tp) - fee, 2),
            "costs": round(money(entry + spread * (1 + 2 * self.opt["slippage"])) + fee, 2), "spread_cost": round(money(entry + spread), 2), "account": self.account_key(acct), "events": []}

    def _exits(self, m: Market, positions: list[dict]) -> None:
        if positions and m.basket is None:   # still open from before a restart
            risk = sum(self.records.get(str(p["ticket"]), {}).get("risk", 0.0) for p in positions)
            m.basket = {"side": positions[0]["side"], "tickets": [p["ticket"] for p in positions], "opened": time.time(), "risk": risk * 1.3, "target": None, "hold": float("inf"), "fill": positions[0]["price_open"]}
            self.log("INFO", f"Looking after {len(positions)} {m.symbol} CHAMPIONS trade that was already open")
        if positions:
            positions = self._manage(m, positions)
        super()._exits(m, positions)

    def _manage(self, m: Market, positions: list[dict]) -> list[dict]:
        """The rules for open trades, once for every finished M5 candle."""
        v = self.view(m)
        if not v or not v["tape"]:
            return positions
        left = []
        for p in positions:
            r = self.records.get(str(p["ticket"]))
            at = float(v["tape"].m5["t"][v["i"]])
            if not r or r.get("managed") == at:
                left.append(p)
                continue
            r["sl"] = p["sl"] or r["sl"]
            stop, leave, why = manage(v["tape"], v["i"], r, self.opt, m.tick["spread_price"])
            if leave:
                self._stage("CLOSING", f"{m.symbol}: {leave}", m.symbol)
                done = self.close([p], leave)[0]
                if not done["ok"]:
                    left.append(p)     # tried again with the next step
                    continue
                r["events"].append({"time": at + 300, "text": f"{leave}: {why}"})
            else:
                left.append(p)
                if stop is not None:
                    stop = round(stop, r["digits"])
                    done = self.conn.modify_sl_tp(p["ticket"], stop, p["tp"])
                    if not done["ok"]:
                        self._warn(f"stop{p['ticket']}", f"#{p['ticket']} stop not moved: {done['error']}")
                        continue
                    r["sl"] = stop
                    self.context.setdefault(p["ticket"], {})["trailed"] = True
                    r["events"].append({"time": at + 300, "text": f"stop {stop}: {why}"})
                    self.log("INFO", f"#{p['ticket']} {m.symbol} stop moved to {stop}: {why}")
            r["managed"] = at
            self.save_records()
        return left

    def _settle(self, m: Market) -> None:
        tickets = list(m.basket["tickets"])
        super()._settle(m)
        if m.basket is None:
            self._book(tickets)

    def _book(self, tickets: list[int]) -> None:
        """Moves finished trades from the open to the closed records, with the result from the account history."""
        deals = {d["ticket"]: d for d in self.conn.history(24 * MODEL_DAYS) if d["ticket"] in tickets}
        for t in tickets:
            r, d = self.records.get(str(t)), deals.get(t)
            if not r or not d:
                continue
            del self.records[str(t)]
            why = self.context.get(t, {}).get("exit") or d.get("exit") or "closed"
            r.update(exit=d["price_close"], closed=float(d["time"]), profit=round(d["profit"], 2), r=round(d["profit"] / r["risk"], 2) if r["risk"] else 0.0, why=why)
            r.pop("managed", None)
            self.closed.append(r)
        self.save_records()

    def _find_lost(self) -> None:
        """Trades that ended while the app was off."""
        key = self.account_key()
        held = {t for m in self.markets.values() if m.basket for t in m.basket["tickets"]} | {p["ticket"] for p in self.conn.positions(self.s.magic)}
        lost = [r["ticket"] for r in self.records.values() if r["account"] == key and r["ticket"] not in held]
        if lost:
            self._book(lost)

    # ---- buttons of the page
    def close_one(self, ticket: int) -> dict:
        with self.lock:
            p = next((p for p in self.conn.positions(self.s.magic) if p["ticket"] == ticket), None)
            if not p:
                raise ValueError("This is not an open CHAMPIONS trade")
            self.retry.pop(ticket, None)
            return self.close([p], "closed by you")[0]

    def new_paper(self, balance: float) -> None:
        """A fresh practice account. Its finished trades are removed, the ones on MT5 stay."""
        with self.lock:
            if self.running and self.conn is self.paper:
                raise ValueError("Stop CHAMPIONS first")
            if self.paper._positions:
                raise ValueError("Close the open paper trades first")
            self.paper.fresh_start(balance)
            if self.paper.guard:
                self.paper.guard.forget(self.paper)
            self.closed = [r for r in self.closed if r["account"] != "paper"]
            self.day = {}
            self.save_records()

    def wallet(self) -> dict:
        """For the live stream: its practice account, because those trades are not among the ones of MT5."""
        if self.conn is not self.paper or not self.paper.connected:
            return {"paper": self.conn is self.paper, "positions": [], "account": None}
        a = self.paper.account()
        return {"paper": True, "positions": self.paper.positions(self.s.magic), "account": {k: a[k] for k in ("currency", "balance", "equity", "margin", "margin_free", "margin_level", "leverage")} if a else None}

    # ---- what it says about itself
    def status(self) -> str:
        now, a = time.time(), (self.views.get(self.focus) or {}).get("answer")
        if self.records and any(m.basket for m in self.markets.values()):
            return "TRADE OPEN"
        if not self.running:
            return "LOCKED" if self.day.get("locked") else "STOPPED"
        if self.pause_until > now or not self.conn.connected:
            return "PAUSED"
        best = [v["answer"]["sides"][v["answer"]["best"]] for v in self.views.values() if v.get("answer")] if self.opt["scope"] != "single" else [a["sides"][a["best"]]] if a else []
        if any(s["ready"] for s in best):
            return "SETUP CONFIRMED"
        return "WAITING FOR SETUP" if any(s["sweep"] == "confirmed" for s in best) else "SCANNING"

    def _describe(self) -> None:
        held = [m for m in self.markets.values() if m.basket]
        if held:
            self._stage("MANAGING", f"{', '.join(m.basket['side'] + ' ' + m.symbol for m in held[:3])}, {sum(m.basket.get('floating', 0) for m in held):+.2f}")
        elif self.pause_until > time.time():
            self._stage("PAUSED", f"Losses in a row, scanning again in {(self.pause_until - time.time()) / 60:.0f} min")
        elif not any(m.live for m in self.markets.values()):
            self._stage("WAITING", "The market is closed. Scanning goes on by itself when it opens")
        else:
            self._stage("SCANNING", self.explain()[0])

    def explain(self) -> list[str]:
        """Why nothing is traded now, or why a trade is right, in plain sentences."""
        m, v = self.markets.get(self.focus), self.views.get(self.focus)
        a = v.get("answer") if v else None
        if m and m.basket:
            r = next((r for r in self.records.values() if r["symbol"] == m.symbol), None)
            if r:
                return [f"{r['side']} {r['symbol']} is open: {r['reason']}.", f"The trade is wrong when a candle closes beyond {r['extreme']:.{r['digits']}f}. The target is {r['tp']:.{r['digits']}f}, {r['goal']}.", *[f"{e['text']}." for e in r["events"][-3:]]]
        if not a:
            return [(v or {}).get("error") or "Reading the candles."]
        s, out = a["sides"][a["best"]], []
        if s["ready"]:
            why = v.get("blocked") or ("CHAMPIONS is stopped" if not self.running else "")
            out.append(f"{s['side']} setup is complete on {self.focus}." + (f" No order: {why}." if why else ""))
        else:
            missing = [c for c in s["checks"] if c["status"] != "PASS" and c["needed"] and c["key"] != "entry"]
            if a["env"] == "TRANSITION":   # said once in plain words, then what else is missing
                out.append(f"No trade on {self.focus}: H1 structure, M15 structure and value do not agree, so no direction is forced.")
                missing = [c for c in missing if c["key"] not in ("context", "state")]
            stops = [c for c in missing if c["status"] in ("FAIL", "UNAVAILABLE")]
            c = None
            if not out:
                c = (stops or missing)[0]
                out.append(f"{'No ' + s['side'] if stops else 'Waiting for a ' + s['side']} on {self.focus}. {c['name']}: {c['text'] or TOLD[c['status']]}.")
            out += [f"{x['name']}: {x['text']}." for x in missing if x is not c and x["text"]][:4]
        out.append(f"H1: {a['h1_text']}. M15: {a['m15_text']}. Value: {a['value']['text']}.")
        return out

    def stats_of(self, key: str) -> dict:
        rows = [r for r in self.closed if r["account"] == key]
        won, lost = sum(r["profit"] for r in rows if r["profit"] > 0), -sum(r["profit"] for r in rows if r["profit"] <= 0)
        total = peak = fall = 0.0
        for r in rows:
            total += r["profit"]
            peak, fall = max(peak, total), max(fall, max(peak, total) - total)
        n = len(rows)
        rs = np.array([r["r"] for r in rows], dtype=float)
        err = 1.96 * float(rs.std(ddof=1)) / n ** 0.5 if n > 1 else None
        return {"trades": n, "won": sum(r["profit"] > 0 for r in rows), "net": round(total, 2), "profit_factor": round(won / lost, 2) if lost else None, "drawdown": round(fall, 2), "avg_r": round(float(rs.mean()), 2) if n else None,
                "low": round(float(rs.mean()) - err, 2) if err is not None else None, "high": round(float(rs.mean()) + err, 2) if err is not None else None, "costs": round(sum(r["costs"] for r in rows), 2), "spread": round(sum(r["spread_cost"] for r in rows), 2)}

    def planned(self, symbol: str, a: dict) -> dict:
        """The lot that the risk engine gives the better side of this answer."""
        s = a["sides"][a["best"]]
        d = (self.conn.symbol_info(symbol) or {"digits": 5})["digits"]
        return self.conn.guard.size(self.conn, symbol, s["side"], round(s["plan"]["sl"], d), round(s["plan"]["tp"], d), magic=self.s.magic, count=self.s.burst, fee=self.opt["commission"], goal=True) if self.conn.guard else {"ok": True, "lot": self.s.lot, "why": ""}

    def look(self) -> dict:
        """Everything for the page."""
        conn, focus = self.conn, self.focus
        with self.lock:
            on = conn.connected
            acct = conn.account() if on else None
            m = self.markets.get(focus)
            if on and (m is None or not self.running):   # the page is open while the robot is stopped: read only the market on the chart
                self._markets()
                m = self.markets[focus]
                m.see(conn.tick(focus))
                m.info, m.tradable = conn.symbol_info(focus), conn.tradable(focus)
                v = self.views.get(focus)
                if not v or not v.get("answer") or time.time() - v["judged"] > 1:
                    self.answer(m)
            v, key = self.views.get(focus) or {}, self.account_key(acct)
            positions = conn.positions(self.s.magic) if on else []
            a, info = v.get("answer"), (m.info if m else None) or {}
            opened = [{**p, **{k: r[k] for k in ("first_sl", "extreme", "risk", "reward", "costs", "reason", "events", "goal", "env", "digits")}, "r": round((p["profit"] + p["swap"]) / r["risk"], 2) if r["risk"] else 0.0} if (r := self.records.get(str(p["ticket"]))) else p for p in positions]
            plan, money = a["sides"][a["best"]]["plan"] if a else None, None
            if plan and info:
                side, one = a["best"], abs(conn.money(focus, a["best"], 1.0, plan["entry"], plan["sl"]) or 0.0)
                deal = self.planned(focus, a)
                size = deal["lot"]
                extra = plan["cost"] - (m.tick["spread_price"] if m.tick else 0.0)
                unit = one / plan["risk"] if plan["risk"] else 0.0
                money = {"lot": size, "risk": round((plan["risk"] + extra) * unit * size, 2), "reward": round((abs(plan["tp"] - plan["entry"]) - extra) * unit * size, 2), "cost": round(plan["cost"] * unit * size, 2), "side": side, "why": deal["why"]}
            return {
                "status": self.status(), "running": self.running, "detail": self.detail, "problem": self.problem, "options": self.opt, "magic": self.s.magic, "symbol": focus, "digits": info.get("digits", 2), "live": bool(m and m.live), "tradable": bool(m and m.tradable),
                "account": {"kind": "paper" if key == "paper" else "app paper" if acct and acct["simulated"] else "real" if acct and acct["is_real"] else "demo", "balance": acct["balance"], "equity": acct["equity"], "currency": acct["currency"]} if acct else None,
                "real_allowed": real_money_allowed(), "tick": m.tick if m else None, "answer": self._slim(a), "money": money, "explain": self.explain(), "error": v.get("error", ""), "late": v.get("late"), "context": self._context(v),
                "open": opened, "closed": [r for r in self.closed if r["account"] == key][::-1][:300], "stats": self.stats_of(key), "signals": [{k: x[k] for k in x if k != "tag"} for x in list(self.signals_seen)[:80]],
                "others_list": sorted(({"symbol": n, "env": x["answer"]["env"], "side": x["answer"]["best"], "passed": x["answer"]["sides"][x["answer"]["best"]]["passed"], "ready": x["answer"]["decision"] != "NO TRADE"} for n, x in self.views.items() if x.get("answer") and n in self.markets), key=lambda x: -x["passed"])[:40] if self.opt["scope"] == "watchlist" else []}

    @staticmethod
    def _slim(a: dict | None) -> dict | None:
        return a and {**a, "sides": a["sides"]}

    def _context(self, v: dict) -> dict | None:
        """Levels for the dashboard: sessions, days, swings and value areas."""
        tape = v.get("tape")
        if not tape:
            return None
        c, i, when = tape.m5, v["i"], float(tape.m5["t"][v["i"]]) + 300
        seen, sessions = set(), []
        for s in reversed(tape.sessions()):
            if s["name"] in seen:
                continue
            seen.add(s["name"])
            sessions.append({"name": s["name"], "high": float(c["h"][s["a"]:s["b"]].max()), "low": float(c["l"][s["a"]:s["b"]].min()), "open": s["ends"] > when, "from": float(c["t"][s["a"]])})
        k = len(tape.days) - 1
        day = next(({"high": float(c["h"][a:b].max()), "low": float(c["l"][a:b].min())} for _, a, b in reversed(tape.days[:k]) if b - a >= 12), None)
        swings = {tf: {kind: [float(x) for x in tape.last_swings(tf, kind, when, 2)][::-1] for kind in ("high", "low")} for tf in ("H1", "M15")}
        return {"sessions": sessions, "day": day, "swings": swings, "source": tape.source, "ticks": tape.has_ticks, "candle": when, "clock": float(tape.shift[-1]) / 3600}


def schema() -> list[dict]:
    """The settings form of the page is drawn from this list."""
    return [{"key": k, "first": v[0], "low": None if isinstance(v[1], tuple) else v[1], "high": v[2], "choices": list(v[1]) if isinstance(v[1], tuple) else None, "label": v[3], "group": v[4]} for k, v in OPTIONS.items() if k not in CENTRAL]


__all__ = ["CHECKS", "ChampionsPaper", "ChampionsRobot", "real_money_allowed", "schema"]
