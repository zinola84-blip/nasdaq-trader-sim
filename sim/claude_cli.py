"""Interface for the Claude-decided traders (run hourly by a scheduled Claude task).

  python -m sim.claude_cli context <trader_id>               # JSON: portfolio + scanner candidates + market
  python -m sim.claude_cli trade <trader_id> <orders.json>    # validate + execute at live prices

orders.json: {"orders": [
   {"action": "buy",  "sym": "NVDA", "weight": 0.15, "stop": 120.5, "target": 150, "reason": "...",
    "trigger": "one Hebrew line: what made you buy now",
    "info": [["label", "value"], ...]},     # the facts behind it, shown on the dashboard
   {"action": "sell", "sym": "AAPL", "reason": "..."},
   {"action": "set_stop", "sym": "MSFT", "stop": 410, "reason": "..."}
 ], "note": "one-paragraph summary of this hour's thinking"}

Limits (config/traders.json -> claude_limits) are enforced here, not trusted to the model.
"""
import datetime as dt
import json
import sys

from . import manager, run
from .indicators import rsi
from .portfolio import Portfolio, shares_for_risk
from .strategies import _exit_lines, momentum_setup, rs_score


def _ctx(api, root, pf):
    now_utc = dt.datetime.now(dt.timezone.utc)
    if not api.clock().get("is_open"):
        return None
    return run.market_context(api, root, now_utc, include_orb_universe=False,
                              extra_symbols=set(pf.positions) | {"QQQ"},
                              save_features=False)  # features.json belongs to the 15-min job


def candidates(ctx, n=15):
    rows, prices, snaps = ctx["rows"], ctx["prices"], ctx["snaps"]
    mom, ovs, rs, movers = [], [], [], []
    for sym, r in rows.items():
        px = prices.get(sym)
        if not px or sym == "QQQ":
            continue
        chg = px / r["close"] - 1
        movers.append((chg, sym))
        if momentum_setup(r):
            mom.append({"sym": sym, "price": px, "pivot": r["high10"], "low10": r["low10"],
                        "r63": r["r63"], "breaking_out": px > r["high10"]})
        if r.get("sma200") and px > r["sma200"]:
            v = rsi(r["closes30"] + [px], 2)
            if v is not None and v < 10:
                ovs.append({"sym": sym, "price": px, "rsi2": round(v, 1)})
            s = rs_score(r)
            if s is not None:
                rs.append((s, sym, px))
    movers.sort()
    mom.sort(key=lambda x: -(x["r63"] or 0))
    ovs.sort(key=lambda x: x["rsi2"])
    rs.sort(reverse=True)
    return {
        "momentum_vcp": mom[:n], "oversold_rsi2": ovs[:n],
        "relative_strength_top": [{"sym": s, "price": p, "score": round(sc, 3)} for sc, s, p in rs[:n]],
        "top_gainers": [{"sym": s, "chg": round(c, 4)} for c, s in movers[-n:][::-1]],
        "top_losers": [{"sym": s, "chg": round(c, 4)} for c, s in movers[:n]],
    }


def context(trader_id, root=run.ROOT, api=None):
    api = api or run.Alpaca()
    cfg = run.load_cfg(root)
    pf = Portfolio.load(root, trader_id)
    ctx = _ctx(api, root, pf)
    if not ctx:
        return {"market_open": False}
    pf.check_exits(ctx["bars5"], ctx["ts"])
    pf.mark(ctx["prices"])
    pf.save(root)
    q = ctx["prices"].get("QQQ")
    qr = ctx["rows"].get("QQQ", {})
    return {
        "market_open": True, "now_et": ctx["now"].isoformat(),
        "close_et": ctx["close_et"].isoformat(),
        "trader": next(t for t in cfg["traders"] if t["id"] == trader_id),
        "limits": cfg["claude_limits"],
        "portfolio": {"cash": round(pf.cash + pf.park_value(ctx["prices"]), 2),
                      "cash_note": "spendable: idle cash sits in %s and is sold as needed for your buys"
                                   % (pf.park.get("sym") or "the index fund"),
                      "equity": round(pf.equity(ctx["prices"]), 2),
                      "positions": pf.positions, "recent_closed": pf.closed[-10:],
                      "recent_log": pf.log[-10:]},
        "market": {"QQQ": q, "QQQ_change": (q / qr["close"] - 1) if q and qr.get("close") else None,
                   "QQQ_above_sma200": bool(q and qr.get("sma200") and q > qr["sma200"]),
                   "liquid_universe": len(ctx["rows"])},
        "candidates": candidates(ctx),
    }


def trade(trader_id, orders_doc, root=run.ROOT, api=None):
    api = api or run.Alpaca()
    cfg = run.load_cfg(root)
    lim = cfg["claude_limits"]
    pf = Portfolio.load(root, trader_id)
    syms = {o.get("sym", "").upper() for o in orders_doc.get("orders", [])}
    ctx = _ctx(api, root, pf)
    if not ctx:
        return {"ok": False, "error": "market closed"}
    missing = (syms - set(ctx["prices"])) - {""}
    if missing:
        from .alpaca import last_price
        extra = api.snapshots(sorted(missing))
        now_utc = dt.datetime.now(dt.timezone.utc)
        for s, v in extra.items():
            px = last_price(v, now_utc, run.MAX_PRICE_AGE_MIN)
            if px:
                ctx["prices"][s] = px
    ts, prices = ctx["ts"], ctx["prices"]
    pf.check_exits(ctx["bars5"], ts)
    others = {t["id"]: Portfolio.load(root, t["id"]) for t in cfg["traders"] if t["id"] != trader_id}
    manager.attach(root, cfg, {trader_id: pf}, ctx["rows"], prices, ctx["now"], ts, extra=others)
    parked = run.park_unpark(cfg, pf, prices)
    results, buys = [], 0
    if orders_doc.get("note"):
        pf.note(ts, "NOTE " + orders_doc["note"][:600])
    orders = sorted(orders_doc.get("orders", []), key=lambda o: o.get("action") != "sell")
    for o in orders:
        act, sym = o.get("action"), o.get("sym", "").upper()
        px = prices.get(sym)
        reason = (o.get("reason") or "")[:300]
        if act == "sell":
            if sym not in pf.positions:
                results.append({"sym": sym, "ok": False, "error": "not held"})
                continue
            fill = pf.sell(sym, px or pf.positions[sym]["last"], ts, reason or "claude sell")
            results.append({"sym": sym, "ok": True, "fill": fill})
        elif act == "set_stop":
            p = pf.positions.get(sym)
            st = o.get("stop")
            if not p or not st or (px and st >= px):
                results.append({"sym": sym, "ok": False, "error": "bad stop or not held"})
                continue
            p["stop"] = float(st)
            pf.note(ts, "%s stop -> %.2f (%s)" % (sym, st, reason))
            results.append({"sym": sym, "ok": True})
        elif act == "buy":
            err = None
            stop, target = o.get("stop"), o.get("target")
            if not px:
                err = "no live price"
            elif sym in pf.positions:
                err = "already held"
            elif len(pf.positions) >= lim["max_positions"]:
                err = "max positions"
            elif buys >= lim["max_buys_per_run"]:
                err = "max buys this run"
            elif lim["require_stop"] and (not stop or stop >= px):
                err = "stop required and must be below price"
            if err:
                results.append({"sym": sym, "ok": False, "error": err})
                continue
            equity = pf.equity(prices)
            weight = min(float(o.get("weight", lim["max_position_pct"])), lim["max_position_pct"])
            qty = shares_for_risk(equity, pf.cash, px, float(stop), lim["max_risk_pct"], weight)
            info = [[str(k)[:40], str(v)[:160]] for k, v in (o.get("info") or [])
                    if isinstance(o.get("info"), list)][:10]
            info.append(["נימוק", reason or "—"])
            info += _exit_lines(px, float(stop), float(target) if target else None, qty, equity)
            fill = pf.buy(sym, px, qty, ts, float(stop), float(target) if target else None,
                          reason or "claude buy", trigger=(o.get("trigger") or reason or "")[:160],
                          info=info)
            buys += 1 if fill else 0
            held = pf.positions.get(sym, {}).get("qty", 0)
            results.append({"sym": sym, "ok": bool(fill), "fill": fill, "qty": held or qty,
                            **({} if fill else {"error": "blocked by the desk manager (see state/manager)"})})
        else:
            results.append({"sym": sym, "ok": False, "error": "unknown action %r" % act})
    if parked:
        run.park_repark(cfg, pf, prices, ts)
    pf.mark(prices)
    pf.save(root)
    run.append_equity(root, trader_id, ts, pf.equity(prices))
    return {"ok": True, "results": results, "equity": round(pf.equity(prices), 2),
            "cash": round(pf.cash, 2)}


def main(argv):
    if len(argv) >= 3 and argv[1] == "context":
        print(json.dumps(context(argv[2]), ensure_ascii=False, indent=1, default=str))
    elif len(argv) >= 4 and argv[1] == "trade":
        with open(argv[3]) as f:
            doc = json.load(f)
        print(json.dumps(trade(argv[2], doc), ensure_ascii=False, indent=1))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
