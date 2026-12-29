"""Robot and backtest checks on a controlled market. Run: python test_robot.py"""
import os
import time
import unittest

import numpy as np

from agents import clean_views, currencies_of
from backtest import Series, replay
from feeds import PaperConnector, find_symbols, same_symbol
from robot_engine import Robot
from strategy import Settings, plan_orders

MAGIC = Settings.magic


class FakeAgent:
    def __init__(self, bias="NEUTRAL", confidence=0):
        self.view, self.event = {"bias": bias, "confidence": confidence}, ""

    def view_for(self, symbol):
        return self.view

    def blackout(self, symbol, minutes):
        return self.event


# short trades and a wide spread limit, so the made-up test prices reach every kind of exit
QUICK = {"max_spread_pct": 15, "sl_atr": 1.5, "tp_ratio": 0.3, "max_hold_sec": 60, "nonstop": 0}


class ScalperTest(unittest.TestCase):
    SYMBOLS = ["XAUUSD"]

    def setUp(self):
        self.conn = PaperConnector(balance=10000, seed=1)
        self.conn.connect()
        for name in self.SYMBOLS:  # prices move only when the test says so
            self.conn._series_for(name).advance = lambda: False
        self.chart, self.news, self.logs = FakeAgent(), FakeAgent(), []
        self.bot = Robot(self.conn, self.chart, self.news, lambda c, t: self.logs.append((c, t)))
        self.bot.set_markets(self.SYMBOLS)
        self.bot.focus = "XAUUSD"
        self.bot.update({"lot_mode": "risk", "risk_pct": 0.5, "burst": 6, "max_total": 18, **QUICK})
        self.bot.start()
        self.bot.first = 0.0  # the first order has its own tests below
        for m in self.bot.markets.values():
            self.steady(m)

    def steady(self, m):
        """Fixed uptrend and volatility, so results do not depend on random candles."""
        m.info, m.trend, m.atr, m.trend_time = self.conn.symbol_info(m.symbol), 1, 1.0, time.time() + 9999

    @property
    def gold(self):
        return self.bot.markets["XAUUSD"]

    def move(self, delta, steps=4, symbol="XAUUSD"):
        for _ in range(steps):
            self.conn._series_for(symbol)._price += delta / steps
            self.bot.step()

    def open(self, symbol=None):
        return [p for p in self.conn.positions(MAGIC) if symbol in (None, p["symbol"])]

    def fire(self):
        self.bot.step()
        self.move(0.5)
        self.assertTrue(self.open(), self.gold.gates)

    def blocked(self, gate, delta=0.5):
        self.bot.step()
        self.move(delta)
        self.assertFalse(self.open())
        self.assertFalse(next(g for g in self.gold.gates if g["name"] == gate)["ok"], self.gold.gates)

    def test_burst_has_stops_and_respects_risk(self):
        self.fire()
        rows = self.open()
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(p["side"] == "BUY" and 0 < p["sl"] < p["price_open"] for p in rows))
        self.assertLessEqual(sum((p["price_open"] - p["sl"]) * 100 * p["volume"] for p in rows), 10000 * 0.005 * 1.05)

    def test_sells_in_a_downtrend(self):
        self.gold.trend = -1
        self.bot.step()
        self.move(-0.5)
        self.assertTrue(self.open() and all(p["side"] == "SELL" and p["sl"] > p["price_open"] for p in self.open()))

    def test_profit_target(self):
        self.fire()
        self.move(3)
        self.assertEqual(self.bot.stats["wins"], 1)
        self.assertGreater(self.bot.stats["net"], 0)

    def test_stop_loss_never_raises_the_lot(self):
        self.fire()
        volume = sum(p["volume"] for p in self.open())
        self.move(-20)
        self.assertEqual((self.open(), self.bot.stats["losses"]), ([], 1))
        self.gold.cooldown_until = 0
        self.gold.ticks.clear()
        self.fire()
        self.assertLessEqual(sum(p["volume"] for p in self.open()), volume)

    def test_time_limit_also_after_stop(self):
        self.fire()
        self.bot.stop()
        self.gold.basket["opened"] -= 100
        self.bot.step()
        self.assertFalse(self.open())

    def test_ai_veto(self):
        self.chart.view = {"bias": "SELL", "confidence": 80}
        self.blocked("TREND")

    def test_careful_mode_needs_ai(self):
        self.bot.update({"mode": "careful"})
        self.blocked("TREND")

    def test_news_event(self):
        self.news.event = "USD CPI"
        self.blocked("NEWS")

    def test_opposing_news(self):
        self.news.view = {"bias": "SELL", "confidence": 90}
        self.blocked("NEWS")

    def test_wide_spread(self):
        self.conn._series_for("XAUUSD").spread_points = 500.0
        self.blocked("SPREAD")

    def test_move_against_trend(self):
        self.blocked("MOMENTUM", -0.5)

    def test_frozen_price(self):
        self.bot.step()
        self.bot.step()
        self.assertFalse(self.gold.gates[0]["ok"])

    def test_broker_blocks_trading(self):
        self.gold.tradable = False
        self.blocked("MARKET")

    def test_daily_loss_locks(self):
        self.fire()
        self.conn._balance -= 400
        self.bot.step()
        self.assertEqual((self.open(), self.bot.state), ([], "LOCKED"))
        with self.assertRaises(ValueError):
            self.bot.start()

    def test_keeps_trading_after_losses_by_default(self):
        self.bot.step()
        m = self.bot.markets["XAUUSD"]
        for ticket in range(8):  # eight finished baskets, all lost
            m.basket = {"side": "BUY", "tickets": [ticket], "opened": time.time(), "risk": 1.0, "target": 0.3}
            deal = {"ticket": ticket, "profit": -1.0, "side": "BUY", "volume": 0.01, "symbol": "XAUUSD", "price_close": 1.0}
            self.conn.history = lambda hours, d=deal: [d]
            self.bot._settle(m)
        self.assertEqual(self.bot.stats["losses"], 8)
        self.assertEqual(self.bot.pause_until, 0.0)

    def test_losing_streak_pauses(self):
        self.bot.s.max_losses, self.bot.s.pause_min = 1, 10
        self.fire()
        self.move(-20)
        self.assertGreater(self.bot.pause_until, time.time())

    def test_tiny_account_refused(self):
        self.conn._balance = self.bot.day["equity"] = 50.0
        self.bot.step()
        self.move(0.5)
        self.assertFalse(self.open())
        self.assertTrue(any("entry skipped" in t for _, t in self.logs))

    def test_account_change_stops(self):
        self.bot.login = 1
        self.bot.step()
        self.assertFalse(self.bot.running)

    def test_bad_settings_change_nothing(self):
        for bad in ({"burst": 2, "risk_pct": 50}, {"burst": float("nan")}, {"mode": "x"}, {"other": 1}, {"lot": "abc"}):
            with self.assertRaises(ValueError):
                self.bot.update(bad)
        self.assertEqual((self.bot.s.burst, self.bot.s.risk_pct), (6, 0.5))

    def test_trades_from_before_a_restart_are_managed(self):
        self.fire()
        self.bot.set_markets(["XAUUSD"])
        self.bot.markets.clear()
        self.bot.step()
        self.assertEqual(len(self.gold.basket["tickets"]), 6)


    # ---- added with the any-symbol version
    def restart(self, **settings):
        self.bot.stop()
        self.bot.update({"lot_mode": "fixed", "burst": 1, "max_total": 1, **settings})
        self.bot.step()
        self.move(0.02)
        self.bot.start()
        self.bot.step()

    def test_first_order_comes_right_after_start(self):
        self.restart()
        self.assertEqual([(p["symbol"], p["volume"]) for p in self.open()], [("XAUUSD", 0.01)])
        names = [s["name"] for s in self.bot.stages]
        self.assertEqual(names[-5:], ["SIGNAL FOUND", "OPENING", "OPEN", "MANAGING"][-5:] if len(names) < 5 else [names[-5], "SIGNAL FOUND", "OPENING", "OPEN", "MANAGING"])

    def test_first_order_waits_for_the_spread(self):
        series = self.conn._series_for("XAUUSD")
        normal, series.spread_points = series.spread_points, 500.0
        self.restart(scope="single")
        self.assertFalse(self.open())
        self.assertIn("XAUUSD spread", self.bot.problem["text"])
        series.spread_points = normal
        self.move(0.02)
        self.assertEqual(len(self.open()), 1)
        self.assertIsNone(self.bot.problem)

    def test_first_order_waits_until_the_market_opens(self):
        self.bot.stop()
        self.bot.update({"lot_mode": "fixed", "burst": 1, "max_total": 1})
        for m in self.bot.markets.values():
            m.changed = 0.0  # closed: no new price
        self.bot.start()
        self.bot.first = time.time() - 3600  # Start was pressed long ago
        self.bot.step()
        self.assertFalse(self.open())
        self.assertGreater(self.bot.first, time.time())
        self.move(0.02)  # the market opens
        self.assertEqual(len(self.open()), 1)

    def test_no_first_order_without_a_reason_shown(self):
        self.gold.tradable = False
        for m in self.bot.markets.values():
            m.tradable = False
        self.restart()
        self.assertFalse(self.open())
        self.assertIn("broker blocks trading", self.bot.problem["text"])

    def test_points_and_trailing_stop(self):
        self.restart(tp_points=500, sl_points=200, trail_points=100)
        p = self.open()[0]
        self.assertAlmostEqual(p["price_open"] - p["sl"], 2.0, places=2)
        self.assertAlmostEqual(p["tp"] - p["price_open"], 5.0, places=2)
        self.move(2.5)
        self.assertGreater(self.open()[0]["sl"], p["price_open"])
        self.move(-3)
        self.assertFalse(self.open())
        self.assertEqual(self.bot.context[p["ticket"]]["exit"], "trailing stop")
        self.assertGreater(self.bot.stats["net"], 0)

    def test_take_profit_at_broker(self):
        self.restart(tp_points=100, sl_points=500)
        ticket = self.open()[0]["ticket"]
        self.move(1.6)
        self.assertEqual(self.bot.context[ticket]["exit"], "take profit")

    def test_total_position_limit(self):
        self.restart(burst=3, max_total=2)
        self.assertEqual(len(self.open()), 2)

    def test_max_spread_points(self):
        self.bot.update({"max_spread_points": 5})
        self.blocked("SPREAD")

    def test_only_robot_trades_are_closed(self):
        mine = self.conn.open_market("XAUUSD", "BUY", 0.01, magic=0)["ticket"]
        self.fire()
        self.bot.close_all("emergency")
        self.assertEqual([p["ticket"] for p in self.conn.positions()], [mine])

    def test_rejected_order_shows_the_error(self):
        self.conn.open_market = lambda *a, **k: {"ok": False, "error": "MT5 error 10018: Market closed"}
        self.restart()
        self.assertIn("10018", self.bot.problem["text"])


class SignalTest(ScalperTest):
    """Ranked signals for manual orders. Runs its own checks only."""

    SYMBOLS = ["XAUUSD", "EURUSD", "US30", "USDJPY"]

    def test_levels_and_order(self):
        self.bot.step()
        view = {"bias": "BUY", "confidence": 80, "reason": "", "source": "", "time": 0}
        for name, trend in zip(self.SYMBOLS, (1, -1, 1, -1)):
            self.bot.markets[name].trend = trend
        self.chart.view_for = lambda symbol: view
        rows = self.bot.signals()
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["percent"] for r in rows], sorted((r["percent"] for r in rows), reverse=True))
        for r in rows:
            self.assertTrue(0 < r["percent"] <= 100)
            low, high = (r["sl"], r["tp"]) if r["side"] == "BUY" else (r["tp"], r["sl"])
            self.assertTrue(low < r["entry"] < high, r)
        by = {r["symbol"]: r for r in rows}
        self.assertEqual(by["XAUUSD"]["side"], "BUY")
        self.assertIn("H1/M15 chart", by["EURUSD"]["against"])
        self.assertGreater(by["XAUUSD"]["percent"], by["EURUSD"]["percent"])
        self.assertFalse(self.conn.positions(), "a signal must never open a trade")


for _name in dir(ScalperTest):  # the inherited checks already run in the two classes around it
    if _name.startswith("test_"):
        setattr(SignalTest, _name, None)


class ManyMarketsTest(ScalperTest):
    SYMBOLS = ["XAUUSD", "EURUSD", "US30", "USDJPY"]

    def test_limit_on_open_markets(self):
        self.bot.s.max_total = 12
        self.bot.step()
        for _ in range(4):
            for name in self.SYMBOLS:
                m, series = self.bot.markets[name], self.conn._series_for(name)
                m.atr = series.point * series.spread_points * 10
                series._price += m.atr * 0.2
            self.bot.step()
        self.assertEqual(len({p["symbol"] for p in self.open()}), 2)
        acct = self.conn.account()
        self.assertGreaterEqual(acct["margin_level"], 390)


    def test_single_scope_trades_only_the_chart_symbol(self):
        self.bot.update({"scope": "single"})
        self.bot.focus = "EURUSD"
        self.bot.step()
        self.move(0.5)
        self.assertFalse(self.open("XAUUSD"))


class NonstopTest(ScalperTest):
    """Group after group on practice accounts."""
    def begin(self, **more):
        self.chart.view = {"bias": "BUY", "confidence": 70}
        self.bot.update({"nonstop": 1, "burst": 3, "max_total": 9, "cooldown_sec": 0, "momentum_atr": 3, "quick_profit": 0, **more})
        self.bot.step()
        self.move(0.02, 1)   # a market counts as live once its price has moved

    def test_opens_a_group_without_a_speed_signal(self):
        self.begin()
        self.assertEqual(len(self.open()), 3)

    def test_winning_group_gets_one_second_group_and_all_close_together(self):
        self.begin()
        b = self.gold.basket
        lots, way = {p["volume"] for p in self.open()}, abs(b["levels"][1] - b["fill"])
        self.bot.next_group = 0
        self.move(way * 0.45)
        self.assertEqual(len(self.open()), 6)
        self.assertLessEqual(max(p["volume"] for p in self.open()), max(lots))
        self.bot.next_group = 0
        self.bot.step()
        self.assertEqual(len(self.open()), 6)
        self.bot.next_group = time.time() + 99
        self.move(way)
        self.assertEqual((self.open(), self.bot.stats["wins"]), ([], 1))
        self.assertGreater(self.bot.stats["net"], 0)
        self.bot.next_group = 0
        self.bot.step()
        self.assertEqual(len(self.open()), 3)   # the next group follows

    def test_fast_exit_takes_a_small_profit_of_the_whole_group(self):
        self.begin(quick_profit=0.3)
        b = self.gold.basket
        self.assertAlmostEqual(b["candle"] * self.bot.s.sl_atr, b["risk"], delta=b["risk"] * 0.05)
        self.bot.next_group = time.time() + 99
        self.move(0.2, 1)
        self.assertEqual(len(self.open()), 3)    # not enough yet: the spread is not even paid
        self.move(0.6, 1)
        self.assertEqual((self.open(), self.bot.stats["wins"]), ([], 1))
        self.assertGreater(self.bot.stats["net"], 0)
        self.bot.next_group = 0
        self.gold.cooldown_until = 0
        self.bot.step()
        self.assertEqual(len(self.open()), 3)    # and the next group follows

    def test_fast_exit_cuts_a_loss_before_the_stop(self):
        self.begin(quick_profit=0.3, quick_loss=3, sl_atr=6)
        risk, lot = self.gold.basket["risk"], self.open()[0]["volume"]
        self.bot.next_group = time.time() + 99
        self.move(-3.2, 16)
        self.assertEqual((self.open(), self.bot.stats["losses"]), ([], 1))
        self.assertLess(-self.bot.stats["net"], risk * 0.75)
        self.bot.next_group = self.gold.cooldown_until = 0
        self.bot.step()
        self.assertLessEqual(max([p["volume"] for p in self.open()] or [0]), lot)   # never a larger lot after a loss

    def test_fast_exit_has_its_own_time_limit_and_survives_a_restart(self):
        self.begin(quick_profit=0.3)
        self.bot.next_group = time.time() + 99
        self.gold.basket = None                  # as after a restart: the trades are found again
        self.bot.step()
        self.assertGreater(self.gold.basket["candle"], 0)
        self.gold.basket["opened"] -= 901
        self.bot.step()
        self.assertFalse(self.open())

    def test_no_fast_exit_with_real_money(self):
        self.begin(quick_profit=0.3)
        account = self.conn.account
        self.conn.account = lambda: {**account(), "is_real": True}
        self.gold.basket = None
        self.bot.step()
        self.assertNotIn("candle", self.gold.basket)

    def test_weak_agreement_opens_nothing(self):
        self.begin()
        self.bot.close_all("test")
        self.bot.step()
        self.chart.view, self.bot.next_group = {"bias": "NEUTRAL", "confidence": 0}, 0
        self.bot.step()
        self.assertFalse(self.open())

    def test_losing_group_never_grows(self):
        self.begin()
        self.bot.next_group = 0
        self.move(-0.4)
        self.assertEqual(len(self.open()), 3)

    def test_wide_spread_news_and_real_money_stop_it(self):
        self.gold.atr = 0.1
        self.begin()
        self.assertFalse(self.open())
        self.gold.atr, self.news.event = 1.0, "CPI"
        self.bot.step()
        self.assertFalse(self.open())
        self.news.event = ""
        account = self.conn.account
        self.conn.account = lambda: {**account(), "is_real": True}
        self.bot.step()
        self.assertFalse(self.open())

    def test_closed_market_is_not_shown_as_closing(self):
        self.begin()
        close, self.conn.close_position = self.conn.close_position, lambda ticket, reason="": {"ok": False, "error": "Market closed (10018)"}
        self.gold.basket["opened"] -= 9999
        self.bot.step()
        self.bot.stop()
        for _ in range(3):
            self.bot.retry.clear()
            self.bot.step()
        self.assertEqual(self.bot.state, "IDLE")
        self.assertIn("OFF", self.bot.detail)
        self.conn.close_position = close
        self.bot.retry.clear()
        self.bot.step()
        self.assertFalse(self.open())


class SymbolTest(unittest.TestCase):
    def test_suffixes(self):
        for name in ("XAUUSDm", "XAUUSD.a", "XAUUSD", "#XAUUSD", "XAUUSDpro", "XAUUSD-ecn"):
            self.assertTrue(same_symbol("XAUUSD", name), name)
        self.assertFalse(same_symbol("AAPL", "AAPLW"))
        self.assertFalse(same_symbol("BTC", "BTCUSD"))

    def test_search(self):
        catalog = [{"name": n, "description": d, "group": "", "tradable": True} for n, d in
                   (("USTEC", "Nasdaq 100"), ("TSLA.r", "Tesla Inc"), ("RELIANCE", "Reliance Industries"), ("EURUSDm", "Euro"))]
        self.assertEqual([find_symbols(catalog, q)[0]["name"] for q in ("NAS100", "tesla", "relian", "eurusd")], ["USTEC", "TSLA.r", "RELIANCE", "EURUSDm"])


class RulesTest(unittest.TestCase):
    def test_fixed_lot(self):
        s = Settings(lot=0.01, burst=3, max_total=3)
        self.assertEqual(plan_orders(s, 10000, 0, 100, 500, 0.01, 0.01, 100), (3, 0.01, ""))
        self.assertEqual(plan_orders(s, 10000, 0, 10, 50, 1.0, 1.0, 100)[1], 1.0)  # stocks with a 1-lot minimum
        self.assertIn("daily limit", plan_orders(s, 1000, 0, 5000, 10, 0.01, 0.01, 100)[2])
        self.assertIn("margin", plan_orders(s, 100, 0, 1, 90000, 0.01, 0.01, 100)[2])

    def test_margin_limits_the_lot(self):
        count, lot, problem = plan_orders(Settings(lot_mode="risk", burst=6, max_total=18), 10000, 0, loss_per_lot=10, margin_per_lot=1000, step=0.01, low=0.01, high=100)
        self.assertEqual(problem, "")
        self.assertLessEqual(count * lot * 1000, 10000 / 4 / 3 + 1)

    def test_ai_answers_are_checked(self):
        rows = {"markets": [{"symbol": "EURUSD", "bias": "buy", "confidence": 250}, {"symbol": "HACK", "bias": "BUY", "confidence": 9},
                            {"symbol": "XAUUSD", "bias": "MOON", "confidence": 9}, "x", {"symbol": "XAUUSD", "bias": "SELL", "confidence": "?"}]}
        out = clean_views(rows, ["EURUSD", "XAUUSD"], "test")
        self.assertEqual({k: (v["bias"], v["confidence"]) for k, v in out.items()}, {"EURUSD": ("BUY", 100)})
        self.assertEqual(clean_views({"markets": None}, ["EURUSD"], "test"), {})

    def test_calendar_currencies(self):
        self.assertEqual(currencies_of("EURGBPm"), {"EUR", "GBP"})
        self.assertEqual((currencies_of("US30"), currencies_of("DE40"), currencies_of("XAUUSD")), ({"USD"}, {"EUR"}, {"USD"}))


class BacktestTest(unittest.TestCase):
    """A hand-made market where the right answer is known."""

    def series(self, path, s, spread=0.1):
        t0 = 1_700_000_000 // 3600 * 3600.0
        times = t0 + np.arange(len(path)) * 0.5
        bid = np.asarray(path, dtype=float)

        def bars(sec, slope):
            return [{"time": t0 - sec * (150 - i), "open": 4000 + slope * i, "close": 4000 + slope * (i + 1),
                     "high": 4000 + slope * (i + 1) + 0.2, "low": 4000 + slope * i - 0.2} for i in range(150)]
        spec = {"value": 100.0, "margin": 400.0, "step": 0.01, "low": 0.01, "high": 100.0, "min_stop": 0.02, "point": 0.01}
        return Series("TEST", s, times, bid, bid + spread, bars(60, 0.6), bars(900, 1), bars(3600, 1), spec)

    def test_rising_market_wins_and_buys(self):
        s = Settings(burst=3, **QUICK)
        r = replay([self.series(4000 + np.arange(4000) * 0.05, s)], s, 10000)
        self.assertGreater(r["baskets"], 5)
        self.assertEqual(r["win_rate"], 100.0)
        self.assertTrue(all(t["side"] == 1 for t in r["trades"]))
        self.assertAlmostEqual(r["end"], 10000 + r["net"], places=1)

    def test_jump_then_crash_loses_about_the_risk(self):
        s = Settings(lot_mode="risk", risk_pct=0.5, burst=3, **QUICK)
        path = np.concatenate([np.full(1500, 4000.0), [4001.0], np.linspace(4001, 3990, 100), np.full(500, 3990.0)])
        r = replay([self.series(path, s)], s, 10000)
        self.assertEqual((r["baskets"], r["win_rate"], [e["name"] for e in r["by_exit"]]), (1, 0, ["stop loss"]))
        t = r["trades"][0]
        self.assertLessEqual(t["exit"], t["stop"])
        self.assertLess(t["stop"], t["entry"])
        self.assertLess(t["entry"], t["target"])
        self.assertEqual(t["balance"], r["end"])
        self.assertTrue(-75 < r["net"] < -30, r["net"])

    def test_flat_market_does_not_trade(self):
        s = Settings(burst=3, **QUICK)
        self.assertEqual(replay([self.series(np.full(3000, 4000.0), s)], s, 10000)["baskets"], 0)

    def test_commission_costs_money(self):
        s = Settings(burst=3, **QUICK)
        x = self.series(4000 + np.arange(4000) * 0.05, s)
        self.assertLess(replay([x], s, 10000, 7.0)["net"], replay([x], s, 10000)["net"])

    def test_default_rules_skip_a_wide_spread_and_take_profit_early(self):
        s, path = Settings(), 4000 + np.arange(9000) * 0.05
        self.assertEqual(replay([self.series(path, s, spread=0.1)], s, 10000)["baskets"], 0)  # 10% of the M1 range
        r = replay([self.series(path, s, spread=0.02)], s, 10000)
        self.assertGreater(r["baskets"], 1)
        t = r["trades"][0]
        self.assertEqual((t["orders"], s.max_hold_sec), (1, 3600))
        self.assertAlmostEqual(t["target"] - t["entry"], (t["entry"] - t["stop"]) / 2, places=2)


class MemoryTest(unittest.TestCase):
    """Runs on a temporary built-in Qdrant with a tiny fake language model."""

    def test_save_recall_ask_and_restart(self):
        import os
        import tempfile

        import vector_db
        os.environ.update(DATA_DIR=tempfile.mkdtemp(), VECTOR_DB_PROVIDER="local")

        class Fake:
            name = "fake"

            def __init__(self, *_):
                pass

            def __call__(self, texts):
                return [[1.0 + t.lower().count(w) for w in ("tesla", "gold", "buy", "sell")] + [0.1] * 380 for t in texts]
        vector_db.LocalEmbedder = Fake

        def ready():
            memory = vector_db.Memory(lambda *a: None)
            memory.start()
            for _ in range(100):
                if memory.ready:
                    return memory
                time.sleep(0.1)
            self.fail(memory.error)
        memory = ready()
        for i, profit in enumerate((52.0, 30.0, -10.0)):
            for _ in range(2):  # saving twice must not count twice
                memory.save_trade({"account": "paper", "ticket": str(i), "symbol": "TSLA", "side": "BUY", "volume": 0.05, "price_open": 340.0, "price_close": 341.0,
                                   "profit": profit, "strategy": "fast momentum", "exit": "profit target", "held": 9, "name": "Tesla Inc.", "chart": ""})
        for _ in range(60):
            text = memory.recall("TSLA", "BUY", "paper")
            if text and "3 past" in text:
                break
            time.sleep(0.1)
        self.assertEqual(text, "Found 3 past TSLA BUY trades like this: 2 wins, avg +$24.00")
        answer = memory.ask("which strategy works best on Tesla?", "paper")
        self.assertIn("fast momentum, 3 trades, 2 wins", answer["answer"])
        self.assertIn("BUY TSLA (Tesla Inc.) 0.05 lot at 340.0", answer["matches"][0]["text"])
        self.assertIn("No trades", memory.ask("Tesla", "real")["answer"])
        memory.stop()
        again = ready()
        self.assertEqual(again.counts["trade_journal"], 3)
        again.stop()


class ReconnectTest(unittest.TestCase):
    def test_connects_again_only_when_mt5_is_open(self):
        from types import SimpleNamespace
        from unittest import mock

        import ui_main
        calls = []
        desk = SimpleNamespace(connecting=False, conn=SimpleNamespace(connected=True), mt5_error="",
                               real=SimpleNamespace(shutdown=lambda: calls.append("drop")), connect_mt5=lambda: calls.append("connect"))
        with mock.patch.object(ui_main, "terminal_running", return_value=True):
            ui_main.Desk.reconnect_if_lost(desk)
            self.assertEqual(calls, [])  # the link is fine
            desk.conn.connected = False
            ui_main.Desk.reconnect_if_lost(desk)
            self.assertEqual(calls, ["drop", "connect"])
        with mock.patch.object(ui_main, "terminal_running", return_value=False):
            ui_main.Desk.reconnect_if_lost(desk)
        self.assertEqual(calls, ["drop", "connect"])
        self.assertIn("closed", desk.mt5_error)


class WatchlistTest(unittest.TestCase):
    def test_list_is_complete_after_a_restart_with_an_open_trade(self):
        import threading
        from types import SimpleNamespace
        import ui_main
        from robot_engine import Market, Robot
        held = Market("HELD")
        held.basket = {"side": "BUY"}
        robot = SimpleNamespace(lock=threading.RLock(), markets={"HELD": held}, focus="XAUUSD")
        robot.set_markets = lambda names: Robot.set_markets(robot, names)
        conn = SimpleNamespace(connected=True, is_real=False, catalog=lambda: [], resolve=lambda names: names[0], select=lambda name: True, tradable=lambda name: True, algo_allowed=lambda: True)
        nothing = SimpleNamespace(refresh=lambda: None)
        desk = SimpleNamespace(connecting=False, conn=conn, real=conn, mode="mt5", robot=robot, listed=False, focus="XAUUSD", chart=nothing, news=nothing, mt5_error="", log=lambda *a: None)
        conn.connected = False  # connect_mt5 begins only without a link
        conn.connect = lambda: (True, "")
        desk.load_watchlist = lambda: ui_main.Desk.load_watchlist(desk)
        ui_main.Desk.connect_mt5(desk)
        next((x.join(5) for x in threading.enumerate() if x.name == "mt5-connect"), None)
        self.assertEqual(desk.mt5_error, "")
        self.assertGreater(len(robot.markets), 10)
        self.assertIs(robot.markets["HELD"], held)
        robot.markets = {"XAUUSD": Market("XAUUSD")}  # the user's own shorter list survives a lost connection
        ui_main.Desk.connect_mt5(desk)
        next((x.join(5) for x in threading.enumerate() if x.name == "mt5-connect"), None)
        self.assertEqual(list(robot.markets), ["XAUUSD"])


class TwoBotsTest(unittest.TestCase):
    """Each robot has its own trades and its own dashboard, and only one of them runs."""

    def setUp(self):
        import tempfile
        from unittest import mock

        import ui_main
        self.folder = tempfile.TemporaryDirectory()
        from pathlib import Path
        for target in ("ui_main.data_dir", "robot_engine.data_dir"):
            p = mock.patch(target, return_value=Path(self.folder.name))
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.folder.cleanup)
        self.desk = ui_main.Desk(paper=True, balance=10000, offline=True)

    def test_only_one_robot_runs(self):
        d = self.desk
        for bot in ("classic", "ai", "classic", "ai"):
            d.start_bot(bot)
            self.assertEqual((d.robot.running, d.nova.running), (bot != "ai", bot == "ai"))

    def test_two_starts_at_the_same_moment(self):
        import threading
        for _ in range(10):
            jobs = [threading.Thread(target=self.desk.start_bot, args=(b,)) for b in ("classic", "ai")]
            [j.start() for j in jobs]
            [j.join() for j in jobs]
            self.assertEqual(self.desk.robot.running + self.desk.nova.running, 1)

    def test_every_order_belongs_to_one_dashboard(self):
        d = self.desk
        numbers = [d.robot.s.magic, d.manual_magic(), d.nova.s.magic, d.manual_magic("ai")]
        self.assertEqual(len(set(numbers)), 4)
        self.assertEqual([d.bot_of(n) is d.nova for n in numbers], [False, False, True, True])

    def test_number_of_positions_is_checked_and_kept(self):
        import ui_main
        d = self.desk
        self.assertEqual((d.nova.s.burst, d.nova.s.max_total), (3, 6))
        for bad in (0, 11, "many", None):
            with self.assertRaises(ValueError):
                d.set_quick({"positions": bad})
        d.set_quick({"positions": 2})
        self.assertEqual((d.nova.s.burst, d.nova.s.max_total), (2, 2))
        again = ui_main.Desk(paper=True, balance=10000, offline=True)
        self.assertEqual((again.nova.quick["positions"], again.nova.s.max_total), (2, 2))


class ClosedMarketTest(unittest.TestCase):
    """A trade whose market is closed: no flood of orders, and a saved close is sent when prices move again."""

    def test_waits_and_closes_later(self):
        import tempfile
        import ui_main
        from robot_engine import market_closed
        folder, old = tempfile.TemporaryDirectory(), os.environ.get("DATA_DIR")
        self.addCleanup(folder.cleanup)
        os.environ["DATA_DIR"] = folder.name
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old) if old else os.environ.pop("DATA_DIR", None))
        desk = ui_main.Desk(paper=True, balance=10000, offline=True)
        conn, bot, really, sent = desk.conn, desk.robot, desk.conn.close_position, []
        ticket = conn.open_market("NVDA", "BUY", 0.05, sl=conn.tick("NVDA")["bid"] - 2, magic=bot.s.magic)["ticket"]
        def refuse(t, **k):
            sent.append(t)
            return {"ok": False, "error": "Market closed \u00b7 Market closed"}
        conn.close_position = refuse
        for _ in range(20):  # the robot wants out 4 times a second
            self.assertTrue(all(not r["ok"] for r in bot.close(conn.positions(), "time limit")))
        self.assertEqual(len(sent), 1)
        self.assertTrue(market_closed(bot.close_all("emergency")[0]))  # you may always try at once
        desk.close_later(conn.positions()[0])
        self.assertIn(ticket, ui_main.Desk(paper=True, balance=10000, offline=True).waiting)  # kept over a restart
        desk.close_waiting()
        self.assertEqual(len(sent), 2)  # nothing new happened, so nothing is sent
        conn.close_position = really
        desk.waiting[ticket].update(tried=time.time() - 40, tick=-1)  # new prices arrived
        desk.close_waiting()
        self.assertFalse(conn.positions())
        self.assertFalse(desk.waiting)


class PlanTest(ScalperTest):
    """The AI Trading bot: drawn plans and the trades made from them."""

    def bars(self, slope):
        out = []
        for i in range(200):
            c = 4000 + slope * (i + 18 * np.sin(i / 6))
            out.append({"time": 1_700_000_000 + i * 300, "open": c - slope, "high": c + 1, "low": c - 1, "close": c, "volume": 1})
        return out

    def test_levels_are_in_order_on_both_sides(self):
        import ai_plan
        for slope, side in ((0.5, "BUY"), (-0.5, "SELL")):
            p, way = ai_plan.build(self.bars(slope), 2), 1 if side == "BUY" else -1
            self.assertEqual((p["side"], p["source"]), (side, "rules"))
            self.assertTrue((p["entry"] - p["sl"]) * way > 0 and (p["tp"] - p["entry"]) * way > 0, p)
            self.assertGreaterEqual(p["ratio"], 1.4)
            self.assertGreaterEqual(len(p["swings"]), 3)
            self.assertEqual(p["path"][-1]["price"], p["tp"])
            kinds = [s["kind"] for s in p["swings"]]
            self.assertTrue(all(a != b for a, b in zip(kinds, kinds[1:])), kinds)

    def test_ai_levels_are_used_only_when_they_make_sense(self):
        import ai_plan
        bars, view = self.bars(0.5), None
        price, atr = bars[-1]["close"], ai_plan.build(bars, 2, view)["size"]
        good = {"side": "SELL", "entry": price, "sl": price + 4 * atr, "tp": price - 8 * atr, "confidence": 71, "summary": "x"}
        p = ai_plan.build(bars, 2, view, good, "ai")
        self.assertEqual((p["side"], p["confidence"], p["sl"], p["source"]), ("SELL", 71, round(price + 4 * atr, 2), "ai"))
        bad = ai_plan.build(bars, 2, view, {**good, "sl": price - 50}, "ai")
        self.assertGreater(bad["sl"], bad["entry"])
        for junk in ({}, {"side": "UP"}, {"side": "BUY", "confidence": "high"}, {**good, "entry": float("nan")}):
            p = ai_plan.build(bars, 2, view, junk, "ai")
            self.assertTrue(p["sl"] == p["sl"] and p["entry"] == p["entry"])

    def test_plan_status(self):
        import ai_plan
        plan = {"side": "BUY", "entry": 100.0, "sl": 98.0, "tp": 104.0, "status": "WAITING", "time": 0, "ended": 0.0}
        for price, status in ((101, "WAITING"), (100, "ACTIVE"), (103, "ACTIVE"), (104.1, "TARGET HIT"), (97, "TARGET HIT")):
            ai_plan.follow(plan, price, price, 0, 300)
            self.assertEqual(plan["status"], status)
        late = {**plan, "status": "WAITING"}
        ai_plan.follow(late, 101, 101, 41 * 300, 300)
        self.assertEqual(late["status"], "EXPIRED")

    def plan(self, away=0.0, confidence=70, style="plan", push=80, count=1):
        from types import SimpleNamespace
        price = self.conn.tick("XAUUSD")["ask"] - away
        plan = {"side": "BUY", "entry": round(price, 2), "sl": round(price - 6, 2), "tp": round(price + 9, 2), "confidence": confidence,
                "status": "WAITING", "turn": True, "traded": 0, "source": "test", "hold": 9999}
        self.flow, self.redrawn = {"now": {"buy": push, "moves": 9}, "book": None}, []
        self.bot.stop()
        self.bot.update({"lot_mode": "fixed", "burst": min(3, count), "max_total": count, "cooldown_sec": 0})
        self.bot.quick = {"style": style, "profit": 1.0, "loss": 1.5}
        self.bot.planner = SimpleNamespace(current=lambda: plan, flow=SimpleNamespace(current=lambda symbol: self.flow), learned=lambda: self.redrawn.append(1))
        self.bot.start("ai")
        self.move(0.02)
        return plan

    def test_plan_style_trades_the_drawing_once(self):
        plan = self.plan()
        self.assertEqual([(p["side"], p["sl"], p["tp"]) for p in self.open()], [("BUY", plan["sl"], plan["tp"])])
        self.move(9.5)
        self.assertFalse(self.open())
        self.assertGreater(self.bot.stats["net"], 0)
        self.move(-9)
        self.assertFalse(self.open())

    def test_plan_style_waits_for_the_entry(self):
        self.plan(away=4)
        self.assertFalse(self.open())
        self.assertIn("entry", self.bot.detail)
        self.move(-4.2)
        self.assertEqual(len(self.open()), 1)

    def test_plan_style_waits_for_a_candle_that_turns(self):
        plan = self.plan(away=4)
        plan["turn"] = False
        self.move(-4.2)
        self.assertFalse(self.open())  # the price is at the entry, but no candle has turned yet
        plan["turn"], drawn = True, plan["entry"]
        self.move(0.5)
        p = self.open()[0]
        self.assertEqual((p["sl"], p["tp"]), (plan["sl"], plan["tp"]))
        self.assertEqual((plan["entry"], plan["drawn"]), (p["price_open"], drawn))  # the chart shows the real entry

    def test_plan_style_does_not_chase_the_price(self):
        plan = self.plan(away=4)  # 4 above the entry with a stop 6 below it: too late
        self.assertFalse(self.open())
        self.assertIn("too far", next(g["text"] for g in self.bot.plan_gates if g["name"] == "ENTRY"))
        self.assertEqual(plan["traded"], 0)

    def test_fast_profit_is_the_first_choice(self):
        import robot_engine
        self.assertEqual(robot_engine.Robot(self.conn, None, None, lambda *a: None).quick["style"], "safe")

    def test_fast_profit_protects_the_trade_and_takes_half(self):
        import ai_plan
        full = ai_plan.build(self.bars(0.5), 2)
        half = ai_plan.halve(full)
        self.assertAlmostEqual(half["tp"] - full["entry"], (full["tp"] - full["entry"]) / 2, places=1)
        self.assertEqual(half["path"][-1]["price"], half["tp"])  # the drawing ends where the order ends
        way = 1 if half["side"] == "BUY" else -1  # past the near target but not yet at the entry: it still waits for the price to come back
        ai_plan.follow(half, half["tp"] + way * 0.01, half["tp"] + way * 0.01, half["time"], 60)
        self.assertEqual(half["status"], "WAITING")
        ai_plan.follow(half, full["tp"] + way * 0.01, full["tp"] + way * 0.01, half["time"], 60)
        self.assertEqual(half["status"], "MISSED")
        plan = self.plan(style="safe")
        first = self.open()[0]
        self.assertEqual(first["sl"], plan["sl"])
        self.move(2.4)
        self.assertGreaterEqual(self.open()[0]["sl"], first["price_open"])
        self.move(-3)
        self.assertFalse(self.open())
        self.assertGreater(self.bot.stats["net"], -0.5)  # the price came back, but almost nothing was lost

    def test_turn_candle(self):
        import ai_plan
        new = lambda **k: {"side": "BUY", "entry": 100.0, "sl": 98.0, "tp": 104.0, "status": "ACTIVE", "traded": 0, "ended": 0.0, **k}  # noqa: E731
        bar = lambda t, o, c: {"time": t, "open": o, "close": c}  # noqa: E731
        plan = new()
        ai_plan.confirm(plan, bar(540, 99, 101), 600, 60)
        self.assertFalse(plan["turn"])  # this candle closed before the price reached the entry
        ai_plan.confirm(plan, bar(600, 100.5, 99.5), 660, 60)
        self.assertFalse(plan["turn"])
        ai_plan.confirm(plan, bar(660, 99.6, 100.3), 720, 60)
        self.assertTrue(plan["turn"])
        ai_plan.confirm(plan, bar(720, 100.3, 99.9), 780, 60)
        self.assertFalse(plan["turn"])  # the permission ends with the next candle
        ai_plan.confirm(plan, bar(900, 100, 99.5), 960, 60)
        self.assertEqual(plan["status"], "NO TURN")
        sell = new(side="SELL", sl=102.0, tp=96.0, touched=600)
        ai_plan.confirm(sell, bar(600, 100.4, 99.7), 660, 60)
        self.assertTrue(sell["turn"])
        waiting = new(status="WAITING")
        ai_plan.confirm(waiting, bar(600, 99, 101), 660, 60)
        self.assertNotIn("turn", waiting)

    def test_bot_skips_an_unsure_plan(self):
        self.plan(confidence=45)
        self.assertFalse(self.open())

    def test_quick_style_takes_a_dollar_and_opens_again(self):
        self.plan(style="quick")
        p = self.open()[0]
        self.assertAlmostEqual(p["tp"] - p["price_open"], 1.0, places=2)
        self.assertAlmostEqual(p["price_open"] - p["sl"], 1.5, places=2)
        self.move(1.2)
        self.assertEqual(self.bot.stats["wins"], 1)
        self.assertAlmostEqual(self.bot.stats["net"], 1.0, delta=0.25)
        self.move(0.02)
        self.assertEqual(len(self.open()), 1)
        self.assertNotEqual(self.open()[0]["ticket"], p["ticket"])
        self.assertEqual((self.bot.results[-1]["flow"], self.bot.results[-1]["side"]), (80, "BUY"))

    def test_several_positions_in_groups_like_a_basket(self):
        self.plan(style="quick", count=6)
        self.assertEqual(len(self.open()), 3)  # the first group opens together
        self.gold.basket["last"] -= 60
        self.move(-0.4)
        self.assertEqual(len(self.open()), 3)  # losing: nothing is added
        self.assertIn("winning", next(g["text"] for g in self.bot.plan_gates if g["name"] == "SLOT"))
        self.move(0.7)
        self.assertEqual(len(self.open()), 6)  # winning: the second group
        self.assertEqual({p["side"] for p in self.open()}, {"BUY"})
        self.gold.basket["last"] -= 60
        self.move(0.1)
        self.assertEqual(len(self.open()), 6)  # never more than chosen
        self.assertTrue(all(p["sl"] and p["tp"] for p in self.open()))
        while len(self.open()) == 6:  # until the first group reaches its target
            self.move(0.05, steps=1)
        self.assertEqual(len(self.open()), 3)
        self.assertEqual(sum("take profit" in t for c, t in self.logs if c == "CLOSE"), 3)
        self.assertEqual(self.bot.stats["baskets"], 0)
        self.gold.basket["last"] -= 60
        self.bot.step()
        self.assertEqual(len(self.open()), 3)  # closed ones are not refilled inside the same basket
        self.flow["now"]["buy"] = 40  # no new basket after this one
        self.move(0.6)
        self.assertFalse(self.open())
        self.assertEqual((self.bot.stats["baskets"], self.bot.stats["wins"]), (1, 1))
        self.assertAlmostEqual(self.bot.stats["net"], 6.0, delta=1.0)

    def test_a_large_target_is_not_blocked_by_the_plan_and_gets_more_time(self):
        self.plan(style="quick")
        self.flow["now"]["buy"] = 40
        self.gold.basket["hold"] = 0
        self.move(0.02)
        self.assertFalse(self.open())
        self.flow["now"]["buy"] = 80
        self.bot.quick = {**self.bot.quick, "profit": 12.0, "loss": 12.0}  # the drawn target is only 9 away
        self.move(0.02)
        p = self.open()[0]
        self.assertAlmostEqual(p["tp"] - p["price_open"], 12.0, places=2)
        self.assertEqual(self.gold.basket["hold"], 7200)

    def test_a_group_is_not_added_without_the_order_flow_or_too_soon(self):
        self.plan(style="quick", count=6)
        self.move(0.3)
        self.assertEqual(len(self.open()), 3)  # too soon
        self.gold.basket["last"] -= 60
        self.flow["now"]["buy"] = 50
        self.move(0.1)
        self.assertEqual(len(self.open()), 3)

    def test_plan_style_with_several_positions(self):
        plan = self.plan(count=4)
        self.assertEqual({(p["sl"], p["tp"]) for p in self.open()}, {(plan["sl"], plan["tp"])})
        self.assertEqual(len(self.open()), 3)
        self.gold.basket["last"] -= 60
        self.move(0.3)
        self.assertEqual(len(self.open()), 4)
        self.move(-8)
        self.assertFalse(self.open())
        self.assertEqual(self.bot.stats["losses"], 1)
        self.move(0.1)
        self.assertFalse(self.open())

    def test_quick_style_needs_the_order_flow(self):
        self.plan(style="quick", push=50)
        self.assertFalse(self.open())
        self.assertFalse(next(g for g in self.bot.plan_gates if g["name"] == "FLOW")["ok"])
        self.flow["now"]["buy"] = 58
        self.move(0.02)
        self.assertEqual(len(self.open()), 1)

    def test_it_asks_for_more_after_losses_and_draws_again(self):
        self.plan(style="quick")
        self.move(-2)
        self.assertEqual(self.bot.losses_in_row, 1)
        self.move(0.02)
        self.flow["now"]["buy"] = 60
        self.move(-2)
        self.assertEqual((self.bot.losses_in_row, self.redrawn), (2, [1]))
        self.move(0.02)
        self.assertFalse(self.open())  # 65% is needed now

    def test_order_flow_numbers(self):
        import order_flow
        t, p = np.arange(100.0), 100 + np.arange(100) * 0.1
        self.assertEqual(order_flow.pressure(t, p, 30)["buy"], 100)
        self.assertEqual(order_flow.pressure(t, -p, 30)["buy"], 0)
        self.assertEqual(order_flow.pressure(t[:1], p[:1], 30), {"buy": 50, "moves": 0})
        self.assertGreater(order_flow.per_minute(t, p)[-1], 0)
        book = order_flow.balance([{"side": "BUY", "price": 9, "size": 30}, {"side": "BUY", "price": 8, "size": 45}, {"side": "SELL", "price": 10, "size": 25}])
        self.assertEqual((book["buy"], book["big_buy"]["size"], book["bids"][0]["price"]), (75, 45, 9))
        self.assertIsNone(order_flow.balance([]))

    def test_price_changes_show_who_pushed(self):
        import order_flow
        t, mid = np.arange(5.0), np.array([10.0, 10.1, 10.1, 10.0, 10.3])
        rows = order_flow.last_changes(t, mid, mid - 0.1, mid + 0.1)
        self.assertEqual([(r["time"], r["side"]) for r in rows], [(4.0, "BUY"), (3.0, "SELL"), (1.0, "BUY")])

    def test_the_ai_gets_the_order_flow_after_every_start(self):
        from types import SimpleNamespace
        import ai_plan
        asked = []
        llm = SimpleNamespace(providers={"x": 1}, ask=lambda prefer, system, payload: (asked.append(payload) or {"side": "BUY", "confidence": 70, "entry": 1, "sl": 1, "tp": 1}, "test model"))
        flow = SimpleNamespace(current=lambda s: {"now": {"buy": 61}, "short": {"buy": 62}, "hour": {"buy": 63}, "book": None})
        self.bot.focus = "XAUUSD"
        planner = ai_plan.Planner(llm, lambda *a: None, self.bot, flow, lambda: "paper")
        self.bot.start("ai")
        for n in (1, 2):
            planner.clear()
            planner.work()
            self.assertEqual((len(asked), planner.current()["source"]), (n, "test model"))
        self.assertEqual(asked[0]["order_flow_buy_percent"], {"now": 61, "short": 62, "hour": 63})
        self.assertEqual(planner.sent[planner.key]["answer"]["side"], "BUY")

    def test_no_indicators_in_the_ai_bot(self):
        import ai_plan
        import order_flow
        for module in (ai_plan, order_flow):
            names = set(vars(module))
            self.assertFalse(names & {"ema_series", "rsi_series", "atr_series", "trend_scores", "m1_trend", "higher_view"})


for _name in dir(ScalperTest):
    if _name.startswith("test_"):
        setattr(PlanTest, _name, None)


class CopyTest(unittest.TestCase):
    """The copy robot, with made-up traders. No internet."""

    def setUp(self):
        import tempfile
        from copy_trading import CopyRobot
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = folder.name
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old) if old else os.environ.pop("DATA_DIR", None))
        self.conn = PaperConnector(balance=10000, seed=1)
        self.conn.connect()
        for name in ("XAUUSD", "NVDA"):
            self.conn._series_for(name).advance = lambda: False
        self.logs = []
        self.new = lambda: CopyRobot(self.conn, FakeAgent(), FakeAgent(), lambda c, t: self.logs.append((c, t)), get=lambda *a: self.fail("no internet in the tests"))
        self.bot = self.new()
        self.bot.focus = "XAUUSD"
        self.bot.update({"magic": MAGIC + 4, "burst": 1})
        self.bot.set_options({"style": "follow"})  # short copies have their own tests in test_risk.py
        self.bot.feed.marks = {"xyz:GOLD": self.price("XAUUSD"), "xyz:NVDA": self.price("NVDA")}
        self.bot.feed.traders = {i: {"id": i, "name": "", "value": 1e6, "before": 1e6, "week": 1.0, "month": 5.0, "month_money": 1e4, "ever": 1e6, "won": 50, "hold": 3600, "per_day": 1.0, "trades": 9, "positions": {}, "read": time.time()} for i in ("0xaaaaaaaa", "0xbbbbbbbb")}
        self.bot.four_hours = lambda symbol: 1.0
        self.bot.start()

    def price(self, symbol):
        return self.conn.tick(symbol)["bid"]

    def holds(self, who, *rows):
        self.bot.feed.see(who, {f"xyz:{c}": {"coin": f"xyz:{c}", "side": side, "size": 1.0, "entry": entry, "value": 1000.0, "profit": 0.0} for c, side, entry in rows})

    def step(self):
        for symbol in ("XAUUSD", "NVDA"):  # the price must move, or the market counts as closed
            self.conn._series_for(symbol)._price += 0.02
        for t in self.bot.feed.traders.values():
            t["read"] = time.time()
        self.bot.step()

    def open(self):
        return {p["symbol"]: p for p in self.conn.positions(MAGIC + 4)}

    def test_opens_and_closes_with_the_trader(self):
        self.bot.four_hours = lambda symbol: -1.0  # the price has been falling, so a SELL is fine
        self.step()
        self.holds("0xaaaaaaaa", ("GOLD", "SELL", self.price("XAUUSD")))
        self.step(); self.step()
        p = self.open()["XAUUSD"]
        self.assertEqual((p["side"], p["tp"]), ("SELL", 0))
        self.assertAlmostEqual(p["sl"] / p["price_open"], 1.03, places=3)
        self.bot.stop()
        self.holds("0xaaaaaaaa")  # the trader closed: the copy closes as well, even after Stop
        self.step()
        self.assertFalse(self.open())
        self.assertEqual([m["what"] for m in self.bot.feed.moves], ["closed", "opened"])

    def test_every_reason_not_to_copy(self):
        gold = self.price("XAUUSD")
        for change, text in ((lambda: self.holds("0xaaaaaaaa", ("GOLD", "BUY", gold * 0.98)), "away from the trader"),
                             (lambda: self.bot.set_options({"off": ["0xaaaaaaaa"]}), "turned this trader off"),
                             (lambda: (self.bot.set_options({"off": []}), self.holds("0xaaaaaaaa", ("GOLD", "BUY", gold)), setattr(self.bot, "four_hours", lambda s: -1.0)), "last 4 hours")):
            change()
            self.step(); self.step()
            self.assertFalse(self.open())
            self.assertIn(text, self.bot.rows[0]["why"])

    def test_one_copy_per_market_and_a_limit(self):
        self.bot.set_options({"positions": 1})
        self.bot.update({"max_total": 1})
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", self.price("XAUUSD")), ("NVDA", "BUY", self.price("NVDA")))
        self.holds("0xbbbbbbbb", ("GOLD", "SELL", self.price("XAUUSD")))
        for _ in range(4):
            self.step()
        self.assertEqual(len(self.open()), 1)
        self.holds("0xbbbbbbbb")  # another trader closing changes nothing
        self.step()
        self.assertEqual(len(self.open()), 1)

    def test_a_different_product_is_never_traded(self):
        self.bot.feed.marks["xyz:NVDA"] = self.price("NVDA") * 1.1
        self.holds("0xaaaaaaaa", ("NVDA", "BUY", self.price("NVDA")))
        self.step(); self.step()
        self.assertFalse(self.open())

    def test_copies_survive_a_restart(self):
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", self.price("XAUUSD")))
        self.step(); self.step()
        self.assertTrue(self.open())
        traders, marks, self.bot = self.bot.feed.traders, self.bot.feed.marks, self.new()
        self.bot.update({"magic": MAGIC + 4})
        self.bot.set_options({"style": "follow"})
        self.bot.feed.traders, self.bot.feed.marks = traders, marks
        self.conn._series_for("XAUUSD")._price *= 1.02  # a big profit must not close it: only the trader does
        self.step()
        self.assertTrue(self.open())
        self.holds("0xaaaaaaaa")
        self.step()
        self.assertFalse(self.open())

    def test_who_is_a_top_trader(self):
        from copy_trading import rank
        row = lambda name, value, month, ever, volume: {"ethAddress": name, "accountValue": str(value), "displayName": None, "windowPerformances": [  # noqa: E731
            [k, {"pnl": str(p), "roi": "0.1", "vlm": str(volume)}] for k, p in (("day", 0), ("week", 0), ("month", month), ("allTime", ever))]}
        rows = [row("small", 9e3, 1e3, 9e6, 1e5), row("lucky", 1e6, 8e5, 9e5, 1e6), row("losing", 1e6, -1e4, 9e6, 1e6), row("machine", 1e6, 1e4, 9e6, 5e8), row("good", 1e6, 1e4, 5e6, 1e6), row("best", 1e6, 1e4, 8e6, 1e6), {"broken": 1}]
        self.assertEqual([t["id"] for t in rank(rows)], ["best", "good"])

    def advice(self, *rows):
        from types import SimpleNamespace
        from copy_trading import Adviser
        self.asked = []
        for name in {"XAUUSD", "NVDA"} & set(self.bot.markets):  # a market counts as open when its price moves
            self.bot.markets[name].changed = time.time()
        return Adviser(SimpleNamespace(providers={"x": 1}, ask=lambda who, text, data: (self.asked.append(data), ({"markets": list(rows)}, "test ai"))[1]), lambda c, t: None, self.bot)

    def test_names(self):
        from copy_trading import label, public_name
        self.assertEqual([public_name(x) for x in ("GordonGekkko", "0x18aa...8d92", None, " a  b ")], ["GordonGekkko", "", "", "a b"])
        t = {"id": "0xb3e475368ed0", "name": "", "markets": ["NVDA"]}
        self.assertEqual(label(t), "NVDA trader b3e4")
        self.assertEqual(label({**t, "name": "Loco"}), "Loco")
        self.bot.set_options({"names": {"0xaaaaaaaa": "  My  best "}})
        self.assertEqual(self.bot.look()["traders"][0]["label"], "My best")

    def test_the_stop_follows_the_profit(self):
        self.bot.set_options({"lock": 0.5})
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", self.price("XAUUSD")))
        self.step(); self.step()
        p = self.open()["XAUUSD"]
        self.assertLess(p["sl"], p["price_open"])
        self.conn._series_for("XAUUSD")._price *= 1.01
        self.step()
        high = self.open()["XAUUSD"]["sl"]
        self.assertGreater(high, p["price_open"])
        self.conn._series_for("XAUUSD")._price *= 0.997
        self.bot.retry.clear()
        self.step()
        self.assertEqual(self.open()["XAUUSD"]["sl"], high)  # it never goes back

    def test_the_deepest_fall(self):
        from copy_trading import curve
        w = {"pnlHistory": [[1000, "0"], [2000, "100"], [3000, "50"], [4000, "120"]], "accountValueHistory": [[1000, "900"], [2000, "1000"], [3000, "950"], [4000, "1020"]]}
        self.assertEqual(curve([["month", w]], "month")["drop"], 5.0)
        self.assertIsNone(curve([], "month")["drop"])

    def test_a_trader_who_loses_too_much_is_switched_off(self):
        saved = []
        self.bot.save_options = lambda: saved.append(1)
        self.bot.set_options({"cut": 0.1})
        gold = self.price("XAUUSD")
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", gold))
        self.step(); self.step()
        self.assertIn("XAUUSD", self.open())
        self.conn._series_for("XAUUSD")._price -= 40
        self.holds("0xaaaaaaaa")
        self.step(); self.step()
        self.assertFalse(self.open())
        r = self.bot.results["0xaaaaaaaa"]
        self.assertEqual((r["copies"], r["won"]), (1, 0))
        self.assertLess(r["money"], -10)
        self.assertEqual((self.bot.options["off"], len(saved)), (["0xaaaaaaaa"], 1))
        self.assertEqual(self.new().results["0xaaaaaaaa"]["copies"], 1)  # kept for the next start
        self.bot.set_options({"off": []})
        self.assertEqual(self.bot.results["0xaaaaaaaa"]["since"], 0)

    def test_the_ai_is_checked_with_later_prices(self):
        self.bot.set_options({"off": ["0xaaaaaaaa"]})
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", self.price("XAUUSD")))
        self.step(); self.step()
        a = self.advice({"symbol": "XAUUSD", "side": "BUY", "confidence": 75, "reason": "r"})
        a.work(); a.work()
        self.assertEqual(len(a.record), 1)  # the same open suggestion is counted once
        x, real = a.record[0], self.conn.rates
        bar = lambda low, high: [{"time": x["time"] - 1, "low": 0, "high": 9e9}, {"time": x["time"] + 900, "low": low, "high": high}]  # noqa: E731
        for low, high, result in ((x["at"], x["at"], ""), (x["at"], x["tp"], "right"), (x["sl"], x["tp"], "wrong")):
            x["result"] = ""
            self.conn.rates = lambda *k: bar(low, high)
            a.judge()
            self.assertEqual(x["result"], result)
        self.conn.rates = real
        self.assertEqual(a.look()["record"]["wrong"], 1)

    def test_a_button_only_for_a_sure_answer(self):
        self.bot.set_options({"off": ["0xaaaaaaaa"]})  # the robot itself must not take them
        self.holds("0xaaaaaaaa", ("GOLD", "BUY", self.price("XAUUSD")), ("NVDA", "SELL", self.price("NVDA")))
        self.step(); self.step()
        for side, sure, ready in (("BUY", 75, True), ("SELL", 75, True), ("BUY", 50, False), ("WAIT", 90, False)):
            a = self.advice({"symbol": "XAUUSD", "side": side, "confidence": sure, "reason": "r"}, {"symbol": "MADEUP", "side": "BUY", "confidence": 99}, {"symbol": "NVDA", "side": "MAYBE", "confidence": 99}, "junk")
            a.work()
            self.assertEqual({d["symbol"] for d in self.asked[0]["markets"]}, {"XAUUSD", "NVDA"})
            ideas = a.look()["ideas"]
            self.assertEqual([(i["symbol"], i["side"], i["ready"]) for i in ideas], [("XAUUSD", side if ready else "WAIT", ready)])
            low, high = sorted((ideas[0]["sl"], ideas[0]["tp"]))
            self.assertTrue(low < ideas[0]["price"] < high)
            self.assertEqual(ideas[0]["sl"] > ideas[0]["tp"], ideas[0]["side"] == "SELL")
        a = self.advice({"symbol": "XAUUSD", "side": "BUY", "confidence": 75, "reason": "r"})
        a.work()
        self.bot.markets["XAUUSD"].shut = True
        self.assertFalse(a.look()["ideas"][0]["ready"])
        self.bot.markets["XAUUSD"].shut = False
        a.ideas["XAUUSD"]["time"] -= 3600  # an old answer
        self.assertFalse(a.look()["ideas"][0]["ready"])
        self.assertFalse(self.open())  # it never orders anything by itself

    def test_a_closed_session_is_not_open(self):
        m = self.bot.markets.setdefault("NVDA", __import__("robot_engine").Market("NVDA"))
        m.see(self.conn.tick("NVDA"))
        m.changed = time.time()
        m.session([{"time": m.tick["time"] - 9000}])  # prices move, but there have been no candles for hours
        self.assertFalse(m.live)
        m.session([{"time": m.tick["time"] - 30}])
        self.assertTrue(m.live)

    def test_all_their_trades_are_shown(self):
        feed, now = self.bot.feed, time.time()
        fill = lambda ago, side, size, start: {"coin": "BTC", "time": (now - ago) * 1000, "side": side, "sz": str(size), "startPosition": str(start), "px": "90000"}  # noqa: E731
        def get(url, body):
            if body["type"] == "userFillsByTime":
                return [fill(7200, "B", 1, 0), fill(7100, "B", 1, 1), fill(3600, "A", 2, 2)] if body["user"] == "0xaaaaaaaa" else []
            if body["type"] == "portfolio":
                return []
            if body["type"] == "metaAndAssetCtxs":
                return [{"universe": []}, []]
            row = {"position": {"coin": "BTC", "szi": "-2", "entryPx": "91000", "positionValue": "180000", "unrealizedPnl": "2000"}}
            return {"assetPositions": [] if body.get("dex") else [row]}
        feed.get, feed.found = get, now
        feed.round()
        row = self.bot.look()["rows"][0]
        self.assertEqual((row["symbol"], row["coin"], row["side"], row["price"]), (None, "BTC", "SELL", 90000))
        self.assertEqual([(m["what"], m["side"]) for m in feed.moves if m["trader"] == "0xaaaaaaaa"], [("opened", "SELL"), ("closed", "BUY"), ("added to", "BUY"), ("opened", "BUY")])

    def test_the_search_keeps_only_active_human_traders(self):
        now, day = time.time() * 1000, 864e5
        def fills(days, trades, last=0.0):  # whole trades spread over so many days
            out = []
            for i in range(trades):
                at = now - last * day - days * day * i / max(1, trades - 1)
                out += [{"coin": "xyz:GOLD", "time": at + k, "side": s, "sz": "1", "startPosition": p, "px": "100", "closedPnl": "0", "fee": "0"} for k, s, p in ((0, "B", "0"), (1000, "A", "1"))]
            return out
        people = {"good": fills(30, 9), "machine": fills(2, 900), "asleep": fills(30, 9, last=20), "holder": fills(30, 2), "elsewhere": fills(30, 9)}
        def get(url, body=None):
            if body is None:
                return {"leaderboardRows": [{"ethAddress": n, "accountValue": "1000000", "windowPerformances": [[k, {"pnl": str(p), "roi": "0.1", "vlm": "1000000"}] for k, p in (("day", 0), ("week", 0), ("month", 1e4), ("allTime", 9e6))]} for n in people]}
            if body["type"] == "userFills":
                return people[body["user"]]
            coin = "xyz:MOON" if body["user"] == "elsewhere" else "xyz:GOLD"
            return {"assetPositions": [{"position": {"coin": coin, "szi": "1", "entryPx": "100", "positionValue": "100", "unrealizedPnl": "0"}}]}
        self.bot.stop()
        feed = self.bot.feed
        feed.get, feed.traders, feed.usable = get, {}, lambda coin: coin == "xyz:GOLD"
        feed.search()
        self.assertEqual(list(feed.traders), ["good"])
        self.assertLess(sum(w for _, w in feed._spent), 400)  # billed by the rows that came back

    def test_whole_trades_from_fills(self):
        from copy_trading import finished_trades, habits
        fill = lambda t, side, size, start, price, won=0.0: {"coin": "xyz:GOLD", "time": t * 1000, "side": side, "sz": str(size), "startPosition": str(start), "px": str(price), "closedPnl": str(won), "fee": "1"}  # noqa: E731
        fills = [fill(0, "B", 1, 0, 100), fill(60, "B", 1, 1, 101), fill(120, "A", 3, 2, 105, 9), fill(180, "B", 1, -1, 103, 2)]  # buys twice, turns around, closes
        got = [(t["side"], t["close"] - t["open"], t["profit"]) for t in finished_trades(fills)]
        self.assertEqual(got, [("BUY", 120, 6.0), ("SELL", 60, 1.0)])
        self.assertEqual(habits(fills)["trades"], 2)


class EnvTest(unittest.TestCase):
    def test_friendly_errors(self):
        import os

        import config
        old = dict(os.environ)
        try:
            os.environ.update(PORT="abc", MT5_LOGIN="me", ROBOT_LOT_SIZE="big", BROKER_MODE="live", APP_ENV="demo")
            text = " ".join(config.check_env())
            for word in ("PORT", "MT5_LOGIN", "ROBOT_LOT_SIZE", "BROKER_MODE"):
                self.assertIn(word, text)
            self.assertFalse(config.live_allowed())
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
