"""Rule-based traders. Each strategy is run(pf, ctx) and mutates the portfolio.

ctx keys:
  now      datetime in America/New_York
  ts       ISO timestamp (UTC) used for fills
  rows     {sym: features row}  (from features.json, data up to yesterday)
  prices   {sym: current price}
  bars5    {sym: [5-minute bars of today, oldest first, t as ISO UTC]}
  open_et, close_et  today's session open / close (datetime, New York)
"""
import datetime as dt

from .indicators import rsi
from .portfolio import shares_for_risk


def _at(ctx, hh, mm):
    return ctx["now"].replace(hour=hh, minute=mm, second=0, microsecond=0)


def _near_close(ctx, minutes=15):
    return ctx["now"] >= ctx["close_et"] - dt.timedelta(minutes=minutes)


def _parse(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00"))


# ======================================================================
# 1. Opening-range breakout (day trade, flat by the close)
# ======================================================================
ORB = {"range_min": 30, "entry_until": (11, 30), "max_trades_day": 3, "max_open": 3,
       "risk": 0.01, "cap": 0.30, "r_multiple": 2.0}


def orb(pf, ctx):
    now, ts, tz = ctx["now"], ctx["ts"], ctx["now"].tzinfo
    day = now.date().isoformat()
    if pf.meta.get("day") != day:
        pf.meta.update({"day": day, "trades_today": 0, "traded": []})

    # flatten everything near the close
    if _near_close(ctx):
        for sym in list(pf.positions):
            px = ctx["prices"].get(sym) or pf.positions[sym]["last"]
            pf.sell(sym, px, ts, "flat by close")
        return

    pf.check_exits(ctx["bars5"], ts)

    range_end = ctx["open_et"] + dt.timedelta(minutes=ORB["range_min"])
    if not (range_end <= now < _at(ctx, *ORB["entry_until"])):
        return
    if pf.meta["trades_today"] >= ORB["max_trades_day"] or len(pf.positions) >= ORB["max_open"]:
        return

    equity = pf.equity(ctx["prices"])
    cands = []
    for sym, bars in ctx["bars5"].items():
        if (sym in pf.positions or sym not in ctx["rows"] or sym == "QQQ"
                or sym in pf.meta.get("traded", [])):
            continue
        rng, after = [], []
        for b in bars:
            start = _parse(b["t"]).astimezone(tz)
            if start < ctx["open_et"]:
                continue
            if start < range_end:
                rng.append(b)
            elif start + dt.timedelta(minutes=5) <= now:   # completed bars only
                after.append(b)
        if len(rng) < ORB["range_min"] // 5 - 1 or not after:
            continue
        hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
        width = (hi - lo) / hi
        if not (0.005 <= width <= 0.04):
            continue
        firsts = [i for i, b in enumerate(after) if b["c"] > hi]
        if not firsts or firsts[0] < len(after) - 3:      # fresh: broke out in the last 15 min
            continue
        price = ctx["prices"].get(sym)
        if not price or price > hi * 1.01 or price <= (hi + lo) / 2:
            continue
        prev = ctx["rows"][sym]["close"]
        cands.append((price / prev - 1, sym, price, hi, lo))

    for _, sym, price, hi, lo in sorted(cands, reverse=True):
        if pf.meta["trades_today"] >= ORB["max_trades_day"] or len(pf.positions) >= ORB["max_open"]:
            break
        stop = round((hi + lo) / 2, 4)
        target = round(price + ORB["r_multiple"] * (price - stop), 4)
        qty = shares_for_risk(equity, pf.cash, price, stop, ORB["risk"], ORB["cap"])
        if pf.buy(sym, price, qty, ts, stop, target,
                  "ORB %.2f-%.2f" % (lo, hi), range_high=hi, range_low=lo):
            pf.meta["trades_today"] += 1
            pf.meta.setdefault("traded", []).append(sym)  # one ORB trade per symbol per day


# ======================================================================
# 2. Momentum / VCP-lite (swing): trend template + tight 10-day base breakout
# ======================================================================
MOM = {"max_open": 8, "risk": 0.01, "cap": 0.20, "stop_floor": 0.92, "target": 1.25,
       "breakeven_at": 1.10}


def momentum_setup(r):
    try:
        trend = (r["close"] > r["sma50"] > r["sma150"] > r["sma200"]
                 and r["sma200_prev"] and r["sma200"] > r["sma200_prev"]
                 and r["close"] >= 0.75 * r["high52"] and r["close"] >= 1.30 * r["low52"])
        tight = (r["high10"] - r["low10"]) / r["high10"] <= 0.10
        dry = r["avgvol10"] < r["avgvol50"]
        return bool(trend and tight and dry)
    except (TypeError, KeyError, ZeroDivisionError):
        return False


def momentum(pf, ctx):
    ts, prices = ctx["ts"], ctx["prices"]
    pf.check_exits(ctx["bars5"], ts)

    if _near_close(ctx):
        for sym in list(pf.positions):
            p, r, px = pf.positions[sym], ctx["rows"].get(sym), prices.get(sym)
            if not px:
                continue
            if r and r.get("sma50") and px < r["sma50"]:
                pf.sell(sym, px, ts, "close below SMA50")
            elif px >= p["entry"] * MOM["breakeven_at"] and (p["stop"] or 0) < p["entry"]:
                p["stop"] = p["entry"]
                pf.note(ts, "%s stop to breakeven" % sym)
        return

    if ctx["now"] < _at(ctx, 9, 45) or len(pf.positions) >= MOM["max_open"]:
        return
    equity = pf.equity(prices)
    cands = []
    for sym, r in ctx["rows"].items():
        if sym in pf.positions or sym == "QQQ" or not momentum_setup(r):
            continue
        px = prices.get(sym)
        if px and r["high10"] < px <= r["high10"] * 1.03:
            cands.append((r["r63"] or 0, sym, px, r))
    for _, sym, px, r in sorted(cands, reverse=True):
        if len(pf.positions) >= MOM["max_open"]:
            break
        stop = round(max(r["low10"], px * MOM["stop_floor"]), 4)
        qty = shares_for_risk(equity, pf.cash, px, stop, MOM["risk"], MOM["cap"])
        pf.buy(sym, px, qty, ts, stop, round(px * MOM["target"], 4),
               "VCP breakout over %.2f" % r["high10"])


# ======================================================================
# 3. Oversold bounce (RSI(2) pullback in an uptrend), decided near the close
# ======================================================================
OVS = {"max_open": 10, "cap": 0.10, "rsi_max": 10, "stop": 0.90, "max_days": 14}


def oversold(pf, ctx):
    ts, prices, now = ctx["ts"], ctx["prices"], ctx["now"]
    pf.check_exits(ctx["bars5"], ts)
    if not _near_close(ctx, 30):
        return
    for sym in list(pf.positions):
        p, r, px = pf.positions[sym], ctx["rows"].get(sym), prices.get(sym)
        if not px or not r:
            continue
        sma5 = (sum(r["closes30"][-4:]) + px) / 5
        held = (now.date() - _parse(p["opened"]).date()).days
        if px > sma5:
            pf.sell(sym, px, ts, "close above SMA5")
        elif held >= OVS["max_days"]:
            pf.sell(sym, px, ts, "time stop")

    if len(pf.positions) >= OVS["max_open"]:
        return
    equity = pf.equity(prices)
    cands = []
    for sym, r in ctx["rows"].items():
        px = prices.get(sym)
        if sym in pf.positions or sym == "QQQ" or not px or not r.get("sma200"):
            continue
        if px <= r["sma200"]:
            continue
        v = rsi(r["closes30"] + [px], 2)
        if v is not None and v < OVS["rsi_max"]:
            cands.append((v, sym, px))
    for v, sym, px in sorted(cands):
        if len(pf.positions) >= OVS["max_open"]:
            break
        qty = shares_for_risk(equity, pf.cash, px, None, 0, OVS["cap"])
        pf.buy(sym, px, qty, ts, round(px * OVS["stop"], 4), None, "RSI2 %.1f" % v)


# ======================================================================
# 4. Relative strength leaders, rebalanced weekly (no market-regime gate since 2026-12-18)
# ======================================================================
RS = {"hold": 10, "buffer": 15}


def rs_score(r):
    vals = [r.get(k) for k in ("r63", "r126", "r189", "r252")]
    if any(v is None for v in vals):
        return None
    return 0.4 * vals[0] + 0.2 * vals[1] + 0.2 * vals[2] + 0.2 * vals[3]


def relstrength(pf, ctx):
    ts, prices, now = ctx["ts"], ctx["prices"], ctx["now"]
    week = "%d-W%02d" % now.isocalendar()[:2]
    if pf.meta.get("week") == week or now < _at(ctx, 10, 0):
        return
    ranked = []
    for sym, r in ctx["rows"].items():
        px = prices.get(sym)
        if sym == "QQQ" or not px or not r.get("sma200") or px <= r["sma200"]:
            continue
        s = rs_score(r)
        if s is not None:
            ranked.append((s, sym, px))
    ranked.sort(reverse=True)
    keep = {sym for _, sym, _ in ranked[:RS["buffer"]]}
    for sym in list(pf.positions):
        if sym not in keep and prices.get(sym):
            pf.sell(sym, prices[sym], ts, "dropped out of RS top %d" % RS["buffer"])
    equity = pf.equity(prices)
    slot = equity / RS["hold"]
    for s, sym, px in ranked[:RS["hold"]]:
        if len(pf.positions) >= RS["hold"]:
            break
        if sym not in pf.positions:
            pf.buy(sym, px, int(slot // (px * 1.001)), ts, None, None, "RS score %.2f" % s)
    pf.meta["week"] = week


# ======================================================================
# 6. Momentum chaser (aggressive): buys the day's strongest movers on volume
# ======================================================================
CHASE = {"max_open": 5, "cap": 0.20, "min_gain": 0.08, "near_high": 0.97, "rel_vol": 1.0,
         "stop": 0.90, "trail": 0.90, "max_days": 5, "max_buys_tick": 2}


def chaser(pf, ctx):
    ts, prices, now, snaps = ctx["ts"], ctx["prices"], ctx["now"], ctx.get("snaps", {})
    pf.check_exits(ctx["bars5"], ts)
    # trail stops up behind the day's high, time stop
    for sym in list(pf.positions):
        p, px = pf.positions[sym], prices.get(sym)
        if not px:
            continue
        hi = max(p.get("meta", {}).get("high", p["entry"]), px)
        p.setdefault("meta", {})["high"] = hi
        new_stop = round(hi * CHASE["trail"], 4)
        if new_stop > (p.get("stop") or 0):
            p["stop"] = new_stop
        held = (now.date() - _parse(p["opened"]).date()).days
        if held >= CHASE["max_days"] and _near_close(ctx, 20):
            pf.sell(sym, px, ts, "time stop")
    if not (_at(ctx, 9, 45) <= now < ctx["close_et"] - dt.timedelta(minutes=30)):
        return
    if len(pf.positions) >= CHASE["max_open"]:
        return
    elapsed = max((now - ctx["open_et"]).total_seconds() / 23400, 0.05)  # share of the session gone
    cands = []
    for sym, r in ctx["rows"].items():
        px = prices.get(sym)
        if sym in pf.positions or sym == "QQQ" or not px or not r.get("close"):
            continue
        gain = px / r["close"] - 1
        if gain < CHASE["min_gain"]:
            continue
        day = (snaps.get(sym) or {}).get("dailyBar") or {}
        hi, vol = day.get("h"), day.get("v") or 0
        if hi and px < hi * CHASE["near_high"]:
            continue                       # already fading off the high
        # IEX volume is a small slice of the tape: compare pace against the IEX-free baseline loosely
        if r.get("avgvol20") and vol / (r["avgvol20"] * elapsed) < CHASE["rel_vol"] * 0.03:
            continue
        cands.append((gain, sym, px))
    equity = pf.equity(prices)
    buys = 0
    for gain, sym, px in sorted(cands, reverse=True):
        if len(pf.positions) >= CHASE["max_open"] or buys >= CHASE["max_buys_tick"]:
            break
        qty = shares_for_risk(equity, pf.cash, px, None, 0, CHASE["cap"])
        if pf.buy(sym, px, qty, ts, round(px * CHASE["stop"], 4), None,
                  "chase +%.1f%% today" % (gain * 100), high=px):
            buys += 1


# ======================================================================
# 5. Benchmark: buy QQQ once, hold
# ======================================================================
def benchmark(pf, ctx):
    px = ctx["prices"].get("QQQ")
    if "QQQ" not in pf.positions and px:
        pf.buy("QQQ", px, int(pf.cash // (px * 1.001)), ctx["ts"], None, None, "benchmark")


STRATEGIES = {"orb": orb, "momentum": momentum, "oversold": oversold,
              "relstrength": relstrength, "benchmark": benchmark, "chaser": chaser}
