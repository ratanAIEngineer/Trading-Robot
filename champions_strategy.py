"""CHAMPIONS rules: market auction, location, trapped traders, failed effort, shift of dominance.

The live robot and the backtest both call `evaluate` and `manage`, so the test plays exactly the live rules.
No EMA, RSI, MACD or ATR. Only prices of finished candles, how often a price was visited, and how one candle
ranks among the candles before it.

What is real and what is a stand-in:
  value area   - exchange volume when the broker reports it (stocks). Otherwise the share of time spent at each
                 price ("time at price"), which needs no volume. The source is always named.
  aggression   - nobody sends real bid/ask delta or footprint over MT5. The stand-in is the size of the pushing
                 candle and its number of price changes, each ranked among the 60 candles before it.

A SELL is the same rule set on a mirrored chart: every price is multiplied by -1 (`sg`), so highs become lows.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np

# name: (default, lowest, highest, label, group). A switch has no limits, a choice has a tuple of names as limits
OPTIONS = {
    "execution": ("paper", ("paper", "mt5"), None, "Where orders go", "robot"),
    "scope": ("single", ("single", "watchlist"), None, "Markets", "robot"),
    "lot_mode": ("fixed", ("fixed", "risk"), None, "Lot size", "robot"),
    "proxy": ("both", ("both", "candles", "off"), None, "Proof of aggression", "robot"),
    "lot": (0.01, 0.001, 100, "Fixed lot", "money"),
    "risk_pct": (0.5, 0.05, 3, "Risk per trade (%)", "money"),
    "max_total": (2, 1, 10, "Most open trades", "money"),
    "daily_loss_pct": (3.0, 0.5, 10, "Daily loss limit (%)", "money"),
    "max_losses": (3, 1, 20, "Losses in a row before a pause", "money"),
    "pause_min": (60, 0, 240, "Length of the pause (minutes)", "money"),
    "commission": (0.0, 0, 100, "Commission per lot, both ways", "money"),
    "slippage": (0.5, 0, 5, "Slippage per fill (x spread)", "money"),
    "news_minutes": (15, 0, 120, "No entry around big news (minutes)", "money"),
    "fib_low": (0.705, 0.5, 0.95, "Fib zone starts at", "setup"),
    "fib_mid": (0.788, 0.5, 0.97, "Fib middle line", "setup"),
    "fib_high": (0.886, 0.55, 0.99, "Fib zone ends at", "setup"),
    "window": (36, 12, 96, "Setup must happen within (M5 candles)", "setup"),
    "reclaim_bars": (12, 1, 48, "Level must be reclaimed within (candles)", "setup"),
    "effort_rank": (70, 50, 99, "Aggression: bigger than (% of the last 60 candles)", "setup"),
    "stall_bars": (2, 1, 12, "Candles without a new extreme", "setup"),
    "buffer": (2.0, 0, 20, "Stop buffer (x spread)", "exit"),
    "max_spread_pct": (15.0, 1, 60, "Largest spread (% of the stop distance)", "exit"),
    "min_rr": (1.5, 0.5, 5, "Smallest reward after costs (R)", "exit"),
    "max_rr": (2.0, 0.5, 10, "Largest target (R)", "exit"),
    "be_r": (1.0, 0, 5, "Stop to break-even at (R, 0 = off)", "exit"),
    "max_hours": (24, 1, 240, "Longest time in a trade (hours)", "exit"),
    "need_fib": (False, None, None, "The Fib zone is a must", "switch"),
    "trade_balanced": (True, None, None, "Also trade failed auctions in a balanced market", "switch"),
    "m1_confirm": (False, None, None, "Wait for one more M1 candle (live only, not tested on the past)", "switch"),
    "trail": (True, None, None, "Move the stop behind new swings", "switch"),
    "fail_exit": (True, None, None, "Leave when our own side pushes and fails", "switch"),
}
WHOLE = {k for k, v in OPTIONS.items() if isinstance(v[0], int) and not isinstance(v[0], bool)}
SWING = 3           # candles on each side of an H1 or M15 swing point
LEG = 96            # M15 candles in which the current leg is searched (one day)
LIFE = 864          # M5 candles for which a level counts (three days of a 24-hour market)
RANK_BARS = 60      # a candle is compared with this many candles before it
DAY_BARS = 36       # a day needs this many M5 candles for a value area
SHARE = 0.70        # part of the profile inside the value area
SESSIONS = (("Asia", 0, 8), ("London", 8, 13), ("New York", 13, 21))   # UTC hours, without overlap
NEVER = 10 ** 9
NEED = {"M5": 1700, "M15": 420, "H1": 320}   # candles the live robot loads


def defaults() -> dict:
    return {k: v[0] for k, v in OPTIONS.items()}


def clean_options(old: dict, changes: dict) -> dict:
    """The options after a change. Everything is checked first, so a bad value changes nothing."""
    new = dict(old)
    for key, value in changes.items():
        if key not in OPTIONS:
            raise ValueError(f"unknown setting {key}")
        first, low, high, label, _ = OPTIONS[key]
        if isinstance(low, tuple):
            if value not in low:
                raise ValueError(f"{label} must be {' or '.join(low)}")
            new[key] = value
        elif isinstance(first, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{label} must be on or off")
            new[key] = value
        else:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a number") from None
            if not math.isfinite(number) or not low <= number <= high:
                raise ValueError(f"{label} must be between {low} and {high}")
            new[key] = int(number) if key in WHOLE else number
    if not new["fib_low"] <= new["fib_mid"] <= new["fib_high"]:
        raise ValueError("The Fib levels must go up: start, middle, end")
    if new["max_rr"] < new["min_rr"]:
        raise ValueError("The largest target cannot be smaller than the smallest reward")
    return new


# ---------------------------------------------------------------- time
def _last_sunday(year: int, month: int) -> float:
    d = datetime(year, month, 31, 1, tzinfo=timezone.utc)
    return (d - timedelta(days=(d.weekday() + 1) % 7)).timestamp()


def utc_shift(times: np.ndarray, now_shift: float) -> np.ndarray:
    """Broker time minus UTC for every candle. Most MT5 brokers use Eastern European time, which has a summer hour."""
    if now_shift not in (7200, 10800) or not len(times):
        return np.full(len(times), float(now_shift))
    out = np.full(len(times), 7200.0)
    for year in range(datetime.fromtimestamp(float(times[0]), timezone.utc).year, datetime.fromtimestamp(float(times[-1]), timezone.utc).year + 1):
        out[(times - 7200 >= _last_sunday(year, 3)) & (times - 10800 < _last_sunday(year, 10))] = 10800.0
    return out


# ---------------------------------------------------------------- building blocks
def pivots(high: np.ndarray, k: int) -> np.ndarray:
    """Positions higher than the k candles before and not lower than the k after. Known only k candles later."""
    n = len(high)
    if n < 2 * k + 1:
        return np.zeros(0, int)
    w = np.lib.stride_tricks.sliding_window_view(high, k)
    mid = high[k:n - k]
    return np.flatnonzero((mid > w[:n - 2 * k].max(1)) & (mid >= w[k + 1:n - k + 1].max(1))) + k


def profile(low: np.ndarray, high: np.ndarray, weight: np.ndarray | None) -> dict | None:
    """Point of control and value area. weight None: every candle counts once at each price it visited."""
    a, b = float(low.min()), float(high.max())
    if b <= a:
        return None
    bins = 60
    step = (b - a) / bins
    first, last = np.minimum(((low - a) / step).astype(int), bins - 1), np.minimum(((high - a) / step).astype(int), bins - 1)
    share = np.ones(len(low)) if weight is None else weight / (last - first + 1)  # a candle's shares are spread over its prices
    edge = np.zeros(bins + 1)
    np.add.at(edge, first, share)
    np.add.at(edge, last + 1, -share)
    hist = np.cumsum(edge)[:bins]
    poc = int(np.argmax(hist))
    lo, hi, inside, total = poc, poc, hist[poc], hist.sum()
    while inside < total * SHARE:
        up, down = hist[hi + 1] if hi + 1 < bins else -1.0, hist[lo - 1] if lo else -1.0
        if up >= down:
            hi += 1
            inside += up
        else:
            lo -= 1
            inside += down
    return {"poc": a + (poc + 0.5) * step, "val": a + lo * step, "vah": a + (hi + 1) * step, "low": a, "high": b}


def columns(bars) -> dict:
    """Lists of candles or ready arrays -> arrays."""
    if isinstance(bars, dict):
        return bars
    names = (("t", "time"), ("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))
    return {short: np.array([b.get(name, 0) for b in bars], dtype=float) for short, name in names}


class Tape:
    """Finished candles of one market with everything that can be known from them.

    Each fact carries the moment it became known. `evaluate(tape, i)` uses only facts known when candle i closed,
    so a long tape gives the same answer as one that ends at candle i."""

    def __init__(self, m5, m15, h1, shift: float = 0.0, real: np.ndarray | None = None):
        self.m5, self.m15, self.h1 = columns(m5), columns(m15), columns(h1)
        self.n = len(self.m5["t"])
        self.shift = utc_shift(self.m5["t"], shift)
        self.real = real if real is not None and len(real) == self.n and real.sum() > 0 else None
        self.source = "volume" if self.real is not None else "time"
        c = self.m5
        self.body = np.abs(c["c"] - c["o"])
        self.has_ticks = bool(self.n and c["v"].max() > 0)
        self.side = {1: {"o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"]}, -1: {"o": -c["o"], "h": -c["l"], "l": -c["h"], "c": -c["c"]}}
        self.swings = {name: {"high": self._swing(b, b["h"], sec), "low": self._swing(b, -b["l"], sec, -1)} for name, b, sec in (("M15", self.m15, 900), ("H1", self.h1, 3600))}
        self.days, self._profiles = self._day_starts(), {}
        self.day_first = np.array([d[1] for d in self.days])
        self.levels = {1: self._levels(1), -1: self._levels(-1)}  # 1: lows that a BUY needs swept, -1: highs, mirrored

    @staticmethod
    def _swing(b: dict, signed: np.ndarray, sec: int, sg: int = 1) -> dict:
        at = pivots(signed, SWING)
        return {"at": at, "price": signed[at] * sg, "time": b["t"][at], "known": b["t"][at + SWING] + sec}

    def _day_starts(self) -> list[tuple[int, int, int]]:
        day = (self.m5["t"] // 86400).astype(int)
        cut = np.flatnonzero(np.diff(day)) + 1
        a, b = np.concatenate([[0], cut]), np.concatenate([cut, [self.n]])
        return [(int(day[x]), int(x), int(y)) for x, y in zip(a, b) if self.n]

    def day_profile(self, k: int, stop: int | None = None) -> dict | None:
        """Value area of day k, or of its first candles up to `stop`."""
        _, a, b = self.days[k]
        end = b if stop is None else stop
        key = (k, end)
        if key not in self._profiles:
            if len(self._profiles) > 600:
                self._profiles.clear()
            self._profiles[key] = profile(self.m5["l"][a:end], self.m5["h"][a:end], None if self.real is None else self.real[a:end]) if end - a >= DAY_BARS else None
        return self._profiles[key]

    def sessions(self) -> list[dict]:
        """Every session with its range so far and the time it ends."""
        if not self.n:
            return []
        utc = self.m5["t"] - self.shift
        hour, day = (utc % 86400) / 3600, (utc // 86400).astype(int)
        key = np.full(self.n, -1)
        for s, (_, a, b) in enumerate(SESSIONS):
            inside = (hour >= a) & (hour < b)
            key[inside] = day[inside] * 10 + s
        cut = np.flatnonzero(np.diff(key)) + 1
        out = []
        for a, b in zip(np.concatenate([[0], cut]), np.concatenate([cut, [self.n]])):
            if key[a] < 0:
                continue
            name, _, end = SESSIONS[key[a] % 10]
            out.append({"name": name, "a": int(a), "b": int(b), "ends": float((key[a] // 10) * 86400 + end * 3600 + self.shift[a])})
        return out

    def _levels(self, sg: int) -> dict:
        """Known highs or lows with the first candle that traded beyond each of them."""
        low, t = self.side[sg]["l"], self.m5["t"]
        word, rows = "low" if sg > 0 else "high", []   # (born, signed price, rank, name)
        for day, a, b in self.days:
            if b - a >= 12:
                rows.append(((day + 1) * 86400.0, float(low[a:b].min()), 4, f"previous day {word}"))
        for s in self.sessions():
            if s["b"] - s["a"] >= 12:
                rows.append((s["ends"], float(low[s["a"]:s["b"]].min()), 3, f"{s['name']} session {word}"))
        for name, rank in (("H1", 2), ("M15", 1)):
            x = self.swings[name][word]
            rows += [(float(k), float(p) * sg, rank, f"{name} swing {word}") for k, p in zip(x["known"], x["price"])]
        rows.sort(key=lambda r: r[0])
        born, price = np.array([r[0] for r in rows]), np.array([r[1] for r in rows])
        at = np.searchsorted(t, born)
        first = np.full(len(rows), NEVER)
        for i, (a, p) in enumerate(zip(at, price)):
            beyond = low[a:a + LIFE] < p
            if beyond.any():
                first[i] = a + int(np.argmax(beyond))
        return {"born": born, "at": at, "price": price, "first": first, "rank": np.array([r[2] for r in rows]), "name": [r[3] for r in rows]}

    def last_swings(self, tf: str, kind: str, when: float, count: int) -> np.ndarray:
        x = self.swings[tf][kind]
        n = int(np.searchsorted(x["known"], when, side="right"))
        return x["price"][max(0, n - count):n]


# ---------------------------------------------------------------- step A: where is value going?
def structure(tape: Tape, tf: str, when: float) -> tuple[int, str]:
    """+1 higher highs and higher lows, -1 lower ones, 0 mixed or just broken."""
    bars, sec = (tape.h1, 3600) if tf == "H1" else (tape.m15, 900)
    last = int(np.searchsorted(bars["t"] + sec, when, side="right")) - 1
    highs, lows = tape.last_swings(tf, "high", when, 2), tape.last_swings(tf, "low", when, 2)
    if last < 0 or len(highs) < 2 or len(lows) < 2:
        return 0, "not enough swings"
    up, down, close = (highs[1] > highs[0], lows[1] > lows[0]), (highs[1] < highs[0], lows[1] < lows[0]), bars["c"][last]
    if all(up):
        return (0, "higher highs and lows, but the last low is broken") if close < lows[1] else (1, "higher highs and higher lows")
    if all(down):
        return (0, "lower highs and lows, but the last high is broken") if close > highs[1] else (-1, "lower highs and lower lows")
    return 0, "higher high but lower low" if up[0] else "lower high but higher low" if up[1] else "no clear steps"


def value(tape: Tape, i: int) -> dict:
    """The value area that counts now, the one before it, and whether value moves up, down or stays."""
    k = int(np.searchsorted(tape.day_first, i, side="right")) - 1
    found = []
    if i + 1 - tape.days[k][1] >= DAY_BARS:
        p = tape.day_profile(k, i + 1)
        if p:
            found.append((p, "today so far"))
    j = k - 1
    while j >= 0 and len(found) < 2 and k - j < 8:
        p = tape.day_profile(j)
        if p:
            found.append((p, "previous day" if not found else "the day before"))
        j -= 1
    if not found:
        return {"now": None, "before": None, "move": 0, "text": "not enough candles for a value area", "name": ""}
    now, before = found[0][0], found[1][0] if len(found) > 1 else None
    move, text = 0, "only one value area is known"
    if before:
        shared = min(now["vah"], before["vah"]) - max(now["val"], before["val"])
        overlap = max(0.0, shared) / max(1e-12, min(now["vah"] - now["val"], before["vah"] - before["val"]))
        if overlap < 0.8 and now["vah"] > before["vah"] and now["val"] > before["val"]:
            move, text = 1, f"value is moving up, {overlap:.0%} overlap"
        elif overlap < 0.8 and now["vah"] < before["vah"] and now["val"] < before["val"]:
            move, text = -1, f"value is moving down, {overlap:.0%} overlap"
        else:
            text = f"value stays in the same place, {overlap:.0%} overlap"
    return {"now": now, "before": before, "move": move, "text": text, "name": found[0][1]}


def environment(h1: int, m15: int, move: int) -> str:
    total = h1 + m15 + move
    if total >= 2 and min(h1, move) >= 0 and (h1 > 0 or move > 0):
        return "VALUE UP"
    if total <= -2 and max(h1, move) <= 0 and (h1 < 0 or move < 0):
        return "VALUE DOWN"
    # the H1 trend and the value agree while M15 pulls back: still the same trend
    if h1 and h1 == move:
        return "VALUE UP" if h1 > 0 else "VALUE DOWN"
    return "BALANCED" if move == 0 and h1 == 0 else "TRANSITION"


# ---------------------------------------------------------------- steps B to G for one side
PASS, FAIL, WAIT, NONE = "PASS", "FAIL", "WAITING", "UNAVAILABLE"
CHECKS = (("context", "Higher-timeframe context aligned"), ("state", "Market balanced or trending"), ("location", "Valid location reached"),
          ("value", "Discount / premium and value area"), ("sweep", "Liquidity sweep or failed auction"), ("trapped", "Trapped participants"),
          ("effort", "Aggressive participation"), ("noprogress", "Aggression makes no progress"), ("shift", "Dominance shift"),
          ("second", "Second attempt failed"), ("stop", "Stop location"), ("target", "Target location"), ("spread", "Spread acceptable"),
          ("reward", "Reward after costs"), ("entry", "Entry approved"))


def _rank(values: np.ndarray, x: float) -> float:
    return 100.0 * float((values < x).mean()) if len(values) else 0.0


def judge(tape: Tape, i: int, sg: int, o: dict, env: str, val: dict, spread: float, entry: float | None, extra: float, m1: list | None, quick: bool) -> dict | None:
    """All rules for one side at candle i. Prices inside are signed, so that BUY and SELL share every line."""
    s, t = tape.side[sg], tape.m5["t"]
    lo, hi, op, cl = s["l"], s["h"], s["o"], s["c"]
    turn = cl[i] > op[i] and cl[i] > hi[i - 1]           # the last candle closed in our favour, beyond the candle before it
    wanted = "VALUE UP" if sg > 0 else "VALUE DOWN"
    good = env == wanted or env == "BALANCED" and o["trade_balanced"]
    if quick and not (turn and good):
        return None
    buy, us, them = sg > 0, "buyers" if sg > 0 else "sellers", "sellers" if sg > 0 else "buyers"
    edge = "low" if buy else "high"
    out: dict = {key: (WAIT, "") for key, _ in CHECKS}
    out["context"] = (PASS, f"{env.lower()} fits a {'BUY' if buy else 'SELL'}") if good else (FAIL, f"{env.lower()} does not allow a {'BUY' if buy else 'SELL'}" + (", balanced trading is off" if env == "BALANCED" else ""))
    out["state"] = (FAIL, "structure and value disagree, so no direction is forced") if env == "TRANSITION" else (PASS, "balanced: only failed auctions at its edges" if env == "BALANCED" else "trending: only pullbacks in its direction")

    # ---- C: the extreme of the setup window, and which known levels were swept there
    start = max(1, i - o["window"] + 1)
    e = i - int(np.argmin(lo[start:i + 1][::-1]))
    ext, now = float(lo[e]), float(cl[i])
    L = tape.levels[sg]
    a, b = int(np.searchsorted(L["at"], i - LIFE, side="left")), int(np.searchsorted(L["born"], t[i] + 300, side="right"))
    first, price, rank = L["first"][a:b], L["price"][a:b], L["rank"][a:b]
    swept = np.flatnonzero((first >= start) & (first <= e) & (price > ext))
    level, best, reclaimed, accepted = None, None, False, False
    for n in sorted(swept, key=lambda n: (-rank[n], price[n])):
        after = np.flatnonzero(cl[first[n]:i + 1] > price[n])
        back = len(after) > 0 and after[0] <= o["reclaim_bars"]
        held = back and now > price[n]
        if best is None or held:
            best, level, reclaimed = int(n), float(price[n]), bool(held)
            accepted = bool(not back and i - first[n] > o["reclaim_bars"])
        if held:
            break
    name = L["name"][a + best] if best is not None else ""
    if best is None:
        out["sweep"] = (WAIT, f"no known {edge} was swept in the last {o['window'] * 5} minutes")
    elif reclaimed:
        out["sweep"] = (PASS, f"{name} swept and reclaimed")
    elif accepted:
        out["sweep"] = (FAIL, f"price was accepted beyond the {name}, so this is a real break and not a failed one")
    else:
        out["sweep"] = (WAIT, f"{name} swept, not reclaimed yet")

    # ---- B: Fib zone of the current leg, premium or discount, value area
    when, zone, in_zone = t[i] + 300, None, False
    m15 = tape.swings["M15"]
    tops, floors = (m15["high"], m15["low"]) if buy else (m15["low"], m15["high"])
    top_n, floor_n = int(np.searchsorted(tops["known"], when, side="right")), int(np.searchsorted(floors["known"], when, side="right"))
    near = [(float(tops["price"][k]) * sg, float(tops["time"][k])) for k in range(max(0, top_n - 30), top_n) if tops["time"][k] >= when - LEG * 900 and tops["time"][k] < t[e]]
    top = max(near, default=None)
    if top:
        under = [float(floors["price"][k]) * sg for k in range(max(0, floor_n - 60), floor_n) if top[1] - LEG * 900 <= floors["time"][k] < top[1]]
        if under and top[0] > min(under):
            base, size = min(under), top[0] - min(under)
            zone = {"from": (top[0] - o["fib_low"] * size) * sg, "mid": (top[0] - o["fib_mid"] * size) * sg, "to": (top[0] - o["fib_high"] * size) * sg, "leg_top": top[0] * sg, "leg_base": base * sg}
            in_zone = o["fib_low"] <= (top[0] - ext) / size <= o["fib_high"]
    va = val["now"]
    edge_low = (va["val"] if buy else -va["vah"]) if va else None
    outside = edge_low is not None and ext < edge_low
    fib_ok, strong = in_zone and outside, best is not None and rank[best] >= 2
    if fib_ok or strong and not o["need_fib"]:
        out["location"] = (PASS, " and ".join(([f"in the Fib zone {o['fib_low']:g} to {o['fib_high']:g}, outside the value area"] if fib_ok else []) + ([f"at the {name}"] if strong else [])))
    else:
        out["location"] = (WAIT, "in the Fib zone, but still inside the value area" if in_zone else f"a small M15 {edge} alone is not enough" if best is not None else f"waiting for the Fib zone or an important {edge}")
    h_high, h_low = tape.last_swings("H1", "high", when, 3), tape.last_swings("H1", "low", when, 3)
    place = None
    if len(h_high) and len(h_low):
        r_top, r_low = max(float(h_high.max()), float(tape.m5["h"][start:i + 1].max())), min(float(h_low.min()), float(tape.m5["l"][start:i + 1].min()))
        place = (float(tape.m5["c"][i]) - r_low) / (r_top - r_low) if r_top > r_low else None
    half, cheap = "discount" if buy else "premium", place is not None and (place <= 0.5 if buy else place >= 0.5)
    if place is None:
        out["value"] = (NONE, "no H1 swing range yet")
    elif va is None:
        out["value"] = (NONE, "no value area yet")
    elif not cheap:
        out["value"] = (FAIL, f"price is at {place:.0%} of the H1 range, a {'BUY' if buy else 'SELL'} needs the {half} half")
    elif env == "BALANCED" and not outside:
        out["value"] = (WAIT, "in a balanced market the extreme must be outside the value area")
    else:
        out["value"] = (PASS, f"{half}, at {place:.0%} of the H1 range" + (", extreme outside the value area" if outside else ""))

    # ---- C and D: who pushed into the extreme, and what came of it
    b0 = max(0, e - 2)
    before = slice(max(0, b0 - RANK_BARS), b0)
    pushes = np.maximum(op[b0:e + 1] - cl[b0:e + 1], 0)
    size_rank = _rank(tape.body[before], float(pushes.max()))
    tick_rank = _rank(tape.m5["v"][before], float(tape.m5["v"][b0:e + 1].max())) if tape.has_ticks else None
    loud = size_rank >= o["effort_rank"]
    busy = tick_rank is not None and tick_rank >= o["effort_rank"]
    if best is None:
        out["trapped"] = (WAIT, f"nobody is trapped without a swept {edge}")
        out["effort"] = (WAIT, f"waiting for {them} to push into a level")
        out["noprogress"] = (WAIT, "")
    else:
        paid = float(((hi + lo + cl)[first[best]:e + 1] / 3).mean())
        out["trapped"] = (PASS, f"{them} beyond the level are losing now, on average from {paid * sg:.6g}") if reclaimed and now > paid else (WAIT, f"{them} beyond the level are not under pressure yet")
        text = f"push candle bigger than {size_rank:.0f}% of the last {RANK_BARS}" + (f", price changes more than {tick_rank:.0f}%" if tick_rank is not None else ", no tick count")
        if o["proxy"] == "both" and tick_rank is None:
            out["effort"] = (NONE, text)
        else:
            out["effort"] = (PASS if loud and (busy or o["proxy"] == "candles") else FAIL, f"{text}. Stand-in, not real delta")
        out["noprogress"] = (PASS, f"{i - e} candles without a new {edge}") if i - e >= o["stall_bars"] else (WAIT, f"{i - e} of {o['stall_bars']} candles without a new {edge}")

    # ---- D: shift, then a second attempt of the losing side that fails at a better price
    wall = max(float(hi[e]), level) if best is not None else float(hi[e])
    won = np.flatnonzero(cl[e + 1:i + 1] > wall)
    d = e + 1 + int(won[0]) if best is not None and len(won) else None
    second = None
    if d is None:
        out["shift"] = (WAIT, f"needs a close beyond {wall * sg:.6g}")
    else:
        out["shift"] = (PASS, f"{us} closed beyond the extreme candle and the level, {i - d} candles ago")
        tries = [j for j in range(d + 1, i + 1) if (cl[j] < op[j] or lo[j] < lo[j - 1]) and (j < i or lo[j] < lo[j - 1])]
        if tries:
            second = float(lo[d + 1:i + 1].min())
        if not tries:
            out["second"] = (WAIT, f"waiting for {them} to try again")
        elif second <= ext:
            out["second"] = (FAIL, f"the second attempt went beyond the first {edge}")
        elif turn:
            out["second"] = (PASS, f"second attempt stopped at {second * sg:.6g}, then {us} closed beyond the candle before")
        else:
            out["second"] = (WAIT, f"{them} tried again and hold at {second * sg:.6g}, now {us} must close beyond the last candle")
    if quick and not all(out[k][0] == PASS for k in ("sweep", "location", "value", "trapped", "noprogress", "shift", "second")):
        return None
    if quick and o["proxy"] != "off" and out["effort"][0] != PASS:
        return None

    # ---- F and G: stop behind the structure, target at opposing liquidity, costs
    plan = None
    if best is not None:
        fill = entry * sg if entry is not None else now + (spread if buy else 0.0)
        stop = ext - o["buffer"] * spread - (0.0 if buy else spread)     # candles show the bid, a SELL is stopped by the ask
        risk = fill - stop
        if risk <= 0:
            out["stop"] = (FAIL, "price is already beyond the structure")
        else:
            out["stop"] = (PASS, f"{stop * sg:.6g}, behind the failed {them}")
            H = tape.levels[-sg]
            x, y = int(np.searchsorted(H["at"], i - LIFE, side="left")), int(np.searchsorted(H["born"], when, side="right"))
            goals = [(-float(p), H["name"][x + n]) for n, (p, f) in enumerate(zip(H["price"][x:y], H["first"][x:y])) if f > i]
            for v, word in ((val["now"], ""), (val["before"], "older ")):
                if v:
                    goals += [(v["poc"] * sg, f"{word}point of control"), (v["vah" if buy else "val"] * sg, f"{word}value area {'high' if buy else 'low'}")]
            cap = fill + o["max_rr"] * (risk + extra) + extra
            goals = sorted((g - (0.0 if buy else spread), n) for g, n in goals if g > fill)
            pays = lambda g: (min(g, cap) - fill - extra) / (risk + extra)  # noqa: E731
            goal = next((g for g in goals if pays(g[0]) >= o["min_rr"] - 1e-9), None)
            if goal:
                target, rr = min(goal[0], cap), pays(goal[0])
                out["target"] = (PASS, f"{target * sg:.6g}, on the way to the {goal[1]}" if target < goal[0] else f"{target * sg:.6g}, {goal[1]}")
                out["reward"] = (PASS, f"{rr:.2f} R after costs, needs {o['min_rr']:g}")
                plan = {"entry": fill * sg, "sl": stop * sg, "tp": target * sg, "risk": risk, "rr": rr, "goal": goal[1], "cost": spread + extra}
            else:
                far = max((pays(g[0]) for g in goals), default=0.0)
                out["target"] = (FAIL, "no opposing level is far enough away")
                out["reward"] = (FAIL, f"at most {far:.2f} R after costs, needs {o['min_rr']:g}")
            share = 100 * spread / risk
            out["spread"] = (PASS if share <= o["max_spread_pct"] else FAIL, f"{share:.0f}% of the stop distance, limit {o['max_spread_pct']:g}%")

    optional = {"effort"} if o["proxy"] == "off" else set()
    ready = all(out[k][0] == PASS for k, _ in CHECKS if k != "entry" and k not in optional)
    if ready and o["m1_confirm"]:
        ok = bool(m1) and len(m1) > 1 and m1[-1]["time"] >= t[i] + 300 and (m1[-1]["close"] - m1[-1]["open"]) * sg > 0
        if not ok:
            ready = False
            out["entry"] = (WAIT if m1 else NONE, "waiting for one M1 candle in our direction" if m1 else "no M1 candles")
    if ready:
        out["entry"] = (PASS, "every rule passed")
    elif out["entry"][1] == "":
        out["entry"] = (FAIL if any(out[k][0] == FAIL for k, _ in CHECKS if k not in optional) else WAIT, "a rule is missing")
    if quick and not ready:
        return None
    sweep = "unavailable" if not len(L["at"]) else "waiting" if best is None or not (reclaimed or accepted) else "invalidated" if accepted else "confirmed"
    done = sum(out[k][0] == PASS for k, _ in CHECKS)
    return {"side": "BUY" if buy else "SELL", "ready": ready, "passed": done, "key": float(t[e]), "extreme": ext * sg, "extreme_time": float(t[e]), "plan": plan, "zone": zone, "place": place,
            "level": None if level is None else {"name": name, "price": level * sg, "time": float(t[first[best]]), "reclaimed": reclaimed, "state": sweep}, "sweep": sweep,
            "second": None if second is None else second * sg, "optional": sorted(optional),
            "checks": [{"key": k, "name": n, "status": out[k][0], "text": out[k][1], "needed": k not in optional} for k, n in CHECKS]}


def evaluate(tape: Tape, i: int, o: dict, spread: float, quote: tuple[float, float] | None = None, fee: float = 0.0, m1: list | None = None, quick: bool = False) -> dict | None:
    """Everything the strategy knows when candle i has closed. quote: (bid, ask) of this moment. fee: commission as a price distance.
    quick: only the finished setup, or None as soon as one rule fails."""
    if i < RANK_BARS + 3 or not tape.days:
        return None
    if quick:  # cheap test first: one of the two sides needs a turning candle
        c = tape.m5
        if not (c["c"][i] > max(c["o"][i], c["h"][i - 1]) or c["c"][i] < min(c["o"][i], c["l"][i - 1])):
            return None
    when = float(tape.m5["t"][i]) + 300
    (h1, h1_text), (m15, m15_text), val = structure(tape, "H1", when), structure(tape, "M15", when), value(tape, i)
    env = environment(h1, m15, val["move"])
    extra = 2 * o["slippage"] * spread + fee
    sides = {}
    for sg in (1, -1):
        price = None if quote is None else quote[1] if sg > 0 else quote[0]
        found = judge(tape, i, sg, o, env, val, spread, price, extra, m1, quick)
        if quick and found:
            return {**found, "env": env}
        sides["BUY" if sg > 0 else "SELL"] = found
    if quick:
        return None
    best = max(sides.values(), key=lambda s: (s["ready"], s["passed"]))
    return {"time": when, "env": env, "h1": h1, "m15": m15, "h1_text": h1_text, "m15_text": m15_text, "value": val, "source": tape.source, "sides": sides, "best": best["side"],
            "decision": best["side"] if best["ready"] else "NO TRADE", "spread": spread}


# ---------------------------------------------------------------- managing an open trade
def manage(tape: Tape, i: int, trade: dict, o: dict, spread: float) -> tuple[float | None, str, str]:
    """After candle i closed: (new stop or None, reason to leave or "", what happened). The stop only ever moves in our favour."""
    sg = 1 if trade["side"] == "BUY" else -1
    s, t = tape.side[sg], tape.m5["t"]
    lo, hi, op, cl = s["l"], s["h"], s["o"], s["c"]
    a = max(0, int(np.searchsorted(t, trade["opened"], side="right")) - 1)      # the candle in which the trade was opened
    if a > i:
        return None, "", ""
    entry, stop, ext = trade["entry"] * sg, trade["sl"] * sg, trade["extreme"] * sg
    risk = entry - trade["first_sl"] * sg
    if cl[i] < ext:
        return None, "structure broken", "a candle closed beyond the extreme that the trade was built on"
    if t[i] + 300 - trade["opened"] >= o["max_hours"] * 3600:
        return None, "time limit", f"the trade is older than {o['max_hours']} hours"
    if o["fail_exit"]:
        for b in range(max(a + 1, i - 6), i - 1):   # our side pushes hard, nothing comes of it, and the push is taken back
            push = cl[b] - op[b]
            if push > 0 and _rank(tape.body[max(0, b - RANK_BARS):b], push) >= o["effort_rank"] and hi[b + 1:i + 1].max() <= hi[b] and cl[i] < lo[b]:
                return None, "our aggression failed", "a strong push in our direction made no progress and was taken back"
    best, new, why = float(hi[a:i + 1].max()), stop, ""
    if o["be_r"] and best - entry >= o["be_r"] * risk and entry + spread * 0.5 > new:
        new, why = entry + spread * 0.5, f"{o['be_r']:g} R reached, stop to break-even"
    if o["trail"]:
        for p in range(i - 2, max(a, i - 60), -1):   # the newest swing after the entry that was followed by a new best price
            if p - 2 >= 0 and lo[p] < min(lo[p - 1], lo[p - 2]) and lo[p] <= min(lo[p + 1], lo[p + 2]):
                if p > a and hi[p + 1:i + 1].max() > hi[a:p + 1].max():
                    line = float(lo[p]) - o["buffer"] * spread - (0.0 if sg > 0 else spread)
                    if line > new:
                        new, why = line, "price made progress, stop behind the new swing"
                    break
    room = cl[i] - (0.0 if sg > 0 else spread)
    if new > stop + 0.1 * spread and new < room - spread:
        return new * sg, "", why
    return None, "", ""
