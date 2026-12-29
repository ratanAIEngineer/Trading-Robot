"""Tests of the shared risk engine. No internet, no broker: python test_risk.py"""
from __future__ import annotations

import math
import os
import tempfile
import time
import unittest
from pathlib import Path

from copy_trading import CopyRobot
from robot_engine import Market
from feeds import PaperConnector, WebMT5Connector
from risk import RiskEngine, clean, defaults, floor_step, widens

NAMES = {1: "classic", 2: "classic", 3: "ai", 4: "ai", 5: "copy", 6: "copy", 7: "champions", 8: "champions"}
# figures of the MetaQuotes demo account, read on 30 Dec 2026: contract, step, smallest lot, digits, price, value of 1.0 of the price for one lot, margin for one lot
BROKER = {
    "EURUSD": (100000, 0.01, 0.01, 5, 1.06273, 100000, 1062.73), "GBPUSD": (100000, 0.01, 0.01, 5, 1.27254, 100000, 1272.54), "XAUUSD": (100, 0.01, 0.01, 2, 3541.46, 100, 3541.46),
    "US30": (1, 0.1, 0.1, 2, 50402.0, 1, 252.01), "USTEC": (1, 0.1, 0.1, 2, 27704.0, 1, 138.52), "TSLA": (1, 1.0, 1.0, 2, 383.65, 1, 383.65)}


class Broker(PaperConnector):
    """A practice account with the contract figures of a real broker and a price that stands still."""

    def __init__(self, equity=10000.0):
        super().__init__(balance=equity, seed=1)
        self.connect()
        self.change: dict = {}
        self.at = {k: v[4] for k, v in BROKER.items()}

    def _spec(self, symbol):
        c, step, low, digits, price, value, margin = BROKER[symbol]
        return {"base": price, "digits": digits, "point": 10 ** -digits, "contract": value, "sigma": 0, "spread": (0, 0), "margin": margin}

    def symbol_info(self, symbol):
        c, step, low, digits, price, value, margin = BROKER[symbol]
        return {"name": symbol, "digits": digits, "point": 10 ** -digits, "volume_min": low, "volume_max": 100.0, "volume_step": step, "contract_size": c, "tick_size": 10 ** -digits, "tick_value": value * 10 ** -digits, "stops_level": 0, "description": symbol, **self.change}

    def _quote(self, symbol):
        p = self.at[symbol]
        return {"bid": p, "ask": p, "time": int(time.time()), "spread_price": 0.0, "spread_points": 0.0}

    def _series_for(self, symbol):
        raise AssertionError("not used")

    def _margin(self, symbol, volume, price):
        return self._spec(symbol)["margin"] * volume


class Base(unittest.TestCase):
    EQUITY = 10000.0

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.logs = Path(folder.name), []
        self.conn = Broker(self.EQUITY)
        self.risk = self.engine()
        self.risk.update({"max_positions": 3, "group": 1})     # small numbers, so that the limits are reached quickly
        self.conn.guard = self.risk

    def engine(self):
        return RiskEngine(lambda: self.folder, lambda: NAMES, lambda ch, text: self.logs.append(text))

    def plan(self, symbol="XAUUSD", away=10.0, side="BUY", magic=1, **more):
        price, way = self.conn.at[symbol], 1 if side == "BUY" else -1
        return self.risk.size(self.conn, symbol, side, price - way * away, price + way * away * 2, magic=magic, **more)

    def send(self, symbol="XAUUSD", away=10.0, side="BUY", magic=1, lot=None):
        d = self.plan(symbol, away, side, magic)
        return self.conn.open_market(symbol, side, lot or d["lot"], sl=d["sl"], tp=d["tp"], magic=magic)

    def refused(self, result, text):
        self.assertFalse(result["ok"])
        self.assertIn(text, result.get("error") or result.get("why"))


class LotTest(Base):
    def test_the_example_of_the_rules(self):
        """10,000 x 0.25% = 25. One lot loses 250. So 0.10 lot."""
        d = self.plan("XAUUSD", 2.5)
        self.assertAlmostEqual(d["loss_per_lot"], 250)
        self.assertEqual((d["lot"], round(d["risk"], 2), round(d["reward"], 2), round(d["rr"], 2)), (0.10, 25.0, 50.0, 2.0))

    def test_every_symbol_never_above_the_limit_and_never_a_step_too_small(self):
        for symbol, away in (("EURUSD", 0.0030), ("GBPUSD", 0.0041), ("XAUUSD", 7.3), ("US30", 151.0), ("USTEC", 83.0), ("TSLA", 5.84)):
            for side in ("BUY", "SELL"):
                with self.subTest(symbol=symbol, side=side):
                    d, step = self.plan(symbol, away, side), BROKER[symbol][1]
                    self.assertTrue(d["ok"], d["why"])
                    self.assertLessEqual(d["risk"], 25.0 + 1e-6)
                    self.assertAlmostEqual(d["lot"] / step, round(d["lot"] / step), places=6)
                    self.assertAlmostEqual(d["risk"], away * BROKER[symbol][5] * d["lot"], places=2)
                    if not d["limited_by"]:
                        self.assertGreater(d["risk"] + d["loss_per_lot"] * step, 25.0)   # one step more would be too much

    def test_rounds_down(self):
        self.assertEqual((floor_step(0.0199, 0.01), floor_step(0.3, 0.1), floor_step(2.99, 1.0), floor_step(0.07, 0.01)), (0.01, 0.3, 2.0, 0.07))

    def test_smallest_lot_too_big_is_refused(self):
        self.refused(self.plan("XAUUSD", 30.0), "the smallest lot 0.01 would lose 30.00")

    def test_largest_lot(self):
        self.conn.change = {"volume_max": 0.05}
        self.assertEqual(self.plan("XAUUSD", 2.5)["lot"], 0.05)
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.06, sl=3539.0, magic=1), "is not possible")

    def test_equity_changes_the_lot_and_a_loss_never_raises_it(self):
        first = self.plan("XAUUSD", 2.5)["lot"]
        self.conn._balance = 20000.0
        time.sleep(0.9)
        self.assertEqual(self.plan("XAUUSD", 2.5)["lot"], first * 2)
        self.conn._balance = 9900.0   # after a loss
        time.sleep(0.9)
        self.assertLess(self.plan("XAUUSD", 2.5)["lot"], first)

    def test_reference_size_is_only_used_when_you_want_it(self):
        self.conn._balance = 100000.0
        self.assertEqual(self.plan("XAUUSD", 2.5)["lot"], 1.0)
        self.risk.update({"cap_reference": True})
        self.assertEqual(self.plan("XAUUSD", 2.5)["lot"], 0.10)

    def test_margin(self):
        d = self.plan("XAUUSD", 0.2)     # 1.25 lot by risk, but that needs 4,426 of margin
        self.assertEqual((d["lot"], d["limited_by"]), (0.23, "its share of the margin"))   # a third of 2,500, so two more trades fit
        self.assertLessEqual(d["margin"], 2500 / 3)
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.75, sl=3541.26, magic=1), "not enough free margin")

    def test_three_stock_trades_fit_next_to_each_other(self):
        for magic in (1, 3, 5):
            self.assertTrue(self.send("TSLA", 1.5, magic=magic)["ok"])
        self.assertEqual(len(self.conn.positions()), 3)

    def test_smallest_lot_may_be_larger_than_its_share(self):
        self.conn.change = {"volume_min": 3.0}
        self.assertEqual(self.plan("TSLA", 1.5)["lot"], 3.0)     # 1,151 of margin, the share is 833

    def test_robot_trades_aim_at_a_dollar_or_more(self):
        self.refused(self.plan("TSLA", 0.2, goal=True), "would win only 0.80")
        self.assertTrue(self.plan("TSLA", 0.2)["ok"])            # your own order is your choice
        self.assertGreaterEqual(self.plan("TSLA", 0.3, goal=True)["reward"], 1.0)
        self.risk.update({"min_profit": 5})
        self.refused(self.plan("TSLA", 0.3, goal=True), "smallest profit target is 5.00")

    def test_no_stop_or_a_wrong_one(self):
        c = self.conn
        self.refused(c.open_market("XAUUSD", "BUY", 0.01, magic=1), "stop loss is missing")
        self.refused(c.open_market("XAUUSD", "BUY", 0.01, sl=3600, magic=1), "wrong side")
        self.refused(c.open_market("XAUUSD", "BUY", 0.01, sl=float("nan"), magic=1), "stop loss is missing")
        self.refused(c.open_market("XAUUSD", "SELL", 0.01, sl=3545, tp=3600, magic=1), "take profit is on the wrong side")
        c.change = {"stops_level": 500}
        self.refused(c.open_market("XAUUSD", "BUY", 0.01, sl=3540, magic=1), "closer than the broker allows")
        self.assertFalse(c.positions())

    def test_figures_that_can_not_be_checked(self):
        for change, text in (({"tick_value": 0}, "tick value"), ({"contract_size": 0}, "contract size"), ({"tick_size": 0}, "tick size"), ({"volume_step": 0}, "volume step"), ({"tick_value": 5.0}, "do not agree")):
            self.conn.change = change
            self.refused(self.plan(), text)
            self.refused(self.conn.open_market("XAUUSD", "BUY", 0.01, sl=3539, magic=1), text)
        self.conn.change = {}
        self.conn.margin_for = lambda *a: None
        self.refused(self.plan(), "did not calculate the margin")
        self.conn.money = lambda *a: None
        self.refused(self.plan(), "did not calculate the loss")

    def test_market_that_the_broker_does_not_let_you_trade(self):
        self.conn.tradable = lambda symbol: symbol != "US30"
        self.refused(self.plan("US30", 100.0), "does not allow new trades in US30")
        self.refused(self.conn.open_market("US30", "BUY", 0.1, sl=50300.0, magic=1), "does not allow new trades in US30")
        self.assertTrue(self.plan("USTEC", 80.0)["ok"])

    def test_a_group_shares_one_risk(self):
        d = self.plan("XAUUSD", 2.5, count=3)
        self.assertEqual((d["count"], d["lot"]), (3, 0.03))
        self.assertLessEqual(d["risk"], 25)

    def test_fixed_lot_is_checked_and_never_changed(self):
        self.risk.update({"fixed_on": True, "fixed_lot": 0.2})
        self.assertEqual(self.plan("XAUUSD", 2.5)["lot"], 0.2)      # 50 = the maximum of 0.5%
        self.refused(self.plan("XAUUSD", 2.6), "your fixed lot 0.2 would lose 52.00")


class LimitTest(Base):
    def test_all_robots_together(self):
        for symbol, away, magic in (("XAUUSD", 2.5, 1), ("EURUSD", 0.0025, 3), ("US30", 125.0, 5)):
            self.assertTrue(self.send(symbol, away, magic=magic)["ok"])
        s = self.risk.status(self.conn)
        self.assertEqual((s["positions"], set(s["robots"])), (3, {"classic", "ai", "copy"}))
        self.assertAlmostEqual(s["risk"], 75, places=1)
        self.refused(self.plan("GBPUSD", 0.003, magic=7), "3 of 3 positions are open")
        self.refused(self.conn.open_market("GBPUSD", "BUY", 0.01, sl=1.27, magic=7), "3 of 3 positions are open")
        self.risk.update({"max_positions": 5})
        self.refused(self.plan("GBPUSD", 0.003, magic=7), "all trades together allows 0.00")
        self.refused(self.conn.open_market("GBPUSD", "BUY", 0.01, sl=1.27, magic=7), "all trades together")

    def test_exposure(self):
        self.send("XAUUSD", 2.5)
        self.assertAlmostEqual(self.risk.status(self.conn)["exposure"], 35414.6, places=0)

    def test_one_market_never_above_the_maximum_per_trade(self):
        self.risk.update({"max_positions": 4})
        self.assertTrue(self.send("XAUUSD", 2.5)["ok"])
        self.assertTrue(self.send("XAUUSD", 2.5)["ok"])
        self.refused(self.plan("XAUUSD", 2.5), "limit for this market")

    def test_an_order_can_not_go_around_the_calculation(self):
        self.refused(self.conn.open_market("XAUUSD", "BUY", 1.0, sl=3539, magic=1), "could lose 246.00")
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.015, sl=3539, magic=1), "is not possible")
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.01, sl=3539, magic=99), "does not belong")
        self.assertFalse(self.conn.positions())

    def test_real_mt5_connector_without_the_engine_sends_nothing(self):
        import mt5_connector
        from unittest import mock
        c = WebMT5Connector()
        c.connected = True
        c.symbol_info, c.tick = self.conn.symbol_info, self.conn.tick
        fake = mock.MagicMock()
        with mock.patch.object(mt5_connector, "mt5", fake):
            self.refused(c.open_market("XAUUSD", "BUY", 0.01, sl=3539), "no risk engine")
            c.guard = mock.Mock(check=lambda *a: "no")
            self.refused(c.open_market("XAUUSD", "BUY", 0.01, sl=3539), "Risk control: no")
        fake.order_send.assert_not_called()

    def test_broker_says_no(self):
        """The refusal is shown, nothing is remembered as open, and the order is not sent again with another lot."""
        import mt5_connector
        from types import SimpleNamespace
        from unittest import mock
        c = WebMT5Connector()
        c.connected = True
        for name in ("symbol_info", "tick", "account", "positions", "history", "money", "margin_for", "tradable"):
            setattr(c, name, getattr(self.conn, name))
        c.guard = self.risk
        fake = mock.MagicMock()
        fake.order_send.return_value = SimpleNamespace(retcode=10019, comment="No money")
        with mock.patch.object(mt5_connector, "mt5", fake):
            r = c.open_market("XAUUSD", "BUY", 0.01, sl=3539, magic=1)
        self.refused(r, "10019")
        self.assertEqual((fake.order_send.call_count, self.risk._sent), (1, []))

    def test_a_just_filled_order_counts_at_once(self):
        self.send("XAUUSD", 2.5)
        hidden = self.conn.positions
        self.conn.positions = lambda magic=None: []   # the broker's list is late
        self.assertEqual(self.risk.status(self.conn)["positions"], 1)
        self.conn.positions = hidden
        self.assertEqual(self.risk.status(self.conn)["positions"], 1)

    def test_daily_limit(self):
        self.send("XAUUSD", 2.5)
        p = self.conn.positions()[0]
        self.conn.close_position(p["ticket"])
        self.conn._closed[-1]["profit"] = -190.0
        self.conn._balance = 9810.0
        time.sleep(3.1)
        d = self.plan("XAUUSD", 2.5)
        self.assertEqual((d["lot"], d["limited_by"]), (0.04, "what is left of the daily loss limit"))
        self.conn._closed[-1]["profit"] = -201.0
        self.conn._balance = 9799.0
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.01, sl=3539, magic=3), "daily loss limit")
        self.conn._closed.clear()
        self.refused(self.conn.open_market("XAUUSD", "BUY", 0.01, sl=3539, magic=3), "daily loss limit")   # it stays for the day

    def test_a_trade_without_a_stop_blocks_new_ones(self):
        self.send("XAUUSD", 2.5)
        next(iter(self.conn._positions.values()))["sl"] = 0.0
        self.refused(self.conn.open_market("EURUSD", "BUY", 0.01, sl=1.06, magic=3), "has no stop loss")

    def test_your_own_trades_are_not_counted(self):
        self.conn.guard = None
        self.conn.open_market("XAUUSD", "BUY", 0.5, magic=777)
        self.conn.guard = self.risk
        self.assertEqual(self.risk.status(self.conn)["positions"], 0)
        self.assertTrue(self.send("EURUSD", 0.0025)["ok"])

    def test_stop_is_never_removed_or_widened(self):
        t = self.send("XAUUSD", 2.5)["ticket"]
        for sl in (0, 3530.0):
            self.refused(self.conn.modify_sl_tp(t, sl), "never removed")
        self.assertTrue(self.conn.modify_sl_tp(t, 3540.0)["ok"])
        self.assertTrue(widens({"side": "SELL", "sl": 10}, 11))
        self.assertFalse(widens({"side": "SELL", "sl": 10}, 9) or widens({"side": "BUY", "sl": 0}, 5))

    def test_emergency_stop_is_kept(self):
        self.risk.emergency(True)
        self.refused(self.send(lot=0.01), "emergency stop")
        self.conn.guard = self.risk = self.engine()   # after a restart
        self.refused(self.send(lot=0.01), "emergency stop")
        self.risk.emergency(False)
        self.assertTrue(self.send("XAUUSD", 2.5)["ok"])

    def test_real_money_is_off(self):
        acct = self.conn.account
        self.conn.account = lambda: {**acct(), "is_real": True}
        self.refused(self.send(lot=0.01), "real money is off")
        self.risk.update({"live": True})
        self.refused(self.send(lot=0.01), "real money is off")   # the two lines in .env are needed as well

    def test_settings(self):
        d = defaults()
        self.assertEqual([d[k] for k in ("reference", "risk_pct", "max_risk_pct", "daily_loss_pct", "portfolio_pct", "max_positions", "fixed_on", "live")], [10000, 0.25, 0.5, 2.0, 0.75, 9, False, False])
        for bad in ({"risk_pct": 0.6}, {"risk_pct": math.nan}, {"max_positions": 2.5}, {"live": "yes"}, {"other": 1}, {"portfolio_pct": 0.3}, {"risk_pct": "x"}):
            with self.assertRaises(ValueError):
                clean(d, bad)
        self.risk.update({"risk_pct": 0.1})
        self.assertEqual(self.engine().settings["risk_pct"], 0.1)
        (self.folder / "risk.json").write_text("{broken")
        self.assertEqual(self.engine().settings, defaults())


class ShortCopyTest(Base):
    def setUp(self):
        super().setUp()
        old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = str(self.folder)
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old) if old else os.environ.pop("DATA_DIR", None))
        self.conn.rates = lambda symbol, tf, n=300: [{"time": int(time.time()) - 60, "open": self.conn.at[symbol] - 1, "high": self.conn.at[symbol] + 2, "low": self.conn.at[symbol] - 3, "close": self.conn.at[symbol], "volume": 1}] * 20
        self.make()

    def make(self):
        b = self.bot = CopyRobot(self.conn, None, None, lambda ch, t: self.logs.append(t), get=lambda *a: self.fail("no internet"))
        b.chart = type("Chart", (), {"view_for": lambda s, x: {"bias": "", "confidence": 0}})()
        b.news = type("News", (), {"blackout": lambda s, x, n: "", "view_for": lambda s, x: {}})()
        b.focus = "XAUUSD"
        b.update({"magic": 5, "burst": 1})
        b.feed.marks = {"xyz:GOLD": self.conn.at["XAUUSD"]}
        b.feed.traders = {"0xa": {"id": "0xa", "name": "", "value": 1e6, "before": 1e6, "week": 1, "month": 1, "month_money": 1, "ever": 1, "won": 50, "hold": 1, "per_day": 1, "trades": 9, "positions": {}, "read": time.time()}}
        b.four_hours = lambda s: 1.0
        b.start()

    def holds(self, *rows):
        self.bot.feed.see("0xa", {f"xyz:{c}": {"coin": f"xyz:{c}", "side": side, "size": 1.0, "entry": self.conn.at["XAUUSD"], "value": 1000.0, "profit": 0.0} for c, side in rows})

    def step(self, n=2):
        for _ in range(n):
            self.conn.at["XAUUSD"] = round(self.conn.at["XAUUSD"] + 0.01, 2)
            self.bot.feed.traders["0xa"]["read"] = time.time()
            self.bot.step()

    def test_near_stop_target_and_time_limit(self):
        self.step()
        self.holds(("GOLD", "BUY"))
        self.step()
        p = self.conn.positions(5)[0]
        self.assertAlmostEqual(p["price_open"] - p["sl"], 5.0, places=1)      # the last hour was 5 high
        self.assertAlmostEqual(p["tp"] - p["price_open"], 5.0, places=1)
        self.assertEqual(p["volume"], 0.05)                                    # 25 / (5 x 100)
        self.bot.markets["XAUUSD"].basket["opened"] -= 7300
        self.step()
        self.assertFalse(self.conn.positions())

    def test_time_limit_survives_a_restart(self):
        self.step()
        self.holds(("GOLD", "BUY"))
        self.step()
        owners = self.bot.owners
        owners["XAUUSD"]["opened"] -= 7300
        self.bot._save_owners()
        held = self.bot.feed.traders
        held["0xa"]["positions"]["xyz:GOLD"]["since"] = 0.0     # after a restart the app does not know when it began
        self.make()
        self.bot.feed.traders = held
        self.step()
        self.assertFalse(self.conn.positions())

    def test_old_trade_is_not_copied_by_itself_but_by_your_click(self):
        self.bot.feed.traders["0xa"]["read"] = 0.0      # it was there before the app looked
        self.holds(("GOLD", "SELL"))
        self.step()
        self.assertIn("too old for a short trade", self.bot.rows[0]["why"])
        self.assertFalse(self.conn.positions())
        self.bot.set_options({"off": ["0xa"]})
        self.bot.stop()
        r = self.bot.take("0xa", "xyz:GOLD", "SELL")
        self.assertTrue(r["ok"])
        self.assertLessEqual(r["risk"], 25.01)
        with self.assertRaises(ValueError):
            self.bot.take("0xa", "xyz:GOLD", "SELL")
        self.holds()                                    # the trader closes, so your copy closes too, even after Stop
        self.step()
        self.assertFalse(self.conn.positions())

    def test_refusal_is_told_and_not_repeated_all_the_time(self):
        self.risk.emergency(True)
        self.step()
        self.holds(("GOLD", "BUY"))
        self.step()
        self.assertIn("emergency stop", self.bot.rows[0]["why"])
        self.assertIn("emergency stop", self.bot.rows[0]["no"])

    def test_options(self):
        for bad in ({"style": "x"}, {"hours": 0}, {"reach": 9}, {"fresh": 0}):
            with self.assertRaises(ValueError):
                self.bot.set_options(bad)


class AppTest(unittest.TestCase):
    """The whole app on made-up prices: every way to place an order."""

    def setUp(self):
        from fastapi.testclient import TestClient
        import ui_main
        folder, old = tempfile.TemporaryDirectory(), os.environ.get("DATA_DIR")
        self.addCleanup(folder.cleanup)
        os.environ["DATA_DIR"] = folder.name
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old) if old else os.environ.pop("DATA_DIR", None))
        app = ui_main.create_app(paper=True, balance=10000, offline=True)
        self.desk, self.web = app.state.desk, TestClient(app, base_url="http://127.0.0.1")
        self.desk.set_risk({"max_positions": 3})
        self.t = self.desk.conn.tick("XAUUSD")["ask"]

    def order(self, **more):
        return self.web.post("/api/order", json={"symbol": "XAUUSD", "side": "BUY", "sl": self.t - 5, "tp": self.t + 5, "bot": "classic", **more})

    def test_every_connector_has_the_engine(self):
        d = self.desk
        self.assertTrue(all(c.guard is d.risk for c in (d.real, d.paper, d.champions.paper, d.robot.conn, d.nova.conn, d.copy.conn, d.champions.conn)))
        self.assertEqual({(b.s.lot_mode, b.s.risk_pct, b.s.daily_loss_pct) for b in d.bots.values()}, {("risk", 0.25, 2.0)})

    def test_no_order_is_sent_outside_the_connectors(self):
        """order_send exists once in the project, and only behind open_market, close and change of a stop."""
        here = Path(__file__).resolve().parent
        found = {p.name: p.read_text(encoding="utf-8").count("order_send(") for p in here.glob("*.py") if p.name != Path(__file__).name}
        self.assertEqual({k: v for k, v in found.items() if v}, {"mt5_connector.py": 1})

    def test_manual_order_gets_the_calculated_lot(self):
        r = self.order(lot=50)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertLessEqual(r.json()["risk"], 25)
        self.assertLessEqual(r.json()["volume"], 0.05)
        self.assertIn("stop loss is missing", self.order(sl=0).json()["detail"])
        self.assertEqual(self.order(sl=self.t + 5).status_code, 400)

    def test_preview_equals_the_order(self):
        p = self.web.post("/api/risk/preview", json={"symbol": "XAUUSD", "side": "BUY", "sl": self.t - 5, "tp": self.t + 5}).json()
        self.assertTrue(p["ok"])
        self.assertEqual(self.order().json()["volume"], p["lot"])

    def test_all_dashboards_share_the_three_positions(self):
        for bot, symbol in (("classic", "XAUUSD"), ("ai", "EURUSD"), ("copy", "NVDA")):
            t = self.desk.conn.tick(symbol)["ask"]
            r = self.web.post("/api/order", json={"symbol": symbol, "side": "BUY", "sl": t * 0.998, "bot": bot})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("3 of 3 positions", self.order(bot="champions").json()["detail"])
        self.assertEqual(self.web.post("/api/test-order", json={"bot": "classic"}).status_code, 400)

    def test_panic_stops_everything_until_released(self):
        self.assertEqual(self.web.post("/api/robot", json={"action": "panic"}).status_code, 200)
        self.assertIn("emergency stop", self.order().json()["detail"])
        for bot in ("classic", "ai", "copy", "champions"):
            self.assertIn("emergency stop", self.web.post("/api/robot", json={"action": "start", "bot": bot}).json()["detail"])
        self.web.post("/api/risk/stop", json={"on": False})
        self.assertEqual(self.order().status_code, 200)

    def test_settings_page(self):
        w = self.web
        self.assertEqual(w.post("/api/risk", json={"changes": {"live": True}}).status_code, 428)
        self.assertEqual(w.post("/api/risk", json={"changes": {"risk_pct": 9}}).status_code, 400)
        self.assertEqual(w.post("/api/risk", json={"changes": {"risk_pct": 0.1, "max_positions": 2}}).status_code, 200)
        self.assertEqual({b.s.risk_pct for b in self.desk.bots.values()}, {0.1})
        w.post("/api/champions/options", json={"max_total": 2})      # saving its own settings must not bring back an own risk
        w.post("/api/settings", json={"lot_mode": "fixed", "risk_pct": 5})
        self.assertEqual({(b.s.lot_mode, b.s.risk_pct) for b in self.desk.bots.values()}, {("risk", 0.1)})

    def test_live_stream_part(self):
        self.order()
        v = self.desk._build()["risk"]
        self.assertEqual(v["main"]["positions"], 1)
        self.assertEqual(set(v["next"]), {"classic", "ai", "copy", "champions"})
        self.assertIsNotNone(v["champions"])

    def test_first_robot_uses_the_engine(self):
        d = self.desk
        d.robot.start()
        m = d.robot.markets["XAUUSD"]
        m.see(d.conn.tick("XAUUSD"))
        d.robot._refresh_trend(m)
        self.assertGreaterEqual(d.robot._enter(m, "BUY", "x", "test", 3), 1)
        self.assertLessEqual(m.basket["risk"], 25.5)
        self.assertGreater(m.basket["risk"], 3)
        self.assertGreaterEqual(m.basket["target"], 1.0)
        self.assertTrue(d.conn.positions(d.robot.s.magic)[0]["tp"])     # the target is at the broker too

    def test_all_four_robots_open_a_group_and_share_one_risk(self):
        d = self.desk
        d.conn._balance = d.champions.paper._balance = 100000.0
        self.assertEqual(d.set_risk({"max_positions": 9})["group"], 3)
        self.assertEqual({k: b.s.burst for k, b in d.bots.items()}, dict.fromkeys(d.bots, 3))
        for bot, symbol in (("classic", "XAUUSD"), ("ai", "EURUSD"), ("copy", "GBPUSD"), ("champions", "XAUUSD")):
            with self.subTest(bot=bot):
                b = d.bots[bot]
                m = b.markets.setdefault(symbol, Market(symbol))
                m.info = b.conn.symbol_info(symbol)
                m.see(b.conn.tick(symbol))
                b._refresh_trend(m)
                price, way = m.tick["ask"], m.tick["ask"] * 0.002
                plan = None if bot == "classic" else {"sl": round(price - way, m.info["digits"]), "tp": round(price + way, m.info["digits"]), "hold": 60}
                self.assertEqual(b._enter(m, "BUY", "x", "test", 9, plan), 3)
                self.assertLessEqual(m.basket["risk"], 255)
        self.assertEqual(d.risk.status(d.conn)["positions"], 9)
        self.assertLessEqual(d.risk.status(d.conn)["risk"], 755)
        for b in d.bots.values():                       # the whole group leaves together at its time limit
            for m in b.markets.values():
                if m.basket:
                    m.basket["opened"] -= 9999
            b.step()
            self.assertFalse(b.conn.positions(b.s.magic))

    def test_nova_group_shares_the_risk(self):
        d = self.desk
        m = d.nova.markets["XAUUSD"]
        m.see(d.conn.tick("XAUUSD"))
        m.info = d.conn.symbol_info("XAUUSD")
        n = d.nova._enter(m, "SELL", "AI plan", "test", 3, {"sl": round(m.tick["bid"] + 3, 2), "tp": round(m.tick["bid"] - 6, 2), "hold": 60})
        self.assertEqual(n, 3)
        self.assertLessEqual(m.basket["risk"], 25.5)


if __name__ == "__main__":
    unittest.main()
