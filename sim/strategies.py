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


def _pct(x, signed=True):
    return ("%+.1f%%" if signed else "%.1f%%") % (x * 100)


def _px(x):
    return "$%.2f" % x if x >= 1 else "$%.4f" % x


def _exit_lines(px, stop, target, qty, equity):
    """INFO lines every buy shares: stop, target, money at risk, position size."""
    out = []
    if stop:
        out.append(["סטופ", "%s (%s)" % (_px(stop), _pct(stop / px - 1))])
    if target:
        out.append(["יעד", "%s (%s)" % (_px(target), _pct(target / px - 1))])
    if qty and equity:
        out.append(["גודל פוזיציה", "%d מניות · %s מהתיק" % (qty, _pct(qty * px / equity, False))])
        if stop:
            out.append(["סיכון בעסקה", "$%.0f (%s מהתיק)" % ((px - stop) * qty, _pct((px - stop) * qty / equity, False))])
    return out


# ======================================================================
# 1. Opening-range breakout (day trade, flat by the close)
# ======================================================================
ORB = {"range_min": 30, "entry_until": (11, 30), "max_trades_day": 3, "max_open": 3,
       "risk": 0.01, "cap": 0.30, "r_multiple": 2.0,
       "flat_min": 25}


def orb(pf, ctx):
    now, ts, tz = ctx["now"], ctx["ts"], ctx["now"].tzinfo
    day = now.date().isoformat()
    if pf.meta.get("day") != day:
        pf.meta.update({"day": day, "trades_today": 0, "traded": []})

    # a day trader never carries a position overnight: anything from an earlier day goes now
    for sym in list(pf.positions):
        if _parse(pf.positions[sym]["opened"]).astimezone(tz).date() < now.date():
            px = ctx["prices"].get(sym) or pf.positions[sym]["last"]
            pf.sell(sym, px, ts, "carried overnight: flattened at the next session")

    # flatten everything near the close (the last scheduled backup run is 20 minutes before it)
    if _near_close(ctx, ORB["flat_min"]):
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
        brk = _parse(after[firsts[0]]["t"]).astimezone(tz)
        cands.append((price / prev - 1, sym, price, hi, lo, brk.strftime("%H:%M"), width))

    for gap, sym, price, hi, lo, brk, width in sorted(cands, reverse=True):
        if pf.meta["trades_today"] >= ORB["max_trades_day"] or len(pf.positions) >= ORB["max_open"]:
            break
        stop = round((hi + lo) / 2, 4)
        target = round(price + ORB["r_multiple"] * (price - stop), 4)
        qty = shares_for_risk(equity, pf.cash, price, stop, ORB["risk"], ORB["cap"])
        info = [["טווח פתיחה (30 דק')", "%s – %s · רוחב %s" % (_px(lo), _px(hi), _pct(width, False))],
                ["נר הפריצה", "נר 5 דק' של %s ET נסגר מעל %s" % (brk, _px(hi))],
                ["מחיר בכניסה", "%s · %s מסגירת אתמול" % (_px(price), _pct(gap))],
                ["כלל סטופ", "אמצע הטווח"], ["כלל יעד", "פי 2 מהסיכון (2R)"],
                ["יציאה", "סגירת כל הפוזיציות לפני סוף היום"]]
        if pf.buy(sym, price, qty, ts, stop, target,
                  "ORB %.2f-%.2f" % (lo, hi), range_high=hi, range_low=lo,
                  trigger="פריצה מעל טווח הפתיחה %s ב-%s ET" % (_px(hi), brk),
                  info=info + _exit_lines(price, stop, target, qty, equity)):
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
        target = round(px * MOM["target"], 4)
        qty = shares_for_risk(equity, pf.cash, px, stop, MOM["risk"], MOM["cap"])
        info = [["מגמה", "מחיר > SMA50 %s > SMA150 %s > SMA200 %s (עולה)" % (_px(r["sma50"]), _px(r["sma150"]), _px(r["sma200"]))],
                ["מול שיא 52 שבועות", _pct(px / r["high52"] - 1)],
                ["מעל שפל 52 שבועות", _pct(px / r["low52"] - 1)],
                ["בסיס 10 ימים", "%s – %s · רוחב %s" % (_px(r["low10"]), _px(r["high10"]), _pct((r["high10"] - r["low10"]) / r["high10"], False))],
                ["ייבוש מחזור", "ממוצע 10 ימים = %s מממוצע 50" % _pct(r["avgvol10"] / r["avgvol50"], False)],
                ["תשואה 3 חודשים", _pct(r["r63"] or 0)],
                ["כלל יציאה", "יעד 25%, סטופ לנקודת כניסה ב-10%+, סגירה מתחת SMA50"]]
        pf.buy(sym, px, qty, ts, stop, target,
               "VCP breakout over %.2f" % r["high10"],
               trigger="פריצה מעל בסיס צר של 10 ימים (%s) במגמה עולה" % _px(r["high10"]),
               info=info + _exit_lines(px, stop, target, qty, equity))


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
            cands.append((v, sym, px, r))
    for v, sym, px, r in sorted(cands, key=lambda c: c[0]):
        if len(pf.positions) >= OVS["max_open"]:
            break
        qty = shares_for_risk(equity, pf.cash, px, None, 0, OVS["cap"])
        stop = round(px * OVS["stop"], 4)
        sma5 = (sum(r["closes30"][-4:]) + px) / 5
        c = r["closes30"]
        info = [["RSI(2)", "%.1f (סף: מתחת ל-%d)" % (v, OVS["rsi_max"])],
                ["מעל SMA200", "%s (SMA200 %s)" % (_pct(px / r["sma200"] - 1), _px(r["sma200"]))],
                ["ירידה ב-3 ימים", _pct(px / c[-3] - 1) if len(c) >= 3 else "—"],
                ["SMA5 עכשיו", "%s · יוצאים כשסוגרים מעליו" % _px(sma5)],
                ["כלל יציאה", "מעל SMA5, או אחרי %d יום, או סטופ 10%%" % OVS["max_days"]]]
        pf.buy(sym, px, qty, ts, stop, None, "RSI2 %.1f" % v,
               trigger="ירידה חדה (RSI2 %.1f) בתוך מגמה עולה" % v,
               info=info + _exit_lines(px, stop, None, qty, equity))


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
    for i, (s, sym, px) in enumerate(ranked[:RS["hold"]]):
        if len(pf.positions) >= RS["hold"]:
            break
        if sym not in pf.positions:
            r = ctx["rows"][sym]
            qty = int(slot // (px * 1.001))
            info = [["דירוג חוזק יחסי", "#%d מתוך %d מניות מעל SMA200" % (i + 1, len(ranked))],
                    ["ציון משוקלל", "%.2f (40%% 3ח' + 20%% כל אחד 6/9/12ח')" % s],
                    ["תשואה 3 / 6 / 12 חודשים", " / ".join(_pct(r[k]) for k in ("r63", "r126", "r252"))],
                    ["מעל SMA200", _pct(px / r["sma200"] - 1)],
                    ["כלל יציאה", "נמכרת אם יורדת מטופ %d באיזון השבועי" % RS["buffer"]]]
            pf.buy(sym, px, qty, ts, None, None, "RS score %.2f" % s,
                   trigger="מקום %d בדירוג החוזק היחסי השבועי" % (i + 1),
                   info=info + _exit_lines(px, None, None, qty, equity))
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
        cands.append((gain, sym, px, hi, vol, r))
    equity = pf.equity(prices)
    buys = 0
    cands.sort(key=lambda c: c[0], reverse=True)
    for rank, (gain, sym, px, hi, vol, r) in enumerate(cands, 1):
        if len(pf.positions) >= CHASE["max_open"] or buys >= CHASE["max_buys_tick"]:
            break
        qty = shares_for_risk(equity, pf.cash, px, None, 0, CHASE["cap"])
        stop = round(px * CHASE["stop"], 4)
        info = [["עלייה היום", "%s מסגירת אתמול %s" % (_pct(gain), _px(r["close"]))],
                ["מהשיא היומי", _pct(px / hi - 1) if hi else "—"],
                ["מחזור היום (IEX)", "{:,}".format(int(vol))],
                ["מקום בין העולים", "#%d מתוך %d מועמדים" % (rank, len(cands))],
                ["כלל יציאה", "סטופ נגרר 10%% מתחת לשיא, יציאה אחרי %d ימים" % CHASE["max_days"]]]
        if pf.buy(sym, px, qty, ts, stop, None,
                  "chase +%.1f%% today" % (gain * 100), high=px,
                  trigger="עלתה %s היום ונסחרת ליד השיא היומי" % _pct(gain),
                  info=info + _exit_lines(px, stop, None, qty, equity)):
            buys += 1


# ======================================================================
# 7-10. Strategies from the 2026-12-22 backtest (desk-plan.md). Decisions once a day.
# ======================================================================
def _first_tick(ctx, pf, key):
    """True once per session, at the first tick from 09:45 ET ("the next open")."""
    day = ctx["now"].date().isoformat()
    if ctx["now"] < _at(ctx, 9, 45) or pf.meta.get(key) == day:
        return False
    pf.meta[key] = day
    return True


def _sessions_held(pf, sym, ctx):
    """Trading sessions a position has lived through, counted on the first tick of each day."""
    p = pf.positions[sym]
    m = p.setdefault("meta", {})
    day = ctx["now"].date().isoformat()
    if m.get("seen") != day:
        m["seen"] = day
        m["sessions"] = m.get("sessions", 0) + 1
    return m["sessions"] - 1          # 0 on the day it was bought


def simple_rsi(closes, n=2):
    """RSI with simple averages of the last n changes (as in the backtest)."""
    if len(closes) < n + 1:
        return None
    ch = [closes[i] - closes[i - 1] for i in range(len(closes) - n, len(closes))]
    up, dn = sum(max(c, 0) for c in ch) / n, sum(max(-c, 0) for c in ch) / n
    if dn == 0:
        return 100.0
    return 100 - 100 / (1 + up / dn)


def _all_in(pf, ctx, sym, why, trigger, info):
    px = ctx["prices"].get(sym)
    if not px or sym in pf.positions:
        return None
    qty = int(pf.cash // (px * 1.001))
    eq = pf.equity(ctx["prices"])
    return pf.buy(sym, px, qty, ctx["ts"], None, None, why, trigger=trigger,
                  info=info + _exit_lines(px, None, None, qty, eq))


DIP = {"trade": "TQQQ", "bull_only": True, "range_pos": 0.20, "rsi_max": 10, "max_days": 10}


def dipbuy(pf, ctx):
    """Buy `trade` with all the cash near the close of a sharp QQQ down day; out above SMA5."""
    q, prices, now = ctx["rows"].get("QQQ"), ctx["prices"], ctx["now"]
    qpx, sym = prices.get("QQQ"), DIP["trade"]
    if pf.positions and qpx:
        for s in list(pf.positions):
            _sessions_held(pf, s, ctx)
    if not (q and qpx and _near_close(ctx, 30)):
        return
    sma5 = (sum(q["closes30"][-4:]) + qpx) / 5
    for s in list(pf.positions):
        held = pf.positions[s]["meta"].get("sessions", 1) - 1
        if held < 1 or not prices.get(s):
            continue                                   # no same-day exit
        if qpx > sma5:
            pf.sell(s, prices[s], ctx["ts"], "QQQ closed above its SMA5")
        elif held >= DIP["max_days"]:
            pf.sell(s, prices[s], ctx["ts"], "time stop (%d sessions)" % DIP["max_days"])
    if pf.positions:
        return
    day = (ctx.get("snaps", {}).get("QQQ") or {}).get("dailyBar") or {}
    hi, lo = max(day.get("h") or qpx, qpx), min(day.get("l") or qpx, qpx)
    pos = (qpx - lo) / (hi - lo) if hi > lo else None
    r2 = simple_rsi(q["closes30"] + [qpx], 2)
    if DIP["bull_only"] and not (q.get("sma200") and qpx > q["sma200"]):
        return
    if not ((pos is not None and pos < DIP["range_pos"]) or (r2 is not None and r2 < DIP["rsi_max"])):
        return
    info = [["QQQ עכשיו", "%s · %s מסגירת אתמול" % (_px(qpx), _pct(qpx / q["close"] - 1))],
            ["מיקום בטווח היום", "%s מהשפל (סף: מתחת ל-20%%)" % (_pct(pos, False) if pos is not None else "—")],
            ["RSI(2) של QQQ", "%.1f (סף: מתחת ל-%d)" % (r2, DIP["rsi_max"]) if r2 is not None else "—"],
            ["QQQ מול SMA200", "%s (SMA200 %s)" % (_pct(qpx / q["sma200"] - 1), _px(q["sma200"])) if q.get("sma200") else "—"],
            ["כלל יציאה", "QQQ סוגר מעל SMA5 (עכשיו %s) או אחרי %d ימי מסחר. בלי סטופ" % (_px(sma5), DIP["max_days"])]]
    _all_in(pf, ctx, sym, "QQQ dip, buy %s" % sym, "יום ירידה חד ב-QQQ: קנייה של %s בסוף היום" % sym, info)


TREND = {"trade": "TQQQ"}


def trend(pf, ctx):
    """Hold `trade` while QQQ closed above its SMA200 yesterday, else cash. Acts at the open."""
    if not _first_tick(ctx, pf, "acted"):
        return
    q, sym = ctx["rows"].get("QQQ"), TREND["trade"]
    if not (q and q.get("sma200")):
        return
    bull = q["close"] > q["sma200"]
    for s in list(pf.positions):
        if (not bull or s != sym) and ctx["prices"].get(s):
            pf.sell(s, ctx["prices"][s], ctx["ts"], "QQQ closed below its SMA200" if not bull else "switch")
    if bull and sym not in pf.positions:
        info = [["QQQ בסגירה אחרונה", "%s · SMA200 %s (%s)" % (_px(q["close"]), _px(q["sma200"]), _pct(q["close"] / q["sma200"] - 1))],
                ["כלל", "מחזיקים %s כל עוד QQQ סוגר מעל SMA200, מזומן כשמתחת" % sym]]
        _all_in(pf, ctx, sym, "trend on, hold %s" % sym, "QQQ סגר מעל ממוצע 200: מחזיקים %s" % sym, info)


def _sharpe126(r):
    if r.get("r126") is None or not r.get("sd126"):
        return None
    return r["r126"] / (r["sd126"] * (126 ** 0.5))


LEAD = {"universe": 50, "keep": 20, "hold": 10, "weight": 0.10}


def leaders(pf, ctx):
    """Monthly: the 10 best risk-adjusted 6-month gainers among the 50 most traded stocks."""
    month = ctx["now"].strftime("%Y-%m")
    if pf.meta.get("month") == month or ctx["now"] < _at(ctx, 9, 45):
        return
    rows, prices = ctx["rows"], ctx["prices"]
    big = sorted((r.get("adv20") or 0, s) for s, r in rows.items() if not r.get("fund"))[-LEAD["universe"]:]
    ranked = []
    for _, s in big:
        r = rows[s]
        sc = _sharpe126(r)
        if sc is not None and r.get("sma200") and r["close"] > r["sma200"]:
            ranked.append((sc, s))
    ranked.sort(reverse=True)
    if not ranked:
        return
    keep = {s for _, s in ranked[:LEAD["keep"]]}
    for s in list(pf.positions):
        if s not in keep and prices.get(s):
            pf.sell(s, prices[s], ctx["ts"], "out of the top %d leaders" % LEAD["keep"])
    eq = pf.equity(prices)
    for i, (sc, s) in enumerate(ranked):
        if len(pf.positions) >= LEAD["hold"]:
            break
        px = prices.get(s)
        if s in pf.positions or not px:
            continue
        r = rows[s]
        qty = int(min(eq * LEAD["weight"], pf.cash) // (px * 1.001))
        info = [["דירוג", "#%d מתוך %d המניות הנסחרות ביותר מעל SMA200" % (i + 1, len(big))],
                ["ציון (תשואה/תנודתיות, חצי שנה)", "%.2f" % sc],
                ["תשואה 6 חודשים", _pct(r["r126"])],
                ["מחזור דולרי יומי", "$%.0fM" % ((r.get("adv20") or 0) / 1e6)],
                ["כלל יציאה", "נמכרת אם יורדת מטופ %d באיזון החודשי" % LEAD["keep"]]]
        pf.buy(s, px, qty, ctx["ts"], None, None, "leader #%d" % (i + 1),
               trigger="מקום %d במובילות החודש" % (i + 1), info=info + _exit_lines(px, None, None, qty, eq))
    pf.meta["month"] = month


B52 = {"min_price": 5.0, "min_adv": 10e6, "weight": 0.05, "max_open": 20, "stop": 0.75, "trail": 0.75}


def breakout52(pf, ctx):
    """Buy liquid stocks that closed at a new 52-week high; 25% trailing stop on closes."""
    rows, prices, ts = ctx["rows"], ctx["prices"], ctx["ts"]
    pf.check_exits(ctx["bars5"], ts)
    if _near_close(ctx, 30):
        # trail on the close, then mark tomorrow's buys
        for s, p in pf.positions.items():
            px = prices.get(s)
            if px:
                hc = max(p.setdefault("meta", {}).get("high_close", p["entry"]), px)
                p["meta"]["high_close"] = hc
                p["stop"] = max(p.get("stop") or 0, round(hc * B52["trail"], 4))
        day = ctx["now"].date().isoformat()
        # rescan at every tick of the last half hour: the scan nearest the close decides
        sig = []
        for s, r in rows.items():
            px = prices.get(s)
            if (s in pf.positions or r.get("fund") or not px or px < B52["min_price"]
                    or (r.get("adv20") or 0) < B52["min_adv"] or not r.get("sma200")
                    or not (r.get("sma50") or 0) > r["sma200"] or px <= r["high52"]):
                continue
            sc = _sharpe126(r)
            if sc is not None:
                sig.append([sc, s, px, r["high52"]])
        sig.sort(reverse=True)
        pf.meta.update(marked=day, scans=(pf.meta.get("scans", 0) + 1 if pf.meta.get("marked") == day else 1),
                       pending=sig[:B52["max_open"]], pending_day=day)
        return
    if not pf.meta.get("pending") or pf.meta.get("pending_day") == ctx["now"].date().isoformat():
        return
    if not _first_tick(ctx, pf, "bought"):
        return
    eq = pf.equity(prices)
    for sc, s, sig_px, h52 in pf.meta.pop("pending"):
        if len(pf.positions) >= B52["max_open"]:
            break
        px = prices.get(s)
        if s in pf.positions or not px:
            continue
        qty = int(min(eq * B52["weight"], pf.cash) // (px * 1.001))
        stop = round(px * B52["stop"], 4)
        info = [["האות", "סגירה של %s מעל שיא 52 שבועות %s" % (_px(sig_px), _px(h52))],
                ["ציון (תשואה/תנודתיות, חצי שנה)", "%.2f" % sc],
                ["מגמה", "SMA50 מעל SMA200, מחזור דולרי יומי $%.0fM" % ((rows.get(s, {}).get("adv20") or 0) / 1e6)],
                ["כלל יציאה", "סטופ נגרר 25% מתחת לסגירה הגבוהה ביותר, בלי יעד"]]
        pf.buy(s, px, qty, ts, stop, None, "52-week high breakout",
               trigger="שבירת שיא 52 שבועות אתמול, קנייה בפתיחה", high_close=px,
               info=info + _exit_lines(px, stop, None, qty, eq))


# ======================================================================
# 5. Benchmark: buy QQQ once, hold
# ======================================================================
def benchmark(pf, ctx):
    px = ctx["prices"].get("QQQ")
    if "QQQ" not in pf.positions and px:
        pf.buy("QQQ", px, int(pf.cash // (px * 1.001)), ctx["ts"], None, None, "benchmark",
               trigger="מדד ייחוס: קנייה חד-פעמית של QQQ והחזקה",
               info=[["כלל", "קנה והחזק, בלי יציאות"]])


NIGHT = {"min_fall": 0.15, "max_range_pos": 0.25, "min_price": 5.0, "min_dollar_vol": 50e6,
         "max_open": 4, "cap": 0.25, "entry_from": 20, "entry_until": 5}


def overnight_rebound(pf, ctx):
    """Buy liquid stocks that crashed 15%+ today and sit near the day low, ~15 minutes before the
    close; sell everything at the first tick from 09:45 ET the next trading day. No stop."""
    rows, prices, snaps, ts, now = ctx["rows"], ctx["prices"], ctx.get("snaps", {}), ctx["ts"], ctx["now"]
    day = now.date().isoformat()
    # exit: anything bought on an earlier day goes at the first tick from 09:45
    if now >= _at(ctx, 9, 45):
        for sym in list(pf.positions):
            p = pf.positions[sym]
            if ((p.get("meta") or {}).get("day") or p["opened"][:10]) < day:
                px = prices.get(sym)
                if px:
                    pf.sell(sym, px, ts, "overnight: sold after the open")
    if pf.meta.get("entered") == day or pf.positions:
        return
    if not (now >= ctx["close_et"] - dt.timedelta(minutes=NIGHT["entry_from"])
            and now <= ctx["close_et"] - dt.timedelta(minutes=NIGHT["entry_until"])):
        return
    sig = []
    for sym, r in rows.items():
        px, prev = prices.get(sym), r.get("close")
        if r.get("fund") or not px or not prev or px < NIGHT["min_price"]:
            continue
        adv = r.get("adv20") or (r.get("avgvol20") or 0) * prev
        if adv < NIGHT["min_dollar_vol"]:
            continue
        fall = px / prev - 1
        if fall > -NIGHT["min_fall"]:
            continue
        bar = (snaps.get(sym) or {}).get("dailyBar") or {}
        hi, lo = max(bar.get("h") or px, px), min(bar.get("l") or px, px)
        pos = (px - lo) / (hi - lo) if hi > lo else 0.0
        if pos >= NIGHT["max_range_pos"]:
            continue
        sig.append((fall, sym, px, prev, pos, hi, lo, adv))
    pf.meta["entered"] = day
    pf.meta["scan"] = {"day": day, "found": len(sig)}
    sig.sort()
    eq = pf.equity(prices)
    for fall, sym, px, prev, pos, hi, lo, adv in sig[:NIGHT["max_open"]]:
        qty = int(min(eq * NIGHT["cap"], pf.cash) // (px * 1.002))
        if qty <= 0:
            break
        info = [["האות", "ירידה של %s היום (סגירת אתמול %s)" % (_pct(fall), _px(prev))],
                ["מיקום בטווח היום", "%s מהשפל (סף: מתחת ל-25%%). טווח %s–%s" % (_pct(pos, False), _px(lo), _px(hi))],
                ["מחזור דולרי יומי", "$%.0fM (סף: $50M)" % (adv / 1e6)],
                ["דירוג", "%d מתוך %d מניות שעברו את הסף היום" % (sig.index((fall, sym, px, prev, pos, hi, lo, adv)) + 1, len(sig))],
                ["כלל יציאה", "מכירה של הכול מחר בפתיחה (09:45 ניו יורק), בלי סטופ ובלי יעד"]]
        pf.buy(sym, px, qty, ts, None, None, "overnight rebound",
               trigger="קריסה של %s היום, ליד השפל: קנייה לפני הסגירה ללילה אחד" % _pct(fall), day=day,
               info=info + _exit_lines(px, None, None, qty, eq))


ROT = {"universe": ["XLK", "XLE", "XLF", "XLV", "XLI", "XLP", "XLU", "XLY", "XLB", "QQQ", "SPY",
                    "GLD", "IWM", "EFA", "EEM", "TLT"],
       "safe": "IEF", "core": "QQQ", "core_w": 0.50, "top": 3, "lookbacks": [63, 126, 252]}


def rotation_symbols():
    return sorted(set(ROT["universe"]) | {ROT["safe"], ROT["core"]})


def rotation_targets(closes):
    """closes: {sym: [daily closes through the previous session]}. Returns ({sym: weight}, scores)."""
    scores = {}
    for s in ROT["universe"]:
        c = closes.get(s) or []
        if len(c) > max(ROT["lookbacks"]):
            scores[s] = sum(c[-1] / c[-1 - n] - 1 for n in ROT["lookbacks"]) / len(ROT["lookbacks"])
    top = sorted(scores, key=lambda k: -scores[k])[:ROT["top"]]
    slot = (1 - ROT["core_w"]) / ROT["top"]
    w = {ROT["core"]: ROT["core_w"]}
    for s in top:
        k = s if scores[s] > 0 else ROT["safe"]
        w[k] = w.get(k, 0) + slot
    return w, scores


def core_rotation(pf, ctx):
    """The manager's own account: half QQQ, half the 3 strongest of 16 index/sector ETFs,
    rebalanced at the first tick from 09:45 ET of each month (and at his start)."""
    now, prices, ts = ctx["now"], ctx["prices"], ctx["ts"]
    month = now.strftime("%Y-%m")
    if pf.meta.get("rebal_month") == month or now < _at(ctx, 9, 45):
        return
    closes = ctx.get("etf_closes") or {}
    w, scores = rotation_targets(closes)
    need = set(w) | set(pf.positions)
    if len(scores) < len(ROT["universe"]) // 2 or any(not prices.get(s) for s in need):
        pf.note(ts, "ROTATION waiting: missing prices or history")
        return
    eq = pf.equity(prices)
    want = {s: int(eq * w.get(s, 0) // (prices[s] * 1.001)) for s in need}
    ranked = sorted(scores, key=lambda k: -scores[k])
    info = [["הכלל", "50% ב-QQQ, ועוד שליש מהחצי השני בכל אחת משלוש התעודות החזקות מתוך 16"],
            ["הדירוג (ממוצע תשואות 3, 6 ו-12 חודשים)", " · ".join("%s %s" % (k, _pct(scores[k])) for k in ranked[:5])],
            ["היעד", " · ".join("%s %.0f%%" % (k, v * 100) for k, v in sorted(w.items(), key=lambda x: -x[1]))],
            ["הבא בתור", "איזון מחדש ביום המסחר הראשון של החודש הבא, 09:45 ניו יורק"]]
    for s in sorted(need):                       # sells first, to free cash
        have = pf.positions.get(s, {}).get("qty", 0)
        if have > want[s]:
            pf.sell_qty(s, have - want[s], prices[s], ts, "איזון חודשי: היעד %.0f%%" % (w.get(s, 0) * 100))
    for s in sorted(need, key=lambda k: -w.get(k, 0)):
        have = pf.positions.get(s, {}).get("qty", 0)
        if want[s] > have:
            pf.add(s, prices[s], want[s] - have, ts, "monthly rotation",
                   trigger="איזון חודשי: %s ביעד %.0f%% מהתיק" % (s, w[s] * 100), info=info)
    pf.meta.update(rebal_month=month, targets=w, scores={k: round(v, 4) for k, v in scores.items()})


def vacant(pf, ctx):
    """A held seat: no trades. Its cash parks in the index until the new trader starts."""
    return None


# tunable settings per strategy; a hire can override them with "params" in config/traders.json
PLAN = {"cap": 0.25, "max_open": 6, "first_entry": (9, 45), "exit_time": (15, 45), "max_buys": 99}


def _hm(s):
    h, m = str(s).split(":")
    return int(h), int(m)


def _src_line(s_):
    kind = {"news": "חדשות", "analyst": "אנליסט", "forum": "פורום", "filing": "דיווח רשמי"}.get(s_.get("kind"), s_.get("kind") or "מקור")
    head = "%s, חוזק %s/3%s" % (kind, s_.get("strength", "?"), (", " + s_["date"]) if s_.get("date") else "")
    return ["מקור (%s)" % head, (s_.get("title") or "") + ((" · " + s_["url"]) if s_.get("url") else "")]


def research_plan(pf, ctx):
    """Carry out today's researched plan (sim.plans). Trades only on a file marked final.
    Entries: from 09:45 ET, on the plan's own condition, never above max_price, before `until`.
    Exits: the plan's stop or target, or 15:45 ET on exit_by. Holdings without a plan meta keep their
    stored stop/target. On the switch day (ctx['plan_switch']) holdings the final plan does not
    'keep' are sold at 09:45. Status per entry goes to pf.meta['plan'] for the dashboard."""
    from . import plans as P
    prices, ts, now = ctx["prices"], ctx["ts"], ctx["now"]
    day = now.date().isoformat()
    doc = ctx.get("plan_doc")
    if doc is None:
        doc = P.load(ctx.get("root", "."), day)
    final = bool(doc.get("final"))
    entries = (doc.get("plans") or {}).get(pf.id) or []
    st = pf.meta.setdefault("plan", {})
    if st.get("day") != day:
        st.clear()
        st.update({"day": day, "status": {}})
    st["final"] = final
    status = st["status"]
    after_open = now >= _at(ctx, *PLAN["first_entry"])
    keep = {e["sym"]: e for e in entries if final and (e.get("entry") or {}).get("type") == "keep" and e.get("sym")}
    # holdings the plan keeps are managed by the plan from now on
    for sym, e in keep.items():
        p = pf.positions.get(sym)
        if p and not P.problems(e):
            p["stop"], p["target"] = e["stop"], e["target"]
            p.setdefault("meta", {}).update(plan_day=day, exit_by=e.get("exit_by") or day, plan_why=e.get("why"))
            status[sym] = "kept"
    # exits
    for sym in list(pf.positions):
        p = pf.positions[sym]
        m = p.get("meta") or {}
        px = prices.get(sym)
        if not px:
            continue
        if p.get("stop") and px <= p["stop"]:
            pf.sell(sym, px, ts, "plan: stop" if m.get("plan_day") else "stop")
        elif p.get("target") and px >= p["target"]:
            pf.sell(sym, px, ts, "plan: target" if m.get("plan_day") else "target")
        elif m.get("exit_by") and (m["exit_by"] < day or (m["exit_by"] == day and now >= _at(ctx, *PLAN["exit_time"]))):
            pf.sell(sym, px, ts, "plan: exit date")
        elif (ctx.get("plan_switch") and final and after_open and not m.get("plan_day") and sym not in keep):
            pf.sell(sym, px, ts, "plan switch: not supported by the research")
    if not final:
        for e in entries:
            status.setdefault(e.get("sym", "?"), "waiting for the final plan")
        return
    if not after_open:
        for e in entries:
            status.setdefault(e.get("sym", "?"), "waiting for the open")
        return
    eq = pf.equity(prices)
    buys = 0
    for e in entries:
        sym = e.get("sym", "?")
        if sym in keep or status.get(sym) in ("bought", "expired", "blocked by the manager", "kept") \
                or str(status.get(sym, "")).startswith("skipped"):
            continue
        bad = P.problems(e)
        if bad:
            status[sym] = "skipped: " + "; ".join(bad)
            continue
        en = e["entry"]
        if en.get("until") and now > _at(ctx, *_hm(en["until"])):
            status[sym] = "expired"
            continue
        if sym in pf.positions:
            status[sym] = "bought"
            continue
        px = prices.get(sym)
        if not px:
            status[sym] = "no price yet"
            continue
        if px > e["max_price"]:
            status[sym] = "waiting: above max price"
            continue
        if px <= e["stop"] or px >= e["target"]:
            status[sym] = "waiting: price outside stop/target"
            continue
        if en["type"] == "limit" and px > en["price"]:
            status[sym] = "waiting: above the limit"
            continue
        if en["type"] == "above" and px < en["price"]:
            status[sym] = "waiting: below the trigger"
            continue
        if len(pf.positions) >= PLAN["max_open"] or buys >= PLAN["max_buys"]:
            status[sym] = "waiting: position limit"
            continue
        qty = int(min(eq * min(float(e["size_pct"]), PLAN["cap"]), pf.cash) // (px * (1 + pf.slip)))
        if qty <= 0:
            status[sym] = "waiting: no cash"
            continue
        info = [["הסיבה", e["why"]]]
        if e.get("against"):
            info.append(["הטיעון הנגדי", e["against"]])
        info += [_src_line(s_) for s_ in (e.get("sources") or [])[:4]]
        cond = {"open": "בפתיחה", "limit": "עד %s" % _px(en.get("price")), "above": "מעל %s" % _px(en.get("price"))}[en["type"]]
        info.append(["תנאי הכניסה", cond + " · לא מעל %s" % _px(e["max_price"]) + ((" · עד %s ניו יורק" % en["until"]) if en.get("until") else "")])
        if sym in (ctx.get("delayed") or {}):
            info.append(["מחיר", "מחיר מושהה של כל השוק (SIP, בר של %s UTC): ל-IEX לא היה מחיר עדכני" % str(ctx["delayed"][sym])[11:16]])
        info.append(["יציאה מתוכננת", "סטופ, יעד, או 15:45 ניו יורק ב-%s" % (e.get("exit_by") or day)])
        pf.buy(sym, px, qty, ts, e["stop"], e["target"], "research plan",
               trigger="תוכנית המחקר: " + e["why"][:120], plan_day=day, exit_by=e.get("exit_by") or day,
               info=info + _exit_lines(px, e["stop"], e["target"], qty, eq))
        if sym in pf.positions:
            status[sym] = "bought"
            buys += 1
        else:
            status[sym] = "blocked by the manager"

PARAMS = {"research_plan": PLAN, "orb": ORB, "momentum": MOM, "oversold": OVS, "relstrength": RS, "chaser": CHASE,
          "benchmark": {}, "dipbuy": DIP, "trend": TREND, "leaders": LEAD, "breakout52": B52, "vacant": {},
          "overnight_rebound": NIGHT, "core_rotation": ROT}

STRATEGIES = {"research_plan": research_plan, "orb": orb, "momentum": momentum, "oversold": oversold,
              "relstrength": relstrength, "benchmark": benchmark, "chaser": chaser,
              "dipbuy": dipbuy, "trend": trend, "leaders": leaders, "breakout52": breakout52, "vacant": vacant,
              "overnight_rebound": overnight_rebound, "core_rotation": core_rotation}
