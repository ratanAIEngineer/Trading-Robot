"""Trading rules shared by the live robot and the backtest, so both decide the same way."""
from __future__ import annotations

import math
from dataclasses import dataclass

MIN_MARGIN_LEVEL = 400.0  # all baskets together must leave the margin level above this %


@dataclass
class Settings:
    mode: str = "fast"              # "fast": broken 1-hour range + speed, AI can veto. "careful": AI must agree
    scope: str = "watchlist"        # "watchlist": scan every market in the list. "single": only the one on the chart
    lot_mode: str = "fixed"         # "fixed": always `lot`. "risk": lot from risk_pct and the stop distance
    lot: float = 0.01
    risk_pct: float = 1.0           # % of equity lost if every stop in one basket is hit
    burst: int = 1                  # max positions per symbol, opened together. 1 spreads the risk over several markets
    max_total: int = 3              # max robot positions over all symbols
    tp_points: int = 0              # 0 = automatic from the market's own volatility
    sl_points: int = 0
    trail_points: int = 0           # 0 = off
    max_spread_points: int = 0      # 0 = only the relative limit below
    max_spread_pct: float = 6.0     # spread as % of the usual M1 candle; the spread is the robot's biggest cost
    sl_atr: float = 6.0             # automatic stop distance in usual M1 candles. Tight stops lose to normal noise
    tp_ratio: float = 0.5           # automatic basket target as a fraction of its risk: profit is taken early
    max_hold_sec: int = 3600        # very short trades pay the spread too often
    cooldown_sec: int = 5
    momentum_sec: float = 3.0
    momentum_atr: float = 0.25      # move within momentum_sec, in usual M1 candles, needed to fire
    min_confidence: int = 60
    news_minutes: int = 15
    daily_loss_pct: float = 3.0
    max_losses: int = 5             # losing baskets in a row before a pause
    pause_min: int = 0              # 0 = keep trading. The daily loss limit always stays on
    nonstop: int = 1                # 1 = practice accounts only: open group after group without waiting for the speed signal
    quick_profit: float = 0.3       # nonstop groups: close the whole group once it has won this many usual M1 candles. 0 = wait for the full target
    quick_loss: float = 3.0         # nonstop groups: close the whole group once it has lost this many usual M1 candles. 0 = only the stop loss
    quick_hold_sec: int = 900       # nonstop groups: never hold longer than this while the fast exit is on
    magic: int = 2026001            # marks the robot's own trades


LIMITS = {
    "lot": (0.001, 100), "risk_pct": (0.05, 5.0), "burst": (1, 10), "max_total": (1, 50), "tp_points": (0, 1_000_000),
    "sl_points": (0, 1_000_000), "trail_points": (0, 1_000_000), "max_spread_points": (0, 1_000_000), "max_spread_pct": (1, 300),
    "sl_atr": (0.5, 6.0), "tp_ratio": (0.1, 3.0), "max_hold_sec": (1, 3600), "cooldown_sec": (0, 600), "momentum_sec": (1, 20),
    "momentum_atr": (0.02, 3), "min_confidence": (0, 95), "news_minutes": (0, 120), "daily_loss_pct": (0.5, 10),
    "max_losses": (1, 20), "pause_min": (0, 240), "nonstop": (0, 1), "quick_profit": (0, 6), "quick_loss": (0, 6), "quick_hold_sec": (30, 3600), "magic": (1, 2_000_000_000),
}
CHOICES = {"mode": ("fast", "careful"), "scope": ("watchlist", "single"), "lot_mode": ("fixed", "risk")}


def apply_settings(s: Settings, changes: dict) -> None:
    """Validate everything first, then change the settings."""
    clean = {}
    for key, value in changes.items():
        if key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError(f"{key} must be {' or '.join(CHOICES[key])}")
            clean[key] = value
            continue
        if key not in LIMITS:
            raise ValueError(f"unknown setting {key}")
        lo, hi = LIMITS[key]
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"must be a number, not '{str(value)[:20]}'") from None
        if not math.isfinite(number) or not lo <= number <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        clean[key] = type(getattr(s, key))(number)
    for key, value in clean.items():
        setattr(s, key, value)


# ---------------------------------------------------------------- direction
# No indicators here: no moving averages, RSI, MACD or ATR. Only highs, lows and closes of finished candles.
RANGE_BARS = 60        # the first robot follows the side on which the price last left its 60-candle range


def candle_sizes(bars: list[dict], n: int = 14) -> list[float]:
    """The usual height of a candle: plain average of high minus low over the last n candles, 0 while there are too few."""
    out, total = [], 0.0
    for i, b in enumerate(bars):
        total += b["high"] - b["low"] - (bars[i - n]["high"] - bars[i - n]["low"] if i >= n else 0.0)
        out.append(total / n if i >= n - 1 else 0.0)
    return out


def broken_range(bars: list[dict], n: int) -> list[int]:
    """+1 after a close above the highest high of the n candles before it, -1 after a close below their lowest low. It stays until the other side breaks."""
    highs, lows, side, out = [b["high"] for b in bars], [b["low"] for b in bars], 0, []
    for i, b in enumerate(bars):
        if i >= n:
            side = 1 if b["close"] > max(highs[i - n:i]) else -1 if b["close"] < min(lows[i - n:i]) else side
        out.append(side)
    return out


def m1_trend(bars: list[dict]) -> list[tuple[int, float]]:
    """For every closed M1 bar: (+1 up / -1 down / 0 unknown, usual candle height)."""
    return list(zip(broken_range(bars, RANGE_BARS), candle_sizes(bars)))


def higher_steps(bars: list[dict], i: int, n: int) -> int:
    """+1 when the last n candles made a higher high and a higher low than the n before them, -1 for lower ones."""
    new, old = bars[i - n + 1:i + 1], bars[i - 2 * n + 1:i - n + 1]
    high, low = max(b["high"] for b in new) - max(b["high"] for b in old), min(b["low"] for b in new) - min(b["low"] for b in old)
    return 1 if high > 0 and low > 0 else -1 if high < 0 and low < 0 else 0


def trend_scores(bars: list[dict]) -> list[int | None]:
    """-4 .. +4 for every closed H1 or M15 bar: two sizes of steps, the last broken range, and the half of the range the price is in."""
    broken, out = broken_range(bars, 20), []
    for i, b in enumerate(bars):
        if i < 55:
            out.append(None)
            continue
        last = bars[i - 19:i + 1]
        middle = (max(x["high"] for x in last) + min(x["low"] for x in last)) / 2
        out.append(higher_steps(bars, i, 5) + higher_steps(bars, i, 10) + broken[i] + (1 if b["close"] > middle else -1))
    return out


def higher_view(h1: int | None, m15: int | None) -> tuple[str, int]:
    """(bias, confidence) from the H1 and M15 scores."""
    if h1 is None or m15 is None or h1 * m15 <= 0 or abs(h1 + m15) < 4:
        return "NEUTRAL", 30
    total = h1 + m15
    return ("BUY" if total > 0 else "SELL"), min(85, 35 + abs(total) * 6)


def allowed_side(s: Settings, trend: int, bias: str, confidence: float) -> tuple[str | None, str]:
    """Which side may be traded now, and why not when there is none."""
    if s.mode == "careful":
        if bias == "NEUTRAL" or confidence < s.min_confidence:
            return None, f"AI {bias} {confidence:.0f}%"
        return bias, f"{bias} {confidence:.0f}%"
    if not trend:
        return None, "no broken range yet"
    side = "BUY" if trend > 0 else "SELL"
    if bias not in ("NEUTRAL", side) and confidence >= s.min_confidence:
        return None, f"M1 {side}, AI {bias}"
    return side, f"M1 {side}"


# ---------------------------------------------------------------- money
def stop_distance(s: Settings, atr: float, spread: float, minimum: float = 0.0, point: float = 0.0) -> float:
    if s.sl_points:
        return max(s.sl_points * point, minimum)
    # never tighter than 3 spreads, or normal noise alone would hit it
    return max(atr * s.sl_atr, spread * 3, minimum)


def plan_orders(s: Settings, equity: float, used_margin: float, loss_per_lot: float, margin_per_lot: float,
                step: float, low: float, high: float, slots: int | None = None) -> tuple[int, float, str]:
    """(orders, lot each, problem). The size never depends on the previous loss."""
    step = step or 0.01
    most = min(s.burst, s.max_total if slots is None else slots)
    if most < 1:
        return 0, 0.0, "position limit reached"
    if loss_per_lot <= 0 or margin_per_lot <= 0:
        return 0, 0.0, "the broker gave no price data to calculate the risk"
    limit = equity / (MIN_MARGIN_LEVEL / 100)
    room = min(limit - used_margin, limit / math.ceil(s.max_total / s.burst))  # leave room for the other baskets
    if s.lot_mode == "fixed":
        lot = min(high, max(low, round(math.floor(s.lot / step + 1e-9) * step, 8)))
        worst = equity * s.daily_loss_pct / 100
        count = min(most, int(room / (margin_per_lot * lot) + 1e-9), int(worst / (loss_per_lot * lot) + 1e-9))
        if count >= 1:
            return count, lot, ""
        if room < margin_per_lot * lot:
            return 0, 0.0, f"not enough free margin: {lot} lot needs {margin_per_lot * lot:.2f}"
        return 0, 0.0, f"one stop with {lot} lot would lose {loss_per_lot * lot:.2f}, more than your daily limit of {worst:.2f}"
    budget = equity * s.risk_pct / 100
    total = min(budget / loss_per_lot, room / margin_per_lot)
    for count in range(most, 0, -1):
        lot = min(high, round(math.floor(total / count / step + 1e-9) * step, 8))
        if lot >= low:
            return count, lot, ""
    if room / margin_per_lot < low:
        return 0, 0.0, f"not enough free margin: the smallest lot {low} needs {margin_per_lot * low:.2f}"
    return 0, 0.0, f"smallest lot {low} risks {loss_per_lot * low:.2f}, your limit per basket is {budget:.2f}"
