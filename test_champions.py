"""Checks of the CHAMPIONS robot. The prices here are made up and seeded: they test the program, not the profit.
Run: python test_champions.py"""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from champions import ChampionsRobot
from champions_backtest import play, random_entries, summary, walk, walk_forward
from champions_strategy import CHECKS, OPTIONS, Tape, clean_options, defaults, evaluate, manage, profile
from feeds import PaperConnector

START = 1_790_553_600   # a Monday, 00:00
SPREAD = 0.1


def candles(n=9000, seed=3):
    """5-minute candles of a random walk, and the same prices as 15-minute and 1-hour candles."""
    rng = np.random.default_rng(seed)
    path = np.round(4000 + np.cumsum(rng.normal(0, 0.35, n * 10)), 2).reshape(n, 10)
    first = np.concatenate([[4000.0], path[:-1, -1]])
    m5 = {"t": START + 300.0 * np.arange(n), "o": first, "h": np.maximum(first, path.max(1)), "l": np.minimum(first, path.min(1)), "c": path[:, -1], "v": rng.integers(50, 900, n).astype(float)}

    def bigger(k):
        m = n // k * k
        r = {a: m5[a][:m].reshape(-1, k) for a in m5}
        return {"t": r["t"][:, 0], "o": r["o"][:, 0], "h": r["h"].max(1), "l": r["l"].min(1), "c": r["c"][:, -1], "v": r["v"].sum(1)}
    return m5, bigger(3), bigger(12)


def cut(sets, when):
    """Only the candles that had closed at this moment."""
    return [{k: v[b["t"] + sec <= when] for k, v in b.items()} for b, sec in zip(sets, (300, 900, 3600))]


SETS = candles()
TAPE = Tape(*SETS, shift=7200)
OPT = {**defaults(), "commission": 0.0}
SETUPS = [(i, s) for i in range(1500, TAPE.n - 400) if (s := evaluate(TAPE, i, OPT, SPREAD, quick=True))]


class Feed(PaperConnector):
    """A connection that plays the candles above. The test moves the clock."""

    def __init__(self, sets, when):
        super().__init__(balance=10000)
        self.sets, self.when, self.price, self.connected, self.moves = sets, when, None, True, 0

    def clock(self):
        return self.when

    def tradable(self, symbol):
        return True

    def algo_allowed(self):
        return True

    def tick(self, symbol):
        done = self.sets[0]["c"][self.sets[0]["t"] + 300 <= self.when]
        bid = round(float(done[-1]) if self.price is None else self.price, 2)
        return {"bid": bid, "ask": round(bid + SPREAD, 2), "time": int(self.when), "spread_price": SPREAD, "spread_points": 10}

    _quote = tick

    def _spec(self, symbol):
        return {"digits": 2, "point": 0.01, "contract": 100.0, "spread": (10, 10), "desc": "test"}

    def rates(self, symbol, tf, count=300):
        b, sec = {"M5": (self.sets[0], 300), "M15": (self.sets[1], 900), "H1": (self.sets[2], 3600), "M1": (self.sets[0], 300)}[tf]
        n = int(np.searchsorted(b["t"], self.when))     # with the candle that is still open, like a real broker
        return [{"time": int(b["t"][i]), "open": float(b["o"][i]), "high": float(b["h"][i]), "low": float(b["l"][i]), "close": float(b["c"][i]), "volume": int(b["v"][i])} for i in range(max(0, n - count), n)]

    def money(self, symbol, side, volume, a, b):
        return (b - a) * (1 if side == "BUY" else -1) * 100 * volume

    def margin_for(self, symbol, side, volume, price):
        return price * volume

    def daily_change_pct(self, symbol):
        return 0.0


class News:
    event = ""

    def view_for(self, _symbol):
        return {"bias": "NEUTRAL", "confidence": 0}

    def blackout(self, _symbol, _minutes):
        return self.event


class RulesTest(unittest.TestCase):
    def test_there_are_setups_of_both_sides(self):
        self.assertEqual({s["side"] for _, s in SETUPS}, {"BUY", "SELL"})

    def test_never_uses_a_later_candle(self):
        """The same answer when everything after this candle is removed."""
        picks = [i for i, _ in SETUPS[:12]] + list(range(1700, 8000, 797))
        for i in picks:
            short = Tape(*cut(SETS, SETS[0]["t"][i] + 300), shift=7200)
            self.assertEqual(short.n - 1, i)
            self.assertEqual(evaluate(short, i, OPT, SPREAD), evaluate(TAPE, i, OPT, SPREAD), i)

    def test_a_setup_is_what_it_says(self):
        """The facts of every setup are checked again on the plain candles."""
        m = SETS[0]
        for i, s in SETUPS:
            up = 1 if s["side"] == "BUY" else -1
            far, near = (m["l"], m["h"]) if up > 0 else (-m["h"], -m["l"])
            close, first = m["c"] * up, m["o"] * up
            e = int(np.flatnonzero(m["t"] == s["extreme_time"])[0])
            level, ext, second = s["level"]["price"] * up, s["extreme"] * up, s["second"] * up
            self.assertLess(ext, level)                         # beyond the level ...
            self.assertGreater(close[i], level)                 # ... and back
            self.assertEqual(ext, far[i - OPT["window"] + 1:i + 1].min())
            self.assertGreaterEqual(i - e, OPT["stall_bars"])   # no progress after the push
            self.assertGreater(close[e + 1:i + 1].max(), max(near[e], level))   # the other side took over
            self.assertGreater(second, ext)                     # the second attempt failed earlier
            self.assertTrue(close[i] > first[i] and close[i] > near[i - 1])
            self.assertNotEqual(s["env"], "VALUE DOWN" if up > 0 else "VALUE UP")
            self.assertNotEqual(s["env"], "TRANSITION")
            p = s["plan"]
            self.assertLess(p["sl"] * up, ext)                  # the stop is behind the structure
            self.assertGreaterEqual(p["rr"], OPT["min_rr"] - 1e-6)
            self.assertLessEqual(p["rr"], OPT["max_rr"] + 1e-6)

    def test_every_rule_is_listed_and_needed(self):
        i, s = SETUPS[0]
        full = evaluate(TAPE, i, OPT, SPREAD)
        self.assertEqual(full["decision"], s["side"])
        self.assertEqual([c["key"] for c in full["sides"]["BUY"]["checks"]], [k for k, _ in CHECKS])
        self.assertTrue(all(c["status"] == "PASS" for c in full["sides"][s["side"]]["checks"]))
        for i in range(1600, 8000, 61):
            for side in evaluate(TAPE, i, OPT, SPREAD)["sides"].values():
                bad = [c for c in side["checks"] if c["status"] != "PASS" and c["needed"] and c["key"] != "entry"]
                self.assertEqual(side["ready"], not bad)
                self.assertTrue({c["status"] for c in side["checks"]} <= {"PASS", "FAIL", "WAITING", "UNAVAILABLE"})

    def test_sell_is_the_mirror_of_buy(self):
        flip = [{**b, "o": 9000 - b["o"], "c": 9000 - b["c"], "h": 9000 - b["l"], "l": 9000 - b["h"]} for b in SETS]
        other, free = Tape(*flip, shift=7200), {**OPT, "proxy": "both"}
        for i, _ in SETUPS[:40]:
            a, b = evaluate(TAPE, i, free, 0.0), evaluate(other, i, free, 0.0)
            for x, y in (("BUY", "SELL"), ("SELL", "BUY")):
                # the value area is built from price steps, so its rounding may differ by one step
                for key in ("sweep", "trapped", "noprogress", "shift", "second", "effort"):
                    get = lambda r, side: next(c["status"] for c in r["sides"][side]["checks"] if c["key"] == key)  # noqa: E731
                    self.assertEqual(get(a, x), get(b, y), (i, key))

    def test_costs_can_forbid_a_trade(self):
        for i, s in SETUPS[:20]:
            full = evaluate(TAPE, i, OPT, 6.0)["sides"][s["side"]]
            self.assertFalse(full["ready"])

    def test_without_price_changes_the_strict_rule_is_unavailable(self):
        silent = [{**b, "v": b["v"] * 0} for b in SETS]
        i, s = SETUPS[0]
        tape = Tape(*silent, shift=7200)
        look = lambda proxy: evaluate(tape, i, {**OPT, "proxy": proxy}, SPREAD)["sides"][s["side"]]  # noqa: E731
        effort = next(c for c in look("both")["checks"] if c["key"] == "effort")
        self.assertEqual(effort["status"], "UNAVAILABLE")
        self.assertFalse(look("both")["ready"])
        self.assertTrue(look("candles")["ready"])
        self.assertTrue(look("off")["ready"])

    def test_value_area(self):
        low, high = np.array([1.0, 4, 4, 4, 5, 9]), np.array([2.0, 6, 6, 6, 6, 10])
        p = profile(low, high, None)
        self.assertTrue(4 <= p["poc"] <= 6 and p["val"] <= p["poc"] <= p["vah"])
        self.assertGreater(profile(low, high, np.array([1.0, 1, 1, 1, 1, 500]))["poc"], 9)   # real volume decides when there is any
        self.assertEqual(TAPE.source, "time")
        self.assertEqual(Tape(*SETS, real=np.ones(TAPE.n)).source, "volume")

    def test_settings_are_checked(self):
        for bad in ({"lot": 0}, {"lot": "x"}, {"proxy": "delta"}, {"trail": 1}, {"nothing": 1}, {"fib_low": 0.9}, {"min_rr": 3}, {"risk_pct": float("nan")}):
            with self.assertRaises(ValueError, msg=str(bad)):
                clean_options(defaults(), bad)
        self.assertEqual(clean_options(defaults(), {"window": "24"})["window"], 24)
        self.assertEqual(defaults()["execution"], "paper")


class ManageTest(unittest.TestCase):
    def test_the_stop_is_never_moved_away(self):
        moved = 0
        for i, s in SETUPS:
            up = 1 if s["side"] == "BUY" else -1
            t = {"side": s["side"], "entry": s["plan"]["entry"], "sl": s["plan"]["sl"], "first_sl": s["plan"]["sl"], "extreme": s["extreme"], "opened": SETS[0]["t"][i + 1] + 1}
            for j in range(i + 1, i + 200):
                stop, leave, why = manage(TAPE, j, t, OPT, SPREAD)
                if leave:
                    break
                if stop is not None:
                    self.assertGreater((stop - t["sl"]) * up, 0)
                    self.assertTrue(why)
                    t["sl"], moved = stop, moved + 1
        self.assertGreater(moved, 5)

    def test_leaves_when_the_structure_breaks(self):
        i, s = SETUPS[0]
        up = 1 if s["side"] == "BUY" else -1
        t = {"side": s["side"], "entry": s["plan"]["entry"], "sl": s["plan"]["sl"], "first_sl": s["plan"]["sl"], "extreme": SETS[0]["c"][i + 1] + up, "opened": SETS[0]["t"][i + 1] + 1}
        self.assertEqual(manage(TAPE, i + 1, t, OPT, SPREAD)[1], "structure broken")


class BacktestTest(unittest.TestCase):
    def test_fills_and_costs(self):
        spread = np.full(TAPE.n, SPREAD)
        i, s = next(x for x in SETUPS if x[1]["side"] == "BUY")
        t = play(TAPE, i, s, OPT, spread)
        self.assertAlmostEqual(t["entry"], SETS[0]["o"][i + 1] + SPREAD * 1.5)     # next candle, ask price, half a spread of slippage
        dear = play(TAPE, i, s, OPT, spread, fee=0.5)
        self.assertAlmostEqual(t["gain"] - dear["gain"], 0.5)

    def test_stop_wins_when_one_candle_touches_both(self):
        i, s = next(x for x in SETUPS if x[1]["side"] == "BUY")
        sets = [{k: v.copy() for k, v in b.items()} for b in SETS]
        sets[0]["l"][i + 1], sets[0]["h"][i + 1] = s["plan"]["sl"] - 1, s["plan"]["tp"] + 1
        self.assertEqual(play(Tape(*sets, shift=7200), i, s, OPT, np.full(TAPE.n, SPREAD))["why"], "stop loss")

    def test_one_trade_at_a_time_and_each_sweep_once(self):
        rows = walk(TAPE, np.full(TAPE.n, SPREAD), OPT)
        self.assertGreater(len(rows), 5)
        self.assertTrue(all(a["j"] <= b["i"] for a, b in zip(rows, rows[1:])))
        self.assertTrue(all(r["r"] < 0 for r in rows if r["why"] == "stop loss"))
        self.assertTrue(random_entries(TAPE, np.full(TAPE.n, SPREAD), rows, OPT, 0.0, 2))

    def test_walk_forward_chooses_only_with_older_trades(self):
        good_later = [(t, t + 1, -1.0 if t < 60 else 9.0) for t in range(100)]
        good_first = [(t, t + 1, 1.0 if t < 60 else -1.0) for t in range(100)]
        w = walk_forward({"a": good_later, "b": good_first}, 0, 99, parts=5, least=10)
        self.assertEqual([s["variant"] for s in w["steps"]], ["b", "b", "b", "a"])    # it finds out only afterwards
        self.assertEqual(w["result"]["trades"], 80)

    def test_summary(self):
        s = summary([1, -1, 2, -1])
        self.assertEqual((s["trades"], s["win_rate"], s["avg_r"], s["profit_factor"], s["drawdown_r"]), (4, 50.0, 0.25, 1.5, 1.0))
        self.assertLess(s["low"], 0)
        self.assertEqual(summary([])["trades"], 0)


class OwnFolder(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        p = mock.patch.dict(os.environ, {"DATA_DIR": self.folder})
        p.start()
        self.addCleanup(p.stop)


class RobotTest(OwnFolder):
    def setUp(self):
        super().setUp()
        self.i, self.setup = next(x for x in SETUPS if x[1]["side"] == "BUY")
        self.feed = Feed(SETS, SETS[0]["t"][self.i] + 295)     # just before the last candle of the setup closes
        self.bot = self.robot()

    def robot(self):
        self.logs = []
        bot = ChampionsRobot(self.feed, News(), News(), lambda c, t: self.logs.append((c, t)), None, 10000)
        bot.share(2026007)
        bot.focus = "XAUUSD"
        return bot

    def go(self, bot, when=None, price=None):
        if when:
            self.feed.when = when
        self.feed.price = price
        self.feed.moves += 1
        bot.step()
        for m in bot.markets.values():
            m.changed = time.time()     # its price has moved a moment ago
        bot.checked = 0
        for v in bot.views.values():
            v["judged"] = 0
        bot.step()

    def open_trade(self, bot=None):
        bot = bot or self.bot
        bot.start()
        self.go(bot)
        self.assertFalse(bot.conn.positions())                  # no trade just because it was started
        self.go(bot, SETS[0]["t"][self.i] + 302)
        (p,) = bot.conn.positions()
        return p

    def test_waits_then_trades_the_plan_on_its_own_paper_account(self):
        p = self.open_trade()
        self.assertEqual((p["side"], p["magic"], p["sl"]), ("BUY", 2026007, round(self.setup["plan"]["sl"], 2)))
        self.assertTrue(p["comment"].startswith("CHAMPIONS"))
        self.assertFalse(self.feed.positions())                 # nothing was sent to the account of the app
        r = self.bot.records[str(p["ticket"])]
        self.assertGreater(r["risk"], 0)
        self.assertAlmostEqual(p["price_open"], round(self.feed.tick("")["ask"] + 0.5 * SPREAD, 2))
        self.assertEqual(self.bot.status(), "TRADE OPEN")
        for _ in range(3):                                      # one sweep is traded once
            self.go(self.bot)
        self.assertEqual(len(self.bot.conn.positions()), 1)

    def test_target_is_booked_with_its_result(self):
        p = self.open_trade()
        self.go(self.bot, self.feed.when + 5, p["tp"] + 1)
        (t,) = self.bot.closed
        self.assertEqual((t["why"], t["exit"]), ("take profit", p["tp"]))
        self.assertAlmostEqual(t["r"], t["profit"] / t["risk"], 1)
        st = self.bot.look()["stats"]
        self.assertEqual((st["trades"], st["won"]), (1, 1))
        self.assertAlmostEqual(self.bot.paper.account()["balance"], 10000 + t["profit"], 2)
        self.go(self.bot, self.feed.when + 5, float(SETS[0]["c"][self.i]))
        self.assertFalse(self.bot.conn.positions())             # and not again for the same sweep

    def test_a_restart_keeps_the_trade_and_its_reason(self):
        p = self.open_trade()
        again = self.robot()
        self.assertEqual([x["ticket"] for x in again.paper.positions()], [p["ticket"]])
        self.go(again)
        self.assertFalse(again.running)                         # it does not start by itself
        self.go(again, self.feed.when + 5, p["sl"] - 1)         # but it looks after the trade
        self.assertEqual([t["why"] for t in again.closed], ["stop loss"])
        self.assertLess(again.closed[0]["profit"], 0)

    def test_a_new_magic_number_does_not_hide_a_paper_trade(self):
        p = self.open_trade()
        again = self.robot()
        again.share(777006)
        self.go(again, self.feed.when + 5, p["sl"] - 1)
        self.assertEqual([t["why"] for t in again.closed], ["stop loss"])

    def test_older_prices_never_touch_a_newer_trade(self):
        p = self.open_trade()
        self.go(self.bot, self.feed.when - 7200, p["sl"] - 5)
        self.assertEqual(len(self.bot.paper.positions()), 1)

    def test_news_and_stop_forbid_an_entry(self):
        self.bot.news.event = "USD rate decision"
        self.bot.start()
        self.go(self.bot, SETS[0]["t"][self.i] + 302)
        self.assertFalse(self.bot.conn.positions())
        self.assertIn("rate decision", " ".join(self.bot.explain()))
        self.bot.news.event = ""
        self.bot.stop()
        self.go(self.bot)
        self.assertFalse(self.bot.conn.positions())

    def test_real_money_is_refused(self):
        self.bot.set_options({"execution": "mt5"})
        real = {**self.feed.account(), "is_real": True, "simulated": False}
        with mock.patch.object(self.feed, "account", return_value=real), mock.patch.dict(os.environ, {"APP_ENV": "live", "BROKER_MODE": "live", "CHAMPIONS_LIVE": "no"}):
            with self.assertRaisesRegex(ValueError, "real money"):
                self.bot.start()
        self.assertFalse(self.bot.running)

    def test_orders_can_go_to_the_account_of_the_app(self):
        self.bot.set_options({"execution": "mt5"})
        p = self.open_trade()
        self.assertEqual([x["ticket"] for x in self.feed.positions()], [p["ticket"]])
        with self.assertRaises(ValueError):                     # not while a trade is open or the robot runs
            self.bot.set_options({"execution": "paper"})
        self.bot.close_one(p["ticket"])
        self.go(self.bot)
        self.assertEqual(self.bot.closed[0]["why"], "closed by you")
        self.assertNotEqual(self.bot.closed[0]["account"], "paper")

    def test_fresh_paper_account(self):
        p = self.open_trade()
        self.bot.stop()
        with self.assertRaises(ValueError):
            self.bot.new_paper(10000)
        self.bot.close_one(p["ticket"])
        self.go(self.bot)
        self.bot.new_paper(10000)
        self.assertEqual((self.bot.closed, self.bot.paper.account()["balance"]), ([], 10000))


class DeskTest(OwnFolder):
    """Inside the app: four robots, one of them running, and none of them sees the trades or settings of another."""

    def setUp(self):
        super().setUp()
        import ui_main
        from fastapi.testclient import TestClient
        self.app = ui_main.create_app(paper=True, balance=10000, offline=True)
        self.desk = self.app.state.desk
        self.web = TestClient(self.app, base_url="http://127.0.0.1")     # without its start-up, so no thread runs

    def test_only_one_robot_runs(self):
        for bot in ("champions", "classic", "champions", "ai", "champions", "copy"):
            self.assertEqual(self.web.post("/api/robot", json={"action": "start", "bot": bot}).status_code, 200)
            self.assertEqual([n for n, b in self.desk.bots.items() if b.running], [bot])
        self.web.post("/api/robot", json={"action": "start", "bot": "champions"})
        self.web.post("/api/robot", json={"action": "stop", "bot": "champions"})
        self.assertFalse(any(b.running for b in self.desk.bots.values()))

    def test_numbers_and_settings_are_its_own(self):
        d = self.desk
        numbers = [n for b in d.bots.values() for n in (b.s.magic, b.s.magic + 1)]
        self.assertEqual(len(set(numbers)), 8)
        self.assertIs(d.bot_of(d.champions.s.magic), d.champions)
        before = {n: b.settings() for n, b in d.bots.items() if n != "champions"}
        self.assertEqual(self.web.post("/api/champions/options", json={"lot": 0.05, "max_total": 4}).status_code, 200)
        self.assertEqual({n: b.settings() for n, b in d.bots.items() if n != "champions"}, before)
        d.save_settings({"lot": 0.33, "magic": 555000})
        self.assertEqual((d.champions.s.lot, d.champions.s.max_total, d.champions.s.magic), (0.05, 9, 555006))  # 4 trades of 3 positions, but 9 is the shared limit of all robots
        import ui_main
        again = ui_main.Desk(paper=True, balance=10000, offline=True)
        self.assertEqual((again.champions.opt["lot"], again.champions.s.lot), (0.05, 0.05))

    def test_a_trade_of_another_robot_is_not_touched(self):
        d = self.desk
        other = d.conn.open_market("XAUUSD", "BUY", 0.01, sl=d.conn.tick("XAUUSD")["bid"] - 5, magic=d.robot.s.magic)["ticket"]
        look = self.web.get("/api/champions").json()
        self.assertEqual((look["open"], look["closed"], look["account"]["kind"]), ([], [], "paper"))
        self.assertEqual(self.web.post("/api/champions/close", json={"ticket": other}).status_code, 400)
        self.assertEqual(len(d.conn.positions()), 1)

    def test_page_data(self):
        look = self.web.get("/api/champions").json()
        self.assertEqual(len(look["answer"]["sides"]["BUY"]["checks"]), 15)
        self.assertIn(look["status"], ("STOPPED",))
        self.assertTrue(look["explain"] and look["context"]["sessions"])
        self.assertEqual({o["key"] for o in self.web.get("/api/champions/options").json()["schema"]}, set(OPTIONS) - {"lot_mode", "lot", "risk_pct", "daily_loss_pct"})  # those are in Risk control
        self.assertEqual(self.web.post("/api/champions/options", json={"lot": -1}).status_code, 400)
        self.assertEqual(self.desk._build()["champions"]["positions"], [])
        self.assertEqual(self.web.get("/api/champions/backtest").json()["running"], False)

    def test_emergency_stop_includes_it(self):
        self.web.post("/api/robot", json={"action": "start", "bot": "champions"})
        c = self.desk.champions
        self.assertTrue(c.paper.open_market("XAUUSD", "BUY", 0.01, sl=c.paper.tick("XAUUSD")["bid"] - 5, magic=c.s.magic)["ok"])
        self.assertEqual(self.web.post("/api/robot", json={"action": "panic"}).status_code, 200)
        self.assertFalse(c.running or c.paper.positions())


if __name__ == "__main__":
    unittest.main(verbosity=1)
