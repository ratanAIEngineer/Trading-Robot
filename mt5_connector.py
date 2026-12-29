"""MetaTrader 5 connector.

Attaches to the MetaTrader 5 terminal that is already installed, running and
logged in on this PC (official `MetaTrader5` package). All public methods are
thread-safe: the UI polls them and the robot engine trades through them.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from config import mt5_credentials
from risk import widens
from trading_math import clamp_volume, pip_for

try:  # the package is Windows-only; elsewhere the app runs with the simulator
    import MetaTrader5 as mt5  # type: ignore
except Exception:  # pragma: no cover - depends on the OS
    mt5 = None  # type: ignore

TIMEFRAME_MAP: dict[str, Any] = {}
if mt5 is not None:
    TIMEFRAME_MAP = {
        "M1": mt5.TIMEFRAME_M1,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "D1": mt5.TIMEFRAME_D1,
    }

KNOWN_RETCODES = {
    10004: "Requote",
    10006: "Request rejected",
    10009: "Done",
    10013: "Invalid request",
    10014: "Invalid volume",
    10015: "Invalid price",
    10016: "Invalid stops",
    10017: "Trade disabled",
    10018: "Market closed",
    10019: "Not enough money",
    10020: "Prices changed",
    10021: "No quotes",
    10027: "AutoTrading disabled by client",
    10030: "Unsupported filling mode",
    10031: "No connection to trade server",
    10038: "Close volume exceeds position",
    10041: "Order activation rejected",
}

SUCCESS_RETCODES = {10008, 10009, 10010}


def retcode_text(code: int) -> str:
    return KNOWN_RETCODES.get(code, f"retcode {code}")


class MT5Connector:
    """Live connector to the running MetaTrader 5 terminal."""

    backend = "MT5"
    simulated = False
    guard = None   # the risk engine. Without it this connector sends no order at all
    shift = 0      # broker clock minus the clock of this PC, in seconds
    _shift_at = 0.0

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.connected = False
        self.is_real = False
        self._symbol_cache: dict[str, dict] = {}
        self.last_error = ""

    # ------------------------------------------------------------------ setup
    def _candidate_terminals(self) -> list[str]:
        """Likely terminal64.exe paths (env override + installed MT5 folders on Windows)."""
        candidates: list[str] = []
        env_path = mt5_credentials().get("path", "")
        if env_path:
            candidates.append(env_path)
        if sys.platform != "win32":
            return candidates
        roots = {os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")}
        keywords = ("meta", "mt5", "trader", "forex")
        for root in sorted(roots):
            if not root or not os.path.isdir(root):
                continue
            try:
                entries = list(os.scandir(root))
            except OSError:
                continue
            for entry in entries:
                if not entry.is_dir():
                    continue
                if not any(key in entry.name.lower() for key in keywords):
                    continue
                for exe in ("terminal64.exe", "terminal.exe"):
                    exe_path = os.path.join(entry.path, exe)
                    if os.path.exists(exe_path) and exe_path not in candidates:
                        candidates.append(exe_path)
                        break
        return candidates[:5]

    def connect(self, discover: bool = True) -> tuple[bool, str]:
        with self._lock:
            if mt5 is None:
                msg = "MetaTrader5 package is not available (install it on Windows: pip install MetaTrader5)"
                self.last_error = msg
                return False, msg
            if self.connected:
                return True, "Already connected"
            try:
                kwargs: dict[str, Any] = {}
                creds = mt5_credentials()
                login, password, server = creds["login"], creds["password"], creds["server"]
                used_env_login = bool(login and password and server)
                if used_env_login:
                    try:
                        kwargs.update(login=int(login), password=password, server=server)
                    except ValueError:
                        used_env_login = False
                        self.last_error = f"MT5_LOGIN in .env is not a number: {login!r}"

                attempts: list[str] = []
                ok = False
                paths = self._candidate_terminals() if discover else []
                for path in paths:
                    try:
                        ok = mt5.initialize(path, **kwargs)
                    except Exception as exc:  # pragma: no cover - depends on terminal
                        ok = False
                        attempts.append(f"{os.path.basename(path)}: {exc}")
                    if ok:
                        break
                    attempts.append(f"{os.path.basename(path)}: {mt5.last_error()}")
                    try:
                        mt5.shutdown()
                    except Exception:
                        pass
                if not ok:
                    try:
                        ok = mt5.initialize(**kwargs)  # default terminal (last used / auto-launch)
                    except Exception as exc:  # pragma: no cover - depends on terminal
                        ok = False
                        attempts.append(f"default: {exc}")
                    if not ok:
                        attempts.append(f"default: {mt5.last_error()}")
                if not ok:
                    detail = "; ".join(attempts[-4:]) if attempts else str(mt5.last_error())
                    self.last_error = (
                        f"MT5 initialize failed ({detail}). Open MetaTrader 5, log in and let Algo Trading run, "
                        "or set MT5_TERMINAL_PATH to your terminal64.exe in .env"
                    )
                    return False, self.last_error
                info = mt5.account_info()
                if info is None:
                    err = mt5.last_error()
                    mt5.shutdown()
                    self.last_error = f"MT5 connected but no account_info ({err}). Log in inside the terminal."
                    return False, self.last_error
                self.connected = True
                self.is_real = int(getattr(info, "trade_mode", 0)) == 2
                self.last_error = ""
                self._symbol_cache.clear()
                kind = "REAL" if self.is_real else "DEMO"
                source = " · login from .env" if used_env_login else ""
                return True, f"Connected to {info.server} · account {info.login} ({kind}){source}"
            except Exception as exc:  # pragma: no cover - depends on terminal
                self.last_error = f"MT5 connect error: {exc}"
                return False, self.last_error

    def shutdown(self) -> None:
        with self._lock:
            self.connected = False
            if mt5 is not None:
                try:
                    mt5.shutdown()
                except Exception:
                    pass

    # ------------------------------------------------------------------ data
    def account(self) -> dict | None:
        with self._lock:
            if mt5 is None or not self.connected:
                return None
            try:
                info = mt5.account_info()
            except Exception as exc:
                self.last_error = str(exc)
                return None
            if info is None:
                self.connected = False
                self.last_error = f"MT5 account_info lost: {mt5.last_error()}"
                return None
            trade_mode = int(getattr(info, "trade_mode", 0))
            self.is_real = trade_mode == 2
            return {
                "login": int(info.login),
                "name": str(info.name or ""),
                "server": str(info.server or ""),
                "company": str(info.company or ""),
                "currency": str(info.currency or "USD"),
                "balance": float(info.balance),
                "equity": float(info.equity),
                "margin": float(info.margin),
                "margin_free": float(info.margin_free),
                "margin_level": float(info.margin_level or 0.0),
                "profit": float(info.profit),
                "leverage": int(info.leverage or 1),
                "trade_mode": trade_mode,
                "is_real": self.is_real,
                "backend": self.backend,
                "simulated": False,
            }

    def symbol_info(self, symbol: str) -> dict | None:
        with self._lock:
            if mt5 is None or not self.connected:
                return None
            try:
                info = mt5.symbol_info(symbol)
                if info is None:
                    mt5.symbol_select(symbol, True)
                    info = mt5.symbol_info(symbol)
            except Exception as exc:
                self.last_error = str(exc)
                return None
            if info is None:
                return None
            digits = int(info.digits)
            point = float(info.point)
            result = {
                "name": str(info.name),
                "digits": digits,
                "point": point,
                "pip": pip_for(symbol, digits, point),
                "volume_min": float(info.volume_min),
                "volume_max": float(info.volume_max),
                "volume_step": float(info.volume_step),
                "contract_size": float(info.trade_contract_size),
                "tick_size": float(info.trade_tick_size),
                "tick_value": float(info.trade_tick_value_loss or info.trade_tick_value),
                "filling": int(getattr(info, "filling_mode", 0)),
                "stops_level": int(getattr(info, "trade_stops_level", 0) or 0),
                "spread": int(getattr(info, "spread", 0) or 0),
                "currency_profit": str(getattr(info, "currency_profit", "USD") or "USD"),
                "description": str(getattr(info, "description", "") or ""),
            }
            self._symbol_cache[symbol] = result
            return result

    def tick(self, symbol: str) -> dict | None:
        with self._lock:
            if mt5 is None or not self.connected:
                return None
            try:
                t = mt5.symbol_info_tick(symbol)
            except Exception as exc:
                self.last_error = str(exc)
                return None
            if t is None or not t.bid or not t.ask:
                return None
            info = self._symbol_cache.get(symbol) or self.symbol_info(symbol)
            point = float(info["point"]) if info else 0.01
            now = time.time()
            shift = round((t.time - now) / 1800) * 1800
            if abs(shift) <= 14 * 3600 and abs(t.time - now - shift) < 120 and (shift >= self.shift or now - self._shift_at > 3600):  # an old price says nothing about the clock
                self.shift, self._shift_at = shift, now
            spread_price = float(t.ask) - float(t.bid)
            return {
                "bid": float(t.bid),
                "ask": float(t.ask),
                "time": int(t.time),
                "spread_price": spread_price,
                "spread_points": spread_price / point if point > 0 else 0.0,
            }

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        with self._lock:
            if mt5 is None or not self.connected:
                return []
            tf = TIMEFRAME_MAP.get(timeframe.upper(), TIMEFRAME_MAP.get("M5"))
            try:
                data = mt5.copy_rates_from_pos(symbol, tf, 0, int(count))
            except Exception as exc:
                self.last_error = str(exc)
                return []
            if data is None or len(data) == 0:
                return []
            bars: list[dict] = []
            for row in data:
                bars.append(
                    {
                        "time": int(row["time"]),
                        "open": float(row["open"]),
                        "high": float(row["high"]),
                        "low": float(row["low"]),
                        "close": float(row["close"]),
                        "volume": int(row["tick_volume"]),
                    }
                )
            return bars

    def symbols(self) -> list[dict]:
        """Every tradable symbol the broker exposes (for the symbol picker + market watch)."""
        with self._lock:
            if mt5 is None or not self.connected:
                return []
            try:
                raw = mt5.symbols_get()
            except Exception as exc:
                self.last_error = str(exc)
                return []
            out: list[dict] = []
            for s in raw or []:
                name = str(getattr(s, "name", "") or "")
                if not name:
                    continue
                mode = int(getattr(s, "trade_mode", 4) or 0)
                if mode == 0:  # SYMBOL_TRADE_MODE_DISABLED
                    continue
                out.append(
                    {
                        "name": name,
                        "description": str(getattr(s, "description", "") or ""),
                        "digits": int(getattr(s, "digits", 2) or 2),
                        "point": float(getattr(s, "point", 0.01) or 0.01),
                    }
                )
            out.sort(key=lambda item: item["name"])
            return out[:800]

    def daily_change_pct(self, symbol: str) -> float | None:
        """Change vs previous daily close (falls back to today's open)."""
        with self._lock:
            if mt5 is None or not self.connected:
                return None
            try:
                data = mt5.copy_rates_from_pos(symbol, TIMEFRAME_MAP["D1"], 0, 2)
            except Exception:
                return None
            if data is None or len(data) == 0:
                return None
            tick = self.tick(symbol)
            if not tick:
                return None
            base = float(data[-2]["close"]) if len(data) >= 2 else float(data[-1]["open"])
            if base <= 0:
                return None
            return (float(tick["bid"]) - base) / base * 100.0

    def positions(self, magic: int | None = None) -> list[dict]:
        with self._lock:
            if mt5 is None or not self.connected:
                return []
            try:
                raw = mt5.positions_get()
            except Exception as exc:
                self.last_error = str(exc)
                return []
            if raw is None:
                return []
            out: list[dict] = []
            for p in raw:
                if magic is not None and int(p.magic) != int(magic):
                    continue
                out.append(
                    {
                        "ticket": int(p.ticket),
                        "symbol": str(p.symbol),
                        "side": "BUY" if int(p.type) == mt5.POSITION_TYPE_BUY else "SELL",
                        "volume": float(p.volume),
                        "price_open": float(p.price_open),
                        "price_current": float(p.price_current),
                        "sl": float(p.sl),
                        "tp": float(p.tp),
                        "swap": float(p.swap),
                        "profit": float(p.profit),
                        "time": int(p.time),
                        "magic": int(p.magic),
                        "comment": str(p.comment or ""),
                    }
                )
            return out

    # ------------------------------------------------------------------ trading
    def validate_volume(self, symbol: str, volume: float) -> float:
        info = self.symbol_info(symbol)
        if not info:
            return round(float(volume), 2)
        return clamp_volume(volume, info["volume_min"], info["volume_max"], info["volume_step"])

    def _filling_candidates(self, info: dict) -> list[int]:
        mask = int(info.get("filling", 0) or 0)
        preferred: list[int] = []
        if mask & 2:
            preferred.append(mt5.ORDER_FILLING_IOC)
        if mask & 1:
            preferred.append(mt5.ORDER_FILLING_FOK)
        preferred.append(mt5.ORDER_FILLING_RETURN)
        preferred.append(mt5.ORDER_FILLING_IOC)
        preferred.append(mt5.ORDER_FILLING_FOK)
        unique: list[int] = []
        for mode in preferred:
            if mode not in unique:
                unique.append(mode)
        return unique

    def _send(self, request: dict, info: dict | None = None) -> tuple[bool, Any, str]:
        """Send an order request, falling back through filling modes on retcode 10030."""
        fillings = self._filling_candidates(info) if info else [mt5.ORDER_FILLING_RETURN]
        last_res = None
        for mode in fillings:
            req = dict(request)
            req["type_filling"] = mode
            try:
                res = mt5.order_send(req)
            except Exception as exc:
                return False, None, f"order_send error: {exc}"
            if res is None:
                return False, None, f"order_send returned None ({mt5.last_error()})"
            last_res = res
            if res.retcode in SUCCESS_RETCODES:
                return True, res, retcode_text(res.retcode)
            if res.retcode != 10030:
                break
        if last_res is None:
            return False, None, "no order result"
        text = str(getattr(last_res, "comment", "") or "").strip()
        return False, last_res, f"{retcode_text(int(last_res.retcode))}{' · ' + text if text else ''}"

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
            if mt5 is None or not self.connected:
                return {"ok": False, "error": "not connected"}
            info = self.symbol_info(symbol)
            tick = self.tick(symbol)
            if not info or not tick:
                return {"ok": False, "error": "symbol or tick unavailable"}
            side = side.upper()
            refused = self.guard.check(self, symbol, side, float(volume), float(sl or 0), float(tp or 0), int(magic)) if self.guard else "no risk engine is connected"
            if refused:
                return {"ok": False, "error": f"Risk control: {refused}", "risk": True}
            vol = clamp_volume(volume, info["volume_min"], info["volume_max"], info["volume_step"])
            price = tick["ask"] if side == "BUY" else tick["bid"]
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": float(vol),
                "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
                "price": float(price),
                "sl": float(round(sl, info["digits"])) if sl else 0.0,
                "tp": float(round(tp, info["digits"])) if tp else 0.0,
                "deviation": int(deviation),
                "magic": int(magic),
                "comment": (comment or "ASTRA")[:27],
                "type_time": mt5.ORDER_TIME_GTC,
            }
            ok, res, msg = self._send(request, info)
            if not ok:
                self.last_error = msg
                return {"ok": False, "error": msg, "retcode": int(getattr(res, "retcode", 0) or 0)}
            ticket = int(getattr(res, "order", 0) or 0)
            if ticket == 0:
                ticket = int(getattr(res, "deal", 0) or 0)
            filled = float(getattr(res, "price", 0) or price)
            result = {
                "ok": True,
                "ticket": ticket,
                "price": filled,
                "volume": float(getattr(res, "volume", vol) or vol),
                "retcode": int(res.retcode),
                "error": "",
            }
            self.guard.sent(self, symbol, side, float(sl), int(magic), result)
            return result

    def modify_sl_tp(self, ticket: int, sl: float, tp: float | None = None) -> dict:
        with self._lock:
            if mt5 is None or not self.connected:
                return {"ok": False, "error": "not connected"}
            pos = self._position_by_ticket(ticket)
            if pos is None:
                return {"ok": False, "error": "position not found"}
            if widens(pos, sl):
                return {"ok": False, "error": "A stop loss is never removed or moved further away"}
            info = self.symbol_info(pos["symbol"])
            digits = info["digits"] if info else 2
            target_tp = float(pos["tp"]) if tp is None else float(tp)
            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": pos["symbol"],
                "position": int(ticket),
                "sl": float(round(sl, digits)),
                "tp": float(round(target_tp, digits)),
                "magic": int(pos["magic"]),
            }
            ok, res, msg = self._send(request, info)
            if not ok:
                self.last_error = msg
                return {"ok": False, "error": msg}
            return {"ok": True, "sl": float(round(sl, digits)), "tp": target_tp}

    def _position_by_ticket(self, ticket: int) -> dict | None:
        for p in self.positions():
            if p["ticket"] == int(ticket):
                return p
        return None

    def close_position(self, ticket: int, reason: str = "manual", deviation: int = 30) -> dict:
        with self._lock:
            if mt5 is None or not self.connected:
                return {"ok": False, "ticket": int(ticket), "error": "not connected"}
            pos = self._position_by_ticket(ticket)
            if pos is None:
                return {"ok": False, "ticket": int(ticket), "error": "position not found"}
            return self._close_pos(pos, reason=reason, deviation=deviation)

    def _close_pos(self, pos: dict, reason: str = "manual", deviation: int = 30) -> dict:
        symbol = pos["symbol"]
        info = self.symbol_info(symbol)
        tick = self.tick(symbol)
        if not info or not tick:
            return {"ok": False, "ticket": pos["ticket"], "error": "symbol or tick unavailable"}
        is_buy = pos["side"] == "BUY"
        price = tick["bid"] if is_buy else tick["ask"]
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(pos["volume"]),
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "position": int(pos["ticket"]),
            "price": float(price),
            "deviation": int(deviation),
            "magic": int(pos["magic"]),
            "comment": f"ASTRA {reason}"[:27],
            "type_time": mt5.ORDER_TIME_GTC,
        }
        ok, res, msg = self._send(request, info)
        profit = float(pos["profit"]) + float(pos["swap"])
        if not ok:
            self.last_error = msg
            return {"ok": False, "ticket": pos["ticket"], "error": msg, "profit": profit}
        price_done = float(getattr(res, "price", 0) or price)
        return {"ok": True, "ticket": pos["ticket"], "price": price_done, "profit": profit, "error": ""}

    def close_all(self, magic: int, reason: str = "close all") -> list[dict]:
        results: list[dict] = []
        for pos in self.positions(magic):
            results.append(self._close_pos(pos, reason=reason))
        return results

    def closed_deal_for(self, position_id: int) -> dict | None:
        """Look up the closing deal of a position in recent history (for log lines)."""
        with self._lock:
            if mt5 is None or not self.connected:
                return None
            try:
                date_from = datetime.now() - timedelta(days=3)
                date_to = datetime.now() + timedelta(hours=2)
                deals = mt5.history_deals_get(date_from, date_to)
            except Exception:
                return None
            if not deals:
                return None
            total_profit = 0.0
            last_price = 0.0
            last_time = 0
            reason_code = None
            found = False
            for d in deals:
                if int(getattr(d, "position_id", 0)) != int(position_id):
                    continue
                if int(getattr(d, "entry", -1)) != mt5.DEAL_ENTRY_OUT:
                    continue
                found = True
                total_profit += float(d.profit) + float(getattr(d, "swap", 0.0)) + float(getattr(d, "commission", 0.0))
                last_price = float(d.price)
                last_time = int(d.time)
                reason_code = int(getattr(d, "reason", 0))
            if not found:
                return None
            reason = "closed"
            if reason_code == mt5.DEAL_REASON_SL:
                reason = "SL"
            elif reason_code == mt5.DEAL_REASON_TP:
                reason = "TP"
            elif reason_code in (mt5.DEAL_REASON_CLIENT, mt5.DEAL_REASON_MOBILE, mt5.DEAL_REASON_WEB):
                reason = "manual"
            elif reason_code == mt5.DEAL_REASON_EXPERT:
                reason = "robot"
            return {"ticket": int(position_id), "profit": total_profit, "price": last_price, "reason": reason, "time": last_time}


class OfflineConnector:
    """Placeholder used when the MetaTrader5 package is missing.

    It never simulates anything: the app stays visibly disconnected until MT5
    is available (or the user explicitly starts it with --sim).
    """

    backend = "MT5"
    simulated = False
    connected = False
    is_real = False

    def __init__(self, message: str):
        self.last_error = message
        self._message = message

    def connect(self, discover: bool = True) -> tuple[bool, str]:
        self.last_error = self._message
        return False, self._message

    def shutdown(self) -> None:
        pass

    def account(self):
        return None

    def symbol_info(self, symbol: str):
        return None

    def tick(self, symbol: str):
        return None

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        return []

    def symbols(self) -> list[dict]:
        return []

    def daily_change_pct(self, symbol: str):
        return None

    def positions(self, magic: int | None = None) -> list[dict]:
        return []

    def validate_volume(self, symbol: str, volume: float) -> float:
        return float(volume)

    def open_market(self, symbol: str, side: str, volume: float, sl: float = 0.0, tp: float = 0.0, magic: int = 0,
                    comment: str = "ASTRA", deviation: int = 25) -> dict:
        return {"ok": False, "error": self._message}

    def modify_sl_tp(self, ticket: int, sl: float, tp: float | None = None) -> dict:
        return {"ok": False, "error": self._message}

    def close_position(self, ticket: int, reason: str = "manual", deviation: int = 30) -> dict:
        return {"ok": False, "ticket": int(ticket), "error": self._message}

    def close_all(self, magic: int, reason: str = "close all") -> list[dict]:
        return []

    def closed_deal_for(self, position_id: int):
        return None


def mt5_available() -> bool:
    return mt5 is not None


def create_connector(force_sim: bool = False, sim_balance: float = 10000.0):
    """Return the real MT5 connector when possible, otherwise the simulator (only if asked)."""
    if not force_sim and mt5 is not None:
        return MT5Connector()
    from simulated_mt5 import SimConnector
    return SimConnector(balance=sim_balance)
