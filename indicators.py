"""Small, dependency-free technical indicator library (pure Python)."""
from __future__ import annotations


def ema_series(values: list[float], period: int) -> list[float | None]:
    """Exponential moving average, seeded with an SMA. Leading values are None."""
    n = len(values)
    out: list[float | None] = [None] * n
    if period <= 0 or n < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, n):
        prev = prev + alpha * (values[i] - prev)
        out[i] = prev
    return out


def rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder's RSI. Leading values are None."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses -= delta
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        delta = closes[i] - closes[i - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def atr_series(bars: list[dict], period: int = 14) -> list[float | None]:
    """Wilder's Average True Range over OHLC bars."""
    n = len(bars)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    trs: list[float] = [0.0] * n
    for i in range(1, n):
        high = bars[i]["high"]
        low = bars[i]["low"]
        prev_close = bars[i - 1]["close"]
        trs[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
    first = sum(trs[1:period + 1]) / period
    out[period] = first
    prev = first
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def crossing_up(a: list[float | None], b: list[float | None], i: int) -> bool:
    if i < 1 or a[i] is None or b[i] is None or a[i - 1] is None or b[i - 1] is None:
        return False
    return a[i - 1] <= b[i - 1] and a[i] > b[i]


def crossing_down(a: list[float | None], b: list[float | None], i: int) -> bool:
    if i < 1 or a[i] is None or b[i] is None or a[i - 1] is None or b[i - 1] is None:
        return False
    return a[i - 1] >= b[i - 1] and a[i] < b[i]


def last_valid(series: list[float | None]) -> float | None:
    for value in reversed(series):
        if value is not None:
            return value
    return None
