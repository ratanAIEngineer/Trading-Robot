"""One risk engine for all robots and for every order you place yourself.

Two doors, and both use the same rules:
  size()   works out the lot of a planned trade, before an order is made
  check()  is asked by the connector itself, in the moment an order is sent. Without a yes nothing leaves this computer

The lot comes from the money you allow to lose, never from a wish for profit:
  money to risk = equity x risk %            loss of 1 lot = the broker's own calculation from entry to stop loss
  lot = money to risk / loss of 1 lot        rounded DOWN to the broker's volume step
It never looks at earlier results, so a loss can not make the next lot bigger.
"""
from __future__ import annotations

import json
import math
import threading
import time

from config import live_allowed

# setting: (first value, lowest, highest)
LIMITS = {
    "reference": (10000.0, 100, 100_000_000),   # the account size you have in mind. Only compared, unless cap_reference is on
    "risk_pct": (0.25, 0.05, 2.0),              # what one new trade may lose, % of equity
    "max_risk_pct": (0.5, 0.05, 2.0),           # what all positions of one robot in one market may lose together
    "daily_loss_pct": (2.0, 0.5, 10.0),
    "portfolio_pct": (0.75, 0.05, 6.0),         # all open trades of all robots together
    "max_positions": (9, 1, 20),
    "group": (3, 1, 10),                        # so many positions are opened together. They share the risk of one trade
    "fixed_lot": (0.01, 0.0001, 100.0),
    "min_profit": (1.0, 0.0, 10_000.0),         # a robot skips a trade whose target would win less than this, in account money
}
SWITCHES = {"cap_reference": False, "fixed_on": False, "live": False}
MARGIN_LEVEL = 400.0      # after the order the margin level must stay above this %
SAME_VALUE = 0.05         # the two broker figures for one lot may differ this much
CENT = 0.006


def defaults() -> dict:
    return {k: v[0] for k, v in LIMITS.items()} | dict(SWITCHES)


def clean(old: dict, changes: dict) -> dict:
    new = dict(old)
    for key, value in changes.items():
        if key in SWITCHES:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be on or off")
            new[key] = value
            continue
        if key not in LIMITS:
            raise ValueError(f"unknown risk setting {key}")
        first, low, high = LIMITS[key]
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number") from None
        if not math.isfinite(number) or not low <= number <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        if isinstance(first, int) and number != int(number):
            raise ValueError(f"{key} must be a whole number")
        new[key] = type(first)(number)
    if not new["risk_pct"] <= new["max_risk_pct"] <= new["portfolio_pct"]:
        raise ValueError("Risk per trade must not be above the maximum per trade, and that must not be above the limit for all trades together")
    return new


def floor_step(volume: float, step: float) -> float:
    return round(math.floor(volume / step + 1e-9) * step, 8)


def widens(position: dict, sl: float) -> bool:
    """Would this stop loss allow a bigger loss than the one the trade has now?"""
    old = position.get("sl") or 0.0
    return bool(old) and (not sl or (sl - old) * (1 if position["side"] == "BUY" else -1) < -1e-9)


class RiskEngine:
    def __init__(self, folder, names, log=lambda channel, text: None):
        """folder(): where risk.json is kept. names(): magic number -> robot, for all robots and their manual orders."""
        self.folder, self.names, self.log = folder, names, log
        self.settings, self.stopped, self.locks, self.peaks = defaults(), False, {}, {}
        self._books: dict[int, tuple] = {}
        self._history: dict[int, tuple] = {}
        self._values: dict[tuple, tuple] = {}
        self._sent: list[dict] = []
        self._disk = threading.Lock()
        self._saved_peak = 0.0
        try:
            saved = json.loads((folder() / "risk.json").read_text())
            self.settings = clean(self.settings, {k: v for k, v in saved["settings"].items() if k in self.settings})
            self.stopped, self.locks = bool(saved.get("stopped")), dict(saved.get("locks") or {})
            self.peaks = {k: [float(v[0]), float(v[1])] for k, v in (saved.get("peaks") or {}).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            log("WARN", "Saved risk settings could not be read. The safe standard values are used, live trading is off")

    # ------------------------------------------------------------ settings
    def save(self) -> None:
        with self._disk:
            path = self.folder() / "risk.json"
            fresh = path.with_suffix(".new")
            peaks = {k: v for k, v in self.peaks.items() if k != "paper"}   # the practice account starts again with every start
            fresh.write_text(json.dumps({"settings": self.settings, "stopped": self.stopped, "locks": {k: v for k, v in self.locks.items() if k != "paper"}, "peaks": peaks}, indent=1))
            fresh.replace(path)

    def update(self, changes: dict) -> dict:
        self.settings = clean(self.settings, changes)
        self._books.clear()
        self.save()
        return self.settings

    def shared(self) -> dict:
        """The settings of every robot that come from here."""
        return {"lot_mode": "fixed" if self.settings["fixed_on"] else "risk", "risk_pct": self.settings["risk_pct"], "daily_loss_pct": self.settings["daily_loss_pct"], "burst": self.settings["group"]}

    def emergency(self, on: bool) -> None:
        self.stopped = on
        self.save()

    # ------------------------------------------------------------ the account now
    @staticmethod
    def account_key(acct: dict) -> str:
        return "champions" if acct["server"] == "CHAMPIONS paper" else "paper" if acct["simulated"] else f"{acct['server']}:{acct['login']}"

    @staticmethod
    def _now(conn) -> float:
        """The clock that the times of the trades use."""
        return conn.clock() if hasattr(conn, "clock") else time.time() + getattr(conn, "shift", 0)

    def _unit(self, conn, symbol: str) -> float:
        """What one lot is worth in account money."""
        at, value = self._values.get((id(conn), symbol), (0.0, 0.0))
        if time.time() - at > 30:
            tick = conn.tick(symbol)
            price = (tick["bid"] + tick["ask"]) / 2 if tick else 0.0
            value = abs(conn.money(symbol, "BUY", 100.0, price, price * 1.01) or 0.0) if price else 0.0   # 100 lots x 1% = the value of one lot
            self._values[id(conn), symbol] = (time.time(), value)
        return value

    def risk_of(self, conn, p: dict) -> float | None:
        """What an open trade loses at its stop, counted from its entry. None when it has no stop."""
        if not p["sl"]:
            return None
        value = conn.money(p["symbol"], p["side"], p["volume"], p["price_open"], p["sl"])
        return None if value is None else max(0.0, -value)

    def book(self, conn, fresh: bool = False) -> dict | None:
        """Everything that is open and what happened today, for one account."""
        at, seen = self._books.get(id(conn), (0.0, None))
        if seen and not fresh and time.time() - at < 0.8:
            return seen
        acct = conn.account() if conn.connected else None
        if not acct:
            return None
        key, names = self.account_key(acct), self.names()
        own = key == "champions"      # only CHAMPIONS trades on that account
        rows = [p for p in conn.positions() if own or p["magic"] in names]
        known = {p["ticket"] for p in rows}
        self._sent = [x for x in self._sent if time.time() - x["at"] < 5]
        rows += [x for x in self._sent if x["account"] == key and x["ticket"] not in known and time.time() - x["at"] < 3]   # just filled, not listed yet
        for p in rows:
            p["risk"] = self.risk_of(conn, p)
        read, deals = self._history.get(id(conn), (0.0, []))
        if fresh or time.time() - read > 3:
            deals = conn.history(24)
            self._history[id(conn)] = (time.time(), deals)
        now = self._now(conn)
        midnight = now // 86400 * 86400
        realized = sum(d["profit"] for d in deals if d["time"] >= midnight and (own or d["magic"] in names))
        floating = sum(p["profit"] + p["swap"] for p in rows)
        equity, day = acct["equity"], time.strftime("%Y-%m-%d", time.gmtime(now))
        began = max(1.0, equity - realized - floating)
        limit = began * self.settings["daily_loss_pct"] / 100
        if realized + floating <= -limit and self.locks.get(key) != day:
            self.locks[key] = day
            self.save()
            self.log("ERROR", f"DAILY LOSS LIMIT: {realized + floating:.2f} today, the limit is -{limit:.2f}. No robot opens a trade before tomorrow")
        peak = self.peaks.get(key)
        if peak is None or equity > peak[0]:
            self.peaks[key] = [equity, peak[1] if peak else time.time()]
            if key != "paper" and time.time() - self._saved_peak > 60:
                self._saved_peak = time.time()
                self.save()
        top = self.peaks[key][0]
        book = {
            "key": key, "account": acct, "rows": rows, "realized": realized, "floating": floating, "limit": limit, "locked": self.locks.get(key) == day,
            "risk": sum(p["risk"] or 0.0 for p in rows), "no_stop": [p for p in rows if p["risk"] is None], "drawdown": top - equity, "drawdown_pct": (top - equity) / top * 100 if top > 0 else 0.0,
            "exposure": sum(self._unit(conn, p["symbol"]) * p["volume"] for p in rows)}
        self._books[id(conn)] = (time.time(), book)
        return book

    def forget(self, conn) -> None:
        """A practice account was started again."""
        acct = conn.account() if conn.connected else None
        if acct and self.account_key(acct) in ("champions", "paper"):
            self.peaks.pop(self.account_key(acct), None)
            self.locks.pop(self.account_key(acct), None)
        self._books.pop(id(conn), None)
        self._history.pop(id(conn), None)

    def closed_for_new(self, book: dict | None) -> str:
        """Why no new trade is allowed at all, or nothing."""
        if not book:
            return "the account can not be read"
        acct = book["account"]
        if self.stopped:
            return "the emergency stop is on. Release it in Risk control first"
        if acct["is_real"] and not (self.settings["live"] and live_allowed()):
            return "live trading with real money is off"
        if book["locked"]:
            return "the daily loss limit was reached. No new trade before tomorrow"
        if book["no_stop"]:
            p = book["no_stop"][0]
            return f"trade #{p['ticket']} {p['symbol']} has no stop loss, so the total risk is unknown. Give it a stop loss or close it first"
        return ""

    # ------------------------------------------------------------ one trade
    def _facts(self, conn, symbol: str, side: str, sl: float, tp: float, entry: float | None) -> tuple[dict, str]:
        """Prices and broker figures of one lot. The second part says what is wrong with them."""
        info, tick = conn.symbol_info(symbol), conn.tick(symbol)
        if side not in ("BUY", "SELL"):
            return {}, "the side must be BUY or SELL"
        if not info or not tick:
            return {}, "the broker gives no price for this market"
        way = 1 if side == "BUY" else -1
        price = entry or (tick["ask"] if way > 0 else tick["bid"])
        f = {"info": info, "price": price, "way": way, "digits": info["digits"]}
        for key, name in (("volume_min", "smallest lot"), ("volume_max", "largest lot"), ("volume_step", "volume step"), ("contract_size", "contract size"), ("tick_size", "tick size"), ("tick_value", "tick value")):
            value = info.get(key)
            if not value or not math.isfinite(value) or value <= 0:
                return f, f"the broker does not give the {name}, so the risk can not be checked"
        if not sl or not math.isfinite(sl):
            return f, "a stop loss is missing. Without it the loss has no limit"
        away = (price - sl) * way
        if away <= 0:
            return f, "the stop loss is on the wrong side of the price"
        if away < info["stops_level"] * info["point"]:
            return f, "the stop loss is closer than the broker allows"
        if tp and (not math.isfinite(tp) or (tp - price) * way <= 0):
            return f, "the take profit is on the wrong side of the price"
        lost, margin = conn.money(symbol, side, 100.0, price, sl), conn.margin_for(symbol, side, 1.0, price)   # 100 lots, because the answer is rounded to cents
        if lost is None or not math.isfinite(lost) or lost >= 0:
            return f, "the broker did not calculate the loss at the stop"
        if not margin or not math.isfinite(margin) or margin <= 0:
            return f, "the broker did not calculate the margin"
        f["loss"], f["margin"] = -lost / 100, margin
        by_tick = away / info["tick_size"] * info["tick_value"]
        if abs(by_tick / f["loss"] - 1) > SAME_VALUE:
            return f, f"two figures of the broker do not agree: one lot loses {f['loss']:.2f} by its calculation and {by_tick:.2f} by its tick value"
        f["gain"] = max(0.0, (conn.money(symbol, side, 100.0, price, tp) or 0.0) / 100) if tp else 0.0
        if hasattr(conn, "tradable") and not conn.tradable(symbol):
            return f, f"your broker does not allow new trades in {symbol} on this account"
        return f, ""

    def _room(self, book: dict, symbol: str, magic: int) -> dict:
        """What is still free under every limit."""
        s, acct = self.settings, book["account"]
        base = min(acct["equity"], s["reference"]) if s["cap_reference"] else acct["equity"]
        same = sum(p["risk"] or 0.0 for p in book["rows"] if p["symbol"] == symbol and p["magic"] == magic)
        return {"base": base, "trade": base * s["risk_pct"] / 100, "market": base * s["max_risk_pct"] / 100 - same, "all": base * s["portfolio_pct"] / 100 - book["risk"],
                "day": book["limit"] + book["realized"] + book["floating"],   # a stop must not break the daily limit either
                "slots": s["max_positions"] - len(book["rows"]), "margin": min(acct["margin_free"], acct["equity"] / (MARGIN_LEVEL / 100) - acct["margin"])}

    def size(self, conn, symbol: str, side: str, sl: float, tp: float = 0.0, *, magic: int = 0, count: int = 1, most: float | None = None, entry: float | None = None, fee: float = 0.0, goal: bool = False) -> dict:
        """The lot for a planned trade, with everything a preview needs. `ok` is False when it must not be opened, and `why` says why.

        count: into how many equal positions it may be split. most: a largest lot chosen by the strategy or by you. fee: commission of one lot, when it is known. goal: a robot's trade, so its target must reach the smallest profit."""
        side, s = str(side).upper(), self.settings
        out = {"ok": False, "why": "", "symbol": symbol, "side": side, "entry": entry, "sl": sl or None, "tp": tp or None, "digits": 2, "lot": 0.0, "count": 0, "risk": 0.0, "risk_pct": 0.0, "reward": None, "rr": None, "margin": 0.0,
               "loss_per_lot": None, "allowed": 0.0, "limited_by": "", "mode": "fixed" if s["fixed_on"] else "dynamic"}
        book = self.book(conn)
        out["why"] = self.closed_for_new(book)
        if not book:
            return out
        f, bad = self._facts(conn, symbol, side, sl, tp, entry)
        if f:
            out.update(entry=f["price"], digits=f["digits"])
        if "loss" in f:
            f["loss"] += fee
            out["loss_per_lot"] = f["loss"]
        room = self._room(book, symbol, magic)
        out["allowed"] = max(0.0, room["trade"])
        if bad or out["why"]:
            out["why"] = bad or out["why"]
            return out
        info = f["info"]
        low, high, step = info["volume_min"], info["volume_max"], info["volume_step"]
        gain = f["gain"]
        if room["slots"] < 1:
            out["why"] = f"{len(book['rows'])} of {s['max_positions']} positions are open, over all robots together"
            return out
        limits = {"the limit for this market": room["market"], "the limit for all trades together": room["all"], "what is left of the daily loss limit": room["day"]}
        if s["fixed_on"]:      # your own lot: never made smaller in silence, only accepted or refused
            lot, count = floor_step(s["fixed_lot"], step), 1
            if most:
                lot = min(lot, floor_step(most, step))
            if not low <= lot <= high:
                out["why"] = f"your fixed lot {s['fixed_lot']:g} does not fit, {symbol} takes {low:g} to {high:g} in steps of {step:g}"
                return out
            tight = min(limits, key=limits.get)
            if f["loss"] * lot > limits[tight] + CENT:
                out["why"] = f"your fixed lot {lot:g} would lose {f['loss'] * lot:.2f}, but {tight} allows {max(0.0, limits[tight]):.2f}"
                return out
            if f["margin"] * lot > room["margin"]:
                out["why"] = f"not enough free margin: {lot:g} lot needs {f['margin'] * lot:.2f}, {max(0.0, room['margin']):.2f} may be used"
                return out
        else:
            limits["your risk per trade"] = room["trade"]
            tight = min(reversed(list(limits)), key=limits.get)
            budget = max(0.0, limits[tight])
            total = budget / f["loss"]
            out["allowed"] = budget
            lot, parts, count = 0.0, max(1, min(int(count), room["slots"])), 0
            share = book["account"]["equity"] / (MARGIN_LEVEL / 100) / s["max_positions"] * parts   # one trade must not use up the margin of the others
            by_risk, free = total, max(0.0, room["margin"])
            if f["margin"] * total > min(free, share):
                total, tight = min(free, share) / f["margin"], "the free margin" if free <= share else "its share of the margin"
            for n in range(parts, 0, -1):
                lot = min(high, floor_step(total / n, step))
                if most:
                    lot = min(lot, floor_step(most, step))
                if lot >= low:
                    count = n
                    break
            if not count and tight == "its share of the margin" and by_risk >= low - 1e-9 and f["margin"] * low <= free and not (most and most < low):
                lot, count = low, 1      # the smallest lot may be larger than its share, when it fits
            if not count:
                if tight in ("the free margin", "its share of the margin"):
                    out["why"] = f"not enough free margin: the smallest lot {low:g} needs {f['margin'] * low:.2f}, {max(0.0, room['margin']):.2f} may be used"
                elif most and floor_step(most, step) < low:
                    out["why"] = f"the lot {most:g} is below the smallest lot {low:g}"
                else:
                    out["why"] = f"the smallest lot {low:g} would lose {f['loss'] * low:.2f}, but {tight} allows {budget:.2f}"
                return out
            out["limited_by"] = "" if tight == "your risk per trade" else tight
        volume = lot * count
        if goal and gain and gain * volume < s["min_profit"] - CENT:
            out["why"] = f"its target would win only {gain * volume:.2f}, your smallest profit target is {s['min_profit']:.2f}"
            return out
        out.update(ok=True, lot=lot, count=count, risk=f["loss"] * volume, risk_pct=f["loss"] * volume / book["account"]["equity"] * 100, margin=f["margin"] * volume,
                   reward=gain * volume if gain else None, rr=gain / f["loss"] if gain else None)
        return out

    def check(self, conn, symbol: str, side: str, volume: float, sl: float, tp: float = 0.0, magic: int = 0) -> str:
        """The last question before an order is sent, with fresh figures. Empty text means yes."""
        book = self.book(conn, fresh=True)
        why = self.closed_for_new(book)
        if why:
            return why
        if book["key"] != "champions" and magic not in self.names():
            return "this order does not belong to a robot or a dashboard"
        f, bad = self._facts(conn, symbol, str(side).upper(), sl, tp, None)
        if bad:
            return bad
        info, room = f["info"], self._room(book, symbol, magic)
        if not math.isfinite(volume) or not info["volume_min"] - 1e-9 <= volume <= info["volume_max"] + 1e-9 or abs(floor_step(volume, info["volume_step"]) - volume) > 1e-7:
            return f"lot {volume:g} is not possible, {symbol} takes {info['volume_min']:g} to {info['volume_max']:g} in steps of {info['volume_step']:g}"
        if room["slots"] < 1:
            return f"{len(book['rows'])} of {self.settings['max_positions']} positions are open, over all robots together"
        loss = f["loss"] * volume
        for name, free in (("the maximum for one trade", room["market"]), ("the limit for all trades together", room["all"]), ("what is left of the daily loss limit", room["day"])):
            if loss > free + CENT:
                return f"this order could lose {loss:.2f}, but {name} allows {max(0.0, free):.2f}"
        if f["margin"] * volume > room["margin"]:
            return f"not enough free margin: this order needs {f['margin'] * volume:.2f}, {max(0.0, room['margin']):.2f} may be used"
        return ""

    def sent(self, conn, symbol: str, side: str, sl: float, magic: int, result: dict) -> None:
        """Remember a filled order at once, because the broker's list can be a moment late."""
        acct = conn.account()
        if acct:
            self._sent.append({"at": time.time(), "account": self.account_key(acct), "ticket": result["ticket"], "symbol": symbol, "side": side, "volume": result["volume"], "price_open": result["price"], "sl": sl, "magic": magic, "profit": 0.0, "swap": 0.0})
        self._books.pop(id(conn), None)

    # ------------------------------------------------------------ for the page
    def status(self, conn) -> dict | None:
        book = self.book(conn)
        if not book:
            return None
        acct, s, names, per = book["account"], self.settings, self.names(), {}
        for p in book["rows"]:
            r = per.setdefault("champions" if book["key"] == "champions" else names.get(p["magic"], ""), {"positions": 0, "risk": 0.0})
            r["positions"] += 1
            r["risk"] += p["risk"] or 0.0
        room = self._room(book, "", -1)
        return {"account": "champions" if book["key"] == "champions" else "paper" if acct["simulated"] else "real" if acct["is_real"] else "demo", "currency": acct["currency"], "balance": acct["balance"], "equity": acct["equity"], "margin_free": acct["margin_free"],
                "realized": round(book["realized"], 2), "floating": round(book["floating"], 2), "day_limit": round(book["limit"], 2), "day_left": round(max(0.0, room["day"]), 2), "locked": book["locked"],
                "drawdown": round(book["drawdown"], 2), "drawdown_pct": round(book["drawdown_pct"], 2), "exposure": round(book["exposure"], 2), "risk": round(book["risk"], 2), "risk_limit": round(room["base"] * s["portfolio_pct"] / 100, 2),
                "per_trade": round(room["trade"], 2), "positions": len(book["rows"]), "robots": per, "why": self.closed_for_new(book)}
