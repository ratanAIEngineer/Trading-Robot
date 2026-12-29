"""Copy Trading: follows 20 real top traders and copies their new trades to MetaTrader 5.

Where the traders come from: Hyperliquid, an exchange on which every account is public. Its API needs no key.
Nothing about you or your account is sent there. Only trades in markets that your broker has as well can be copied,
and the price must be the same in both places.

TraderFeed   - finds the traders, and reads their open positions every few seconds
Adviser      - asks the AI what it would do in the markets these traders hold, for the buttons on the page
CopyRobot    - the third robot: opens when a trader opens, closes when that trader closes
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque

from config import data_dir
from robot_engine import Market, Robot

BOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
INFO = "https://api.hyperliquid.xyz/info"
DEX = "xyz"                    # the part of the exchange with gold, currencies and stocks
WANTED = 20                    # how many traders are followed
WEIGHT = 1000                  # the exchange allows 1200 points a minute for each internet address
ADVICE_GAP = 180               # seconds between two questions to the AI, while somebody looks at the copy screen
ADVICE_LIFE = 480              # an idea older than this has no button any more
SURE = 55                      # percent the AI needs before a button appears
LIST = 2                       # a saved list of an older app version is made again
LIST_AGE = 86400               # look for better traders once a day
STALE = 45                     # seconds: older positions of a trader are not acted on
MOVES = 100                    # how many of their newest moves are kept
MAX_SPREAD = 0.15              # % of the price: a copy must not start with a big cost
ACTIVE_DAYS = 7                # a trader who did nothing for longer gives nothing to copy
DUST = 10                      # USD: smaller positions are only leftovers
SAME_PRICE = 0.01              # the two markets must agree within 1%, otherwise it is not the same product
NAMES = {"GOLD": ["XAUUSD", "GOLD"], "SILVER": ["XAGUSD", "SILVER"], "PLATINUM": ["XPTUSD"], "PALLADIUM": ["XPDUSD"], "EUR": ["EURUSD"], "GBP": ["GBPUSD"],
         "JPY": ["USDJPY"], "SP500": ["US500", "SPX500", "SP500"], "XYZ100": ["USTEC", "NAS100", "US100"], "CL": ["XTIUSD", "WTIUSD", "USOIL", "WTI"],
         "BRENTOIL": ["XBRUSD", "BRENT", "UKOIL"], "JP225": ["JP225"]}


def fetch(url: str, body: dict | None = None):
    request = urllib.request.Request(url, json.dumps(body).encode() if body else None, {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=40) as reply:
        return json.loads(reply.read())


# ---------------------------------------------------------------- who is good
def public_name(text) -> str:
    """The name the trader chose on the exchange. A shortened address is not a name."""
    text = " ".join(str(text or "").split())
    return "" if "..." in text or "…" in text else text[:24]


def rank(rows: list[dict]) -> list[dict]:
    """Accounts that earned before this month AND this month, without the machines that trade all day.

    Sorted by what they earned before this month, so one lucky month is not enough."""
    out = []
    for r in rows:
        try:
            w = {name: {k: float(v) for k, v in x.items()} for name, x in r["windowPerformances"]}
            value, month, ever = float(r["accountValue"]), w["month"], w["allTime"]
        except (KeyError, TypeError, ValueError):
            continue
        before = ever["pnl"] - month["pnl"]
        if value < 50_000 or value - month["pnl"] < 50_000 or before < 200_000 or month["pnl"] <= 0 or not month["vlm"] or month["vlm"] / value > 100:
            continue
        out.append({"id": r["ethAddress"], "name": public_name(r.get("displayName")), "value": value, "before": before,
                    "week": w["week"]["roi"] * 100, "month": month["roi"] * 100, "month_money": month["pnl"], "ever": ever["pnl"]})
    return sorted(out, key=lambda t: -t["before"])


def finished_trades(fills: list[dict]) -> list[dict]:
    """Whole trades, from flat to flat, out of single fills."""
    out, now = [], {}
    for f in sorted(fills, key=lambda f: f["time"]):
        coin, size = f["coin"], float(f["sz"]) * (1 if f["side"] == "B" else -1)
        start, end, tiny = float(f["startPosition"]), float(f["startPosition"]) + size, abs(size) * 1e-6 + 1e-9
        if abs(start) <= tiny:
            now[coin] = {"coin": coin, "side": "BUY" if size > 0 else "SELL", "open": f["time"] / 1000, "entry": float(f["px"]), "profit": 0.0, "fills": 0}
        t = now.get(coin)
        if not t:
            continue  # it began before the first fill that is known
        t["profit"] += float(f["closedPnl"]) - float(f.get("fee") or 0)
        t["fills"] += 1
        if abs(end) <= tiny or start * end < 0:
            out.append({**t, "close": f["time"] / 1000, "exit": float(f["px"])})
            now.pop(coin)
            if start * end < 0:
                now[coin] = {"coin": coin, "side": "BUY" if end > 0 else "SELL", "open": f["time"] / 1000, "entry": float(f["px"]), "profit": 0.0, "fills": 1}
    return out


def habits(fills: list[dict]) -> dict:
    """How this trader works: share of trades won, usual holding time, trades a day."""
    if not fills:
        return {"days": 0.0, "last": 0.0, "trades": 0, "won": None, "hold": None, "per_day": 0.0, "factor": None, "win": None, "loss": None, "markets": [], "recent": []}
    days = max(0.01, (max(f["time"] for f in fills) - min(f["time"] for f in fills)) / 864e5)
    done = finished_trades(fills)
    holds = sorted(t["close"] - t["open"] for t in done)
    wins, losses = [t["profit"] for t in done if t["profit"] > 0], [-t["profit"] for t in done if t["profit"] <= 0]
    often = Counter(f["coin"].split(":")[-1] for f in fills if f["coin"][0] not in "@#" and "/" not in f["coin"])
    return {"days": days, "last": max(f["time"] for f in fills) / 1000, "trades": len(done), "won": round(100 * sum(t["profit"] > 0 for t in done) / len(done)) if len(done) > 4 else None,
            "hold": holds[len(holds) // 2] if holds else None, "per_day": round(len(done) / days, 2),
            "factor": round(sum(wins) / sum(losses), 2) if len(done) > 4 and wins and sum(losses) > 0 else None, "win": sum(wins) / len(wins) if wins else None, "loss": sum(losses) / len(losses) if losses else None,
            "markets": [c for c, _ in often.most_common(4)], "recent": [{**t, "coin": t["coin"].split(":")[-1]} for t in sorted(done, key=lambda t: -t["close"])[:20]]}


class TraderFeed:
    """Reads the public accounts. Works only while the copy screen is open, the robot is on, or copies are open."""

    def __init__(self, log, get=fetch):
        self.log, self.get = log, get
        self.traders: dict[str, dict] = {}
        self.marks: dict[str, float] = {}
        self.moves: deque = deque(maxlen=MOVES)  # newest changes of their positions
        self.crypto: dict[str, tuple[float, dict]] = {}
        self.nick: dict[str, str] = {}         # names you gave them
        self.records: dict[str, dict] = {}     # profit over time of each trader
        self.asked_past: set[str] = set()
        self.changed = 0.0                     # when a trader opened or closed something
        self.status, self.error = "Press Start or open this screen", ""
        self.seen, self.needed = 0.0, lambda: False
        self.usable = lambda coin: True        # is this market offered by the broker?
        self.found = 0.0                       # when the list was made
        self._spent: deque = deque()
        self._warned = 0.0
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # ---- the exchange's own limit is respected
    def ask(self, body: dict, weight: int):
        while True:
            now = time.time()
            while self._spent and now - self._spent[0][0] > 60:
                self._spent.popleft()
            if sum(w for _, w in self._spent) + weight <= WEIGHT or self._stop.is_set():
                break
            self._stop.wait(0.5)
        self._spent.append(spent := [time.time(), weight])
        reply = self.get(INFO, body)
        if body["type"].startswith("userFills"):  # its price is 20 points and 1 more for every 20 rows
            spent[1] = 20 + len(reply) // 20 + 1
        return reply

    # ---- positions
    def read_marks(self) -> None:
        meta, live = self.ask({"type": "metaAndAssetCtxs", "dex": DEX}, 20)
        self.marks = {u["name"]: float(c["markPx"]) for u, c in zip(meta["universe"], live) if c.get("markPx") and not u.get("isDelisted")}

    def positions_of(self, address: str) -> dict[str, dict]:
        out = {}
        for row in self.ask({"type": "clearinghouseState", "user": address, "dex": DEX}, 2)["assetPositions"]:
            p = row["position"]
            size = float(p["szi"])
            if size:
                out[p["coin"]] = {"coin": p["coin"], "side": "BUY" if size > 0 else "SELL", "size": abs(size), "entry": float(p["entryPx"] or 0),
                                  "value": float(p["positionValue"]), "profit": float(p["unrealizedPnl"])}
        return out

    def crypto_of(self, address: str) -> dict[str, dict]:
        """Their coins, for the page only: read once a minute, because your broker does not offer them."""
        at, held = self.crypto.get(address, (0.0, {}))
        if time.time() - at > 60:
            held = {}
            for row in self.ask({"type": "clearinghouseState", "user": address}, 2)["assetPositions"]:
                p = row["position"]
                size = float(p["szi"])
                if size:
                    value = float(p["positionValue"])
                    held[p["coin"]] = {"coin": p["coin"], "side": "BUY" if size > 0 else "SELL", "size": abs(size), "entry": float(p["entryPx"] or 0),
                                       "value": value, "profit": float(p["unrealizedPnl"]), "price": value / abs(size)}
            self.crypto[address] = (time.time(), held)
        return {k: dict(v) for k, v in held.items()}

    def past(self, address: str) -> None:
        """What this trader did in the 24 hours before the app began to watch, once for each trader."""
        t = self.traders[address]
        rows = self.ask({"type": "userFillsByTime", "user": address, "startTime": int((t["read"] - 86400) * 1000), "aggregateByTime": True}, 120)
        found = {}
        for f in sorted(rows, key=lambda f: f["time"]):
            size, start = float(f["sz"]) * (1 if f["side"] == "B" else -1), float(f["startPosition"])
            end, tiny = start + size, abs(size) * 1e-6 + 1e-9
            if f["time"] / 1000 >= t["read"]:
                continue
            what = "closed" if abs(end) <= tiny else "opened" if abs(start) <= tiny or start * end < 0 else "added to" if start * size > 0 else "reduced"
            side = "BUY" if (start if what in ("closed", "reduced") else end) > 0 else "SELL"
            found[f["coin"], what, side] = {"time": f["time"] / 1000, "trader": t["id"], "label": label(t), "what": what, "coin": f["coin"], "side": side, "price": float(f["px"])}  # many small fills are one move
        with self._lock:
            self.moves = deque(sorted([*self.moves, *found.values()], key=lambda x: -x["time"])[:MOVES], maxlen=MOVES)
            self.asked_past.add(address)

    def history_of(self, address: str) -> dict:
        reply = self.ask({"type": "portfolio", "user": address}, 20)
        self.records[address] = {"at": time.time(), "month": curve(reply, "month"), "ever": curve(reply, "allTime")}
        return self.records[address]

    def rename(self, names: dict) -> None:
        self.nick = names
        for t in list(self.traders.values()):
            t["nick"] = names.get(t["id"], "")

    def see(self, address: str, fresh: dict[str, dict]) -> None:
        """Compare with the last look. `since` is when this app first saw the position, 0 when it was there already."""
        with self._lock:
            t, now = self.traders.get(address), time.time()
            if not t:
                return
            old, known = t["positions"], t["read"] > 0 and now - t["read"] < 120
            for coin, p in fresh.items():
                before = old.get(coin)
                same = before and before["side"] == p["side"]
                p["since"] = before["since"] if same else now if known else 0.0
                if known and not same:
                    self._move(t, "opened", p)
                elif known and p["size"] > before["size"] * 1.2:
                    self._move(t, "added to", p)
                elif known and p["size"] < before["size"] * 0.8:
                    self._move(t, "reduced", p)
            for coin, p in old.items():
                if known and (coin not in fresh or fresh[coin]["side"] != p["side"]):
                    self._move(t, "closed", p)
            t["positions"], t["read"] = fresh, now

    def _move(self, t: dict, what: str, p: dict) -> None:
        self.changed = time.time()
        self.moves.appendleft({"time": time.time(), "trader": t["id"], "label": label(t), "what": what, "coin": p["coin"], "side": p["side"], "price": self.marks.get(p["coin"]) or p.get("price") or p["entry"]})

    # ---- the list
    def _file(self):
        return data_dir() / "traders.json"

    def load(self) -> None:
        try:
            saved = json.loads(self._file().read_text())
            if len(saved["traders"]) >= WANTED // 2:  # an older list is renewed in round(), but never while copies are open
                self.traders = {t["id"]: {**t, "positions": {}, "read": 0.0} for t in saved["traders"]}
                self.found = saved["found"] if saved.get("version") == LIST else 0.0
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def search(self) -> None:
        """Best earners first: keep those who hold markets your broker has, and trade at a human pace."""
        self.status = "Reading the public list of all traders"
        rows = self.get(BOARD)["leaderboardRows"]
        best, checked = rank(rows), 0
        total, rows = len(rows), None
        best.sort(key=lambda t: not t["name"])  # the same rules for all, but those with a public name are looked at first
        chosen: dict[str, dict] = {}
        looked = time.time()
        for t in best[:600]:
            if len(chosen) >= WANTED or self._stop.is_set():
                break
            checked += 1
            if chosen and time.time() - looked > 15:  # the search takes minutes: keep the ones already found up to date
                looked = time.time()
                self.read_marks()
                for address in list(chosen):
                    self.see(address, self.positions_of(address))
            self.status = f"Checking traders: {len(chosen)} of {WANTED} chosen from {total:,} accounts"
            fresh = self.positions_of(t["id"])
            if not any(self.usable(c) for c in fresh):
                continue
            h = habits(self.ask({"type": "userFills", "user": t["id"], "aggregateByTime": True}, 120))
            days, trades, active = (2, 0, 2 * ACTIVE_DAYS) if t["name"] else (10, 5, ACTIVE_DAYS)  # people with a public name may trade faster or hold longer
            if h["days"] < days:  # 2,000 trades in a few days: a machine, too fast to copy
                continue
            if h["trades"] < trades or time.time() - h["last"] > active * 86400:  # rich, but hardly ever trades
                continue
            chosen[t["id"]] = {**t, **h, "positions": {}, "read": 0.0, "nick": self.nick.get(t["id"], "")}
            with self._lock:
                self.traders.setdefault(t["id"], chosen[t["id"]])
            self.see(t["id"], fresh)
        if len(chosen) >= WANTED // 2:
            with self._lock:
                keep = {a for a, t in self.traders.items() if a in chosen}
                self.traders = {a: {**chosen[a], "positions": self.traders[a]["positions"], "read": self.traders[a]["read"]} for a in chosen if a in keep}
            self.found = time.time()
            self._file().write_text(json.dumps({"version": LIST, "found": self.found, "traders": [{k: v for k, v in t.items() if k not in ("positions", "read")} for t in self.traders.values()]}))
            self.log("INFO", f"{len(self.traders)} top traders chosen from {total:,} public accounts, {checked} looked at")

    # ---- loop
    def start(self) -> None:
        self.load()
        threading.Thread(target=self._loop, name="traders", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            pause = 1.0
            if time.time() - self.seen < 30 or self.needed():
                try:
                    self.round()
                    self.error, pause = "", 5.0
                except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
                    self.error, pause = f"The public trader data did not answer ({type(exc).__name__}). Trying again.", 10.0
                    if time.time() - self._warned > 300:
                        self._warned = time.time()
                        self.log("WARN", self.error)
            self._stop.wait(pause)

    def round(self) -> None:
        self.read_marks()
        if time.time() - self.found > LIST_AGE and (not self.traders or not self.needed()):  # never swap traders while copies are open
            self.search()
        for address in list(self.traders):
            if self._stop.is_set():
                return
            self.see(address, {**self.crypto_of(address), **self.positions_of(address)})
        new = next((a for a in self.traders if a not in self.asked_past), None)
        if new:  # one in each round, so that the open positions stay fresh
            self.past(new)
        old = next((a for a in self.traders if time.time() - self.records.get(a, {"at": 0.0})["at"] > 6 * 3600), None)
        if old:
            self.history_of(old)
        self.status = f"Following {len(self.traders)} traders, read every few seconds"


def label(t: dict) -> str:
    """Your own name for the trader, or the public one. Without both: the market they trade most, and the start of the address."""
    top = (t.get("markets") or [None])[0]
    return t.get("nick") or t["name"] or (f"{top} trader {t['id'][2:6]}" if top else f"{t['id'][:6]}…{t['id'][-4:]}")


def curve(history: list, name: str) -> dict:
    """Profit over time of one public account, and its deepest fall from a top, in % of the account at that top."""
    w = next((x for key, x in history if key == name), None) or {"pnlHistory": [], "accountValueHistory": []}
    points = [[a[0] / 1000, float(a[1])] for a in w["pnlHistory"]]
    values, top, drop = [float(v[1]) for v in w["accountValueHistory"]], None, 0.0
    for (_, profit), value in zip(points, values):
        if top is None or profit > top[0]:
            top = (profit, value)
        elif top[1] > 0:
            drop = max(drop, (top[0] - profit) / top[1] * 100)
    return {"points": points, "drop": min(100.0, drop) if len(points) > 2 else None}


# ---------------------------------------------------------------- the AI's opinion
ADVICE = (
    "You help a person who watches 20 successful traders with public accounts. For each market you get: which of these traders hold it, on which side, how big, from which price, "
    "their profit there, their own record, what they did in the last hours, how the price moved, and the closes of the last 15 minute candles. No indicators are used. "
    "Decide for each market what fits the next 4 to 24 hours: BUY, SELL or WAIT. Know this from a test: several top traders on the same side is NOT enough, the next hours went their way only about half of the time. "
    "Copies did better when a trader entered recently, near the present price, and the price has moved with that side in the last 4 hours. An old position far from the present price says little. "
    "Large losing positions are a warning. Say WAIT when it is unclear, that is a good answer. Confidence is how strongly the data supports the side. Be honest: below 55 the side must be WAIT. "
    'Reply with JSON only: {"markets":[{"symbol":string,"side":"BUY"|"SELL"|"WAIT","confidence":0-100,"reason":"max 25 simple words that say why"}]}'
)


class Adviser:
    """Looks at the markets the traders hold and says BUY, SELL or WAIT. It never sends an order: that is your click."""

    def __init__(self, llm, log, robot):
        self.llm, self.log, self.robot = llm, log, robot
        self.ideas: dict[str, dict] = {}
        self.busy, self.error, self.asked, self.watched = False, "", 0.0, 0.0
        self.record: list[dict] = self._load_record()
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="adviser", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(2):
            now, r = time.time(), self.robot
            waited = now - self.asked
            if now - self.watched > 15 or hasattr(r.conn, "ended") or not r.conn.connected or not r.rows or waited < 60:
                continue
            if waited < ADVICE_GAP and r.feed.changed < self.asked:
                continue
            try:
                self.work()
            except Exception as exc:
                self.error = f"The AI suggestion failed ({type(exc).__name__}). Trying again."
            finally:
                self.busy = False

    def markets(self) -> list[dict]:
        """What the AI is given: only open markets of your broker that at least one trader holds."""
        r, groups, now = self.robot, defaultdict(list), time.time()
        for row in list(r.rows):
            m = r.markets.get(row["symbol"]) if row["symbol"] else None
            if m and m.live and m.tradable and m.info:
                groups[row["symbol"]].append(row)
        out = []
        for symbol, rows in sorted(groups.items(), key=lambda g: (-len(g[1]), -sum(x["value"] for x in g[1])))[:12]:
            bars = r.conn.rates(symbol, "M15", 97)
            if len(bars) < 20:
                continue
            price, digits, coin = bars[-1]["close"], r.markets[symbol].info["digits"], rows[0]["coin"]
            back = lambda n: round((price / bars[-min(n + 1, len(bars))]["close"] - 1) * 100, 3)  # noqa: E731
            who = [{"side": x["side"], "size_usd": round(x["value"]), "entry": x["entry"], "price_is_away_percent": round((price / x["entry"] - 1) * 100, 2) if x["entry"] else None, "profit_usd": round(x["profit"]),
                    "trader_won_percent": r.feed.traders[x["trader"]]["won"], "trader_month_percent": round(r.feed.traders[x["trader"]]["month"], 1)} for x in rows if x["trader"] in r.feed.traders][:12]
            moves = [f"{(now - x['time']) / 3600:.1f} hours ago: {x['what']} {x['side']} at {x['price']}" for x in list(r.feed.moves) if x["coin"].split(":")[-1] == coin][:10]
            out.append({"symbol": symbol, "price": price, "moved_percent": {"1_hour": back(4), "4_hours": back(16), "24_hours": back(96)}, "traders_on_buy": sum(x["side"] == "BUY" for x in rows), "traders_on_sell": sum(x["side"] == "SELL" for x in rows),
                        "traders": who, "last_moves": moves, "closes_15min": [round(b["close"], digits) for b in bars[-32:]]})
        return out

    def rules(self, data: list[dict]) -> dict:
        """Without an AI key: the only rule that did better in the test, a side that the price has moved with for 4 hours."""
        rows = []
        for d in data:
            lead, moved = d["traders_on_buy"] - d["traders_on_sell"], d["moved_percent"]["4_hours"]
            near = any(abs(w["price_is_away_percent"] or 99) < 1 and (w["side"] == "BUY") == (lead > 0) for w in d["traders"])
            go = lead * moved > 0 and near
            rows.append({"symbol": d["symbol"], "side": ("BUY" if lead > 0 else "SELL") if go else "WAIT", "confidence": 60 if go else 40,
                         "reason": f"{abs(lead)} more traders on this side, one of them near the price, and the price moved with them for 4 hours" if go else "The traders and the price do not agree"})
        return {"markets": rows}

    # ---- was the AI right? Every suggestion is checked with the real prices that came after it
    def _file(self):
        return data_dir() / "advice.json"

    def _load_record(self) -> list[dict]:
        try:
            return [x for x in json.loads(self._file().read_text()) if {"symbol", "side", "sl", "tp", "time", "result"} <= set(x)]
        except (OSError, ValueError, TypeError):
            return []

    def _note(self, idea: dict) -> None:
        """One open entry for each market. A changed opinion does not remove the older one."""
        m = self.robot.markets.get(idea["symbol"])
        if m and m.info and m.tick and not any(x["symbol"] == idea["symbol"] and not x["result"] for x in self.record):
            price, sl, tp = self.levels(idea, m)
            self.record = (self.record + [{"symbol": idea["symbol"], "side": idea["side"], "confidence": idea["confidence"], "at": price, "sl": sl, "tp": tp, "digits": m.info["digits"], "time": m.tick["time"], "result": ""}])[-300:]

    def judge(self) -> None:
        for x in self.record:
            if x["result"]:
                continue
            way = 1 if x["side"] == "BUY" else -1
            for b in self.robot.conn.rates(x["symbol"], "M15", 500):
                if b["time"] <= x["time"]:
                    continue  # the candle in which it was said began earlier
                if (b["low"] <= x["sl"]) if way > 0 else (b["high"] >= x["sl"]):  # both in one candle counts as wrong
                    x["result"] = "wrong"
                elif (b["high"] >= x["tp"]) if way > 0 else (b["low"] <= x["tp"]):
                    x["result"] = "right"
                if x["result"]:
                    break
        try:
            self._file().write_text(json.dumps(self.record))
        except OSError:
            pass

    @staticmethod
    def levels(idea: dict, m: Market) -> tuple[float, float, float]:
        """Price now, stop loss and take profit. Both are as far away as the market was high in the last 4 hours."""
        info, tick, way = m.info, m.tick, -1 if idea["side"] == "SELL" else 1
        price = tick["ask"] if way > 0 else tick["bid"]
        away = max(idea["size"], tick["spread_price"] * 8, (info["stops_level"] + 2) * info["point"])
        return price, round(price - way * away, info["digits"]), round(price + way * away, info["digits"])

    def work(self) -> None:
        self.busy, self.asked = True, time.time()
        self.judge()
        data = self.markets()
        if not data:
            self.ideas = {}
            return
        answer, source = self.llm.ask("deepseek", ADVICE, {"markets": data}) if self.llm.providers else (None, "")
        rows = answer.get("markets") if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            rows, source = self.rules(data)["markets"], "fixed rules, no AI answer"
        known, new = {d["symbol"]: d for d in data}, {}
        for x in rows:
            d = known.get(x.get("symbol")) if isinstance(x, dict) else None
            if not d:
                continue
            side = str(x.get("side", "")).upper()
            try:
                sure = max(0, min(100, round(float(x.get("confidence")))))
            except (TypeError, ValueError, OverflowError):
                continue
            if side not in ("BUY", "SELL", "WAIT"):
                continue
            side = side if sure >= SURE else "WAIT"
            bars = self.robot.conn.rates(d["symbol"], "M15", 17)
            new[d["symbol"]] = {"symbol": d["symbol"], "side": side, "confidence": sure, "reason": str(x.get("reason", ""))[:220], "source": source, "time": time.time(), "at": d["price"],
                                "size": max(b["high"] for b in bars) - min(b["low"] for b in bars), "buyers": d["traders_on_buy"], "sellers": d["traders_on_sell"]}
        self.ideas, self.error = new, ""
        for idea in new.values():
            if idea["side"] != "WAIT":
                self._note(idea)
        self.judge()
        picks = [f"{i['side']} {s} {i['confidence']}%" for s, i in new.items() if i["side"] != "WAIT"]
        self.log("INFO", f"AI suggestion: {', '.join(picks) or 'wait, nothing is clear enough'} ({source})")

    def look(self) -> dict:
        """The ideas with the prices of this moment. `ready` puts the button on the page."""
        r, out, now = self.robot, [], time.time()
        held = {p["symbol"] for p in r.conn.positions() if p["magic"] in (r.s.magic, r.s.magic + 1)} if r.conn.connected else set()
        for i in list(self.ideas.values()):
            m = r.markets.get(i["symbol"])
            if not m or not m.info or not m.tick:
                continue
            info, (price, sl, tp) = m.info, self.levels(i, m)
            away = abs(price - sl)
            deal = r.deal(i["symbol"], i["side"], sl, tp, 1) if i["side"] != "WAIT" else {"lot": 0.0, "risk": 0.0, "why": ""}
            why = ("" if i["side"] == "WAIT" else "The market is closed now" if not m.live or not m.tradable else
                   "You already have a trade in this market" if i["symbol"] in held else "The price has moved, a new answer comes soon" if now - i["time"] > ADVICE_LIFE or abs(price - i["at"]) > away / 2 else f"No order: {deal['why']}" if deal["why"] else "")
            out.append({**{k: i[k] for k in ("symbol", "side", "confidence", "reason", "source", "buyers", "sellers")}, "age": round(now - i["time"]), "price": price, "sl": sl, "tp": tp, "lot": deal["lot"], "digits": info["digits"], "live": m.live,
                        "lose": deal["risk"], "ready": i["side"] != "WAIT" and not why, "why": why})
        return {"ideas": sorted(out, key=lambda x: (not x["ready"], x["side"] == "WAIT", -x["confidence"])), "busy": self.busy, "error": self.error, "asked": round(now - self.asked) if self.asked else None,
                "record": {"right": sum(x["result"] == "right" for x in self.record), "wrong": sum(x["result"] == "wrong" for x in self.record), "open": sum(not x["result"] for x in self.record), "last": self.record[-12:][::-1]}}


# ---------------------------------------------------------------- the robot
class CopyRobot(Robot):
    """One copy per market. It belongs to the trader who opened it, and closes when that trader closes."""

    def __init__(self, conn, chart, news, log, memory=None, get=fetch):
        super().__init__(conn, chart, news, log, memory)
        self.bot = "copy"
        self.feed = TraderFeed(log, get)
        self.feed.needed = lambda: self.running or bool(self.owners)
        self.feed.usable = lambda coin: bool(self.match(coin, trade=True))
        # style "short": a stop and a target near the price and a time limit. "follow": open until the trader closes. fresh in minutes, reach = target / stop
        self.options = {"style": "short", "hours": 2.0, "reach": 1.0, "fresh": 10, "positions": 5, "stop": 3.0, "late": 0.3, "trend": True, "cut": 1.0, "lock": 0.0, "off": [], "names": {}}   # stop and late in % of the price, cut in % of the balance, lock in % of the price (0 = off)
        self.save_options = lambda: None       # the app keeps the choices on disk
        self.results: dict[str, dict] = self._load_results()
        self.names: dict[str, tuple[float, str | None]] = {}
        self.moved: dict[str, tuple[float, float]] = {}
        self.ranges: dict[str, tuple[float, float]] = {}
        self.deals: dict[tuple, tuple[float, dict]] = {}
        self.owners: dict[str, dict] = self._load_owners()
        self.markets = {name: Market(name) for name in self.owners}
        self.began, self.tried = 0.0, {}
        self.rows: list[dict] = []

    # ---- which MT5 symbol is this?
    def match(self, coin: str, trade: bool = False) -> str | None:
        """The broker's name for a market of the exchange. The price must agree, so that a wrong product is never traded."""
        at, name = self.names.get(coin, (0.0, None))
        if time.time() - at > (600 if name else 60):
            name, mark = None, self.feed.marks.get(coin)
            if mark and self.conn.connected:
                short = coin.split(":")[-1]
                found = self.conn.resolve(NAMES.get(short, [short]))
                if found and self.conn.select(found):
                    tick = self.conn.tick(found)
                    if tick and abs((tick["bid"] + tick["ask"]) / 2 / mark - 1) <= SAME_PRICE:
                        name = found
            self.names[coin] = (time.time(), name)
        return name if name and (not trade or self.conn.tradable(name)) else None

    def four_hours(self, symbol: str) -> float:
        """How far this market moved in its last 4 hours of trading, in %."""
        at, move = self.moved.get(symbol, (0.0, 0.0))
        if time.time() - at > 30:
            bars = self.conn.rates(symbol, "M15", 17)
            move = (bars[-1]["close"] / bars[0]["open"] - 1) * 100 if len(bars) >= 10 else 0.0
            self.moved[symbol] = (time.time(), move)
        return move

    def hour_range(self, symbol: str) -> float:
        """Highest minus lowest price of the last hour of trading: the room a short trade needs here."""
        at, size = self.ranges.get(symbol, (0.0, 0.0))
        if time.time() - at > 30:
            bars = self.conn.rates(symbol, "M5", 13)
            size = max(b["high"] for b in bars) - min(b["low"] for b in bars) if len(bars) >= 10 else 0.0
            self.ranges[symbol] = (time.time(), size)
        return size

    def levels(self, m: Market, way: int, price: float) -> tuple[float, float, float]:
        """(stop loss, take profit, longest time in seconds) of a copy that starts at this price. 0 = no take profit."""
        o, info = self.options, m.info
        least, most = max((info["stops_level"] + 2) * info["point"], m.tick["spread_price"] * 5), price * o["stop"] / 100
        if o["style"] == "follow":
            return round(price - way * max(most, least), info["digits"]), 0.0, float("inf")
        away = max(least, min(most, self.hour_range(m.symbol)))
        return round(price - way * away, info["digits"]), round(price + way * away * o["reach"], info["digits"]), o["hours"] * 3600

    def deal(self, symbol: str, side: str, sl: float, tp: float, by_hand: int = 0) -> dict:
        """Lot and possible loss from the risk engine, kept for 2 seconds because many rows ask."""
        key = (symbol, side, by_hand)
        at, found = self.deals.get(key, (0.0, None))
        if found is None or time.time() - at > 2:
            if self.conn.guard:
                found = self.conn.guard.size(self.conn, symbol, side, sl, tp, magic=self.s.magic + by_hand, goal=not by_hand)
            else:   # tests without the app
                info, tick = self.conn.symbol_info(symbol), self.conn.tick(symbol)
                lot = min(info["volume_max"], max(info["volume_min"], self.s.lot))
                found = {"ok": True, "lot": lot, "why": "", "risk": abs(self.conn.money(symbol, side, lot, tick["ask"] if side == "BUY" else tick["bid"], sl) or 0.0)}
            self.deals[key] = (time.time(), found)
        return found

    # ---- who owns which copy, kept on disk for a restart
    def _file(self):
        return data_dir() / "copies.json"

    def _load_owners(self) -> dict:
        try:
            saved = json.loads(self._file().read_text())
            return {k: v for k, v in saved.items() if isinstance(v, dict) and {"trader", "coin", "side", "label"} <= set(v)}
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_owners(self) -> None:
        self._file().write_text(json.dumps(self.owners))

    # ---- what the copies of each trader brought
    def _load_results(self) -> dict:
        try:
            saved = json.loads((data_dir() / "copy_results.json").read_text())
            return {k: v for k, v in saved.items() if {"copies", "won", "money", "since"} <= set(v)}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}

    def _settle(self, m: Market) -> None:
        owner, before = self.owners.get(m.symbol), self.stats["net"]
        super()._settle(m)
        if m.basket or not owner or hasattr(self.conn, "ended"):
            return
        net, acct = round(self.stats["net"] - before, 2), self.conn.account()
        r = self.results.setdefault(owner["trader"], {"copies": 0, "won": 0, "money": 0.0, "since": 0.0})
        r["copies"], r["won"], r["money"], r["since"] = r["copies"] + 1, r["won"] + (net > 0), round(r["money"] + net, 2), round(r["since"] + net, 2)
        if acct and r["since"] <= -acct["balance"] * self.options["cut"] / 100 and owner["trader"] not in self.options["off"]:
            self.log("WARN", f"The copies of {owner['label']} lost {-r['since']:.2f}, your limit for one trader. They are not copied any more until you switch them on again")
            self.options = {**self.options, "off": [*self.options["off"], owner["trader"]]}
            self.save_options()
        try:
            (data_dir() / "copy_results.json").write_text(json.dumps(self.results))
        except OSError:
            pass

    def reset(self, conn) -> None:
        super().reset(conn)
        self.names, self.moved, self.rows, self.ranges, self.deals = {}, {}, [], {}, {}

    def start(self, bot: str = "copy") -> None:
        with self.lock:
            if self.focus not in self.markets:
                self.markets[self.focus] = Market(self.focus)
            if hasattr(self.conn, "ended"):
                raise ValueError("Copy Trading needs live prices, because the traders trade now. Paper plays old prices. Choose MetaTrader 5, a demo account is fine.")
            super().start("copy")
            self.began, self.tried = time.time(), {}

    # ---- exits: also after Stop
    def _exits(self, m: Market, positions: list[dict]) -> None:
        owner = self.owners.get(m.symbol)
        if positions and owner:
            t = self.feed.traders.get(owner["trader"])
            if t and time.time() - t["read"] < STALE:
                now = t["positions"].get(owner["coin"])
                if not now or now["side"] != owner["side"]:
                    self._stage("CLOSING", f"{m.symbol}: {owner['label']} closed", m.symbol)
                    self.close(positions, "the trader closed")
                    positions = self.conn.positions(self.s.magic)
                    positions = [p for p in positions if p["symbol"] == m.symbol]
        if positions and m.basket is None:  # still open from before a restart. A short trade keeps its time limit, the others end with the trader or the stop loss
            risk = sum(abs(min(0.0, self.conn.money(p["symbol"], p["side"], p["volume"], p["price_open"], p["sl"]) or 0.0)) for p in positions if p["sl"])
            m.basket = {"side": positions[0]["side"], "tickets": [p["ticket"] for p in positions], "opened": (owner or {}).get("opened") or time.time(), "risk": risk, "target": None, "hold": (owner or {}).get("hold") or float("inf")}
        if owner:
            self._keep_profit(m, positions)
        super()._exits(m, positions)
        if not m.basket and owner and not positions and not hasattr(self.conn, "ended"):  # recorded prices know nothing about copies on MT5
            self.owners.pop(m.symbol, None)
            self._save_owners()

    def _keep_profit(self, m: Market, positions: list[dict]) -> None:
        """Your choice: once a copy has won this many percent, its stop loss follows the price at that distance."""
        info = m.info or self.conn.symbol_info(m.symbol)
        if not self.options["lock"] or not info:
            return
        for p in positions:
            sign = 1 if p["side"] == "BUY" else -1
            away = max(p["price_open"] * self.options["lock"] / 100, (info["stops_level"] + 2) * info["point"])
            stop = round(p["price_current"] - sign * away, info["digits"])
            if (stop - p["price_open"]) * sign < 0 or p["sl"] and (stop - p["sl"]) * sign < away * 0.05 or time.time() < self.retry.get(("stop", p["ticket"]), 0):
                continue
            r = self.conn.modify_sl_tp(p["ticket"], stop, p["tp"])
            self.retry["stop", p["ticket"]] = time.time() + 5
            if r["ok"]:
                self.context.setdefault(p["ticket"], {})["trailed"] = True
                self.log("INFO", f"#{p['ticket']} {p['symbol']} stop follows the price, now at {stop}")
            else:
                self._warn(f"protect{p['ticket']}", f"#{p['ticket']} stop not moved: {r['error']}")

    # ---- entries
    def _follow_plan(self, used: int) -> int:
        """Look at every open position of every trader, and copy the first one that passes all checks."""
        now, rows, opened, limit = time.time(), [], 0, self.options["late"]
        # one copy can be a group of several positions, so markets are counted here and not positions
        short, slots = self.options["style"] == "short", min(self.options["positions"], -(-self.s.max_total // self.s.burst))
        used = sum(1 for m in self.markets.values() if m.basket)
        crowd = defaultdict(set)
        for t in list(self.feed.traders.values()):
            for p in list(t["positions"].values()):
                crowd[p["coin"], p["side"]].add(t["id"])
        for t in list(self.feed.traders.values()):
            for p in list(t["positions"].values()):
                symbol = self.match(p["coin"])
                if not symbol:
                    continue
                m = self.markets.get(symbol)
                if m is None:
                    m = self.markets[symbol] = Market(symbol)
                    m.see(self.conn.tick(symbol))
                if now - m.trend_time > 5:
                    m.info, m.tradable, m.trend_time = self.conn.symbol_info(symbol), self.conn.tradable(symbol), now
                    m.session(self.conn.rates(symbol, "M1", 2))
                way, mark = 1 if p["side"] == "BUY" else -1, self.feed.marks.get(p["coin"])
                price = (m.tick["ask"] if way > 0 else m.tick["bid"]) if m.tick else 0.0
                new = p["since"] > self.began > 0
                start = p["entry"]
                off = (price / start - 1) * 100 * way if start and price else 999.0   # + means later and worse than the trader
                spread = m.tick["spread_price"] / price * 100 if price else 999.0
                if p["value"] < DUST and not (symbol in self.owners):
                    continue
                owner, key = self.owners.get(symbol), (t["id"], p["coin"], p["side"], p["since"])
                event = self.news.blackout(symbol, self.s.news_minutes) if self.s.news_minutes and self.news else ""
                why = ("copied" if owner and owner["trader"] == t["id"] and m.basket else
                       "you turned this trader off" if t["id"] in self.options["off"] else
                       "view only at your broker" if not m.tradable else
                       "market is closed" if not m.live else
                       "waiting for fresh data" if now - t["read"] > STALE else
                       "already copied from another trader" if m.basket else
                       self.tried[key][1] if key in self.tried and now - self.tried[key][0] < 300 else
                       "opened before the robot was watching, too old for a short trade" if short and not p["since"] else
                       f"opened {(now - p['since']) / 60:.0f} minutes ago, too late for a short trade" if short and now - p["since"] > self.options["fresh"] * 60 else
                       f"price is {abs(off):.2f}% away from the trader's entry" if abs(off) > limit else
                       "price moved against this side in the last 4 hours" if self.options["trend"] and self.four_hours(symbol) * way <= 0 else
                       f"spread is too wide, {spread:.2f}%" if spread > MAX_SPREAD else
                       event if event else
                       f"{used + opened} of {slots} copies are open" if used + opened >= slots else "")
                row = {"trader": t["id"], "label": label(t), "symbol": symbol, "coin": p["coin"].split(":")[-1], "key": p["coin"], "side": p["side"], "entry": start, "mark": mark, "price": price, "digits": m.info["digits"] if m.info else 2,
                       "value": p["value"], "profit": p["profit"], "since": p["since"], "with": len(crowd[p["coin"], p["side"]]), "against": len(crowd[p["coin"], "SELL" if way > 0 else "BUY"]), "why": why or "copy now"}
                if price and m.info and m.live and m.tradable and not m.basket and spread <= MAX_SPREAD and now - t["read"] < STALE:  # you can take the same side with one click
                    sl, tp, _ = self.levels(m, way, price)
                    deal = self.deal(symbol, p["side"], sl, tp)
                    row.update(lot=deal["lot"], sl=sl, tp=tp, lose=deal["risk"], no=deal["why"])
                rows.append(row)
                if why or not self.running or not m.info:
                    continue
                n = self._copy(m, t, p, price, f"copy of {label(t)}, who {'just opened' if new else 'holds'} {p['side']} {p['coin'].split(':')[-1]} from {start:g}")
                opened += bool(n)
                row["why"] = "copied" if n else self.tried[key][1]
        self.rows = sorted(rows, key=lambda r: (r["why"] != "copied", r["why"] in ("view only at your broker", "market is closed"), -r["with"], -r["value"]))
        fresh = sum(now - t["read"] < STALE for t in self.feed.traders.values())
        waits = next((r["why"] for r in self.rows if r["why"] not in ("copied", "copy now")), "no position yet")
        on = sum(a not in self.options["off"] for a in list(self.feed.traders))
        self.plan_gates = [{"name": n, "ok": bool(ok), "text": text} for n, ok, text in (
            ("TRADERS", fresh, f"{fresh} of {len(self.feed.traders)} read" if self.feed.traders else "loading"),
            ("SWITCHED ON", on, f"{on} traders" if on else "none, press Follow all"),
            ("TRADES", rows, f"{len(rows)} open in your markets"),
            ("MATCH", any(r["why"] in ("copied", "copy now") for r in rows), waits if rows else "waiting"),
            ("SLOT", used + opened < slots, f"{used + opened} of {slots} used"))]
        return opened

    def _copy(self, m: Market, t: dict, p: dict, price: float, reason: str) -> int:
        """Open one copy that belongs to this trader. It ends at its stop, its target, its time limit, or when the trader closes."""
        sl, tp, hold = self.levels(m, 1 if p["side"] == "BUY" else -1, price)
        self.problem = None
        n = self._enter(m, p["side"], "Copy trading", reason, self.s.burst, {"sl": sl, "tp": tp, "hold": hold})
        self.tried[t["id"], p["coin"], p["side"], p["since"]] = (time.time() if not n else float("inf"), f"not opened, {self.problem['text']}" if self.problem else "was copied already")
        if n:
            m.basket["target"] = None
            self.owners[m.symbol] = {"trader": t["id"], "coin": p["coin"], "side": p["side"], "label": label(t), "opened": time.time(), "hold": hold if hold < float("inf") else None}
            self._save_owners()
        return n

    def take(self, trader: str, coin: str, side: str) -> dict:
        """Your click on a trade of a trader: the same copy that the robot makes, so it also closes when that trader closes."""
        with self.lock:
            t = self.feed.traders.get(trader)
            p = t["positions"].get(coin) if t else None
            if not p or p["side"] != side or time.time() - t["read"] > STALE:
                raise ValueError("This trader does not hold that trade any more")
            symbol = self.match(coin, trade=True)
            m = self.markets.get(symbol) if symbol else None
            if not m or not m.info or not m.live:
                raise ValueError("This market is closed or not offered by your broker")
            if m.basket or any(x["symbol"] == symbol for x in self.conn.positions(self.s.magic)):
                raise ValueError(f"You already copy a trade in {symbol}")
            m.see(self.conn.tick(symbol))
            price = m.tick["ask"] if side == "BUY" else m.tick["bid"]
            if not self._copy(m, t, p, price, f"your click, copy of {label(t)} from {p['entry']:g}"):
                raise ValueError(f"Not placed: {self.problem['text']}" if self.problem else "The order was not placed")
            if not self.running:
                self._stage("MANAGING", f"Looking after your copy in {symbol}")
            x = next((x for x in self.conn.positions(self.s.magic) if x["ticket"] in m.basket["tickets"]), {})
            return {"ok": True, "ticket": m.basket["tickets"][0], "price": m.basket["fill"], "volume": x.get("volume"), "risk": m.basket["risk"]}

    def _describe(self) -> None:
        held = [m for m in self.markets.values() if m.basket]
        if held:
            total = sum(m.basket.get("floating", 0) for m in held)
            self._stage("MANAGING", f"{len(held)} copies open: {', '.join(m.symbol for m in held[:4])}, {total:+.2f}")
        elif self.feed.traders and all(a in self.options["off"] for a in self.feed.traders):
            self._stage("SCANNING", "No trader is switched on, so nothing can be copied. Press Follow all")
        elif not self.feed.traders:
            self._stage("SCANNING", self.feed.error or self.feed.status)
        else:
            self._stage("SCANNING", f"Watching {len(self.feed.traders)} traders. A copy opens when one of them trades near the current price")

    # ---- for the page
    def look(self) -> dict:
        self.feed.seen = now = time.time()
        if not self.running and self.conn.connected:
            with self.lock:
                for m in self.markets.values():
                    if not m.basket:
                        m.see(self.conn.tick(m.symbol))
                self._follow_plan(len(self.conn.positions(self.s.magic)))
        others = []  # everything else they hold, so that the page shows all of their trades
        for t in list(self.feed.traders.values()):
            for p in list(t["positions"].values()):
                if p["value"] >= DUST and not self.match(p["coin"]):
                    price = p.get("price") or self.feed.marks.get(p["coin"]) or 0.0
                    others.append({"trader": t["id"], "label": label(t), "symbol": None, "coin": p["coin"].split(":")[-1], "side": p["side"], "entry": p["entry"], "mark": price, "price": price,
                                   "digits": 5 if price < 1 else 3 if price < 100 else 2, "value": p["value"], "profit": p["profit"], "since": p["since"], "with": 0, "against": 0, "why": "your broker does not have this market"})
        crowd = defaultdict(int)
        for r in others:
            crowd[r["coin"], r["side"]] += 1
        for r in others:
            r["with"], r["against"] = crowd[r["coin"], r["side"]], crowd[r["coin"], "SELL" if r["side"] == "BUY" else "BUY"]
        others.sort(key=lambda r: -r["value"])
        order = sorted(self.feed.traders.values(), key=lambda t: -t["before"])
        return {"status": self.feed.status, "error": self.feed.error, "found": self.feed.found, "options": self.options, "gates": self.plan_gates, "rows": (self.rows + others)[:600],
                "owners": self.owners, "moves": [dict(x, symbol=self.names.get(x["coin"], (0, None))[1], coin=x["coin"].split(":")[-1]) for x in list(self.feed.moves)],
                "traders": [{k: t.get(k) for k in ("id", "value", "before", "week", "month", "month_money", "ever", "won", "hold", "per_day", "trades", "factor", "win", "loss", "markets", "last")} | {
                    "public": t["name"], "nick": t.get("nick", ""), "drop": self.feed.records.get(t["id"], {}).get("month", {}).get("drop"), "lever": sum(p["value"] for p in t["positions"].values()) / t["value"] if t["value"] else 0.0,
                    "floating": sum(p["profit"] for p in t["positions"].values()), "copies": self.results.get(t["id"]),
                    "label": label(t), "open": len(t["positions"]), "age": round(now - t["read"]) if t["read"] else None, "on": t["id"] not in self.options["off"]} for t in order]}

    def profile(self, address: str) -> dict:
        """One trader's page: profit over time and the newest finished trades."""
        t = self.feed.traders.get(address)
        if not t:
            raise ValueError("This trader is not on the list any more")
        r = self.feed.records.get(address) or self.feed.history_of(address)
        return {"id": address, "month": r["month"], "ever": r["ever"], "recent": t.get("recent") or []}

    def set_options(self, changes: dict) -> None:
        new = dict(self.options)
        if "names" in changes:
            if not isinstance(changes["names"], dict) or len(changes["names"]) > 200:
                raise ValueError("names must be a list of traders and names")
            new["names"] = {str(k)[:64]: " ".join(str(v).split())[:24] for k, v in changes["names"].items() if str(v).strip()}
        for key, low, high in (("positions", 1, 20), ("stop", 0.2, 20), ("late", 0.05, 5), ("cut", 0.1, 50), ("lock", 0, 20), ("hours", 0.1, 24), ("reach", 0.3, 5), ("fresh", 1, 240)):
            if key in changes:
                try:
                    value = float(changes[key])
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be a number") from None
                if not low <= value <= high:
                    raise ValueError(f"{key} must be between {low} and {high}")
                new[key] = int(value) if key == "positions" else value
        if "style" in changes:
            if changes["style"] not in ("short", "follow"):
                raise ValueError("style must be short or follow")
            new["style"] = changes["style"]
        if "trend" in changes:
            new["trend"] = bool(changes["trend"])
        if "off" in changes:
            if not isinstance(changes["off"], list) or len(changes["off"]) > 200:
                raise ValueError("off must be a list of traders")
            new["off"] = [str(a)[:64] for a in changes["off"]]
            for a in set(self.options["off"]) - set(new["off"]):  # switched on again: the count for the limit starts at zero
                if a in self.results:
                    self.results[a]["since"] = 0.0
        self.options = new
        self.feed.rename(new["names"])
