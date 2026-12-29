"""Order flow: who is pushing the price now, buyers or sellers?

Two real sources from the broker:
  ticks - every price change. A change up means buyers pushed, a change down means sellers pushed.
  book  - the waiting buy and sell orders (depth of market), for symbols where the broker shares it.

It is one broker's data, not the whole world market. No broker shows what other
people earned: their trades and profits are private.
"""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

WINDOWS = {"now": 30, "short": 300, "hour": 3600}


def pressure(times, mids, seconds: float) -> dict:
    """Share of the price movement made by buyers in the last `seconds`."""
    if len(times) < 2:
        return {"buy": 50, "moves": 0}
    recent = times >= times[-1] - seconds
    steps = np.diff(mids[recent])
    up, down = float(steps[steps > 0].sum()), float(-steps[steps < 0].sum())
    return {"buy": round(100 * up / (up + down)) if up + down else 50, "moves": int(np.count_nonzero(steps))}


def per_minute(times, mids, count: int = 30) -> list[int]:
    """For each of the last minutes: up moves minus down moves."""
    if len(times) < 2:
        return []
    minute, way = (times[1:] // 60).astype(int), np.sign(np.diff(mids))
    last = int(times[-1] // 60)
    return [int(way[minute == m].sum()) for m in range(last - count + 1, last + 1)]


def last_changes(times, mids, bids, asks, count: int = 14) -> list[dict]:
    """The newest price changes, newest first, with the side that pushed each one."""
    out = []
    for i in range(len(mids) - 1, max(0, len(mids) - 200), -1):
        move = float(mids[i] - mids[i - 1])
        if move:
            out.append({"time": float(times[i]), "bid": float(bids[i]), "ask": float(asks[i]), "move": move, "side": "BUY" if move > 0 else "SELL"})
        if len(out) == count:
            break
    return out


def from_candles(bars: list[dict]) -> tuple:
    """When a symbol has no tick data yet: walk each M1 candle through its open, high, low and close."""
    t, p = [], []
    for b in bars:
        middle = (b["low"], b["high"]) if b["close"] >= b["open"] else (b["high"], b["low"])
        for i, price in enumerate((b["open"], *middle, b["close"])):
            t.append(b["time"] + i * 15)
            p.append(price)
    return np.array(t, dtype=float), np.array(p, dtype=float)


def balance(book: list[dict]) -> dict | None:
    """Waiting buy orders against waiting sell orders, and the biggest one on each side."""
    buys, sells = [r for r in book if r["side"] == "BUY"], [r for r in book if r["side"] == "SELL"]
    total = sum(r["size"] for r in buys + sells)
    if not buys or not sells or not total:
        return None
    return {"buy": round(100 * sum(r["size"] for r in buys) / total),
            "bids": sorted(buys, key=lambda r: -r["price"])[:8], "asks": sorted(sells, key=lambda r: r["price"])[:8],
            "big_buy": max(buys, key=lambda r: r["size"]), "big_sell": max(sells, key=lambda r: r["size"])}


class FlowMonitor:
    """Reads the flow of the chart symbol every second and of the whole watchlist in turn."""

    def __init__(self, desk):
        self.desk, self.seen = desk, 0.0
        self.now: dict = {}
        self.table: dict[str, dict] = {}
        self._mode, self._next = "", 0
        self.readings: deque = deque(maxlen=40)  # what NOVA read and decided, one row each time it changed
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="flow", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def measure(self, symbol: str) -> dict:
        conn = self.desk.conn
        found = conn.ticks(symbol, WINDOWS["hour"])
        source = "ticks"
        if found is None or len(found[0]) < 20:
            found, source = from_candles(conn.rates(symbol, "M1", 60)), "candles"
        times, mids = found[:2]
        return {"symbol": symbol, "source": source, "time": time.time(), "minutes": per_minute(times, mids),
                "ticks": len(times) if source == "ticks" else 0, "at": float(times[-1]) if len(times) else 0.0,
                "changes": last_changes(*found) if len(found) == 4 else [], **{name: pressure(times, mids, s) for name, s in WINDOWS.items()}}

    def note(self) -> None:
        """Add a row to the reading log when the numbers or the decision changed."""
        f, nova = self.now, self.desk.nova
        plan = self.desk.planner.current() if nova.running else None
        gates = {g["name"]: g for g in nova.plan_gates} if nova.running else {}
        missing = [n for n, g in gates.items() if not g["ok"]]
        m = nova.markets.get(f["symbol"])
        decision = "OFF" if not nova.running else "IN TRADE" if m and m.basket else "DRAWING" if not plan else missing[0] if missing else "ENTER"
        row = {"symbol": f["symbol"], "time": f["at"], "now": f["now"]["buy"], "short": f["short"]["buy"], "hour": f["hour"]["buy"], "moves": f["now"]["moves"],
               "book": f["book"]["buy"] if f.get("book") else None, "plan": plan["side"] if plan else None, "decision": decision}
        if self.readings and self.readings[0]["symbol"] != row["symbol"]:
            self.readings.clear()
        if not self.readings or any(self.readings[0][k] != row[k] for k in row if k != "time"):
            self.readings.appendleft(row)

    def current(self, symbol: str) -> dict | None:
        """The flow of this symbol if it is fresh, else None."""
        f = self.now
        return f if f and f["symbol"] == symbol and time.time() - f["time"] < 6 else None

    def view(self) -> dict:
        rows = sorted(self.table.values(), key=lambda r: -abs(r["short"] - 50))
        return {"now": self.current(self.desk.focus), "table": rows, "readings": [r for r in list(self.readings) if r["symbol"] == self.desk.focus][:14]}

    def _loop(self) -> None:
        while not self._stop.wait(0.8):
            desk = self.desk
            if not desk.conn.connected or (time.time() - self.seen > 15 and not desk.nova.running):
                continue
            try:
                if self._mode != desk.mode:
                    self._mode, self.table, self.now = desk.mode, {}, {}
                    self.readings.clear()
                symbol = desk.focus
                self.now = {**self.measure(symbol), "book": balance(desk.conn.book(symbol))}
                self.note()
                markets = list(desk.robot.markets.values())
                self.table = {k: v for k, v in self.table.items() if k in desk.robot.markets}
                for _ in range(min(4, len(markets))):  # a few per round, so the broker connection stays free for orders
                    self._next = (self._next + 1) % len(markets)
                    m = markets[self._next]
                    if m.live:
                        f = self.measure(m.symbol)
                        self.table[m.symbol] = {"symbol": m.symbol, "short": f["short"]["buy"], "hour": f["hour"]["buy"], "ticks": f["ticks"],
                                                "traded": desk.conn.traded(m.symbol), "change": m.change}
                    else:
                        self.table.pop(m.symbol, None)
            except Exception as exc:
                desk.nova._warn("flow", f"Order flow: {type(exc).__name__}: {exc}")
