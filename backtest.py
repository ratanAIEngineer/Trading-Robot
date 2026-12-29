"""Replay the robot on real MT5 tick history.

The web app starts this file as its own process, so a long test never slows the
live robot. It also works alone:

    python backtest.py XAUUSD EURUSD --days 3

It uses the same rules as the live robot (strategy.py). Differences, on purpose:
  - AI and news cannot be replayed, so the H1/M15 rule score stands in for them.
  - Prices are checked every 0.5 s and orders fill 0.5 s after the decision.
  - A stop loss fills at the stop or at the worse market price.
  - The daily loss limit looks at closed trades only.
"""
from __future__ import annotations

import argparse
import heapq
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone

import numpy as np

from strategy import CHOICES, LIMITS, Settings, apply_settings, higher_view, m1_trend, plan_orders, trend_scores

GRID = 0.5
STALE = 60.0


class Series:
    """One market prepared for replay: prices on a time grid and the moments when an entry was allowed."""

    def __init__(self, symbol: str, s: Settings, times, bid, ask, m1, m15, h1, spec: dict):
        self.symbol, self.spec = symbol, spec
        keep = (bid > 0) & (ask >= bid)
        times, bid, ask = times[keep], bid[keep], ask[keep]
        if len(times) < 1000:
            raise ValueError("not enough ticks")
        self.t0 = float(np.ceil(times[0]))
        grid = np.arange(self.t0, times[-1], GRID)
        at = np.searchsorted(times, grid, side="right") - 1
        self.bid, self.ask = bid[at], ask[at]
        live = grid - times[at] < STALE
        self.n, self.ticks = len(grid), len(times)
        self.cand, self.side, self.dist = self._signals(s, grid, live, m1, m15, h1)

    @staticmethod
    def _asof(grid, bars, seconds, values):
        """Value of the last bar that had already closed at each grid time."""
        closed = np.array([b["time"] + seconds for b in bars], dtype=float)
        at = np.searchsorted(closed, grid, side="right") - 1
        return np.where(at >= 0, np.asarray(values, dtype=float)[np.maximum(at, 0)], 0.0)

    def _signals(self, s, grid, live, m1, m15, h1):
        trend_atr = m1_trend(m1)
        trend = self._asof(grid, m1, 60, [t for t, _ in trend_atr])
        atr = self._asof(grid, m1, 60, [a for _, a in trend_atr])
        # higher timeframe view as a signed number: +confidence for BUY, -confidence for SELL
        sh, sm = self._asof(grid, h1, 3600, [x or 0 for x in trend_scores(h1)]), self._asof(grid, m15, 900, [x or 0 for x in trend_scores(m15)])
        table = np.zeros((9, 9))
        for a in range(-4, 5):
            for b in range(-4, 5):
                bias, conf = higher_view(a, b)
                table[a + 4, b + 4] = 0 if bias == "NEUTRAL" else conf if bias == "BUY" else -conf
        view = table[sh.astype(int) + 4, sm.astype(int) + 4]
        strong = np.abs(view) >= s.min_confidence
        if s.mode == "careful":
            side = np.where(strong, np.sign(view), 0)
        else:
            side = np.where(strong & (np.sign(view) == -trend), 0, trend)
        mid, spread, back = (self.bid + self.ask) / 2, self.ask - self.bid, max(1, round(s.momentum_sec / GRID))
        move = np.zeros_like(mid)
        move[back:] = mid[back:] - mid[:-back]
        ok = live & (atr > 0) & (side != 0) & (spread <= atr * s.max_spread_pct / 100) & (move * side >= atr * s.momentum_atr)
        ok[: back + 1] = False
        ok &= (s.max_spread_points == 0) | (spread <= s.max_spread_points * self.spec["point"] + 1e-12)
        wanted = np.full_like(atr, s.sl_points * self.spec["point"]) if s.sl_points else np.maximum(atr * s.sl_atr, spread * 3)
        dist = np.maximum(wanted, self.spec["min_stop"])
        hit = np.flatnonzero(ok)
        return hit, side[hit].astype(int), dist[hit]

    def trade(self, s: Settings, k: int) -> dict | None:
        """Play one basket. Prices only; money is added by the caller."""
        i, side, dist = int(self.cand[k]) + 1, int(self.side[k]), float(self.dist[k])
        if i + 2 >= self.n:
            return None
        entry = float(self.ask[i] if side > 0 else self.bid[i])
        end = min(self.n - 1, i + max(1, int(s.max_hold_sec / GRID)))
        out = (self.bid if side > 0 else self.ask)[i + 1: end + 1]
        gain = (out - entry) * side
        point, floor = self.spec["point"], np.full_like(gain, -dist)
        if s.trail_points:  # the stop follows the best price reached before each moment
            best, trail = np.maximum.accumulate(np.concatenate([[0.0], gain[:-1]])), s.trail_points * point
            floor = np.where(best >= trail, np.maximum(floor, best - trail), floor)
        stops, wins = np.flatnonzero(gain <= floor), np.flatnonzero(gain >= (s.tp_points * point or dist * s.tp_ratio))
        a, b = stops[0] if len(stops) else len(gain), wins[0] if len(wins) else len(gain)
        if a <= b and a < len(gain):
            j, why, result = int(a), "trailing stop" if floor[a] > -dist else "stop loss", float(min(floor[a], gain[a]))
        else:
            why, first = ("profit target", int(b)) if b < len(gain) else ("time limit", len(gain) - 1)
            j = min(first + 1, len(gain) - 1)  # the closing order also needs time to fill
            result = float(gain[j])
        return {"opened": self.t0 + i * GRID, "closed": self.t0 + (i + 1 + j) * GRID, "side": side, "entry": entry,
                "exit": entry + result * side, "stop": entry - dist * side, "target": entry + (s.tp_points * point or dist * s.tp_ratio) * side,
                "spread": float(self.ask[i] - self.bid[i]), "gain": result, "dist": dist, "why": why}


def replay(series: list[Series], s: Settings, balance: float, commission: float = 0.0) -> dict:
    equity = peak = balance
    drawdown = 0.0
    queue: list[tuple[float, int, int]] = []  # (time, market, candidate)
    for m, x in enumerate(series):
        if len(x.cand):
            heapq.heappush(queue, (x.t0 + x.cand[0] * GRID, m, 0))
    running: list[tuple[float, int, dict]] = []
    trades, curve = [], []
    day, day_equity, locked, pause, losses, count = None, equity, False, 0.0, 0, 0
    skipped = locked_days = 0

    def after(m: int, when: float) -> None:
        x = series[m]
        k = int(np.searchsorted(x.cand, (when - x.t0) / GRID, side="left"))
        if k < len(x.cand):
            heapq.heappush(queue, (x.t0 + x.cand[k] * GRID, m, k))

    def settle(until: float) -> None:
        nonlocal equity, peak, drawdown, losses, pause, locked, locked_days
        while running and running[0][0] <= until:
            when, _, t = heapq.heappop(running)
            roll(when)
            equity += t["profit"]
            peak = max(peak, equity)
            drawdown = max(drawdown, (peak - equity) / peak * 100)
            t["balance"] = round(equity, 2)
            trades.append(t)
            curve.append((when, round(equity, 2)))
            losses = 0 if t["profit"] > 0 else losses + 1
            if losses >= s.max_losses:
                pause, losses = when + s.pause_min * 60, 0
            if equity <= day_equity * (1 - s.daily_loss_pct / 100):
                locked_days += not locked
                locked = True

    def roll(when: float) -> None:
        nonlocal day, day_equity, locked
        if int(when // 86400) != day:
            day, day_equity, locked = int(when // 86400), equity, False

    while queue:
        now, m, k = heapq.heappop(queue)
        settle(now)
        roll(now)
        x = series[m]
        if locked:
            after(m, (now // 86400 + 1) * 86400)
        elif now < pause:
            after(m, pause)
        elif sum(r[2]["orders"] for r in running) >= s.max_total:
            after(m, max(now + GRID, running[0][0]))
        else:
            t = x.trade(s, k)
            if t is None:
                continue
            p = x.spec
            orders, lot, problem = plan_orders(s, equity, sum(r[2]["margin"] for r in running), t["dist"] * p["value"],
                                               p["margin"], p["step"], p["low"], p["high"],
                                               s.max_total - sum(r[2]["orders"] for r in running))
            if problem:
                skipped += 1
                after(m, now + 60)
                continue
            lots = orders * lot
            t.update(symbol=x.symbol, lots=round(lots, 2), orders=orders, margin=p["margin"] * lots,
                     profit=round(t["gain"] * p["value"] * lots - commission * lots, 2), cost=t["spread"] * p["value"] * lots + commission * lots)
            count += 1
            heapq.heappush(running, (t["closed"], count, t))
            after(m, t["closed"] + s.cooldown_sec)
    settle(float("inf"))
    return {**report(trades, curve, balance, equity, drawdown, skipped, series), "locked_days": locked_days}


def report(trades, curve, balance, equity, drawdown, skipped, series) -> dict:
    def stats(rows):
        won, lost = [t["profit"] for t in rows if t["profit"] > 0], [t["profit"] for t in rows if t["profit"] <= 0]
        return {"baskets": len(rows), "win_rate": round(100 * len(won) / len(rows), 1) if rows else 0,
                "net": round(sum(won) + sum(lost), 2), "avg_win": round(sum(won) / len(won), 2) if won else 0,
                "avg_loss": round(sum(lost) / len(lost), 2) if lost else 0,
                "profit_factor": round(sum(won) / -sum(lost), 2) if sum(lost) < 0 else None}

    step = max(1, len(curve) // 400)

    def split(key) -> list[dict]:
        names = dict.fromkeys(key(t) for t in trades)
        return [{"name": n, **stats([t for t in trades if key(t) == n])} for n in names]

    digits = {x.symbol: x.spec.get("digits", 5) for x in series}
    rows = [{**{k: t[k] for k in ("symbol", "side", "lots", "orders", "opened", "closed", "profit", "balance", "why")},
             **{k: round(t[k], digits[t["symbol"]]) for k in ("entry", "exit", "stop", "target")}} for t in trades]
    return {
        **stats(trades), "start": balance, "end": round(equity, 2), "return_pct": round((equity / balance - 1) * 100, 2),
        "max_drawdown_pct": round(drawdown, 2), "skipped": skipped, "ticks": sum(x.ticks for x in series), "cost": round(sum(t["cost"] for t in trades), 2),
        "by_exit": split(lambda t: t["why"]), "by_side": split(lambda t: "BUY" if t["side"] > 0 else "SELL"),
        "by_day": split(lambda t: datetime.fromtimestamp(t["closed"], timezone.utc).strftime("%a %d %b")),
        "avg_seconds": round(sum(t["closed"] - t["opened"] for t in trades) / len(trades), 1) if trades else 0,
        "from": min((x.t0 for x in series), default=0), "to": max((x.t0 + x.n * GRID for x in series), default=0),
        "curve": curve[::step] + (curve[-1:] if curve and (len(curve) - 1) % step else []),
        "markets": [{"symbol": x.symbol, "digits": digits[x.symbol], "ticks": x.ticks, **stats([t for t in trades if t["symbol"] == x.symbol])} for x in series],
        "trades": rows[-5000:],
    }


def last_time(symbol: str) -> int:
    from feeds import mt5
    tick = mt5.symbol_info_tick(symbol) if mt5.symbol_select(symbol, True) else None
    return tick.time if tick else 0


def load(symbol: str, s: Settings, days: int, stop: int = 0) -> Series:
    """Every market is replayed over the same days, ending at `stop`."""
    from feeds import mt5
    if not mt5.symbol_select(symbol, True):
        raise ValueError("not offered by this broker")
    tick, info = mt5.symbol_info_tick(symbol), mt5.symbol_info(symbol)
    if not tick or not tick.time:
        raise ValueError("no price history")
    stop = stop or tick.time
    if tick.time < stop - days * 86400:
        raise ValueError("no recent prices")
    end = datetime.fromtimestamp(stop + 1, timezone.utc)
    begin = datetime.fromtimestamp(stop - days * 86400, timezone.utc)
    ticks = mt5.copy_ticks_range(symbol, begin, end, mt5.COPY_TICKS_INFO)
    if ticks is None or len(ticks) < 1000:
        raise ValueError("no tick history")

    def bars(tf, count):
        rows = mt5.copy_rates_from(symbol, tf, end, count)
        return [] if rows is None else [{k: float(r[k]) for k in ("time", "open", "high", "low", "close")} for r in rows]

    m1, m15, h1 = bars(mt5.TIMEFRAME_M1, days * 1440 + 200), bars(mt5.TIMEFRAME_M15, days * 96 + 200), bars(mt5.TIMEFRAME_H1, days * 24 + 200)
    if min(len(m1), len(m15), len(h1)) < 80:
        raise ValueError("candles are still downloading, run it again")
    price = float(tick.ask or ticks["ask"][-1])
    # a small move keeps the currency conversion right; blocked symbols still have contract data
    value = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, symbol, 100.0, price, price * 1.001)  # 100 lots, because the answer is rounded to cents
    margin = mt5.order_calc_margin(mt5.ORDER_TYPE_BUY, symbol, 1.0, price)
    value = value / (price * 0.1) if value else info.trade_contract_size
    spec = {"value": value, "margin": margin or price * value / 100, "step": info.volume_step, "low": info.volume_min,
            "high": info.volume_max, "min_stop": (info.trade_stops_level + 2) * info.point, "point": info.point, "digits": info.digits}
    return Series(symbol, s, ticks["time_msc"] / 1000.0, ticks["bid"].astype(float), ticks["ask"].astype(float), m1, m15, h1, spec)


def run(symbols: list[str], s: Settings, days: int, balance: float, commission: float, terminal: str, progress) -> dict:
    from feeds import mt5
    progress(0, "Waiting for MetaTrader 5. This can take a minute while it downloads price history")
    if mt5 is None or not (mt5.initialize(terminal) if terminal else mt5.initialize()):
        raise RuntimeError("MetaTrader 5 is not available. The backtest needs its price history.")
    series, problems = [], []
    acct = mt5.account_info()
    try:
        stop = max(last_time(symbol) for symbol in symbols)
        for i, symbol in enumerate(symbols):
            progress(round(90 * i / len(symbols)), f"Loading {symbol}")
            try:
                series.append(load(symbol, s, days, stop))
            except ValueError as exc:
                problems.append(f"{symbol}: {exc}")
    finally:
        mt5.shutdown()
    if not series:
        raise RuntimeError("No usable price history. " + "; ".join(problems[:4]))
    progress(92, "Replaying the robot")
    return {**replay(series, s, balance, commission), "problems": problems, "days": days, "server": acct.server if acct else "MetaTrader 5", "currency": acct.currency if acct else "", "settings": asdict(s)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the robot on real MT5 ticks")
    parser.add_argument("symbols", nargs="*", default=["XAUUSD"])
    parser.add_argument("--days", type=int, default=3)
    parser.add_argument("--balance", type=float, default=10000)
    parser.add_argument("--mode", choices=CHOICES["mode"], default="fast")
    parser.add_argument("--json", action="store_true", help="read the job from stdin and write JSON lines (used by the web app)")
    args = parser.parse_args()
    s = Settings(mode=args.mode)
    if not args.json:
        r = run(args.symbols, s, args.days, args.balance, 0.0, "", lambda p, t: print(f"{p:3}% {t}", file=sys.stderr))
        for key in ("baskets", "win_rate", "net", "return_pct", "profit_factor", "max_drawdown_pct", "avg_win", "avg_loss", "avg_seconds", "ticks", "cost", "by_exit", "by_day", "locked_days", "problems"):
            print(f"{key:18} {r[key]}")
        for m in r["markets"]:
            print(f"  {m['symbol']:<9} {m['baskets']:>5} baskets  {m['win_rate']:>5}% won  {m['net']:>10.2f}")
        return
    job = json.loads(sys.stdin.readline())
    emit = lambda **row: print(json.dumps(row), flush=True)  # noqa: E731
    try:
        if job.get("robot") == "champions":   # the CHAMPIONS page uses this same process with its own rules
            import champions_backtest
            emit(result=champions_backtest.run(job, lambda p, t: emit(progress=p, text=t)))
            return
        apply_settings(s, {k: v for k, v in job["settings"].items() if k in CHOICES or k in LIMITS})
        emit(result=run(job["symbols"], s, job["days"], job["balance"], job["commission"], job["terminal"],
                        lambda p, t: emit(progress=p, text=t)))
    except Exception as exc:
        emit(error=str(exc) or type(exc).__name__)


if __name__ == "__main__":
    main()
