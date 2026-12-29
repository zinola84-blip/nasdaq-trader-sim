"""Paper portfolio that follows the public Telegram channel @kikarhashuk, separate from the desk.

kikar/calls.json is the only input; the portfolio is recomputed from it on every run.
Each call: {"post": id, "ts": post time UTC ISO, "action": "open"|"close", "symbol", "side": "long"|"short",
"pct": share of equity (default .25), "explicit": true if he named the trade, false if interpreted, "view": Hebrew}
A call fills at the open of the first regular-session 5-minute bar at least 15 minutes after the post.
Prices are adjusted for splits and dividends; short borrow fees are not modelled.
Usage: python -m kikar.replay
Two results: "live" starts at state.json's live_from with the calls still open then (the real test);
"history" starts at the first call and was built with hindsight about which posts to read as calls.
"""
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

from sim.alpaca import Alpaca

HERE = os.path.dirname(os.path.abspath(__file__))
ET, UTC = ZoneInfo("America/New_York"), dt.timezone.utc
CASH, SLIP, DELAY = 10_000.0, 0.0005, dt.timedelta(minutes=15)
MAX_GROSS = 1.0                      # no leverage: long + short value never opened above equity


def when(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def regular(t):
    e = when(t).astimezone(ET)
    return e.weekday() < 5 and dt.time(9, 30) <= e.time() < dt.time(16)


def replay(calls, bars):
    """bars: {symbol: regular-session 5Min bars, oldest first}. QQQ must be present."""
    cash, pos, closed, daily, notes = CASH, {}, [], {}, []
    px = {}
    queue = sorted(calls, key=lambda c: c["ts"])
    at = {}
    for s, rows in bars.items():
        for b in rows:
            at.setdefault(b["t"], {})[s] = b
    equity = lambda: cash + sum(p["qty"] * px[s] for s, p in pos.items())
    for t in sorted(at):
        for s, b in at[t].items():
            px[s] = b["o"]
        rest = []
        for c in queue:
            s = c["symbol"]
            if when(c["ts"]) + DELAY > when(t) or s not in at[t]:
                rest.append(c)
                continue
            if s in pos and (c["action"] == "close" or (pos[s]["qty"] > 0) != (c["side"] == "long")):
                p = pos.pop(s)
                fill = px[s] * (1 - SLIP if p["qty"] > 0 else 1 + SLIP)
                cash += p["qty"] * fill
                closed.append(dict(p, symbol=s, exit=fill, closed=t, exit_post=c["post"],
                                   pnl=round(p["qty"] * (fill - p["entry"]), 2)))
            elif c["action"] == "close":
                notes.append("post %s: close %s ignored, not held" % (c["post"], s))
            if c["action"] == "open" and s not in pos:
                eq = equity()
                room = eq * MAX_GROSS - sum(abs(p["qty"]) * px[x] for x, p in pos.items())
                sign = 1 if c["side"] == "long" else -1
                fill = px[s] * (1 + sign * SLIP)
                n = int(min(eq * c.get("pct", .25), max(room, 0)) // fill)
                if n:
                    cash -= sign * n * fill
                    pos[s] = {"qty": sign * n, "entry": fill, "opened": t, "post": c["post"],
                              "explicit": c.get("explicit", False), "view": c.get("view", "")}
                else:
                    notes.append("post %s: no room for %s" % (c["post"], s))
        queue = rest
        for s, b in at[t].items():
            px[s] = b["c"]
        daily[when(t).astimezone(ET).date().isoformat()] = [round(equity(), 2), px.get("QQQ")]
    open_ = [dict(p, symbol=s, last=px[s], pnl=round(p["qty"] * (px[s] - p["entry"]), 2))
             for s, p in pos.items()]
    q0 = next((b["o"] for b in bars.get("QQQ", [])), None)
    return {"equity": round(equity(), 2), "qqq": round(CASH * px["QQQ"] / q0, 2) if q0 else None,
            "open": open_, "closed": closed, "pending": queue, "notes": notes,
            "daily": [[d, e, round(CASH * q / q0, 2)] for d, (e, q) in daily.items() if q]}


def live_calls(calls, start):
    """Calls still open at start are entered at start; later calls keep their own time."""
    held = {}
    for c in sorted(calls, key=lambda c: c["ts"]):
        if when(c["ts"]) < when(start):
            held.pop(c["symbol"], None)
            if c["action"] == "open":
                held[c["symbol"]] = dict(c, ts=start)
    return list(held.values()) + [c for c in calls if when(c["ts"]) >= when(start)]


def main():
    calls = json.load(open(os.path.join(HERE, "calls.json")))
    live_from = json.load(open(os.path.join(HERE, "state.json")))["live_from"]
    start = min([c["ts"][:10] for c in calls] + [live_from[:10]])
    end = (dt.datetime.now(UTC) - dt.timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = Alpaca().bars({"QQQ"} | {c["symbol"] for c in calls}, "5Min", start, end)
    bars = {s: [b for b in r if regular(b["t"])] for s, r in raw.items()}
    after = {s: [b for b in r if when(b["t"]) >= when(live_from)] for s, r in bars.items()}
    out = {"live": replay(live_calls(calls, live_from), after) if any(after.values()) else
           {"equity": CASH, "qqq": CASH, "open": [], "closed": [], "daily": [], "notes": [],
            "pending": live_calls(calls, live_from)},
           "history": replay(calls, bars)}
    json.dump(out, open(os.path.join(HERE, "result.json"), "w"), ensure_ascii=False, indent=1)
    for name, r in out.items():
        print(name, "equity", r["equity"], "qqq", r["qqq"], "pending", len(r["pending"]), r["notes"])
        for p in r["open"] + r["closed"]:
            print("  ", p["symbol"], p["qty"], round(p["entry"], 2), "->", p.get("exit", p.get("last")),
                  p["opened"], p.get("closed", "open"), p["pnl"])


if __name__ == "__main__":
    main()
