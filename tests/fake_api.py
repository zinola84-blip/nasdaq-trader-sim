"""Deterministic stand-in for the Alpaca client, for offline tests."""
import datetime as dt
import math
import random
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def _days(end, n):
    out, d = [], end
    while len(out) < n:
        d -= dt.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out[::-1]


class FakeApi:
    def __init__(self, today, symbols=None, seed=7, is_open=True):
        self.today = today
        self.symbols = symbols or ["AAA", "BBB", "CCC", "DDD", "EEE", "QQQ", "TQQQ", "FFF"]
        self.names = {"QQQ": "Invesco QQQ Trust", "TQQQ": "ProShares UltraPro QQQ",
                      "FFF": "Direxion Daily FAKE Bull 2X ETF"}
        self.rng = random.Random(seed)
        self.is_open = is_open
        self.daily = {s: self._daily(s) for s in self.symbols}
        self.intraday = {}
        self.price_override = {}

    def _daily(self, sym):
        days = _days(self.today, 300)
        px, out = 50 + 10 * self.symbols.index(sym), []
        drift = {"DDD": -0.0005, "AAA": 0.003}.get(sym, 0.002)
        noise = 0.004 if sym == "AAA" else 0.01
        for i, d in enumerate(days):
            px *= 1 + drift + self.rng.gauss(0, noise)
            if sym == "CCC" and i >= len(days) - 3:
                px *= 0.95  # sharp pullback -> oversold
            out.append({"t": d.isoformat() + "T05:00:00Z", "o": px, "h": px * 1.01,
                        "l": px * 0.99, "c": px, "v": 2_000_000})
        if sym == "AAA":  # tight 10-day base below the high
            base = out[-11]["c"]
            for b in out[-10:]:
                b.update(o=base, h=base * 1.02, l=base * 0.98, c=base, v=800_000)
        return out

    def clock(self):
        return {"is_open": self.is_open, "timestamp": "x"}

    def calendar(self, s, e):
        return [{"date": s, "open": "09:30", "close": "16:00"}]

    def nasdaq_assets(self, with_names=False):
        syms = [s for s in self.symbols if s != "QQQ"]
        if with_names:
            return {s: self.names.get(s, s + " Inc. Common Stock") for s in syms}
        return syms

    def bars(self, symbols, timeframe, start, end=None, feed="sip", adjustment="all"):
        if timeframe == "1Day":
            return {s: self.daily[s] for s in symbols if s in self.daily}
        return {s: self.intraday.get(s, []) for s in symbols if self.intraday.get(s)}

    def snapshots(self, symbols, feed="iex"):
        out = {}
        for s in symbols:
            px = self.price_override.get(s) or (self.daily[s][-1]["c"] if s in self.daily else None)
            if px:
                out[s] = {"latestTrade": {"p": px, "t": "2099-01-01T00:00:00.123456789Z"}, "dailyBar": {"t": self.today.isoformat(), "c": px}}
        return out
