import datetime as dt
import math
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
            self.assertIn("10:10", p["meta"]["trigger"])
            self.assertTrue(any("טווח" in k for k, _ in p["meta"]["info"]))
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
            self.assertIn("10:10", pf.closed[-1]["trigger"])     # INFO survives the sale

    def test_orb_flattens_near_close(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 40))      # the last hourly backup run
            pf = Portfolio("orb")
            pf.buy("BBB", 50, 10, iso(et(10, 15)), stop=1, target=1000)
            strategies.orb(pf, ctx)
            self.assertEqual(pf.positions, {})

    def test_orb_never_carries_overnight(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(9, 45))
            pf = Portfolio("orb")
            pf.buy("BBB", 50, 10, iso(et(10, 15) - dt.timedelta(days=1)), stop=1, target=1000)
            pf.buy("AAA", 50, 10, iso(et(9, 40)), stop=1, target=1000)
            strategies.orb(pf, ctx)
            self.assertNotIn("BBB", pf.positions)
            self.assertIn("AAA", pf.positions)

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
            self.assertGreaterEqual(len(pf.positions["AAA"]["meta"]["info"]), 6)

    def test_oversold_only_near_close(self):
        with Root() as root:
            api = FakeApi(TODAY)
            pf = Portfolio("oversold")
            strategies.oversold(pf, ctx_for(api, root, et(11, 0)))
            self.assertEqual(pf.positions, {})
            strategies.oversold(pf, ctx_for(api, root, et(15, 40)))
            self.assertIn("CCC", pf.positions)
            self.assertIn("RSI2", pf.positions["CCC"]["meta"]["trigger"])

    def test_relstrength_weekly_and_benchmark(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(10, 30))
            pf = Portfolio("relstrength")
            strategies.relstrength(pf, ctx)
            n = len(pf.positions)
            self.assertGreater(n, 0)
            self.assertTrue(all(p["meta"]["info"] for p in pf.positions.values()))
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
            self.assertIn("+12.0%", pf.positions["BBB"]["meta"]["trigger"])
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
            self.assertEqual(sorted(v["rank"] for v in rep.values()), list(range(1, len(rep) + 1)))
            with open(os.path.join(root, "state", "dashboard.json")) as f:
                dash = json.load(f)
            self.assertEqual(len(dash["traders"]), len(run.load_cfg(root)["traders"]))

    def test_claude_trade_limits(self):
        with Root() as root:
            api = FakeApi(TODAY)
            features.build(api, root, TODAY)
            import sim.claude_cli as cc
            real = dt.datetime
            res = cc.trade("claude_news", {"orders": [
                {"action": "buy", "sym": "AAA", "weight": 0.9, "reason": "no stop"},
                {"action": "buy", "sym": "BBB", "weight": 0.9, "stop": 1.0, "reason": "ok",
                 "trigger": "קטליזטור", "info": [["חדשות", "דוח חזק"]]},
                {"action": "sell", "sym": "ZZZ"}], "note": "test"}, root, api)
            by = {r["sym"]: r for r in res["results"]}
            self.assertFalse(by["AAA"]["ok"])
            self.assertTrue(by["BBB"]["ok"])
            self.assertFalse(by["ZZZ"]["ok"])
            pf = Portfolio.load(root, "claude_news")
            pos = pf.positions["BBB"]
            self.assertLessEqual(pos["qty"] * pos["entry"], 10000 * 0.25 + 1)
            self.assertEqual(pos["meta"]["trigger"], "קטליזטור")
            self.assertEqual(pos["meta"]["info"][0], ["חדשות", "דוח חזק"])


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


class ResearchCheckTest(unittest.TestCase):
    def doc(self, **kw):
        src = {"title": "t", "url": "https://x.example", "kind": "news", "strength": 2, "date": "2027-01-04"}
        e = {"sym": "ABCD", "side": "buy", "why": "w", "against": "a", "sources": [src],
             "entry": {"type": "open", "until": "11:30"}, "max_price": 10.3, "stop": 9.6, "target": 11.5,
             "size_pct": 0.1, "exit_by": "2027-01-11"}
        e.update(kw)
        note = {"headline": "h", "summary": "s", "learned": [{"what": "x", "source": src, "led_to": None}], "skipped": []}
        from sim import research
        return {"plans": {t: ([e] if t == "claude_news" else []) for t in research.TRADERS},
                "notes": {t: note for t in research.TRADERS}}

    def bad(self, **kw):
        from sim import research
        return research.check_doc(self.doc(**kw), {"ABCD": 10.0}, "2027-01-05")

    def test_good_plan_passes(self):
        self.assertEqual(self.bad(), [])

    def test_rules_are_enforced(self):
        forum = [{"title": "t", "url": "https://x.example", "kind": "forum", "strength": 1, "date": "2027-01-04"}]
        for kw, word in (({"sources": forum}, "strength"), ({"max_price": 10.8, "target": 14}, "5%"),
                         ({"target": 10.6}, "reward"), ({"against": ""}, "against"), ({"exit_by": "2027-01-04"}, "past")):
            self.assertTrue(any(word in m for m in self.bad(**kw)), kw)


if __name__ == "__main__":
    unittest.main()


class RosterTest(unittest.TestCase):
    CAND = {"id": "rsi_hunter", "name": "צייד RSI", "kind": "rule", "strategy": "oversold",
            "params": {"rsi_max": 5}, "style": "סווינג קצר", "summary": "s", "source": "x",
            "persona": {"name": "דנה", "nickname": "n", "traits": ["a"], "bio": "b",
                        "dials": {"סיכון": 2}}, "pitch": "p"}

    def test_fire_and_hire(self):
        from sim import export, roster
        with Root() as root:
            with open(os.path.join(root, "config", "candidates.json"), "w") as f:
                json.dump({"pool": [self.CAND, dict(self.CAND, id="extra")], "seats": {"chaser": ["rsi_hunter"]}}, f)
            pf = Portfolio("chaser")
            pf.buy("AAA", 10.0, 100, "2026-12-15T15:00:00Z", stop=9)
            pf.mark({"AAA": 9.5})
            pf.save(root)
            run.append_equity(root, "chaser", "2026-12-15T15:00:00Z", 9950)
            with self.assertRaises(SystemExit):
                roster.fire("qqq", "rsi_hunter", root, offline=True)
            res = roster.fire("chaser", "rsi_hunter", root, reason="הפסדים", offline=True,
                              today="2026-12-16")
            self.assertLess(res["final_equity"], 10000)
            cfg = run.load_cfg(root)
            ids = [t["id"] for t in cfg["traders"]]
            self.assertIn("rsi_hunter", ids)
            self.assertNotIn("chaser", ids)
            self.assertEqual(len(ids), len(run.load_cfg(HERE)["traders"]))
            self.assertTrue(os.path.exists(os.path.join(root, res["archive"], "traders.json")))
            self.assertFalse(os.path.exists(Portfolio.path(root, "chaser")))
            with open(os.path.join(root, "config", "roster.json")) as f:
                hist = json.load(f)["history"]
            self.assertEqual(hist[0]["replaced_by"], "rsi_hunter")
            with open(os.path.join(root, "config", "candidates.json")) as f:
                left = json.load(f)
            self.assertEqual([c["id"] for c in left["pool"]], ["extra"])
            self.assertEqual(left["seats"], {"chaser": []})
            roster.hire("extra", root, today="2026-12-16")
            self.assertEqual(run.load_cfg(root)["traders"][-1]["id"], "qqq")   # benchmark stays last
            # the hire trades with its own settings, and the shared defaults stay untouched
            api = FakeApi(TODAY)
            run.tick(root, api, et(15, 40).astimezone(UTC))
            self.assertEqual(strategies.OVS["rsi_max"], 10)
            out = os.path.join(root, "out")
            n = export.export(root, out)
            self.assertEqual(n["roster"], 1)   # the fired record; the pool is empty
            with open(os.path.join(out, "traders.json")) as f:
                rows = {r["id"]: r for r in json.load(f)["rows"]}
            self.assertEqual(rows["rsi_hunter"]["persona"], "דנה")
            self.assertEqual(rows["rsi_hunter"]["hired"], "2026-12-16")

    def test_fire_sells_park_and_returns_to_pool(self):
        from sim import roster
        with Root() as root:
            with open(os.path.join(root, "config", "candidates.json"), "w") as f:
                json.dump({"pool": [self.CAND], "seats": {}}, f)
            pf = Portfolio("sniper_tqqq")
            pf.repark("QQQ", 500.0, "2026-12-23T15:00:00Z")
            self.assertGreater(pf.park["qty"], 0)
            pf.save(root)
            res = roster.fire("sniper_tqqq", "rsi_hunter", root, offline=True, today="2026-12-23", to_pool=True)
            self.assertGreater(res["final_equity"], 9980)          # park sold, not lost
            with open(os.path.join(root, "config", "candidates.json")) as f:
                pool = json.load(f)["pool"]
            self.assertEqual([c["id"] for c in pool], ["sniper_tqqq"])
            self.assertIn("חוזר מהחדר", pool[0]["pitch"])
            self.assertIsNone(roster.validate_candidate(pool[0], run.load_cfg(root)))

    def test_fire_manager(self):
        from sim import export, roster
        with Root() as root:
            mc = {"id": "mgr_strict", "name": "מנהל קשוח", "kind": "manager", "style": "s", "summary": "s",
                  "persona": {"name": "רות", "traits": ["קשוחה"], "bio": "b"},
                  "rules": {"dd_freeze": 0.10}, "rules_text": ["כלל"]}
            with open(os.path.join(root, "config", "candidates.json"), "w") as f:
                json.dump({"pool": [mc, dict(mc, id="bad", rules={"moon": 1})], "seats": {"manager": ["mgr_strict"]}}, f)
            with self.assertRaises(SystemExit):
                roster.fire("manager", "bad", root, today="2026-12-23")
            roster.fire("manager", "mgr_strict", root, today="2026-12-23")
            desk = run.load_cfg(root)["desk"]
            self.assertEqual(desk["manager"]["name"], "רות")
            self.assertEqual(desk["rules"]["dd_freeze"], 0.10)
            self.assertIn("max_traders_per_stock", desk["rules"])
            n = export.export(root, os.path.join(root, "out"))
            with open(os.path.join(root, "out", "manager.json")) as f:
                m = [r for r in json.load(f)["rows"] if r["row"] == "manager"][0]
            self.assertEqual(m["title"], "רות")
            self.assertTrue(m["mood"])

    def test_mood_and_case(self):
        from sim import case
        cfg = run.load_cfg(HERE)
        t = next(x for x in cfg["traders"] if x["id"] == "chaser")
        row = {"own_return": -0.03, "day_return": -0.025, "max_drawdown": -0.05, "trades": 3,
               "win_rate": 0.0, "open_positions": 5, "park_value": 100}
        e, label, why = case.mood(row)
        self.assertEqual(label, "בלחץ כבד" if e == "😣" else label)
        self.assertEqual(e, "😟")
        self.assertEqual(case.mood({"own_return": 0, "trades": 0, "open_positions": 0})[1], "מחכה לאות")
        self.assertEqual(case.mood(dict(row, max_drawdown=-0.12))[0], "😣")
        keep, expect, view = case.trader_case(t, row, "על תנאי")
        self.assertIn("-3.00%", keep)
        self.assertIn("אין לי הבטחה לרווח", expect)
        self.assertIn("-59.5%", view)

    def test_unknown_strategy_is_refused(self):
        from sim import roster
        with Root() as root:
            bad = dict(self.CAND, strategy="moonshot")
            self.assertIn("not implemented", roster.validate_candidate(bad, run.load_cfg(root)))


class NewStrategyTest(unittest.TestCase):
    def setUp(self):
        self._saved = {k: dict(v) for k, v in strategies.PARAMS.items()}

    def tearDown(self):
        for k, v in self._saved.items():
            strategies.PARAMS[k].clear()
            strategies.PARAMS[k].update(v)

    def test_company_names_are_not_funds(self):
        self.assertFalse(features.is_fund_name("10x Genomics, Inc. Class A Common Stock"))
        self.assertFalse(features.is_fund_name("Daily Journal Corp. (S.C.) Common Stock"))
        self.assertTrue(features.is_fund_name("Direxion Daily FAKE Bull 2X ETF"))
        self.assertTrue(features.is_fund_name("GraniteShares 2x Long NVDA Daily ETF"))
        self.assertTrue(features.is_fund_name("ProShares UltraPro QQQ"))

    def test_funds_are_marked(self):
        with Root() as root:
            rows = features.build(FakeApi(TODAY), root, TODAY)["rows"]
            self.assertTrue(rows["FFF"]["fund"])
            self.assertTrue(rows["TQQQ"]["fund"])
            self.assertFalse(rows["AAA"]["fund"])
            self.assertIsNotNone(rows["AAA"]["sd126"])

    def test_dipbuy_buys_near_close_and_exits_above_sma5(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 40))
            q = ctx["rows"]["QQQ"]
            low = q["close"] * 0.98
            ctx["prices"]["QQQ"] = low
            ctx["snaps"]["QQQ"] = {"dailyBar": {"h": q["close"] * 1.005, "l": low * 0.999}}
            strategies.DIP.update(trade="TQQQ", bull_only=False)
            pf = Portfolio("dip")
            strategies.dipbuy(pf, ctx)
            self.assertIn("TQQQ", pf.positions)
            self.assertLess(pf.cash, 300)
            self.assertIn("QQQ", pf.positions["TQQQ"]["meta"]["trigger"])
            strategies.dipbuy(pf, ctx)          # same day: never exits
            self.assertIn("TQQQ", pf.positions)
            nxt = ctx_for(api, root, et(15, 40) + dt.timedelta(days=1))
            nxt["prices"]["QQQ"] = q["close"] * 1.05
            strategies.dipbuy(pf, nxt)
            self.assertNotIn("TQQQ", pf.positions)

    def test_dipbuy_bull_only_waits_below_sma200(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 40))
            ctx["rows"]["QQQ"]["sma200"] = ctx["rows"]["QQQ"]["close"] * 2
            ctx["prices"]["QQQ"] = ctx["rows"]["QQQ"]["close"] * 0.97
            strategies.DIP.update(bull_only=True)
            pf = Portfolio("dip")
            strategies.dipbuy(pf, ctx)
            self.assertEqual(pf.positions, {})

    def test_trend_holds_above_sma200_once_a_day(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(10, 0))
            strategies.TREND.update(trade="QQQ")
            pf = Portfolio("trend")
            ctx["rows"]["QQQ"]["sma200"] = ctx["rows"]["QQQ"]["close"] * 0.9
            strategies.trend(pf, ctx)
            self.assertIn("QQQ", pf.positions)
            ctx["rows"]["QQQ"]["sma200"] = ctx["rows"]["QQQ"]["close"] * 1.1
            strategies.trend(pf, ctx)            # already acted today
            self.assertIn("QQQ", pf.positions)
            nxt = ctx_for(api, root, et(10, 0) + dt.timedelta(days=1))
            nxt["rows"]["QQQ"]["sma200"] = nxt["rows"]["QQQ"]["close"] * 1.1
            strategies.trend(pf, nxt)
            self.assertEqual(pf.positions, {})

    def test_leaders_monthly_skips_funds(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(10, 0))
            pf = Portfolio("leaders")
            strategies.leaders(pf, ctx)
            self.assertTrue(pf.positions)
            self.assertFalse(any(ctx["rows"][s]["fund"] for s in pf.positions))
            n = len(pf.positions)
            strategies.leaders(pf, ctx)
            self.assertEqual(len(pf.positions), n)
            self.assertEqual(pf.closed, [])

    def test_breakout52_marks_at_close_buys_next_open_and_trails(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 40))
            r = ctx["rows"]["BBB"]
            r.update(adv20=50e6, sma50=r["sma200"] * 1.1)
            ctx["prices"]["BBB"] = r["high52"] * 1.02
            ctx["prices"]["FFF"] = ctx["rows"]["FFF"]["high52"] * 1.02
            pf = Portfolio("b52")
            strategies.breakout52(pf, ctx)
            self.assertEqual(pf.positions, {})
            self.assertIn("BBB", [p[1] for p in pf.meta["pending"]])
            self.assertNotIn("FFF", [p[1] for p in pf.meta["pending"]])
            nxt = ctx_for(api, root, et(9, 50) + dt.timedelta(days=1))
            nxt["prices"]["BBB"] = 100.0
            strategies.breakout52(pf, nxt)
            p = pf.positions["BBB"]
            self.assertAlmostEqual(p["stop"], 75.0)
            self.assertLessEqual(p["qty"] * p["entry"], 10000 * 0.05 + 1)
            late = ctx_for(api, root, et(15, 45) + dt.timedelta(days=1))
            late["prices"]["BBB"] = 120.0
            strategies.breakout52(pf, late)
            self.assertAlmostEqual(pf.positions["BBB"]["stop"], 90.0)


    def test_overnight_rebound_buys_crash_near_close_sells_next_morning(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(15, 30))
            for s in ("BBB", "CCC", "DDD"):
                ctx["rows"][s]["adv20"] = 80e6
            b, c, d = (ctx["rows"][s]["close"] for s in ("BBB", "CCC", "DDD"))
            ctx["prices"].update(BBB=b * 0.80, CCC=c * 0.70, DDD=d * 0.90)      # -20%, -30%, -10%
            ctx["snaps"]["BBB"]["dailyBar"].update(h=b, l=b * 0.79)
            ctx["snaps"]["CCC"]["dailyBar"].update(h=c, l=c * 0.69)
            ctx["snaps"]["DDD"]["dailyBar"].update(h=d, l=d * 0.89)
            pf = Portfolio("night")
            pf.slip = 0.001
            strategies.overnight_rebound(pf, ctx)                 # 15:30: too early
            self.assertEqual(pf.positions, {})
            ctx = dict(ctx, now=et(15, 45), ts="2026-12-15T20:45:00Z")
            strategies.overnight_rebound(pf, ctx)
            self.assertEqual(sorted(pf.positions), ["BBB", "CCC"])   # DDD fell only 10%
            self.assertAlmostEqual(pf.positions["CCC"]["entry"], round(c * 0.70 * 1.001, 4))
            self.assertLessEqual(pf.positions["CCC"]["qty"] * pf.positions["CCC"]["entry"], 2500.01)
            self.assertIsNone(pf.positions["CCC"]["stop"])
            cash = pf.cash
            strategies.overnight_rebound(pf, dict(ctx, now=et(15, 50)))   # one batch a day
            self.assertEqual(pf.cash, cash)
            early = ctx_for(api, root, et(9, 35) + dt.timedelta(days=1))
            early["prices"].update(BBB=b, CCC=c)
            strategies.overnight_rebound(pf, early)
            self.assertEqual(len(pf.positions), 2)                # not before 09:45
            nxt = ctx_for(api, root, et(9, 45) + dt.timedelta(days=1))
            nxt["prices"].update(BBB=b, CCC=c)
            strategies.overnight_rebound(pf, nxt)
            self.assertEqual(pf.positions, {})
            self.assertTrue(all(t["pnl"] > 0 for t in pf.closed))


class RotationTest(unittest.TestCase):
    ETFS = ["XLK", "XLE", "XLF", "XLV", "XLI", "XLP", "XLU", "XLY", "XLB", "SPY", "GLD", "IWM", "EFA", "EEM", "TLT", "IEF"]

    def test_targets(self):
        up = [100 * 1.001 ** i for i in range(300)]
        dn = [100 * 0.999 ** i for i in range(300)]
        closes = {s: dn for s in strategies.ROT["universe"]}
        closes.update(XLE=[c * 1.0005 ** i for i, c in enumerate(up)], XLV=up, QQQ=up)
        w, sc = strategies.rotation_targets(closes)
        self.assertAlmostEqual(w["QQQ"], 0.5 + 1 / 6)          # QQQ in the top 3 adds to the core
        self.assertAlmostEqual(w["XLE"], 1 / 6)
        self.assertAlmostEqual(w["XLV"], 1 / 6)
        closes = {s: dn for s in strategies.ROT["universe"]}
        w, _ = strategies.rotation_targets(closes)
        self.assertAlmostEqual(w["IEF"], 0.5)                   # nothing positive: the safe asset

    def test_gideon_rotates_once_a_month_and_is_not_frozen(self):
        with Root() as root:
            api = FakeApi(TODAY, symbols=["AAA", "BBB", "CCC", "DDD", "EEE", "QQQ", "TQQQ", "FFF"] + self.ETFS)
            run.tick(root, api, et(9, 50).astimezone(UTC))
            pf = Portfolio.load(root, "gideon")
            self.assertIn("QQQ", pf.positions)
            self.assertEqual(len(pf.positions), len(pf.meta["targets"]))
            q = pf.positions["QQQ"]["qty"] * pf.positions["QQQ"]["last"]
            self.assertAlmostEqual(q / pf.equity({}), pf.meta["targets"]["QQQ"], delta=0.03)
            n = len(pf.closed)
            run.tick(root, api, et(10, 50).astimezone(UTC))
            self.assertEqual(len(Portfolio.load(root, "gideon").closed), n)   # holds until next month
            self.assertEqual(Portfolio.load(root, "gideon").meta["rebal_month"], "2026-12")


class ManagerOrderTest(unittest.TestCase):
    def test_manager_sell_order_runs_at_next_tick(self):
        from sim import manager
        with Root() as root:
            for tid, sym in (("oversold", "NVDS"), ("claude_news", "BBB")):
                pf = Portfolio(tid)
                pf.buy(sym, 10.0, 100, "2026-12-14T15:00:00Z")
                pf.save(root)
            manager.queue_sell(root, "oversold", "NVDS", "תעודה הפוכה ממונפת")
            manager.queue_sell(root, "claude_news", "BBB", "סיכון", qty=40)
            api = FakeApi(TODAY, symbols=["AAA", "BBB", "CCC", "DDD", "EEE", "QQQ", "TQQQ", "FFF", "NVDS"])
            run.tick(root, api, et(9, 50).astimezone(UTC))
            ov, cn = Portfolio.load(root, "oversold"), Portfolio.load(root, "claude_news")
            self.assertNotIn("NVDS", ov.positions)
            self.assertIn("הוראת המנהל", ov.closed[-1]["reason"])
            self.assertEqual(cn.positions["BBB"]["qty"], 60)
            self.assertEqual(cn.closed[-1]["sym"], "BBB")
            self.assertEqual(manager._orders(root), [])
            log = manager.read_log(root, TODAY.isoformat())
            self.assertEqual([l["action"] for l in log if l["action"] == "sell"], ["sell", "sell"])


class EarlyCloseTest(unittest.TestCase):
    def test_overnight_rebound_on_a_13_00_close(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(12, 45))
            ctx["close_et"] = et(13, 0)
            b = ctx["rows"]["BBB"]["close"]
            ctx["rows"]["BBB"]["adv20"] = 80e6
            ctx["prices"]["BBB"] = b * 0.8
            ctx["snaps"]["BBB"]["dailyBar"].update(h=b, l=b * 0.79)
            pf = Portfolio("night")
            strategies.overnight_rebound(pf, dict(ctx, now=et(12, 30)))      # before close-20
            self.assertEqual(pf.positions, {})
            strategies.overnight_rebound(pf, ctx)
            self.assertIn("BBB", pf.positions)


class ManagerTest(unittest.TestCase):
    def _mgr(self, root, pfs, rows, prices, extra=None):
        from sim import manager
        cfg = run.load_cfg(root)
        return manager.attach(root, cfg, pfs, rows, prices, et(11, 0), "2026-12-15T16:00:00Z", extra), cfg

    def test_house_rules(self):
        from sim import manager
        with Root() as root:
            rows = {"AAA": {"close": 10.0}, "PEN": {"close": 2.0}, "ETF": {"close": 20.0, "fund": True}}
            prices = {"AAA": 12.0, "PEN": 2.0, "ETF": 20.0}
            a, b = Portfolio("relstrength"), Portfolio("oversold")
            a.buy("ZZZ", 10, 1, "t")
            b.buy("ZZZ", 10, 1, "t")
            o = Portfolio("orb")
            self._mgr(root, {"orb": o}, dict(rows, ZZZ={"close": 10.0}), dict(prices, ZZZ=10.0),
                      {"relstrength": a, "oversold": b})
            self.assertIsNone(o.buy("AAA", 12.0, 10, "t"))        # +20% today
            self.assertIsNone(o.buy("ZZZ", 10.0, 10, "t"))        # two traders already hold it
            self.assertIsNone(o.buy("ETF", 20.0, 10, "t"))        # a fund
            o.buy("PEN", 2.0, 2000, "t")                          # penny: 5% cap
            self.assertLessEqual(o.positions["PEN"]["qty"] * 2.0, 10000 * 0.05 + 1)
            log = manager.read_log(root, TODAY.isoformat())
            self.assertEqual([l["rule"] for l in log][:3], ["זינוק שכבר קרה", "יותר מדי סוחרים באותה מניה", "תעודת סל"])

    def test_drawdown_halves_then_freezes(self):
        with Root() as root:
            metrics.write_daily_point(root, "momentum", "2026-12-14", 8800)  # -12% from the start
            pf = Portfolio("momentum")
            pf.cash = 8800
            self._mgr(root, {"momentum": pf}, {"AAA": {"close": 10.0}}, {"AAA": 10.0})
            pf.buy("AAA", 10.0, 50, "t")
            self.assertEqual(pf.positions["AAA"]["qty"], 25)
            metrics.write_daily_point(root, "chaser", "2026-12-14", 8400)
            ch = Portfolio("chaser")
            ch.cash = 8400
            self._mgr(root, {"chaser": ch}, {"AAA": {"close": 10.0}}, {"AAA": 10.0})
            self.assertIsNone(ch.buy("AAA", 10.0, 50, "t"))

    def test_day_loss_halt_lasts_the_session(self):
        from sim import manager
        with Root() as root:
            metrics.write_daily_point(root, "orb", "2026-12-14", 10000)
            o = Portfolio("orb")
            o.cash = 9600                                           # -4% today, no buy attempted
            self._mgr(root, {"orb": o}, {"AAA": {"close": 10.0}}, {"AAA": 10.0})
            self.assertIn("orb", json.load(open(os.path.join(root, "state", "manager", "halts.json")))["traders"])
            o.cash = 9950                                           # recovered to -0.5%
            self._mgr(root, {"orb": o}, {"AAA": {"close": 10.0}}, {"AAA": 10.0})
            self.assertIsNone(o.buy("AAA", 10.0, 10, "t"))         # still halted today
            cfg = run.load_cfg(root)
            manager.attach(root, cfg, {"orb": o}, {"AAA": {"close": 10.0}}, {"AAA": 10.0},
                           et(11, 0) + dt.timedelta(days=1), "2026-12-16T16:00:00Z")
            self.assertIsNotNone(o.buy("AAA", 10.0, 10, "t"))      # next session: free again

    def test_index_traders_skip_stock_rules(self):
        with Root() as root:
            cfg = run.load_cfg(root)
            cfg["traders"].append({"id": "dip", "kind": "rule", "strategy": "dipbuy"})
            from sim import manager
            pf = Portfolio("dip")
            manager.attach(root, cfg, {"dip": pf}, {"TQQQ": {"close": 50.0, "fund": True}},
                           {"TQQQ": 50.0}, et(15, 40), "t")
            self.assertTrue(pf.buy("TQQQ", 50.0, 190, "t"))


class ParkTest(unittest.TestCase):
    def test_idle_cash_parks_and_funds_buys(self):
        pf = Portfolio("x")
        pf.unpark(400.0)
        pf.repark("QQQ", 400.0, "t1")
        self.assertEqual(pf.park["qty"], 24)                 # 24 * 400.2 = 9604.8
        self.assertLess(pf.cash, 400)
        eq0 = pf.equity({"QQQ": 400.0})
        # a strategy sees all of it as cash and spends 5,000
        pf.unpark(410.0)
        self.assertGreater(pf.cash, 9800)
        pf.buy("AAA", 50.0, 100, "t2")
        pf.repark("QQQ", 410.0, "t2")
        self.assertGreaterEqual(pf.cash, 0)
        self.assertEqual(pf.park["qty"], 24 - math.ceil((5002.5 - (eq0 - 24 * 400.0)) / 409.795))
        self.assertLess(pf.cash, 410)
        # the parked gain is tracked apart from trading
        self.assertGreater(pf.park_pnl({"QQQ": 410.0}), 200)
        total = pf.equity({"QQQ": 410.0, "AAA": 50.0})
        self.assertAlmostEqual(total, 10000 + pf.park_pnl({"QQQ": 410.0}) - 100 * 50 * 0.0005, delta=3)

    def test_tick_parks_every_trader_but_the_benchmark(self):
        with Root() as root:
            api = FakeApi(TODAY)
            run.tick(root, api, et(11, 0).astimezone(UTC))
            for t in run.load_cfg(root)["traders"]:
                if t["kind"] != "rule":
                    continue
                pf = Portfolio.load(root, t["id"])
                if t["id"] == "qqq":
                    self.assertFalse(pf.park.get("qty"))
                else:
                    self.assertGreater(pf.park["qty"], 0, t["id"])
                    self.assertLess(pf.cash, 25 + 1000)
                    self.assertNotIn("QQQ", pf.positions)

    def test_manager_ignores_the_parked_loss(self):
        from sim import manager
        with Root() as root:
            metrics.write_daily_point(root, "momentum", "2026-12-14", 8000, -2000)   # all from the park
            pf = Portfolio("momentum")
            manager.attach(root, run.load_cfg(root), {"momentum": pf}, {"AAA": {"close": 10.0}},
                           {"AAA": 10.0}, et(11, 0), "t")
            pf.buy("AAA", 10.0, 50, "t")
            self.assertEqual(pf.positions["AAA"]["qty"], 50)


class ResearchPlanTest(unittest.TestCase):
    def _plan(self, root, entries, final=True):
        from sim import plans
        os.makedirs(os.path.join(root, "state", "plans"), exist_ok=True)
        with open(plans.path(root, TODAY.isoformat()), "w") as f:
            json.dump({"final": final, "plans": {"r1": entries}}, f)

    def test_plan_entries_exits_and_status(self):
        from sim import plans
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = ctx_for(api, root, et(9, 40))
            ctx["root"] = root
            b = ctx["rows"]["BBB"]["close"]
            self._plan(root, [
                {"sym": "BBB", "why": "דוח חזק", "entry": {"type": "limit", "price": b, "until": "11:00"},
                 "max_price": b * 1.02, "stop": b * 0.95, "target": b * 1.10, "size_pct": 0.5,
                 "exit_by": TODAY.isoformat(), "against": "השוק חלש",
                 "sources": [{"title": "x", "kind": "news", "strength": 3, "date": "2026-12-14"}]},
                {"sym": "CCC", "why": "y", "entry": {"type": "above", "price": 10**6, "until": "10:00"},
                 "max_price": 10**7, "stop": 1, "target": 10**8, "size_pct": 0.1},
                {"sym": "DDD", "why": "z", "entry": {"type": "open"}, "max_price": 9, "stop": 5, "target": 4, "size_pct": 0.1}])
            self.assertIn("BBB", plans.symbols(root, TODAY.isoformat()))
            pf = Portfolio("r1")
            ctx["prices"]["BBB"] = b * 1.01
            strategies.research_plan(pf, ctx)                    # before 09:45: nothing
            self.assertEqual(pf.positions, {})
            ctx = dict(ctx, now=et(9, 45))
            strategies.research_plan(pf, ctx)                    # above the limit: waits
            self.assertEqual(pf.positions, {})
            ctx["prices"]["BBB"] = b * 0.99
            strategies.research_plan(pf, ctx)
            p = pf.positions["BBB"]
            self.assertLessEqual(p["qty"] * p["entry"], 2500.01)  # size capped at 25%
            st = pf.meta["plan"]["status"]
            self.assertEqual(st["BBB"], "bought")
            self.assertTrue(st["DDD"].startswith("skipped"))
            strategies.research_plan(pf, dict(ctx, now=et(10, 30)))
            self.assertEqual(pf.meta["plan"]["status"]["CCC"], "expired")
            strategies.research_plan(pf, dict(ctx, now=et(15, 40)))
            self.assertIn("BBB", pf.positions)
            strategies.research_plan(pf, dict(ctx, now=et(15, 45)))   # exit_by today, 15:45
            self.assertEqual(pf.positions, {})
            self.assertEqual(pf.closed[-1]["reason"], "plan: exit date")

    def test_no_final_plan_no_buys_and_max_price(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = dict(ctx_for(api, root, et(10, 0)), root=root)
            b = ctx["rows"]["BBB"]["close"]
            e = {"sym": "BBB", "why": "w", "entry": {"type": "open"}, "max_price": b * 0.9,
                 "stop": b * 0.5, "target": b * 2, "size_pct": 0.1}
            self._plan(root, [e], final=False)
            pf = Portfolio("r1")
            strategies.research_plan(pf, ctx)
            self.assertEqual(pf.positions, {})
            self.assertEqual(pf.meta["plan"]["status"]["BBB"], "waiting for the final plan")
            self._plan(root, [e], final=True)
            strategies.research_plan(pf, ctx)
            self.assertEqual(pf.meta["plan"]["status"]["BBB"], "waiting: above max price")

    def test_switch_day_sells_unkept_holdings(self):
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = dict(ctx_for(api, root, et(9, 45)), root=root, plan_switch=True)
            b, c = ctx["rows"]["BBB"]["close"], ctx["rows"]["CCC"]["close"]
            pf = Portfolio("r1")
            pf.buy("BBB", b, 10, "t0", b * 0.5, b * 2, "old")
            pf.buy("CCC", c, 10, "t0", None, None, "old")
            self._plan(root, [{"sym": "BBB", "why": "still good", "entry": {"type": "keep"},
                               "stop": b * 0.8, "target": b * 1.5, "exit_by": "2026-12-20"}])
            strategies.research_plan(pf, ctx)
            self.assertEqual(sorted(pf.positions), ["BBB"])
            self.assertAlmostEqual(pf.positions["BBB"]["stop"], b * 0.8)
            self.assertEqual(pf.closed[-1]["reason"], "plan switch: not supported by the research")

    def test_effective_switches_on_plan_from(self):
        t = {"id": "x", "kind": "claude", "strategy": "claude_news", "plan_from": "2026-12-31", "plan_params": {"cap": 0.05}}
        self.assertEqual(run.effective(t, "2026-12-30")["strategy"], "claude_news")
        self.assertEqual(run.effective(t, "2026-12-31")["strategy"], "research_plan")
        self.assertEqual(run.effective(t, "2026-12-31")["params"], {"cap": 0.05})


class SipFallbackTest(unittest.TestCase):
    def test_stale_iex_uses_recent_sip_bar_only(self):
        now = dt.datetime(2026, 12, 15, 15, 15, tzinfo=dt.timezone.utc)
        class Api:
            def bars(self, syms, tf, start, end=None, feed="sip", adjustment="all"):
                assert feed == "sip" and end <= "2026-12-15T14:59:00Z"
                return {"JAZZ": [{"t": "2026-12-15T14:58:00Z", "c": 101.5}],
                        "OLD": [{"t": "2026-12-15T14:40:00Z", "c": 5.0}]}
        ctx = {"prices": {"AAA": 10.0}}
        got = run.sip_fallback(Api(), ctx, now, {"AAA", "JAZZ", "OLD"})
        self.assertEqual(ctx["prices"]["JAZZ"], 101.5)
        self.assertNotIn("OLD", ctx["prices"])          # 35 minutes old: too stale
        self.assertEqual(list(got), ["JAZZ"])
        self.assertEqual(run.sip_fallback(Api(), {"prices": {"JAZZ": 1}}, now, {"JAZZ"}), {})


class PlanOpenEntryTest(unittest.TestCase):
    def test_open_entry_without_price_buys(self):
        from sim import plans
        with Root() as root:
            api = FakeApi(TODAY)
            ctx = dict(ctx_for(api, root, et(10, 0)), root=root)
            b = ctx["rows"]["BBB"]["close"]
            os.makedirs(os.path.join(root, "state", "plans"), exist_ok=True)
            with open(plans.path(root, TODAY.isoformat()), "w") as f:
                json.dump({"final": True, "plans": {"r1": [{"sym": "BBB", "why": "w", "entry": {"type": "open"},
                           "max_price": b * 2, "stop": b * 0.5, "target": b * 1.5, "size_pct": 0.1}]}}, f)
            pf = Portfolio("r1")
            strategies.research_plan(pf, ctx)
            self.assertIn("BBB", pf.positions)
            self.assertEqual(pf.meta["plan"]["status"]["BBB"], "bought")
