"""Shows what the risk engine calculates with the real figures of your broker. It only reads: no order is ever sent.

    python risk_check.py                          the usual symbols
    python risk_check.py EURUSD XAUUSD TSLA       your own list
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import MetaTrader5 as mt5

from feeds import WebMT5Connector
from risk import RiskEngine, defaults

USUAL = ["EURUSD", "GBPUSD", "XAUUSD", "US30", "USTEC", "TSLA", "AAPL", "NVDA"]


def main(names: list[str]) -> int:
    conn = WebMT5Connector()
    if not conn.connect():
        print("MetaTrader 5 is not connected. Open it, log in, and try again.")
        return 1
    real = conn.account()
    print(f"Account {real['equity']:,.2f} {real['currency']}. Stop = the range of the last hour. Risk 0.25% for one trade.")
    print("Loss of 1 lot comes from MetaTrader 5 (order_calc_profit). Check = the broker's own answer to this order (order_check), nothing is sent.\n")
    with tempfile.TemporaryDirectory() as folder:      # its own settings, so yours stay as they are
        read = conn.account
        conn.tradable = lambda name: True      # so that the sum is shown for blocked markets too. The last column tells what the broker says
        for equity in (defaults()["reference"], real["equity"]):
            engine = RiskEngine(lambda: Path(folder), lambda: {1: "check"}, lambda *a: None)
            conn.account = lambda e=equity: {**read(), "balance": e, "equity": e, "margin": 0.0, "margin_free": e}
            print(f"With {equity:,.0f} {real['currency']}, so {equity * engine.settings['risk_pct'] / 100:,.2f} may be lost")
            print(f"{'symbol':8}{'entry':>11}{'stop':>11}{'1 lot loses':>13}{'raw lot':>10}{'step':>7}{'lot':>9}{'loses':>10}{'margin':>11}  check")
            for name in names:
                conn.ensure_symbol(name) if hasattr(conn, "ensure_symbol") else mt5.symbol_select(name, True)
                info, tick = conn.symbol_info(name), conn.tick(name)
                bars = conn.rates(name, "M5", 13) if info else []
                if not info or not tick or len(bars) < 10:
                    print(f"{name:8} no figures from this broker now")
                    continue
                away = max(b["high"] for b in bars) - min(b["low"] for b in bars)
                sl = round(tick["ask"] - away, info["digits"])
                d = engine.size(conn, name, "BUY", sl, magic=1)
                raw = equity * engine.settings["risk_pct"] / 100 / d["loss_per_lot"] if d["loss_per_lot"] else 0
                row = f"{name:8}{tick['ask']:>11.{info['digits']}f}{sl:>11.{info['digits']}f}{d['loss_per_lot']:>13,.2f}{raw:>10.3f}{info['volume_step']:>7g}"
                if not d["ok"]:
                    print(f"{row}  refused: {d['why']}")
                    continue
                answer = mt5.order_check({"action": mt5.TRADE_ACTION_DEAL, "symbol": name, "volume": d["lot"], "type": mt5.ORDER_TYPE_BUY, "price": tick["ask"], "sl": sl, "deviation": 20, "magic": 1, "type_filling": filling(name)})
                print(f"{row}{d['lot']:>9g}{d['risk']:>10.2f}{d['margin']:>11,.2f}  {'ok' if answer and answer.retcode == 0 else (answer.comment if answer else 'no answer')}{', lot limited by ' + d['limited_by'] if d['limited_by'] else ''}")
            print()
    return 0


def filling(name: str) -> int:
    allowed = mt5.symbol_info(name).filling_mode
    return mt5.ORDER_FILLING_FOK if allowed & 1 else mt5.ORDER_FILLING_IOC if allowed & 2 else mt5.ORDER_FILLING_RETURN


if __name__ == "__main__":
    raise SystemExit(main([x.upper() if x.isascii() else x for x in sys.argv[1:]] or USUAL))
