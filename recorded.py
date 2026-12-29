"""Paper mode: a practice account that plays back REAL recorded prices from MetaTrader 5.

Every tick, candle, lot limit, contract value and margin comes from the broker.
The recording ends at the broker's last tick and starts REPLAY_HOURS earlier, so
the robot can also practise when the market is closed. Orders are filled in
memory and never reach the broker.
"""
from __future__ import annotations

import time
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone

import numpy as np

import mt5_connector as base
from config import env_first
from feeds import TF_SECONDS, PaperConnector, mt5


class RecordedConnector(PaperConnector):
    backend = "RECORDED"

    def __init__(self, real, balance: float):
        super().__init__(balance=balance)
        self.real = real
        self.anchor: list[str] = []  # the symbol whose last tick ends the recording, best first
        self.hours = float(env_first("REPLAY_HOURS") or 8)
        self.begin = self.end = self.started = 0.0
        self._specs: dict[str, dict] = {}
        self._candles: dict[tuple, tuple[list[dict], list[float]]] = {}
        self._loaded: dict[tuple, int] = {}
        self._next_ticket = int(time.time())

    # ---- clock of the recording (broker time)
    def clock(self) -> float:
        return min(self.begin + time.time() - self.started, self.end)

    @property
    def ended(self) -> bool:
        return self.connected and self.clock() >= self.end

    def restart(self) -> None:
        with self._lock:
            if not self._positions:
                self.started = time.time()

    def connect(self, discover: bool = True) -> tuple[bool, str]:
        if not self.real.connected:
            return False, "Paper mode plays back real prices, so it needs MetaTrader 5 to be open and logged in"
        for name in self.anchor:
            symbol = self.real.resolve([name])
            tick = self.real.tick(symbol) if symbol and self.real.select(symbol) else None
            if tick and tick["time"]:
                acct = self.real.account() or {}
                self._currency, self._leverage = acct.get("currency", "USD"), acct.get("leverage", 100)
                self.end, self.started = float(tick["time"]), time.time()
                self.begin = self.end - self.hours * 3600
                self._series.clear()
                self._candles.clear()
                self._loaded.clear()
                self.connected = True
                return True, "Recorded prices loaded"
        return False, "MetaTrader 5 has no recorded prices for the symbol on the chart"

    # ---- data from the broker
    def _series_for(self, symbol: str) -> dict:
        found = self._series.get(symbol)
        if found is None:
            with self.real._lock:
                rows = mt5.copy_ticks_range(symbol, self._when(self.begin - 3600), self._when(self.end + 1), mt5.COPY_TICKS_INFO)
            if rows is None or not len(rows):
                found = {"t": np.zeros(0), "bid": np.zeros(0), "ask": np.zeros(0)}
            else:
                keep = (rows["bid"] > 0) & (rows["ask"] >= rows["bid"])
                found = {"t": rows["time_msc"][keep] / 1000.0, "bid": rows["bid"][keep].astype(float), "ask": rows["ask"][keep].astype(float)}
            self._series[symbol] = found
        return found

    @staticmethod
    def _when(seconds: float) -> datetime:
        return datetime.fromtimestamp(seconds, timezone.utc)

    def _bars(self, symbol: str, timeframe: str, count: int = 1) -> tuple[list[dict], list[float]]:
        """Candles up to the end of the recording. Only as many as asked for: old history can be a slow download."""
        key = (symbol, timeframe)
        count += int(self.hours * 3600 / TF_SECONDS[timeframe]) + 2
        if key not in self._candles or self._loaded[key] < count:
            self._loaded[key] = count
            with self.real._lock:
                rows = mt5.copy_rates_from(symbol, base.TIMEFRAME_MAP[timeframe], self._when(self.end), count)
            bars = [] if rows is None else [{"time": int(r["time"]), **{k: float(r[k]) for k in ("open", "high", "low", "close")}, "volume": int(r["tick_volume"])} for r in rows]
            self._candles[key] = bars, [b["time"] for b in bars]
        return self._candles[key]

    def _spec(self, symbol: str) -> dict:
        spec = self._specs.get(symbol)
        if spec is None:
            info, tick = self.real.symbol_info(symbol), self.real.tick(symbol)
            if not info or not tick:
                raise ValueError(f"{symbol} has no prices at this broker")
            price = tick["ask"] or tick["bid"]
            value = self.real.money(symbol, "BUY", 100.0, price, price * 1.001)  # 100 lots, because the answer is rounded to cents
            value = value / (price * 0.1) if value else info["contract_size"]
            spec = self._specs[symbol] = {
                **info, "contract": value, "margin": self.real.margin_for(symbol, "BUY", 1.0, price) or price * value / self._leverage}
        return spec

    def _margin(self, symbol: str, volume: float, price: float) -> float:
        return self._spec(symbol)["margin"] * volume

    # ---- same interface as the live connector
    def symbol_info(self, symbol: str) -> dict | None:
        try:
            return dict(self._spec(symbol))
        except ValueError:
            return None

    def _quote(self, symbol: str) -> dict | None:
        s, now, spec = self._series_for(symbol), self.clock(), self._spec(symbol)
        i = int(np.searchsorted(s["t"], now, side="right")) - 1
        if i >= 0:
            bid, ask, when = float(s["bid"][i]), float(s["ask"][i]), float(s["t"][i])
        else:  # no tick yet in this recording: the last finished candle
            bars, times = self._bars(symbol, "M1")
            n = bisect_right(times, now - 60)
            if not n:
                return None
            bid, when = bars[n - 1]["close"], bars[n - 1]["time"]
            ask = round(bid + spec["spread"] * spec["point"], spec["digits"])
        return {"bid": bid, "ask": ask, "time": int(when), "spread_price": ask - bid, "spread_points": (ask - bid) / spec["point"]}

    def ticks(self, symbol: str, seconds: float):
        s, now = self._series_for(symbol), self.clock()
        a, b = np.searchsorted(s["t"], [now - seconds, now], side="right")
        bid, ask = s["bid"][a:b], s["ask"][a:b]
        return s["t"][a:b], (bid + ask) / 2, bid, ask

    def _sync(self, symbol: str | None = None) -> None:
        for name in {p["symbol"] for p in self._positions.values()}:
            self._mark(name)

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        if not self.connected:
            return []
        self._bars(symbol, timeframe, count)  # a download must not hold up the robot, so it happens before the lock
        with self._lock:
            now, sec = self.clock(), TF_SECONDS.get(timeframe, 60)
            bars, times = self._bars(symbol, timeframe, count)
            done = bisect_right(times, now - sec)
            out = [dict(b) for b in bars[max(0, done - count):done]]
            # the candle that is still forming: finished minutes plus the ticks of this minute
            start, minute = now // sec * sec, now // 60 * 60
            m1, m1_times = self._bars(symbol, "M1")
            parts = m1[bisect_left(m1_times, start):bisect_right(m1_times, now - 60)]
            s = self._series_for(symbol)
            a, b = np.searchsorted(s["t"], [minute, now], side="right")
            if b > a:
                bid = s["bid"][a:b]
                parts = [*parts, {"open": float(bid[0]), "high": float(bid.max()), "low": float(bid.min()), "close": float(bid[-1]), "volume": int(b - a)}]
            if parts:
                out.append({"time": int(start), "open": parts[0]["open"], "high": max(p["high"] for p in parts), "low": min(p["low"] for p in parts),
                            "close": parts[-1]["close"], "volume": sum(p["volume"] for p in parts)})
            return out[-count:]

    def daily_change_pct(self, symbol: str) -> float | None:
        with self._lock:
            quote, days = self._quote(symbol) if self.connected else None, self.rates(symbol, "D1", 2)
            return (quote["bid"] / days[0]["close"] - 1) * 100 if quote and len(days) == 2 else None

    def account(self) -> dict | None:
        acct = super().account()
        return dict(acct, server="Recorded prices", company="Practice account") if acct else None

    def catalog(self) -> list[dict]:
        return [dict(s, tradable=True, note="") for s in self.real.catalog()]

    def resolve(self, names: list[str]) -> str | None:
        return self.real.resolve(names)

    def select(self, symbol: str) -> bool:
        if not self.real.select(symbol) or not self.symbol_info(symbol):
            return False
        self._series_for(symbol)
        self._bars(symbol, "M1", 100)
        self._bars(symbol, "D1", 2)
        with self._lock:
            return bool(self._quote(symbol))
