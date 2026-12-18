import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from zoneinfo import ZoneInfo

from sim import claude_cli, features, metrics, run, strategies
from sim.portfolio import Portfolio, shares_for_risk
from tests.fake_api import FakeApi

NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
TODAY = dt.date(2026, 12, 15)  # a Tuesday
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def et(h, m):
    return dt.datetime(TODAY.year, TODAY.month, TODAY.day, h, m, tzinfo=NY)


def iso(d):
    return run.utc_iso(d)


def bar(h, m, o, hi, lo, c):
    return {"t": iso(et(h, m)), "o": o, "h": hi, "l": lo, "c": c}


class Root:
    def __enter__(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "config"))
        shutil.copy(os.path.join(HERE, "config", "traders.json"), os.path.join(self.d, "config"))
        return self.d

    def __exit__(self, *a):
        shutil.rmtree(self.d)


def ctx_for(api, root, now):
    return run.market_context(api, root, now.astimezone(UTC), True, {"QQQ"})


class PortfolioTest(unittest.TestCase):
    def test_buy_sell_accounting(self):
        pf = Portfolio("x")
        fill = pf.buy("AAA", 100.0, 10, "t1")
        self.assertAlmostEqual(fill, 100.05)
        self.assertAlmostEqual(pf.cash, 10000 - 1000.5)
        pf.sell("AAA", 110.0, "t2", "test")
        self.assertAlmostEqual(pf.closed[0]["pnl"], 10 * (110 * 0.9995 - 100.05), places=2)
        self.assertNotIn("AAA", pf.positions)

    def test_never_spends_more_than_cash(self):
        pf = Portfolio("x")
        pf.buy("AAA", 100.0, 1000, "t")
        self.assertGreaterEqual(pf.cash, 0)
        self.assertEqual(pf.positions["AAA"]["qty"], 99)

    def test_stop_before_target_in_same_bar(self):
        pf = Portfolio("x")
        pf.buy("AAA", 100.0, 10, "2026-12-15T15:00:00Z", stop=98, target=104)
        pf.check_exits({"AAA": [{"t": "2026-12-15T15:05:00Z", "o": 100, "h": 105, "l": 97, "c": 101}]}, "now")
        self.assertEqual(pf.closed[0]["reason"], "stop")

    def test_gap_through_stop_fills_at_open(self):
        pf = Portfolio("x")
        pf.buy("AAA", 100.0, 10, "2026-12-14T15:00:00Z", stop=95)
        pf.check_exits({"AAA": [{"t": "2026-12-15T14:30:00Z", "o": 90, "h": 91, "l": 89, "c": 90}]}, "now")
        self.assertAlmostEqual(pf.closed[0]["exit"], 90 * 0.9995)

    def test_sizing(self):
        self.assertEqual(shares_for_risk(10000, 10000, 100, 98, 0.01, 0.3), 30)   # cap 3000/100
        self.assertEqual(shares_for_risk(10000, 10000, 100, 90, 0.01, 0.3), 10)   # risk 100/10


class StrategyTest(unittest.TestCase):
    def test_orb_entry_stop_and_flatten(self):
        with Root() as root:
            api = FakeApi(TODAY)
            # BBB: range 100-102 from 9:30-10:00, breakout bar 10:10 closes 102.5
            rngb = [bar(9, 30 + 5 * i, 101, 102, 100, 101) for i in range(6)]
            api.intraday["BBB"] = rngb + [bar(10, 0, 101, 101.8, 100.8, 101.5),
                                         bar(10, 5, 101.5, 102.0, 101.2, 101.9),
                                         bar(10, 10, 101.9, 102.7, 101.8, 102.5)]
            api.price_override["BBB"] = 102.6
            ctx = ctx_for(api, root, et(10, 16))
            pf = Portfolio("orb")
            strategies.orb(pf, ctx)
            p = pf.positions["BBB"]
            self.assertAlmostEqual(p["stop"], 101.0)
            self.assertAlmostEqual(p["target"], round(102.6 + 2 * (102.6 - 101.0), 4))
            # risk ~1% of equity
            self.assertLessEqual((p["entry"] - p["stop"]) * p["qty"], 10000 * 0.011)
            # next tick: a bar trades through the stop
            api.intraday["BBB"].append(bar(10, 20, 102.4, 102.5, 100.9, 101.2))
            ctx = ctx_for(api, root, et(10, 31))
            strategies.orb(pf, ctx)
            self.assertNotIn("BBB", pf.positions)
            self.assertEqual(pf.closed[-1]["reason"], "stop")

    def test_orb_flattens_near_close(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 50))
            pf = Portfolio("orb")
            pf.buy("BBB", 50, 10, iso(et(10, 15)), stop=1, target=1000)
            strategies.orb(pf, ctx)
            self.assertEqual(pf.positions, {})

    def test_momentum_buys_base_breakout(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(11, 0))
            r = ctx["rows"]["AAA"]
            self.assertTrue(strategies.momentum_setup(r), r)
            ctx["prices"]["AAA"] = r["high10"] * 1.01
            pf = Portfolio("momentum")
            strategies.momentum(pf, ctx)
            self.assertIn("AAA", pf.positions)
            self.assertGreaterEqual(pf.positions["AAA"]["stop"], ctx["prices"]["AAA"] * 0.92 - 1e-6)

    def test_oversold_only_near_close(self):
        with Root() as root:
            api = FakeApi(TODAY)
            pf = Portfolio("oversold")
            strategies.oversold(pf, ctx_for(api, root, et(11, 0)))
            self.assertEqual(pf.positions, {})
            strategies.oversold(pf, ctx_for(api, root, et(15, 40)))
            self.assertIn("CCC", pf.positions)

    def test_relstrength_weekly_and_benchmark(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(10, 30))
            pf = Portfolio("relstrength")
            strategies.relstrength(pf, ctx)
            n = len(pf.positions)
            self.assertGreater(n, 0)
            self.assertNotIn("QQQ", pf.positions)
            strategies.relstrength(pf, ctx)  # same week: no churn
            self.assertEqual(len(pf.closed), 0)
            b = Portfolio("qqq")
            strategies.benchmark(b, ctx)
            self.assertGreater(b.positions["QQQ"]["qty"], 0)


class ChaserTest(unittest.TestCase):
    def test_buys_big_gainer_near_high_and_trails(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(11, 0))
            prev = ctx["rows"]["BBB"]["close"]
            px = prev * 1.12
            ctx["prices"]["BBB"] = px
            ctx["snaps"]["BBB"] = {"dailyBar": {"h": px * 1.01, "v": 10_000_000}}
            pf = Portfolio("chaser")
            strategies.chaser(pf, ctx)
            self.assertIn("BBB", pf.positions)
            self.assertAlmostEqual(pf.positions["BBB"]["stop"], round(px * 0.9, 4))
            ctx["prices"]["BBB"] = px * 1.2
            strategies.chaser(pf, ctx)
            self.assertGreater(pf.positions["BBB"]["stop"], px)

    def test_skips_gainer_fading_off_high(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(11, 0))
            px = ctx["rows"]["BBB"]["close"] * 1.12
            ctx["prices"]["BBB"] = px
            ctx["snaps"]["BBB"] = {"dailyBar": {"h": px * 1.2, "v": 10_000_000}}
            pf = Portfolio("chaser")
            strategies.chaser(pf, ctx)
            self.assertNotIn("BBB", pf.positions)


class EndToEndTest(unittest.TestCase):
    def test_tick_report_dashboard(self):
        with Root() as root:
            api = FakeApi(TODAY)
            run.tick(root, api, et(10, 30).astimezone(UTC))
            self.assertTrue(os.path.exists(os.path.join(root, "state", "dashboard.json")))
            self.assertTrue(os.path.exists(os.path.join(root, "state", "traders", "qqq.json")))
            api.is_open = False
            run.tick(root, api, et(16, 20).astimezone(UTC))   # closed -> writes the daily report
            with open(os.path.join(root, "reports", TODAY.isoformat() + ".json")) as f:
                rep = json.load(f)
            self.assertEqual(set(rep), {t["id"] for t in run.load_cfg(root)["traders"]})
            self.assertEqual(sorted(v["rank"] for v in rep.values()), list(range(1, 9)))
            with open(os.path.join(root, "state", "dashboard.json")) as f:
                dash = json.load(f)
            self.assertEqual(len(dash["traders"]), 8)

    def test_claude_trade_limits(self):
        with Root() as root:
            api = FakeApi(TODAY)
            features.build(api, root, TODAY)
            import sim.claude_cli as cc
            real = dt.datetime
            res = cc.trade("claude_news", {"orders": [
                {"action": "buy", "sym": "AAA", "weight": 0.9, "reason": "no stop"},
                {"action": "buy", "sym": "BBB", "weight": 0.9, "stop": 1.0, "reason": "ok"},
                {"action": "sell", "sym": "ZZZ"}], "note": "test"}, root, api)
            by = {r["sym"]: r for r in res["results"]}
            self.assertFalse(by["AAA"]["ok"])
            self.assertTrue(by["BBB"]["ok"])
            self.assertFalse(by["ZZZ"]["ok"])
            pf = Portfolio.load(root, "claude_news")
            pos = pf.positions["BBB"]
            self.assertLessEqual(pos["qty"] * pos["entry"], 10000 * 0.20 + 1)


class PriceTest(unittest.TestCase):
    def test_stale_prints_are_ignored(self):
        from sim.alpaca import last_price
        now = dt.datetime(2026, 12, 16, 18, 41, tzinfo=UTC)
        snap = {"latestTrade": {"p": 65.7, "t": "2026-12-16T17:05:01.123456789Z"},
                "minuteBar": {"c": 66.1, "t": "2026-12-16T18:35:00Z"},
                "dailyBar": {"c": 64.0, "t": "2026-12-16T05:00:00Z"}}
        self.assertEqual(last_price(snap, now, 20), 66.1)
        snap["minuteBar"]["t"] = "2026-12-16T17:00:00Z"
        self.assertIsNone(last_price(snap, now, 20))
        self.assertEqual(last_price(snap), 65.7)


class MetricsTest(unittest.TestCase):
    def test_disqualification_and_ranking(self):
        with Root() as root:
            cfg = run.load_cfg(root)
            pfs = {t["id"]: Portfolio(t["id"]) for t in cfg["traders"]}
            for tid in pfs:
                metrics.write_daily_point(root, tid, "2026-12-14", 10000)
                metrics.write_daily_point(root, tid, "2026-12-15", 10100)
            metrics.write_daily_point(root, "orb", "2026-12-15", 8000)
            m = metrics.evaluate(root, cfg, pfs)
            self.assertIn("ירידה מקסימלית מעבר ל-15%", m["orb"]["disqualified"])
            self.assertTrue(m["momentum"]["disqualified"])  # < 10 trades


if __name__ == "__main__":
    unittest.main()
