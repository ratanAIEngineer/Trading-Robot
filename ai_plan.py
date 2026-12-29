"""NOVA, the AI Trading bot: reads the bare chart and the order flow, and draws one trade plan.

No indicators are used: no moving averages, RSI, MACD or ATR. NOVA looks at
  structure  - higher highs and higher lows, or lower highs and lower lows
  break      - the price closed beyond the last swing
  sweep      - the price ran over a swing, then came back: stops were collected there
  zones      - the candle where a strong move began (demand below, supply above)
  order flow - who pushes the price, and the waiting orders in the broker's book
  own trades - what won and lost before

The AI (whichever key is in .env) then chooses the side and may move the levels.
Its numbers are used only when they make sense. A plan is an estimate, not a promise.
"""
from __future__ import annotations

import threading
import time

from feeds import TF_SECONDS, FeedError

LIFE_BARS = 40       # a plan whose entry is not reached by then is dropped
HOLD_BARS = 60       # longest time in a trade that follows the drawn levels
FRESH_BARS = 15      # quick trading: draw again after this many candles
TURN_BARS = 6        # after the price reaches the entry, a candle must turn in the plan's direction within this many candles
AI_GAP = 60          # seconds between two AI calls for the same chart
ENDED = ("TARGET HIT", "STOPPED", "MISSED", "EXPIRED", "NO TURN")
PROMPT = (
    "You are NOVA, a trader who reads bare candles and order flow. You use no indicators. You get candles, swings, supply and demand zones, order flow "
    "(buy = percent of the price movement pushed by buyers), the broker's order book and the results of your own last trades. Learn from those results. "
    "Choose the more likely side for the next 10 to 40 candles and draw one plan. BUY needs sl < entry < tp and an entry at or below the price. SELL "
    "needs tp < entry < sl and an entry at or above the price. Put the stop behind a swing or zone. The target should be 1.2 to 3 times as far from the "
    "entry as the stop. Confidence is how strongly the data supports the side. Be honest: use less than 60 when it is mixed. "
    'Reply with JSON only: {"side":"BUY"|"SELL","entry":number,"sl":number,"tp":number,"confidence":0-100,"summary":"max 30 simple words that say why"}'
)


def candle_size(bars: list[dict]) -> float:
    """The usual height of a candle on this chart: high minus low, plain average of the last 30."""
    recent = bars[-30:]
    return sum(b["high"] - b["low"] for b in recent) / len(recent) if recent else 0.0


def swings(bars: list[dict], size: float) -> list[dict]:
    """Turning points that are at least `size` apart, as in a zigzag."""
    if not bars or size <= 0:
        return []
    out, way = [], 0
    hi = lo = 0
    for i, b in enumerate(bars):
        if b["high"] >= bars[hi]["high"]:
            hi = i
        if b["low"] <= bars[lo]["low"]:
            lo = i
        if way >= 0 and bars[hi]["high"] - b["low"] >= size and hi < i:
            out.append({"time": bars[hi]["time"], "price": bars[hi]["high"], "kind": "high"})
            way, lo = -1, i
            hi = i
        elif way <= 0 and b["high"] - bars[lo]["low"] >= size and lo < i:
            out.append({"time": bars[lo]["time"], "price": bars[lo]["low"], "kind": "low"})
            way, hi = 1, i
            lo = i
    if way:  # the swing that is still growing
        i, kind = (hi, "high") if way > 0 else (lo, "low")
        out.append({"time": bars[i]["time"], "price": bars[i][kind], "kind": kind})
    return out


def zones(bars: list[dict], size: float) -> list[dict]:
    """Where strong moves began and the price has not closed through since. Nearest first, two on each side at most."""
    out, price = {"demand": [], "supply": []}, bars[-1]["close"]
    for i in range(len(bars) - 5, 0, -1):
        b, after = bars[i], bars[i + 1:i + 4]
        for kind, way in (("demand", 1), ("supply", -1)):
            if (b["close"] - b["open"]) * way > 0 or (after[-1]["close"] - b["close"]) * way < size * 2.2:
                continue  # the last candle against the move, followed by a strong move
            edge = b["low"] if way > 0 else b["high"]
            if any((x["close"] - edge) * way < 0 for x in bars[i + 1:]) or (price - edge) * way < 0:
                continue
            if all(b["low"] > z["high"] or b["high"] < z["low"] for z in out[kind]):
                out[kind].append({"kind": kind, "low": b["low"], "high": b["high"], "time": b["time"]})
    near = lambda z: abs((z["low"] + z["high"]) / 2 - price)  # noqa: E731
    return [z for rows in out.values() for z in sorted(rows, key=near)[:2]]


def read(bars: list[dict], points: list[dict], areas: list[dict], size: float, flow: dict | None) -> list[dict]:
    """Every reason for a side: `way` is +1 for BUY, -1 for SELL, and `weight` says how much it counts."""
    out, price = [], bars[-1]["close"]
    say = lambda way, weight, text: out.append({"way": way, "weight": weight, "text": text})  # noqa: E731
    highs, lows = [p["price"] for p in points if p["kind"] == "high"], [p["price"] for p in points if p["kind"] == "low"]
    if len(highs) > 1 and len(lows) > 1:
        up, down = (highs[-1] > highs[-2]) + (lows[-1] > lows[-2]), (highs[-1] < highs[-2]) + (lows[-1] < lows[-2])
        if up == 2:
            say(1, 2, "Higher highs and higher lows")
        elif down == 2:
            say(-1, 2, "Lower highs and lower lows")
    last = {"high": highs[-2] if len(highs) > 1 else None, "low": lows[-2] if len(lows) > 1 else None}
    if last["high"] and price > last["high"]:
        say(1, 1, "Price broke above the last high")
    if last["low"] and price < last["low"]:
        say(-1, 1, "Price broke below the last low")
    recent = bars[-8:]
    if last["low"] and min(b["low"] for b in recent) < last["low"] <= price:
        say(1, 1, "Price dipped under a low and came back")
    if last["high"] and max(b["high"] for b in recent) > last["high"] >= price:
        say(-1, 1, "Price ran over a high and came back")
    for z in areas:
        if z["low"] - size <= price <= z["high"] + size:
            say(1 if z["kind"] == "demand" else -1, 1, f"Price is at a {z['kind']} zone")
    if flow:
        for name, text in (("short", "5 minutes"), ("hour", "hour")):
            share = flow[name]["buy"]
            if abs(share - 50) >= 3:
                say(1 if share > 50 else -1, 1, f"{'Buyers' if share > 50 else 'Sellers'} pushed more in the last {text} ({max(share, 100 - share)}%)")
        if flow.get("book") and abs(flow["book"]["buy"] - 50) >= 6:
            share = flow["book"]["buy"]
            say(1 if share > 50 else -1, 1, f"More waiting {'buy' if share > 50 else 'sell'} orders in the book ({max(share, 100 - share)}%)")
    return out


def levels(bars: list[dict], size: float, side: str) -> tuple[float, float, float]:
    """(entry, stop, target): enter after a half pullback, stop behind the swing, target at least 1.5 x the risk."""
    way, price, recent = (1 if side == "BUY" else -1), bars[-1]["close"], bars[-60:]
    start = min(range(len(recent)), key=lambda i: recent[i]["low"] if way > 0 else -recent[i]["high"])
    base = recent[start]["low"] if way > 0 else recent[start]["high"]
    top = max(b["high"] for b in recent[start:]) if way > 0 else min(b["low"] for b in recent[start:])
    entry = top - (top - base) * 0.5
    if (price - entry) * way < size * 0.3 or (price - entry) * way > size * 4:  # already there, or too far away to wait for
        entry = price
    stop = base - way * size * 0.5
    risk = min(max((entry - stop) * way, size * 2), size * 8)
    target = max((top - entry) * way, risk * 1.5)
    return entry, entry - way * risk, entry + way * min(target, risk * 3)


def sensible(side, entry, sl, tp, price: float, size: float) -> bool:
    way = 1 if side == "BUY" else -1
    risk, reward, wait = (entry - sl) * way, (tp - entry) * way, (price - entry) * way
    return size * 1.5 <= risk <= size * 12 and 1.0 <= reward / risk <= 5 and -size * 0.3 <= wait <= size * 6


def path(side: str, price: float, entry: float, tp: float, size: float) -> list[dict]:
    """The drawn future: to the entry, then in waves to the target. `bars` counts candles from now."""
    way = 1 if side == "BUY" else -1
    n = round(min(12, max(3, abs(price - entry) / size * 2)))
    total, m = tp - entry, round(min(26, max(12, abs(tp - entry) / size * 2)))
    turn = entry - way * size * 0.6 if abs(price - entry) < size * 0.4 else entry
    points = [(0, price), (n, turn), (n + round(m * 0.42), entry + total * 0.55), (n + round(m * 0.62), entry + total * 0.4), (n + m, tp)]
    return [{"bars": b, "price": p} for b, p in points]


def build(bars: list[dict], digits: int, flow: dict | None = None, answer: dict | None = None, source: str = "rules") -> dict:
    """One plan from closed candles, the order flow and, if there is one, the AI's answer."""
    size = candle_size(bars)
    if not size:
        raise ValueError("not enough candles yet")
    price, points = bars[-1]["close"], []
    for factor in (3.5, 2.5, 1.8, 1.2):  # smaller swings when the market has only shallow pullbacks
        points = swings(bars[-160:], size * factor)[-7:]
        if len(points) >= 4:
            break
    areas = zones(bars[-120:], size)
    reasons = read(bars, points, areas, size, flow)
    score, most = sum(r["way"] * r["weight"] for r in reasons), sum(r["weight"] for r in reasons)
    side = "BUY" if (score or bars[-1]["close"] - bars[-20]["close"]) >= 0 else "SELL"
    confidence = round(40 + 45 * abs(score) / max(most, 5))
    text, own = "Read from the bare candles and the order flow", "rules"
    entry, sl, tp = levels(bars, size, side)
    if answer:
        asked = str(answer.get("side", "")).upper()
        try:
            sure, numbers = float(answer.get("confidence")), [float(answer.get(k)) for k in ("entry", "sl", "tp")]
        except (TypeError, ValueError):
            sure, numbers = -1.0, []
        if asked in ("BUY", "SELL") and 0 <= sure <= 100:
            side, confidence, text = asked, round(sure), str(answer.get("summary", ""))[:260] or text
            entry, sl, tp = levels(bars, size, side)
            own = source
            if sensible(side, *numbers, price, size):
                entry, sl, tp = numbers
    r = lambda v: round(v, digits)  # noqa: E731
    recent, way = bars[-60:], 1 if side == "BUY" else -1
    return {
        "id": time.time_ns(), "side": side, "confidence": confidence, "summary": text, "source": own, "entry": r(entry), "sl": r(sl), "tp": r(tp),
        "ratio": round(abs(tp - entry) / abs(entry - sl), 2), "size": size, "digits": digits, "time": bars[-1]["time"], "price": r(price),
        "swings": points, "zones": areas, "reasons": [{"for": x["way"] == way, "text": x["text"]} for x in reasons],
        "path": [dict(p, price=r(p["price"])) for p in path(side, price, entry, tp, size)],
        "high": r(max(b["high"] for b in recent)), "low": r(min(b["low"] for b in recent)),
        "status": "WAITING", "turn": False, "traded": 0, "ended": 0.0,
    }


def halve(plan: dict) -> dict:
    """Fast profit: the target at half the way, drawn there too, so the picture and the order are the same."""
    tp = round(plan["entry"] + (plan["tp"] - plan["entry"]) * 0.5, plan["digits"])
    points = path(plan["side"], plan["price"], plan["entry"], tp, plan["size"])
    return {**plan, "half": True, "far": plan["tp"], "tp": tp, "ratio": round(abs(tp - plan["entry"]) / abs(plan["entry"] - plan["sl"]), 2), "path": [dict(p, price=round(p["price"], plan["digits"])) for p in points]}


def follow(plan: dict, bid: float, ask: float, now_bar: float, seconds: int) -> None:
    """Move the plan on as the price moves: waiting, active, then ended."""
    if plan["status"] in ENDED:
        return
    way = 1 if plan["side"] == "BUY" else -1
    enter, leave = (ask, bid) if way > 0 else (bid, ask)
    if (leave - plan["sl"]) * way <= 0:
        plan["status"] = "STOPPED"
    elif (leave - (plan["tp"] if plan["status"] == "ACTIVE" else plan.get("far", plan["tp"]))) * way >= 0:  # before the entry, only the full move means it left without us
        plan["status"] = "TARGET HIT" if plan["status"] == "ACTIVE" else "MISSED"
    elif plan["status"] == "WAITING" and (enter - plan["entry"]) * way <= 0:
        plan["status"] = "ACTIVE"
    elif plan["status"] == "WAITING" and now_bar - plan["time"] > LIFE_BARS * seconds:
        plan["status"] = "EXPIRED"
    if plan["status"] in ENDED:
        plan["ended"] = time.time()


def confirm(plan: dict, closed: dict, now_bar: float, seconds: int) -> None:
    """The price must not only touch the entry. A candle has to close beyond it, in the plan's direction, before an order goes out.

    `closed` is the newest finished candle. The permission counts only during the candle that follows it."""
    if plan["status"] != "ACTIVE" or plan["traded"]:
        return
    touched, way = plan.setdefault("touched", now_bar), 1 if plan["side"] == "BUY" else -1
    plan["turn"] = closed["time"] >= touched and (closed["close"] - closed["open"]) * way > 0 and (closed["close"] - plan["entry"]) * way > 0
    if not plan["turn"] and now_bar - touched >= TURN_BARS * seconds:
        plan["status"], plan["ended"] = "NO TURN", time.time()


class Planner:
    """Keeps one plan for the symbol on the chart, only while the AI robot is on."""

    def __init__(self, llm, log, robot, flow, mode):
        self.llm, self.log, self.robot, self.flow, self.mode = llm, log, robot, flow, mode  # mode() -> "mt5" or "paper"
        self.tf, self.busy, self.error = "M5", False, ""
        self.plans: dict[tuple, dict] = {}
        self.asked: dict[tuple, float] = {}
        self.sent: dict[tuple, dict] = {}  # what the AI was given last, and what it answered
        self._redraw = False
        self._stop = threading.Event()
        self._wake = threading.Event()

    @property
    def key(self) -> tuple:
        return self.mode(), self.robot.focus, self.tf

    def current(self) -> dict | None:
        return self.plans.get(self.key)

    def look(self, tf: str) -> dict:
        """What the page shows. Nothing is drawn while the AI robot is off."""
        self.flow.seen = time.time()
        if tf != self.tf:
            self.tf = tf
            self._wake.set()
        on = self.robot.running
        plan = self.current() if on else None
        return {"on": on, "plan": plan, "busy": on and self.busy, "error": self.error if on and not plan else "", "seconds": TF_SECONDS[self.tf],
                "symbol": self.robot.focus, "tf": self.tf, "flow": self.flow.view(), "sent": self.sent.get(self.key) if on else None}

    def clear(self) -> None:
        """Start and Stop both begin with an empty chart."""
        self.plans.clear()
        self.asked.clear()  # every Start asks the AI again
        self.sent.clear()
        self.error = ""
        self._wake.set()

    def redraw(self) -> None:
        if not self.robot.running:
            raise ValueError("Press Start AI robot first. NOVA draws only while it is on.")
        self._redraw = True
        self._wake.set()

    def learned(self) -> None:
        """Called after two losses in a row: the drawn idea was wrong, so think again."""
        self._redraw = True
        self._wake.set()

    def _in_trade(self) -> bool:
        m = self.robot.markets.get(self.robot.focus)
        return bool(m and m.basket)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="nova-plan", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            if not self.robot.running:
                continue
            try:
                self.work()
                self.error = ""
            except (FeedError, ValueError) as exc:
                self.error = str(exc)
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                self.robot._warn("nova", f"AI plan: {self.error}")
            self.busy = False

    def _old(self, plan: dict, key: tuple, bar: float) -> bool:
        """Is it time for a new drawing?"""
        if self._in_trade():
            return False
        if plan["status"] in ENDED:
            return time.time() - plan["ended"] > 6
        if plan["traded"]:  # its trades are closed, so this drawing is finished
            return True
        unsure = plan["confidence"] < self.robot.plan_need and time.time() - self.asked.get(key, 0) > AI_GAP
        stale = self.robot.quick["style"] == "quick" and bar - plan["time"] > FRESH_BARS * TF_SECONDS[key[2]]
        return unsure or stale

    def work(self) -> None:
        key, conn = self.key, self.robot.conn
        symbol, tf = key[1], key[2]
        if not conn.connected:
            raise ValueError("Waiting for MetaTrader 5")
        plan, tick = self.plans.get(key), conn.tick(symbol)
        if not tick:
            raise ValueError(f"{symbol} has no price yet")
        if plan:
            last = conn.rates(symbol, tf, 2)
            bar = last[-1]["time"] if last else plan["time"]
            follow(plan, tick["bid"], tick["ask"], bar, TF_SECONDS[tf])
            if len(last) > 1:
                confirm(plan, last[-2], bar, TF_SECONDS[tf])
            if not self._old(plan, key, bar) and (not self._redraw or self._in_trade()):
                return
        self._redraw, self.busy = False, True
        bars, info = conn.rates(symbol, tf, 260)[:-1], conn.symbol_info(symbol)
        if len(bars) < 80 or not info:
            raise ValueError(f"{symbol} {tf}: candles are still loading")
        flow, answer, source, sent = self.flow.current(symbol), None, "rules", None
        draft = build(bars, info["digits"], flow)
        if self.llm.providers and time.time() - self.asked.get(key, 0) > AI_GAP:
            self.asked[key] = time.time()
            payload = {
                "symbol": symbol, "timeframe": tf, "price": draft["price"], "usual_candle_height": round(draft["size"], info["digits"] + 1),
                "swings": [{"kind": p["kind"], "price": p["price"]} for p in draft["swings"]],
                "zones": [{k: z[k] for k in ("kind", "low", "high")} for z in draft["zones"]],
                "signs": [("for " if x["for"] else "against ") + f"{draft['side']}: {x['text']}" for x in draft["reasons"]],
                "order_flow_buy_percent": {k: flow[k]["buy"] for k in ("now", "short", "hour")} if flow else "not available",
                "book": {"buy_percent": flow["book"]["buy"], "biggest_buy": flow["book"]["big_buy"], "biggest_sell": flow["book"]["big_sell"]} if flow and flow.get("book") else "not available",
                "my_last_trades": [r for r in self.robot.results if r["symbol"] == symbol][-12:],
                "rule_plan": {k: draft[k] for k in ("side", "entry", "sl", "tp")},
                "candles_open_high_low_close": [[b["open"], b["high"], b["low"], b["close"]] for b in bars[-60:]]}
            answer, source = self.llm.ask("deepseek", PROMPT, payload)
            keep = {k: str(answer.get(k, ""))[:300] for k in ("side", "confidence", "entry", "sl", "tp", "summary")} if isinstance(answer, dict) else None
            sent = {"time": tick["time"], "seconds": round(time.time() - self.asked[key], 1), "model": source, "data": payload, "answer": keep}
        if not self.robot.running or key != self.key:
            return  # stopped, or another symbol was chosen, while the AI was thinking
        if sent:
            self.sent[key] = sent
        plan = dict(build(bars, info["digits"], flow, answer, source), hold=HOLD_BARS * TF_SECONDS[tf])
        if self.robot.quick["style"] == "safe":
            plan = halve(plan)
        self.plans[key] = plan
        self.log("INFO", f"{symbol} {tf} plan: {plan['side']} at {plan['entry']} SL {plan['sl']} TP {plan['tp']}, {plan['confidence']}% ({plan['source']})")
