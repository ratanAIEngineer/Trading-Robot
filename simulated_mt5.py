"""Offline market simulator that exposes the exact same API as MT5Connector.

Used automatically when the MetaTrader5 package is unavailable (macOS/Linux) or
when the user explicitly picks "Run simulation". It is clearly badged
SIMULATED in the UI and never touches a broker account.
"""
from __future__ import annotations

import random
import threading
import time
from collections import deque

from risk import widens
from trading_math import clamp_volume, pip_for

STEP_SECONDS = 0.35

SPECS: dict[str, dict] = {
    "XAUUSD": {"base": 2648.00, "digits": 2, "point": 0.01, "contract": 100.0, "sigma": 0.15, "spread": (12, 46), "desc": "Gold vs US Dollar"},
    "XAGUSD": {"base": 31.400, "digits": 3, "point": 0.001, "contract": 5000.0, "sigma": 0.004, "spread": (18, 70), "desc": "Silver vs US Dollar"},
    "EURUSD": {"base": 1.08420, "digits": 5, "point": 0.00001, "contract": 100000.0, "sigma": 0.00003, "spread": (6, 24), "desc": "Euro vs US Dollar"},
    "GBPUSD": {"base": 1.26750, "digits": 5, "point": 0.00001, "contract": 100000.0, "sigma": 0.00004, "spread": (8, 28), "desc": "British Pound vs US Dollar"},
    "USDJPY": {"base": 149.820, "digits": 3, "point": 0.001, "contract": 100000.0, "sigma": 0.006, "spread": (8, 26), "desc": "US Dollar vs Japanese Yen"},
    "BTCUSD": {"base": 67420.0, "digits": 1, "point": 0.1, "contract": 1.0, "sigma": 6.0, "spread": (160, 900), "desc": "Bitcoin vs US Dollar"},
    "AAPL": {"base": 228.40, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.06, "spread": (20, 60), "desc": "Apple Inc."},
    "TSLA": {"base": 342.10, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.12, "spread": (40, 140), "desc": "Tesla Inc."},
    "MSFT": {"base": 428.20, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.09, "spread": (30, 90), "desc": "Microsoft Corp."},
    "NVDA": {"base": 138.50, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.08, "spread": (20, 70), "desc": "NVIDIA Corp."},
    "AMZN": {"base": 186.30, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.07, "spread": (20, 60), "desc": "Amazon.com Inc."},
    "GOOGL": {"base": 168.90, "digits": 2, "point": 0.01, "contract": 1.0, "sigma": 0.06, "spread": (20, 60), "desc": "Alphabet Inc."},
}

ALIASES = {"GOLD": "XAUUSD", "SILVER": "XAGUSD"}


def _find_spec(symbol: str) -> dict:
    upper = (symbol or "").upper()
    for alias, target in ALIASES.items():
        if alias in upper:
            upper = target
            break
    if upper in SPECS:
        return dict(SPECS[upper])
    for key, spec in SPECS.items():
        if key in upper or upper in key:
            return dict(spec)
    return {"base": 100.0, "digits": 2, "point": 0.01, "contract": 100.0, "sigma": 0.03, "spread": (10, 34)}


class _SimSeries:
    """Random-walk price series that builds bars quickly so the demo feels live."""

    def __init__(self, symbol: str, spec: dict, bar_seconds: float, rng: random.Random, history: int = 280):
        self.symbol = symbol
        self.spec = spec
        self.digits = int(spec["digits"])
        self.point = float(spec["point"])
        self.sigma = float(spec["sigma"])
        self.rng = rng
        self.bar_seconds = max(0.02, float(bar_seconds))
        self._price = float(spec["base"])
        self._dir = rng.choice([-1, 1])
        self._phase_left = rng.randint(60, 200)
        self._last_step = time.time()
        # bar timestamps stay aligned with the wall clock (buckets of bar_seconds)
        self._bucket = int(time.time() // self.bar_seconds)
        self._next_bar_time = int(self._bucket * self.bar_seconds)
        self.bars: deque[dict] = deque(maxlen=900)
        self.spread_points = float(rng.randint(spec["spread"][0], spec["spread"][0] + 8))

        t = self._next_bar_time - history * 60
        for _ in range(history):
            o = self._price
            hi = o
            lo = o
            for _ in range(22):
                self._step_price()
                hi = max(hi, self._price)
                lo = min(lo, self._price)
            self.bars.append(
                {
                    "time": t,
                    "open": round(o, self.digits),
                    "high": round(hi, self.digits),
                    "low": round(lo, self.digits),
                    "close": round(self._price, self.digits),
                    "volume": rng.randint(40, 190),
                }
            )
            t += 60
        self._cur = {
            "time": self._next_bar_time,
            "open": round(self._price, self.digits),
            "high": round(self._price, self.digits),
            "low": round(self._price, self.digits),
            "close": round(self._price, self.digits),
            "volume": 0,
        }
        self.bars.append(self._cur)

    def _step_price(self) -> None:
        if self._phase_left <= 0:
            self._dir = 1 if self.rng.random() < 0.5 else -1
            self._phase_left = self.rng.randint(80, 280)
        self._phase_left -= 1
        drift = self._dir * self.sigma * 0.42
        self._price = max(self._price + drift + self.rng.gauss(0.0, self.sigma), self.spec["base"] * 0.2)

    def _roll_bar(self, bar_time: int) -> None:
        rng = self.rng
        lo_sp, hi_sp = self.spec["spread"]
        base_sp = lo_sp + max(4, (hi_sp - lo_sp) // 3)
        spread = int(rng.gauss(base_sp, 5))
        if rng.random() < 0.05:
            spread += rng.randint(8, hi_sp - lo_sp)
        self.spread_points = float(max(lo_sp, min(hi_sp, spread)))
        t = max(int(bar_time), self._cur["time"])
        price = round(self._price, self.digits)
        self._cur = {"time": t, "open": price, "high": price, "low": price, "close": price, "volume": 0}
        self.bars.append(self._cur)

    def advance(self) -> bool:
        now = time.time()
        steps = int((now - self._last_step) / STEP_SECONDS)
        if steps <= 0:
            return False
        steps = min(steps, 40)
        self._last_step += steps * STEP_SECONDS
        for _ in range(steps):
            self._step_price()
            price = round(self._price, self.digits)
            cur = self._cur
            cur["high"] = max(cur["high"], price)
            cur["low"] = min(cur["low"], price)
            cur["close"] = price
            cur["volume"] += 1
        bucket = int(now // self.bar_seconds)
        if bucket != self._bucket:
            rolls = min(max(1, bucket - self._bucket), 6)
            first = bucket - rolls + 1
            for b in range(first, bucket + 1):
                self._roll_bar(int(b * self.bar_seconds))
            self._bucket = bucket
        return True


class SimConnector:
    """Paper-trading connector backed by _SimSeries."""

    backend = "SIM"
    simulated = True
    guard = None   # the risk engine. The app always sets it

    def __init__(self, balance: float = 10000.0, bar_seconds: float = 12.0, seed: int | None = None):
        self._lock = threading.RLock()
        self.connected = False
        self.is_real = False
        self._balance = float(balance)
        self._leverage = 100
        self._currency = "USD"
        self._bar_seconds = bar_seconds
        self._rng = random.Random(seed)
        self._series: dict[str, _SimSeries] = {}
        self._positions: dict[int, dict] = {}
        self._closed: list[dict] = []
        self._next_ticket = 500101
        self.last_error = ""

    # ------------------------------------------------------------------ setup
    def connect(self, discover: bool = True) -> tuple[bool, str]:
        with self._lock:
            self.connected = True
            return True, "Simulated feed connected (paper trading, no real orders)"

    def shutdown(self) -> None:
        with self._lock:
            self.connected = False

    # ------------------------------------------------------------------ internals
    def _spec(self, symbol: str) -> dict:
        return _find_spec(symbol)

    def _margin(self, symbol: str, volume: float, price: float) -> float:
        return price * self._spec(symbol)["contract"] * volume / self._leverage

    def clock(self) -> float:
        return time.time()

    def _series_for(self, symbol: str) -> _SimSeries:
        series = self._series.get(symbol)
        if series is None:
            series = _SimSeries(symbol, self._spec(symbol), self._bar_seconds, self._rng)
            self._series[symbol] = series
        return series

    def _sync(self, symbol: str | None = None) -> None:
        for sym in list(self._series.keys()):
            if symbol is not None and sym != symbol:
                continue
            self._series[sym].advance()
            self._mark(sym)

    def _quote(self, symbol: str) -> dict | None:
        series = self._series_for(symbol)
        series.advance()
        digits = series.digits
        half = series.spread_points * series.point / 2.0
        bid = round(series._price - half, digits)
        ask = round(series._price + half, digits)
        if ask - bid < series.point:
            ask = round(bid + series.point, digits)
        spread_price = ask - bid
        return {
            "bid": bid,
            "ask": ask,
            "time": int(time.time()),
            "spread_price": spread_price,
            "spread_points": spread_price / series.point if series.point > 0 else 0.0,
        }

    def _contract(self, symbol: str) -> float:
        return float(self._spec(symbol)["contract"])

    def _mark(self, symbol: str) -> None:
        quote = self._quote(symbol)
        if not quote:
            return
        bid, ask = quote["bid"], quote["ask"]
        contract = self._contract(symbol)
        for ticket, pos in list(self._positions.items()):
            if pos["symbol"] != symbol:
                continue
            is_buy = pos["side"] == "BUY"
            pos["price_current"] = bid if is_buy else ask
            direction = 1.0 if is_buy else -1.0
            pos["profit"] = round((pos["price_current"] - pos["price_open"]) * contract * pos["volume"] * direction, 2)
            hit_price = None
            hit_reason = ""
            sl, tp = pos["sl"], pos["tp"]
            if is_buy:
                if sl > 0 and bid <= sl:
                    hit_price, hit_reason = min(sl, bid), "SL"  # a jump fills at the worse price
                elif tp > 0 and bid >= tp:
                    hit_price, hit_reason = tp, "TP"
            else:
                if sl > 0 and ask >= sl:
                    hit_price, hit_reason = max(sl, ask), "SL"
                elif tp > 0 and ask <= tp:
                    hit_price, hit_reason = tp, "TP"
            if hit_price is not None:
                self._close_at(pos, hit_price, hit_reason)

    def _close_at(self, pos: dict, price: float, reason: str) -> dict:
        is_buy = pos["side"] == "BUY"
        direction = 1.0 if is_buy else -1.0
        profit = round((price - pos["price_open"]) * self._contract(pos["symbol"]) * pos["volume"] * direction, 2)
        profit += float(pos["swap"])
        self._balance = round(self._balance + profit, 2)
        self._closed.append(
            {
                "ticket": pos["ticket"],
                "profit": profit,
                "price": price,
                "reason": reason,
                "time": int(self.clock()),
                "symbol": pos["symbol"],
                "side": pos["side"],
                "volume": pos["volume"],
                "magic": pos["magic"],
            }
        )
        self._positions.pop(pos["ticket"], None)
        return {"ok": True, "ticket": pos["ticket"], "price": price, "profit": round(profit, 2), "error": ""}

    # ------------------------------------------------------------------ data
    def account(self) -> dict | None:
        with self._lock:
            if not self.connected:
                return None
            self._sync()
            margin = 0.0
            profit = 0.0
            for pos in self._positions.values():
                margin += self._margin(pos["symbol"], pos["volume"], pos["price_current"])
                profit += pos["profit"] + pos["swap"]
            equity = self._balance + profit
            margin_free = equity - margin
            margin_level = (equity / margin * 100.0) if margin > 0 else 0.0
            return {
                "login": 88001234,
                "name": "SIM Pilot",
                "server": "ASTRA-SIM",
                "company": "Simulated Liquidity Desk",
                "currency": self._currency,
                "balance": round(self._balance, 2),
                "equity": round(equity, 2),
                "margin": round(margin, 2),
                "margin_free": round(margin_free, 2),
                "margin_level": round(margin_level, 2),
                "profit": round(profit, 2),
                "leverage": self._leverage,
                "trade_mode": 0,
                "is_real": False,
                "backend": self.backend,
                "simulated": True,
            }

    def symbol_info(self, symbol: str) -> dict | None:
        with self._lock:
            spec = self._spec(symbol)
            lo, hi = spec["spread"]
            digits = int(spec["digits"])
            point = float(spec["point"])
            return {
                "name": symbol,
                "digits": digits,
                "point": point,
                "pip": pip_for(symbol, digits, point),
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "contract_size": float(spec["contract"]),
                "tick_size": point,
                "tick_value": float(spec["contract"]) * point,
                "filling": 2,
                "stops_level": 0,
                "spread": (lo + hi) // 2,
                "currency_profit": "USD",
                "description": "Simulated instrument",
            }

    def tick(self, symbol: str) -> dict | None:
        with self._lock:
            if not self.connected:
                return None
            return self._quote(symbol)

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        with self._lock:
            if not self.connected:
                return []
            series = self._series_for(symbol)
            series.advance()
            bars = list(series.bars)
            return [dict(b) for b in bars[-int(count):]]

    def symbols(self) -> list[dict]:
        with self._lock:
            return sorted(
                [
                    {
                        "name": name,
                        "description": str(spec.get("desc", name)),
                        "digits": int(spec["digits"]),
                        "point": float(spec["point"]),
                    }
                    for name, spec in SPECS.items()
                ],
                key=lambda item: item["name"],
            )

    def daily_change_pct(self, symbol: str) -> float | None:
        with self._lock:
            if not self.connected:
                return None
            series = self._series_for(symbol)
            quote = self._quote(symbol)
            if not quote or not series.bars:
                return None
            base = float(series.bars[0]["open"])
            return ((float(quote["bid"]) - base) / base * 100.0) if base else None

    def positions(self, magic: int | None = None) -> list[dict]:
        with self._lock:
            if not self.connected:
                return []
            self._sync()
            out = []
            for pos in sorted(self._positions.values(), key=lambda p: p["ticket"]):
                if magic is not None and int(pos["magic"]) != int(magic):
                    continue
                out.append(dict(pos))
            return out

    # ------------------------------------------------------------------ trading
    def validate_volume(self, symbol: str, volume: float) -> float:
        info = self.symbol_info(symbol)
        return clamp_volume(volume, info["volume_min"], info["volume_max"], info["volume_step"])

    def open_market(
        self,
        symbol: str,
        side: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        magic: int = 0,
        comment: str = "ASTRA",
        deviation: int = 25,
    ) -> dict:
        with self._lock:
            if not self.connected:
                return {"ok": False, "error": "not connected"}
            quote = self._quote(symbol)
            spec = self._spec(symbol)
            if not quote:
                return {"ok": False, "error": "no quote"}
            acct = self.account()
            if acct is None:
                return {"ok": False, "error": "no account"}
            side = side.upper()
            refused = self.guard.check(self, symbol, side, float(volume), float(sl or 0), float(tp or 0), int(magic)) if self.guard else ""
            if refused:
                return {"ok": False, "error": f"Risk control: {refused}", "risk": True}
            vol = self.validate_volume(symbol, volume)
            price = round(quote["ask"] if side == "BUY" else quote["bid"], spec["digits"])
            needed = self._margin(symbol, vol, price)
            if needed > acct["margin_free"]:
                return {"ok": False, "error": "Not enough money", "retcode": 10019}
            ticket = self._next_ticket
            self._next_ticket += 1
            self._positions[ticket] = {
                "ticket": ticket,
                "symbol": symbol,
                "side": side,
                "volume": vol,
                "price_open": price,
                "price_current": price,
                "sl": round(float(sl), spec["digits"]) if sl else 0.0,
                "tp": round(float(tp), spec["digits"]) if tp else 0.0,
                "swap": 0.0,
                "profit": 0.0,
                "time": int(self.clock()),
                "magic": int(magic),
                "comment": comment,
            }
            result = {"ok": True, "ticket": ticket, "price": price, "volume": vol, "retcode": 10009, "error": ""}
            if self.guard:
                self.guard.sent(self, symbol, side, float(sl), int(magic), result)
            return result

    def modify_sl_tp(self, ticket: int, sl: float, tp: float | None = None) -> dict:
        with self._lock:
            pos = self._positions.get(int(ticket))
            if pos is None:
                return {"ok": False, "error": "position not found"}
            if widens(pos, float(sl)):
                return {"ok": False, "error": "A stop loss is never removed or moved further away"}
            quote = self._quote(pos["symbol"])
            spec = self._spec(pos["symbol"])
            if not quote:
                return {"ok": False, "error": "no quote"}
            new_sl = round(float(sl), spec["digits"])
            new_tp = float(pos["tp"]) if tp is None else round(float(tp), spec["digits"])
            if pos["side"] == "BUY":
                if new_sl >= quote["bid"] or (new_tp and new_tp <= quote["bid"]):
                    return {"ok": False, "error": "Invalid stops"}
            else:
                if new_sl and new_sl <= quote["ask"]:
                    return {"ok": False, "error": "Invalid stops"}
                if new_tp and new_tp >= quote["ask"]:
                    return {"ok": False, "error": "Invalid stops"}
            pos["sl"] = new_sl if new_sl > 0 else pos["sl"]
            pos["tp"] = new_tp
            return {"ok": True, "sl": pos["sl"], "tp": pos["tp"]}

    def close_position(self, ticket: int, reason: str = "manual", deviation: int = 30) -> dict:
        with self._lock:
            pos = self._positions.get(int(ticket))
            if pos is None:
                return {"ok": False, "ticket": int(ticket), "error": "position not found"}
            quote = self._quote(pos["symbol"])
            if not quote:
                return {"ok": False, "ticket": int(ticket), "error": "no quote"}
            price = quote["bid"] if pos["side"] == "BUY" else quote["ask"]
            return self._close_at(pos, price, reason)

    def close_all(self, magic: int, reason: str = "close all") -> list[dict]:
        results: list[dict] = []
        with self._lock:
            for ticket, pos in list(self._positions.items()):
                if int(pos["magic"]) != int(magic):
                    continue
                results.append(self.close_position(ticket, reason=reason))
        return results

    def closed_deal_for(self, position_id: int) -> dict | None:
        with self._lock:
            for deal in reversed(self._closed):
                if deal["ticket"] == int(position_id):
                    return dict(deal)
            return None
