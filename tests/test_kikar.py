import unittest
from kikar.replay import live_calls, replay


def bar(t, o, c):
    return {"t": t, "o": o, "c": c}


class Kikar(unittest.TestCase):
    T = ["2026-12-28T14:30:00Z", "2026-12-28T14:45:00Z", "2026-12-28T15:00:00Z"]

    def run_(self, calls, spy=(100, 100, 90)):
        return replay(calls, {"QQQ": [bar(t, 50, 50) for t in self.T],
                              "SPY": [bar(t, p, p) for t, p in zip(self.T, spy)]})

    def call(self, ts, **k):
        return dict({"post": 1, "ts": ts, "action": "open", "symbol": "SPY", "side": "short"}, **k)

    def test_short_gains_when_price_falls_and_fill_waits_15_min(self):
        r = self.run_([self.call("2026-12-28T14:25:00Z")])
        self.assertEqual(r["open"][0]["opened"], self.T[1])
        self.assertEqual(r["open"][0]["qty"], -25)
        self.assertAlmostEqual(r["equity"], 10000 + 25 * (99.95 - 90), 1)

    def test_close_and_reverse(self):
        r = self.run_([self.call("2026-12-28T10:00:00Z"), self.call("2026-12-28T14:45:00Z", side="long", post=2)])
        self.assertGreater(r["closed"][0]["pnl"], 0)
        self.assertGreater(r["open"][0]["qty"], 0)

    def test_no_leverage_and_future_call_pending(self):
        r = self.run_([self.call("2026-12-28T10:00:00Z", pct=5), self.call("2026-12-29T10:00:00Z")])
        self.assertLessEqual(abs(r["open"][0]["qty"]) * 100, 10000)
        self.assertEqual(len(r["pending"]), 1)

    def test_live_start_keeps_only_calls_still_open(self):
        calls = [self.call("2026-12-01T10:00:00Z"), self.call("2026-12-02T10:00:00Z", action="close"),
                 self.call("2026-12-03T10:00:00Z", symbol="GLD", side="long"),
                 self.call("2026-12-30T10:00:00Z", symbol="VGK")]
        got = live_calls(calls, "2026-12-29T05:30:00+00:00")
        self.assertEqual([(c["symbol"], c["ts"][:10]) for c in got], [("GLD", "2026-12-29"), ("VGK", "2026-12-30")])


if __name__ == "__main__":
    unittest.main()
