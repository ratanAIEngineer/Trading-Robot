"""CHAMPIONS on past candles of MetaTrader 5, with the same rules as the live robot (champions_strategy.py).

The page starts it through backtest.py. It also works alone:  python champions_backtest.py XAUUSD --days 180

How a trade is played:
  - The decision uses only candles that had closed. The order fills at the open of the next M5 candle.
  - BUY fills at the ask and leaves at the bid, SELL the other way round. The spread is the one stored with the candle,
    but never lower than the usual spread of the newest ticks, because brokers store the lowest one of each candle.
  - Slippage is added to every market fill, commission to every trade.
  - When one candle touches the stop and the target, the stop counts. A gap fills at the worse price.
Not tested, because the past has no such data: order book, bid/ask delta, footprint, options positions, news pauses, M1 confirmation.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

import numpy as np

from champions_strategy import RANK_BARS, Tape, defaults, evaluate, manage

WARM = 1000   # candles before the first decision


def play(tape: Tape, i: int, setup: dict, o: dict, spread: np.ndarray, fee: float = 0.0) -> dict | None:
    """One trade from the open of candle i + 1. Results are price distances."""
    m = tape.m5
    if i + 2 >= tape.n:
        return None
    sg, gap = (1 if setup["side"] == "BUY" else -1), float(spread[i + 1])
    slip = o["slippage"] * gap
    raw = float(m["o"][i + 1]) + (gap if sg > 0 else 0.0)
    plan = setup["plan"]
    entry = raw + sg * slip
    trade = {"side": setup["side"], "entry": entry, "sl": plan["sl"], "first_sl": plan["sl"], "extreme": setup["extreme"], "opened": float(m["t"][i + 1]) + 1}
    risk = (entry - plan["sl"]) * sg
    if risk <= gap or (plan["tp"] - entry) * sg <= 0:   # the market jumped over the plan
        return None
    leave, best, worst = "", 0.0, 0.0
    for j in range(i + 1, tape.n):
        gap = float(spread[j])
        add = 0.0 if sg > 0 else gap                       # a SELL is closed at the ask
        first, high, low = float(m["o"][j]) + add, float(m["h"][j]) + add, float(m["l"][j]) + add
        bad, good = (low, high) if sg > 0 else (high, low)
        slip = o["slippage"] * gap
        if leave:
            out, why = first - sg * slip, leave
            break
        if (bad - trade["sl"]) * sg <= 0:
            out = (min(first, trade["sl"]) if sg > 0 else max(first, trade["sl"])) if j > i + 1 else trade["sl"]
            out, why = out - sg * slip, "stop loss" if trade["sl"] == trade["first_sl"] else "moved stop"
            worst = min(worst, (out - entry) * sg)
            break
        if (good - plan["tp"]) * sg >= 0:
            out, why = plan["tp"], "take profit"
            best = max(best, (out - entry) * sg)
            break
        best, worst = max(best, (good - entry) * sg), min(worst, (bad - entry) * sg)
        stop, leave, _ = manage(tape, j, trade, o, gap)
        if stop is not None:
            trade["sl"] = stop
    else:
        j, out, why = tape.n - 1, float(m["c"][-1]), "end of data"
    gain = (out - entry) * sg - fee
    return {"i": i, "j": j, "side": setup["side"], "opened": float(m["t"][i + 1]), "closed": float(m["t"][j]) + (0 if why in (leave, "end of data") and leave else 150), "entry": entry, "exit": out, "stop": plan["sl"], "target": plan["tp"],
            "gain": gain, "risk": risk, "r": gain / risk, "cost": (float(spread[i + 1]) * (1 + o["slippage"]) + (slip if why != "take profit" else 0.0) + fee) / risk, "cost_price": float(spread[i + 1]) * (1 + o["slippage"]) + fee,
            "best": best / risk, "worst": worst / risk, "why": why, "env": setup["env"], "level": setup["level"]["name"], "rr": plan["rr"]}


def walk(tape: Tape, spread: np.ndarray, o: dict, fee: float = 0.0, begin: int = WARM, end: int | None = None) -> list[dict]:
    """All trades of one market, one at a time, each sweep only once."""
    out, i, used, end = [], max(begin, RANK_BARS + 3), set(), min(end or tape.n, tape.n) - 2
    while i < end:
        setup = evaluate(tape, i, o, float(spread[i]), fee=fee, quick=True)
        if setup and (setup["side"], setup["key"]) not in used:
            used.add((setup["side"], setup["key"]))
            trade = play(tape, i, setup, o, spread, fee)
            if trade:
                out.append(trade)
                i = max(i + 1, trade["j"])
                continue
        i += 1
    return out


def summary(rs) -> dict:
    """Plain numbers of a list of results in R, with the range in which the true average may lie."""
    r = np.asarray(rs, dtype=float)
    n = len(r)
    if not n:
        return {"trades": 0, "win_rate": 0.0, "avg_r": 0.0, "low": None, "high": None, "profit_factor": None, "sum_r": 0.0, "drawdown_r": 0.0}
    curve = np.cumsum(r)
    err = 1.96 * r.std(ddof=1) / np.sqrt(n) if n > 1 else float("inf")
    lost = -r[r <= 0].sum()
    return {"trades": n, "win_rate": round(100 * float((r > 0).mean()), 1), "avg_r": round(float(r.mean()), 3), "low": round(float(r.mean() - err), 3) if n > 1 else None, "high": round(float(r.mean() + err), 3) if n > 1 else None,
            "profit_factor": round(float(r[r > 0].sum() / lost), 2) if lost > 0 else None, "sum_r": round(float(curve[-1]), 1), "drawdown_r": round(float((np.maximum.accumulate(np.concatenate([[0], curve])) - np.concatenate([[0], curve])).max()), 1)}


def random_entries(tape: Tape, spread: np.ndarray, trades: list[dict], o: dict, fee: float, rounds: int, seed: int = 7) -> list[float]:
    """The average R of random entries: a random moment and side, with the stop distance, target and exits of the real trades."""
    rng, out = np.random.default_rng(seed), []
    if not trades:
        return out
    for _ in range(rounds):
        got = []
        for x in trades:
            for _try in range(20):
                i = int(rng.integers(WARM, tape.n - 3))
                sg = 1 if rng.random() < 0.5 else -1
                if tape.m5["t"][i + 1] - tape.m5["t"][i] > 300:
                    continue
                size = x["risk"] / x["entry"] * float(tape.m5["c"][i])
                fill = float(tape.m5["o"][i + 1]) + (float(spread[i + 1]) if sg > 0 else 0.0)
                far = abs(x["target"] - x["entry"]) / x["risk"]
                buffer = o["buffer"] * float(spread[i])
                fake = {"side": "BUY" if sg > 0 else "SELL", "extreme": fill - sg * max(size - buffer, size * 0.5), "plan": {"sl": fill - sg * size, "tp": fill + sg * size * far, "rr": far}, "env": "", "level": {"name": ""}}
                t = play(tape, i, fake, o, spread, fee)
                if t:
                    got.append(t["r"])
                    break
        if got:
            out.append(float(np.mean(got)))
    return out


# ---------------------------------------------------------------- walk-forward: settings chosen on older trades, judged on newer ones
VARIANTS = {"standard": {}, "bigger push": {"effort_rank": 85}, "smaller push": {"effort_rank": 55}, "short window": {"window": 24}, "far target": {"min_rr": 2.0, "max_rr": 3.0},
            "stop never moved": {"be_r": 0, "trail": False, "fail_exit": False}, "trend only": {"trade_balanced": False}, "Fib zone needed": {"need_fib": True}}


def walk_forward(rows: dict[str, list[tuple[float, float, float]]], begin: float, end: float, parts: int = 5, least: int = 30) -> dict:
    """rows: for every variant its trades as (opened, closed, R). The first part only teaches. In each later part the variant is used
    that was best on the trades already closed before it, so no result had a say in its own choice."""
    edge, out, steps = np.linspace(begin, end + 1, parts + 1), [], []
    for a, b in zip(edge[1:-1], edge[2:]):
        past = {k: [r for _, closed, r in v if closed < a] for k, v in rows.items()}
        past = {k: v for k, v in past.items() if len(v) >= least}
        if not past:
            continue
        name = max(past, key=lambda k: np.mean(past[k]))
        got = [r for opened, _, r in rows[name] if a <= opened < b]
        steps.append({"from": float(a), "to": float(b), "variant": name, "before": summary(past[name]), "after": summary(got)})
        out += got
    return {"steps": steps, "result": summary(out)}


# ---------------------------------------------------------------- history from MetaTrader 5
def load(mt5, symbol: str, days: float, stop: float | None = None) -> tuple[Tape, np.ndarray, dict]:
    if not mt5.symbol_select(symbol, True):
        raise ValueError("not offered by this broker")
    info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
    if not info or not tick or not tick.time:
        raise ValueError("no price history")
    count = min(99000, int(days * 288) + WARM + 300)
    got = {}
    for tf, n in (("M5", count), ("M15", min(99000, count // 3 + 400)), ("H1", min(99000, count // 12 + 400))):
        rows = mt5.copy_rates_from_pos(symbol, getattr(mt5, f"TIMEFRAME_{tf}"), 1, n)   # 1: without the candle that is still open
        if rows is None or len(rows) < 100:
            raise ValueError("candles are still downloading, run it again")
        got[tf] = rows
    for tf in ("M15", "H1"):   # enough older candles for the first decisions, nothing more is needed
        if got[tf]["time"][0] > got["M5"]["time"][0]:
            keep = got["M5"]["time"] >= got[tf]["time"][0]
            got["M5"] = got["M5"][keep]
    first = max(0, int(np.searchsorted(got["M5"]["time"], got["M5"]["time"][-1] - days * 86400)) - WARM)   # a stock has far fewer candles a day
    got["M5"] = got["M5"][first:]
    day = datetime.fromtimestamp(tick.time - 3 * 86400, timezone.utc), datetime.fromtimestamp(tick.time + 1, timezone.utc)
    ticks = mt5.copy_ticks_range(symbol, *day, mt5.COPY_TICKS_INFO)
    usual = float(np.median((ticks["ask"] - ticks["bid"])[(ticks["bid"] > 0) & (ticks["ask"] >= ticks["bid"])])) if ticks is not None and len(ticks) > 100 else info.spread * info.point
    names = (("t", "time"), ("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "tick_volume"))
    arrays = {tf: {a: rows[b].astype(float) for a, b in names} for tf, rows in got.items()}
    import time
    shift = round((tick.time - time.time()) / 1800) * 1800
    if abs(shift) > 14 * 3600:   # the market is closed, so its last tick says nothing about the clock
        shift = 7200
    price = float(tick.ask or tick.bid)
    value = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, symbol, 100.0, price, price * 1.001)
    spec = {"digits": info.digits, "point": info.point, "low": info.volume_min, "high": info.volume_max, "step": info.volume_step or 0.01, "value": value / (price * 0.1) if value else info.trade_contract_size, "usual_spread": usual}
    tape = Tape(arrays["M5"], arrays["M15"], arrays["H1"], clock_shift(mt5, shift), got["M5"]["real_volume"].astype(float))
    return tape, np.maximum(got["M5"]["spread"] * info.point, usual), spec


def clock_shift(mt5, guess: float) -> float:
    """Broker clock minus UTC. Asked from the market with the newest tick, because a closed or delayed one lags behind."""
    import time
    last = max((t.time for t in (mt5.symbol_info_tick(s.name) for s in (mt5.symbols_get() or [])[:400] if s.visible) if t), default=0)
    found = round((last - time.time()) / 1800) * 1800
    return found if abs(found) <= 14 * 3600 else guess


def run(job: dict, progress) -> dict:
    """The test that the CHAMPIONS page starts."""
    from feeds import mt5
    progress(0, "Waiting for MetaTrader 5")
    terminal = job.get("terminal") or ""
    if mt5 is None or not (mt5.initialize(terminal) if terminal else mt5.initialize()):
        raise RuntimeError("MetaTrader 5 is not available. The backtest needs its price history.")
    o, balance, symbols = {**defaults(), **job["options"]}, float(job["balance"]), job["symbols"]
    rows, markets, problems, chance = [], [], [], []
    acct = mt5.account_info()
    try:
        loaded = []
        for n, symbol in enumerate(symbols):
            progress(round(30 * n / len(symbols)), f"Loading {symbol}")
            try:
                loaded.append((symbol, *load(mt5, symbol, job["days"])))
            except ValueError as exc:
                problems.append(f"{symbol}: {exc}")
    finally:
        mt5.shutdown()
    if not loaded:
        raise RuntimeError("No usable price history. " + "; ".join(problems[:4]))
    begin, end = float("inf"), 0.0
    for n, (symbol, tape, spread, spec) in enumerate(loaded):
        progress(30 + round(60 * n / len(loaded)), f"Playing {symbol}")
        fee = o["commission"] / spec["value"] if spec["value"] else 0.0
        found = walk(tape, spread, o, fee)
        start = float(tape.m5["t"][min(WARM, tape.n - 1)])
        begin, end = min(begin, start), max(end, float(tape.m5["t"][-1]))
        for x in found:
            x.update(symbol=symbol, value=spec["value"], digits=spec["digits"], spec=spec)
        rows += found
        markets.append({"symbol": symbol, "source": tape.source, **summary([x["r"] for x in found])})
        rounds = max(3, min(60, 1500 // max(1, len(found))))
        chance += [(len(found), np.array(random_entries(tape, spread, found, o, fee, rounds)))] if found else []
    rows.sort(key=lambda x: x["closed"])
    money, curve, peak, fall, costs = balance, [], balance, 0.0, 0.0
    for x in rows:
        s = x.pop("spec")
        lot = o["lot"] if o["lot_mode"] == "fixed" else money * o["risk_pct"] / 100 / (x["risk"] * x["value"])
        lot = min(s["high"], np.floor(lot / s["step"] + 1e-9) * s["step"])
        lot = lot if lot >= s["low"] else 0.0   # never rounded up: such a trade counts in R, but not in money
        x["lot"], x["profit"] = round(float(lot), 3), round(float(x["gain"] * x["value"] * lot), 2)
        money += x["profit"]
        costs += x["cost"] * x["risk"] * x["value"] * lot
        peak, fall = max(peak, money), max(fall, (peak - money) / peak * 100 if peak > 0 else 0.0)
        curve.append((x["closed"], round(money, 2)))
    r = [x["r"] for x in rows]
    half = begin + (end - begin) * 0.6
    total = sum(n for n, _ in chance)
    luck = sum(n * v.mean() for n, v in chance) / total if total else None

    def split(key):
        return [{"name": name, **summary([x["r"] for x in rows if key(x) == name])} for name in dict.fromkeys(key(x) for x in rows)]
    existing = None
    if job.get("existing"):   # the first robot on the newest days of the same markets, with its own tick test
        from backtest import run as first_robot
        from strategy import Settings, apply_settings
        try:
            s = Settings()
            apply_settings(s, job.get("settings") or {})
            x = first_robot([m["symbol"] for m in markets][:4], s, min(5, int(job["days"])), balance, o["commission"], terminal, lambda p, t: progress(90 + round(p * 0.08), f"First robot: {t}"))
            existing = {"days": min(5, int(job["days"])), "trades": x["baskets"], **{k: x[k] for k in ("win_rate", "profit_factor", "net")}}
        except (RuntimeError, ValueError) as exc:
            problems.append(f"First robot not compared: {exc}")
    progress(98, "Adding up")
    keep = ("symbol", "side", "opened", "closed", "entry", "exit", "stop", "target", "r", "profit", "lot", "why", "env", "level", "digits")
    return {**summary(r), "from": begin, "to": end, "start": balance, "end": round(money, 2), "net": round(money - balance, 2), "drawdown_pct": round(fall, 2), "costs": round(costs, 2), "currency": acct.currency if acct else "",
            "first_part": summary([x["r"] for x in rows if x["opened"] < half]), "last_part": summary([x["r"] for x in rows if x["opened"] >= half]), "split_at": half, "existing": existing, "random_r": None if luck is None else round(float(luck), 3),
            "markets": markets, "by_exit": split(lambda x: x["why"]), "by_env": split(lambda x: x["env"]), "curve": curve[::max(1, len(curve) // 400)], "list": [{k: x[k] for k in keep} for x in rows[-600:]], "problems": problems}


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Test CHAMPIONS on past MT5 candles")
    parser.add_argument("symbols", nargs="*", default=["XAUUSD"])
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--walk-forward", action="store_true", help="choose the settings on older trades, test them on newer ones (about 1.5 minutes per market for 330 days)")
    args = parser.parse_args()
    if args.walk_forward:
        return forward(args.symbols, args.days)
    r = run({"symbols": args.symbols, "days": args.days, "balance": 10000, "options": {}}, lambda p, t: print(f"{p:3}% {t}", file=sys.stderr))
    for k in ("trades", "win_rate", "avg_r", "low", "high", "profit_factor", "drawdown_r", "random_r", "net", "costs", "first_part", "last_part", "by_exit", "by_env", "markets", "problems"):
        print(f"{k:14} {r[k]}")


def forward(symbols: list[str], days: int) -> None:
    from feeds import mt5
    if mt5 is None or not mt5.initialize():
        raise SystemExit("MetaTrader 5 is not available. The test needs its price history.")
    rows, begin, end = {k: [] for k in VARIANTS}, float("inf"), 0.0
    for symbol in symbols:
        tape, spread, _ = load(mt5, symbol, days)
        begin, end = min(begin, float(tape.m5["t"][min(WARM, tape.n - 1)])), max(end, float(tape.m5["t"][-1]))
        for name, change in VARIANTS.items():
            rows[name] += [(x["opened"], x["closed"], x["r"]) for x in walk(tape, spread, {**defaults(), **change})]
        print(symbol, "done", file=sys.stderr)
    mt5.shutdown()
    for name, v in rows.items():
        print(f"{name:18} {summary([r for *_, r in v])}")
    got = walk_forward(rows, begin, end)
    for s in got["steps"]:
        print(f"{datetime.fromtimestamp(s['from'], timezone.utc):%d %b %Y} to {datetime.fromtimestamp(s['to'], timezone.utc):%d %b %Y}: {s['variant']}, before {s['before']['avg_r']:+} R, after {s['after']['avg_r']:+} R in {s['after']['trades']} trades")
    print("walk-forward result", got["result"])


if __name__ == "__main__":
    main()
