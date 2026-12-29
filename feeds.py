"""Connectors used by the web app.

WebMT5Connector  - the real MetaTrader 5 terminal (extends mt5_connector.MT5Connector)
PaperConnector   - made-up prices, used by the tests and by --offline only
Recorded prices for Paper mode are in recorded.py

Both expose the same methods, so the robot does not care which one it uses.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone

import mt5_connector as base
from mt5_connector import MT5Connector
from simulated_mt5 import SPECS, STEP_SECONDS, SimConnector, _find_spec

mt5 = base.mt5
if mt5 is not None:
    base.TIMEFRAME_MAP.setdefault("H4", mt5.TIMEFRAME_H4)

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


MAJORS = ("EUR", "GBP", "AUD", "NZD", "USD", "CAD", "CHF", "JPY")
CURRENCY_PAIRS = [a + b for i, a in enumerate(MAJORS) for b in MAJORS[i + 1:]]
# Default watchlist. Each entry lists the names brokers use; the first one found is taken.
WATCHLIST = [
    ["XAUUSD"], ["XAGUSD"], ["US30", "DJ30", "WS30", "DJI30"], ["USTEC", "NAS100", "US100"], ["US500", "SPX500", "SP500"],
    ["DE40", "GER40", "DAX40"], ["UK100", "FTSE100"], ["XTIUSD", "WTIUSD", "USOIL", "WTI"], ["XBRUSD", "BRENT", "UKOIL"], ["BTCUSD"], ["ETHUSD"],
    ["AAPL"], ["TSLA"], ["NVDA"], ["MSFT"], ["AMZN"], ["META"],
] + [[pair] for pair in sorted(CURRENCY_PAIRS, key=lambda p: "USD" not in p)]
STOCKS = {"AAPL", "TSLA", "NVDA", "MSFT", "AMZN", "META"}
GROUPS = ("Forex", "Metals", "Crypto", "Indices", "Energies", "Stocks", "Other")
_CCY = "USD|EUR|GBP|JPY|AUD|NZD|CAD|CHF|SEK|NOK|DKK|SGD|HKD|ZAR|MXN|TRY|PLN|HUF|CZK|CNH|INR|THB|ILS"


def classify(name: str, path: str) -> str:
    """Market type from the broker's folder and the symbol name."""
    n, folder = name.upper().lstrip("#."), path.lower()
    if re.search(r"stock|share|equit|nasdaq|nyse|etf|\\bse\\b|\\nse\\b", folder):
        return "Stocks"
    if re.match(r"XA[UG]|XP[TD]|GOLD|SILVER", n):
        return "Metals"
    if "crypto" in folder or re.match(r"BTC|ETH|LTC|XRP|SOL|DOGE|ADA|BNB", n):
        return "Crypto"
    if re.search(r"energ|oil", folder) or re.match(r"XTI|XBR|XNG|WTI|BRENT|USOIL|UKOIL|NGAS", n):
        return "Energies"
    if re.search(r"indic|index", folder) or re.match(r"US30|US500|USTEC|NAS100|US100|SPX|DJ|DE[34]0|GER[34]0|UK100|JP225|FRA40|EU50|AUS200", n):
        return "Indices"
    if re.match(rf"({_CCY})({_CCY})", n):
        return "Forex"
    return "Other"


def same_symbol(wanted: str, name: str) -> bool:
    """True for XAUUSD -> XAUUSDm, XAUUSD.a, #AAPL, AAPL.r, US30.cash, EURUSDpro. False for AAPL -> AAPLW."""
    return bool(re.fullmatch(rf"[#.]?{re.escape(wanted)}([._\-#+!].*|[A-Z]?[a-z]{{1,5}})?", name))


def find_symbols(catalog: list[dict], query: str, group: str = "") -> list[dict]:
    """Search by name, full name or a common other name (NAS100 finds USTEC)."""
    q = query.strip().upper()
    also = {n for names in WATCHLIST for n in names if q and q in names} - {q}

    def rank(s: dict) -> int | None:
        name, text = s["name"].upper(), s["description"].upper()
        if not q:
            return 3
        if name == q or same_symbol(q, s["name"]):
            return 0
        if any(same_symbol(a, s["name"]) for a in also):
            return 1
        return 2 if name.startswith(q) else 3 if q in name else 4 if q in text else None
    rows = [(r, not s["tradable"], len(s["name"]), s["name"], s) for s in catalog if (not group or s["group"] == group) and (r := rank(s)) is not None]
    return [row[4] for row in sorted(rows, key=lambda row: row[:4])]

# practice market: prices, spreads and a contract size already converted to USD per 1.0 of price
_TO_USD = {"USD": 1.0, "JPY": 1 / 150, "GBP": 1.27, "CHF": 1.12, "CAD": 0.73, "AUD": 0.65, "NZD": 0.60}
_IN_USD = {**_TO_USD, "EUR": 1.08}
for _pair in CURRENCY_PAIRS:
    _a, _b = _pair[:3], _pair[3:]
    _jpy = _b == "JPY"
    SPECS[_pair] = {"base": _IN_USD[_a] / _TO_USD[_b], "digits": 3 if _jpy else 5, "point": 0.001 if _jpy else 0.00001,
                    "contract": 100000 * _TO_USD[_b], "sigma": 0, "spread": (2, 7), "desc": f"{_a} vs {_b}"}
SPECS["XAUUSD"].update(base=4030.0, spread=(8, 14))
SPECS["XAGUSD"].update(base=62.0, spread=(4, 7))
for _name, _base, _desc in (("AAPL", 227.4, "Apple Inc."), ("TSLA", 342.1, "Tesla Inc."), ("NVDA", 188.5, "NVIDIA Corp."), ("MSFT", 512.2, "Microsoft Corp."),
                            ("AMZN", 226.3, "Amazon.com Inc."), ("META", 664.0, "Meta Platforms Inc."), ("GOOGL", 268.9, "Alphabet Inc.")):
    SPECS[_name] = {"base": _base, "digits": 2, "point": 0.01, "contract": 100.0, "sigma": 0, "spread": (1, 3), "desc": _desc}
SPECS["ETHUSD"] = {"base": 3050.0, "digits": 2, "point": 0.01, "contract": 10.0, "sigma": 0, "spread": (10, 25), "desc": "Ethereum vs US Dollar"}
SPECS["BTCUSD"].update(base=88000.0, spread=(20, 60))
SPECS["XTIUSD"] = {"base": 61.2, "digits": 3, "point": 0.001, "contract": 1000.0, "sigma": 0, "spread": (2, 4), "desc": "WTI Crude Oil"}
SPECS["XBRUSD"] = {"base": 64.8, "digits": 3, "point": 0.001, "contract": 1000.0, "sigma": 0, "spread": (2, 4), "desc": "Brent Crude Oil"}
for _name, _base, _desc in (("US30", 48200, "Dow Jones 30"), ("USTEC", 25400, "Nasdaq 100"), ("US500", 6900, "S&P 500"), ("DE40", 24300, "Germany 40"), ("UK100", 9800, "UK 100")):
    SPECS[_name] = {"base": float(_base), "digits": 1, "point": 0.1, "contract": 1.0, "sigma": 0, "desc": _desc,
                    "spread": (max(2, _base // 5000), max(5, _base // 1800))}


class FeedError(RuntimeError):
    """The broker did not answer. Never treat this as 'no positions'."""


base.KNOWN_RETCODES.update({
    10007: "Request canceled", 10011: "Request processing error", 10012: "Request timed out", 10022: "Invalid expiration",
    10024: "Too many requests", 10026: "AutoTrading disabled by the broker", 10029: "Order or position frozen", 10032: "Only for live accounts",
    10033: "Pending order limit reached", 10034: "Volume limit for this symbol reached", 10035: "Invalid order type", 10036: "Position already closed",
    10040: "Position limit of the account reached", 10042: "Only long positions allowed", 10043: "Only short positions allowed",
    10044: "Only closing allowed", 10045: "Positions must be closed in FIFO order",
})
TRADE_MODES = {0: "trading disabled by the broker", 1: "only BUY allowed", 2: "only SELL allowed", 3: "only closing allowed", 4: ""}


class WebMT5Connector(MT5Connector):
    _catalog: list[dict] = []

    def connect(self, discover: bool = True) -> tuple[bool, str]:
        self._catalog, self._book_of = [], ""
        return super().connect(discover)

    def catalog(self) -> list[dict]:
        """Every symbol of this broker account, read once after connecting."""
        with self._lock:
            if not self._catalog and mt5 is not None and self.connected:
                self._catalog = [{"name": s.name, "description": s.description or s.name, "group": classify(s.name, s.path),
                                  "tradable": s.trade_mode == 4, "note": TRADE_MODES.get(s.trade_mode, "")} for s in mt5.symbols_get() or []]
            return self._catalog

    def open_market(self, *args, **kwargs) -> dict:
        result = super().open_market(*args, **kwargs)
        if not result["ok"] and result.get("retcode"):
            result["error"] = f"MT5 error {result['retcode']}: {result['error'].replace(' \u00b7 ', ', ')}"
        return result

    def positions(self, magic: int | None = None) -> list[dict]:
        # MT5 answers None on failure. Reporting that as an empty list would make
        # the robot think its trades were closed and open new ones on top.
        with self._lock:
            if mt5 is None or not self.connected:
                raise FeedError("MT5 is not connected")
            raw = mt5.positions_get()
            if raw is None:
                raise FeedError(f"positions unavailable: {mt5.last_error()}")
            return [
                {
                    "ticket": int(p.ticket), "symbol": str(p.symbol),
                    "side": "BUY" if int(p.type) == mt5.POSITION_TYPE_BUY else "SELL",
                    "volume": float(p.volume), "price_open": float(p.price_open),
                    "price_current": float(p.price_current), "sl": float(p.sl), "tp": float(p.tp),
                    "swap": float(p.swap), "profit": float(p.profit), "time": int(p.time),
                    "magic": int(p.magic), "comment": str(p.comment or ""),
                }
                for p in raw
                if magic is None or int(p.magic) == int(magic)
            ]

    def algo_allowed(self) -> bool:
        with self._lock:
            info = mt5.terminal_info() if mt5 is not None and self.connected else None
            return bool(info and info.trade_allowed)

    def tradable(self, symbol: str) -> bool:
        """False when the broker shows a price but does not accept orders for it."""
        with self._lock:
            info = mt5.symbol_info(symbol) if mt5 is not None and self.connected else None
            return bool(info and info.trade_mode == 4)

    def resolve(self, names: list[str]) -> str | None:
        """Find a symbol including broker suffixes such as XAUUSDm or US30.cash."""
        for name in names:
            rows = [s for s in self.catalog() if same_symbol(name, s["name"]) and (name in STOCKS or s["group"] != "Stocks")]
            if rows:
                return min(rows, key=lambda s: (not s["tradable"], s["name"] != name, len(s["name"])))["name"]
        return None

    def candles_between(self, symbol: str, timeframe: str, begin: float, end: float) -> list[dict]:
        with self._lock:
            if mt5 is None or not self.connected:
                raise FeedError("MetaTrader 5 is not connected")
            rows = mt5.copy_rates_range(symbol, base.TIMEFRAME_MAP[timeframe], datetime.fromtimestamp(begin, timezone.utc), datetime.fromtimestamp(end, timezone.utc))
        return [] if rows is None else [{"time": int(r["time"]), **{k: float(r[k]) for k in ("open", "high", "low", "close")}} for r in rows]

    def terminal(self) -> str:
        with self._lock:
            info = mt5.terminal_info() if mt5 is not None and self.connected else None
            return info.path + "\\terminal64.exe" if info else ""

    def select(self, symbol: str) -> bool:
        with self._lock:
            return bool(mt5 is not None and self.connected and mt5.symbol_select(symbol, True))

    def money(self, symbol: str, side: str, volume: float, p_open: float, p_close: float) -> float | None:
        """P/L in account currency for a price move (exact broker calculation)."""
        with self._lock:
            kind = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
            value = mt5.order_calc_profit(kind, symbol, float(volume), float(p_open), float(p_close))
            return None if value is None else float(value)

    def margin_for(self, symbol: str, side: str, volume: float, price: float) -> float | None:
        with self._lock:
            kind = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
            value = mt5.order_calc_margin(kind, symbol, float(volume), float(price))
            return None if value is None else float(value)

    # ---- order flow
    _book_of = ""

    def ticks(self, symbol: str, seconds: float):
        """(times, mid prices, bids, asks) of the last ticks, or None."""
        with self._lock:
            last = mt5.symbol_info_tick(symbol) if mt5 is not None and self.connected else None
            if not last:
                return None
            rows = mt5.copy_ticks_range(symbol, datetime.fromtimestamp(last.time - seconds, timezone.utc), datetime.fromtimestamp(last.time + 5, timezone.utc), mt5.COPY_TICKS_INFO)
        if rows is None or not len(rows):
            return None
        keep = (rows["bid"] > 0) & (rows["ask"] > 0)
        bid, ask = rows["bid"][keep], rows["ask"][keep]
        return rows["time_msc"][keep] / 1000.0, (bid + ask) / 2, bid, ask

    def book(self, symbol: str) -> list[dict]:
        """The waiting orders the broker shares for this symbol. Empty when it shares none."""
        with self._lock:
            if mt5 is None or not self.connected:
                return []
            if self._book_of != symbol:
                if self._book_of:
                    mt5.market_book_release(self._book_of)
                mt5.market_book_add(symbol)
                self._book_of = symbol
            rows = mt5.market_book_get(symbol) or []
            return [{"side": "SELL" if r.type in (mt5.BOOK_TYPE_SELL, mt5.BOOK_TYPE_SELL_MARKET) else "BUY", "price": float(r.price), "size": float(r.volume_dbl or r.volume)} for r in rows]

    def traded(self, symbol: str) -> int | None:
        """Real volume traded today (shares). Only exchanges report it, so currencies and gold have none."""
        with self._lock:
            rows = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_D1, 0, 1) if mt5 is not None and self.connected else None
            return int(rows[0]["real_volume"]) or None if rows is not None and len(rows) else None

    def exchange_volume(self, symbol: str, count: int) -> dict:
        """Traded volume of the last M5 candles. Empty when the broker reports none, as for currencies and gold."""
        with self._lock:
            rows = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M5, 0, int(count)) if mt5 is not None and self.connected else None
        return {} if rows is None or not len(rows) or not rows["real_volume"].any() else {int(r["time"]): int(r["real_volume"]) for r in rows}

    def history(self, hours: int = 24) -> list[dict]:
        with self._lock:
            if mt5 is None or not self.connected:
                return []
            # broker time can be ahead of this PC, so ask well past "now"
            deals = mt5.history_deals_get(datetime.now() - timedelta(hours=hours), datetime.now() + timedelta(days=1))
            grouped: dict[int, dict] = {}
            for d in deals or []:
                pid = int(d.position_id)
                if not pid or int(d.type) not in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL):
                    continue
                row = grouped.setdefault(pid, {"ticket": pid, "symbol": d.symbol, "side": "", "volume": 0.0,
                                               "price_open": None, "price_close": None, "time_open": None,
                                               "time": None, "profit": 0.0, "magic": 0})
                row["profit"] += float(d.profit) + float(d.swap) + float(d.commission) + float(getattr(d, "fee", 0.0))
                row["magic"] = row["magic"] or int(d.magic)
                if int(d.entry) == mt5.DEAL_ENTRY_IN:
                    row["side"] = "BUY" if int(d.type) == mt5.DEAL_TYPE_BUY else "SELL"
                    row["price_open"], row["time_open"] = float(d.price), int(d.time)
                    row["volume"] = float(d.volume)
                else:
                    if not row["side"]:
                        row["side"] = "SELL" if int(d.type) == mt5.DEAL_TYPE_BUY else "BUY"
                    row["volume"] = row["volume"] or float(d.volume)
                    row["price_close"], row["time"] = float(d.price), int(d.time)
                    row["exit"] = {mt5.DEAL_REASON_SL: "stop loss", mt5.DEAL_REASON_TP: "take profit", mt5.DEAL_REASON_SO: "margin stop out",
                                   mt5.DEAL_REASON_EXPERT: "closed by the robot"}.get(int(d.reason), "closed by hand")
        out = [dict(r, profit=round(r["profit"], 2)) for r in grouped.values() if r["price_close"] is not None]
        out.sort(key=lambda r: r["time"], reverse=True)
        return out


class _PaperSeries:
    """Driftless random walk. It has no trend on purpose: a practice market that
    always trends would make any robot look profitable."""

    HISTORY_MINUTES = 60 * 24 * 14

    def __init__(self, symbol: str, spec: dict, rng):
        self.spec, self.rng = spec, rng
        self.digits, self.point = int(spec["digits"]), float(spec["point"])
        self._price = float(spec["base"])
        name = symbol.upper()
        self.minute_sigma = self._price * (0.00025 if name in CURRENCY_PAIRS else 0.0005 if name.startswith("BTC") else 0.0004)
        self.sigma = self.minute_sigma * (STEP_SECONDS / 60.0) ** 0.5
        self._last_step = time.time()
        lo, hi = spec["spread"]
        self._spread_lo, self._spread_hi = lo, hi
        self.spread_points = float(lo + (hi - lo) * 0.25)
        now_min = int(time.time() // 60) * 60
        self.bars: list[dict] = []
        for i in range(self.HISTORY_MINUTES, 0, -1):
            o = self._price
            path = [o]
            for _ in range(4):
                path.append(path[-1] + rng.gauss(0, self.minute_sigma / 2))
            self._price = path[-1]
            self.bars.append(self._bar(now_min - i * 60, path, rng.randint(40, 190)))
        self.bars.append(self._bar(now_min, [self._price], 0))

    def _bar(self, t: int, path: list[float], volume: int) -> dict:
        d = self.digits
        return {"time": t, "open": round(path[0], d), "high": round(max(path), d),
                "low": round(min(path), d), "close": round(path[-1], d), "volume": volume}

    def advance(self) -> bool:
        now = time.time()
        steps = int((now - self._last_step) / STEP_SECONDS)
        if steps <= 0:
            return False
        self._last_step += steps * STEP_SECONDS
        for _ in range(min(steps, 400)):
            self._price += self.rng.gauss(0, self.sigma)
        self.spread_points = float(min(self._spread_hi, max(self._spread_lo, self.spread_points + self.rng.gauss(0, 1.2))))
        price = round(self._price, self.digits)
        minute = int(now // 60) * 60
        cur = self.bars[-1]
        while cur["time"] < minute:
            cur = self._bar(cur["time"] + 60, [cur["close"]], 0)
            self.bars.append(cur)
        cur["high"], cur["low"], cur["close"] = max(cur["high"], price), min(cur["low"], price), price
        cur["volume"] += 1
        if len(self.bars) > self.HISTORY_MINUTES + 2000:
            del self.bars[:1000]
        return True


class PaperConnector(SimConnector):
    """Practice account. Orders are filled in memory and never reach a broker."""

    def _series_for(self, symbol: str):
        series = self._series.get(symbol)
        if series is None:
            series = self._series[symbol] = _PaperSeries(symbol, _find_spec(symbol), self._rng)
        return series

    def rates(self, symbol: str, timeframe: str, count: int = 300) -> list[dict]:
        with self._lock:
            if not self.connected:
                return []
            series = self._series_for(symbol)
            series.advance()
            sec = TF_SECONDS.get(timeframe, 60)
            src = series.bars[-(count + 1) * (sec // 60):]
            out: list[dict] = []
            for b in src:
                t = b["time"] - b["time"] % sec
                if out and out[-1]["time"] == t:
                    cur = out[-1]
                    cur["high"], cur["low"] = max(cur["high"], b["high"]), min(cur["low"], b["low"])
                    cur["close"], cur["volume"] = b["close"], cur["volume"] + b["volume"]
                else:
                    out.append(dict(b, time=t))
            return out[-count:]

    def algo_allowed(self) -> bool:
        return True

    def ticks(self, symbol: str, seconds: float):
        return None

    def book(self, symbol: str) -> list[dict]:
        return []

    def traded(self, symbol: str) -> int | None:
        return None

    def tradable(self, symbol: str) -> bool:
        return True

    def resolve(self, names: list[str]) -> str | None:
        return next((n for n in names if n in SPECS), None)

    def catalog(self) -> list[dict]:
        return [{"name": n, "description": s["desc"], "group": classify(n, "stocks" if n in STOCKS or n == "GOOGL" else ""), "tradable": True, "note": ""}
                for n, s in SPECS.items()]

    def symbol_info(self, symbol: str) -> dict | None:
        info = super().symbol_info(symbol)
        return dict(info, description=_find_spec(symbol).get("desc", symbol)) if info else None

    def daily_change_pct(self, symbol: str) -> float | None:
        with self._lock:
            bars = self._series_for(symbol).bars
            base_price = bars[-min(len(bars), 1440)]["open"]
            return (bars[-1]["close"] / base_price - 1) * 100

    def select(self, symbol: str) -> bool:
        return symbol in {s["name"] for s in self.symbols()}

    def money(self, symbol: str, side: str, volume: float, p_open: float, p_close: float) -> float:
        sign = 1 if side == "BUY" else -1
        return (p_close - p_open) * sign * self._contract(symbol) * volume

    def margin_for(self, symbol: str, side: str, volume: float, price: float) -> float:
        return self._margin(symbol, volume, price)

    def _close_at(self, pos: dict, price: float, reason: str) -> dict:
        result = super()._close_at(pos, price, reason)
        self._closed[-1].update(price_open=pos["price_open"], price_close=price, time_open=pos["time"])
        return result

    def history(self, hours: int = 24) -> list[dict]:
        with self._lock:
            since = self.clock() - hours * 3600
            return [dict(d, profit=round(d["profit"], 2)) for d in reversed(self._closed) if d["time"] >= since]
