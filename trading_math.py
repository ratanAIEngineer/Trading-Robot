"""Pip / volume / P&L helpers shared by connectors and the UI."""
from __future__ import annotations

import math

METAL_KEYWORDS = ("XAU", "GOLD", "XAG", "SILVER", "XPT", "XPD")


def pip_for(symbol: str, digits: int, point: float) -> float:
    """Return the price distance of 1 pip for a symbol.

    FX 5/3-digit quotes: pip = 10 points. Metals quoted with 2-3 digits
    (XAUUSD 2650.32): pip = 0.10 = 10 points. Everything else: 1 point.
    """
    upper = (symbol or "").upper()
    if any(key in upper for key in METAL_KEYWORDS):
        return point * 10.0
    if digits in (3, 5):
        return point * 10.0
    return point


def step_decimals(step: float) -> int:
    if step <= 0:
        return 2
    text = f"{step:.8f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def clamp_volume(volume: float, vmin: float, vmax: float, vstep: float) -> float:
    """Round a lot size down to the broker's step and clamp it to min/max."""
    if vstep <= 0:
        vstep = 0.01
    try:
        vol = float(volume)
    except (TypeError, ValueError):
        vol = vmin
    if not math.isfinite(vol):
        vol = vmin
    steps = math.floor((vol + 1e-9) / vstep)
    vol = steps * vstep
    vol = min(max(vol, vmin), vmax)
    return round(vol, max(2, step_decimals(vstep)))


def pips_between(price_now: float, price_open: float, side: str, pip: float) -> float:
    if pip <= 0:
        return 0.0
    delta = (price_now - price_open) if side == "BUY" else (price_open - price_now)
    return delta / pip
