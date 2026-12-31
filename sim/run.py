"""Entry point for the 15-minute job.

  python -m sim.run tick      # one market tick: features (once a day), rule traders, dashboard
  python -m sim.run report    # end-of-day evaluation (also run automatically after the close)
  python -m sim.run dashboard # rebuild state/dashboard.json only
"""
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

from . import features, manager, metrics, plans, strategies
from .alpaca import Alpaca, last_price
from .portfolio import Portfolio
from .strategies import PARAMS, STRATEGIES

NY = ZoneInfo("America/New_York")
ROOT = os.environ.get("SIM_ROOT", os.getcwd())
MAX_PRICE_AGE_MIN = 20  # ignore IEX prints older than this when trading


def load_cfg(root=ROOT):
    with open(os.path.join(root, "config", "traders.json")) as f:
        return json.load(f)


def utc_iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def session_times(api, day):
    cal = api.calendar(day.isoformat(), day.isoformat())
    if not cal or cal[0]["date"] != day.isoformat():
        return None
    c = cal[0]
    o = dt.datetime.fromisoformat("%sT%s" % (c["date"], c["open"])).replace(tzinfo=NY)
    e = dt.datetime.fromisoformat("%sT%s" % (c["date"], c["close"])).replace(tzinfo=NY)
    return o, e


def append_equity(root, tid, ts, equity):
    p = os.path.join(root, "state", "equity", tid + ".csv")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a") as f:
        f.write("%s,%.2f\n" % (ts, equity))


def market_context(api, root, now_utc, include_orb_universe=True, extra_symbols=(),
                   save_features=True):
    """Everything a strategy needs for one tick. Returns ctx or None if market is closed."""
    now = now_utc.astimezone(NY)
    sess = session_times(api, now.date())
    if not sess:
        return None
    open_et, close_et = sess
    feats = features.load(root)
    if not feats or feats.get("built_for") != now.date().isoformat():
        feats = features.build(api, root, now.date(), save=save_features)
    rows = feats["rows"]
    want = set(rows) | set(extra_symbols)
    snaps = api.snapshots(sorted(want))
    prices = {}
    for s, v in snaps.items():
        px = last_price(v, now_utc, MAX_PRICE_AGE_MIN)
        if px:
            prices[s] = px
    held = set(extra_symbols)
    bar_syms = held | (set(rows) if include_orb_universe else set())
    bars5 = {}
    if bar_syms:
        raw = api.bars(sorted(bar_syms), "5Min", utc_iso(open_et), utc_iso(now_utc), feed="iex",
                       adjustment="raw")
        bars5 = {s: [{"t": b["t"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
                     for b in bs] for s, bs in raw.items()}
    return {"now": now, "ts": utc_iso(now_utc), "rows": rows, "prices": prices, "bars5": bars5,
            "open_et": open_et, "close_et": close_et, "snaps": snaps}


def etf_closes(api, root, today):
    """Daily closes (SIP, adjusted) through the previous session for the manager's ETF list.
    Most of these trade on NYSE Arca, so they are not in the NASDAQ feature rows. Cached per day."""
    p = os.path.join(root, "state", "cache", "etf_closes.json")
    try:
        with open(p) as f:
            doc = json.load(f)
        if doc.get("for") == today.isoformat():
            return doc["closes"]
    except (OSError, ValueError):
        pass
    syms = strategies.rotation_symbols()
    bars = api.bars(syms, "1Day", (today - dt.timedelta(days=400)).isoformat(),
                    (today - dt.timedelta(days=1)).isoformat(), feed="sip", adjustment="all")
    closes = {s: [b["c"] for b in bs if b["t"][:10] < today.isoformat()] for s, bs in bars.items()}
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump({"for": today.isoformat(), "closes": closes}, f)
    return closes


def park_cfg(cfg, tid):
    pk = cfg.get("desk", {}).get("park") or {}
    if not pk.get("symbol") or tid in pk.get("skip", []):
        return None
    return pk


def park_unpark(cfg, pf, prices):
    """Before a trader decides: its parked index shares count as cash it can spend."""
    pk = park_cfg(cfg, pf.id)
    if not pk:
        return False
    pf.unpark(prices.get(pk["symbol"]) or pf.park.get("last"))
    return True


def park_repark(cfg, pf, prices, ts):
    """After it decides: whatever cash is left goes (back) into the index fund."""
    pk = park_cfg(cfg, pf.id)
    pf.repark(pk["symbol"], prices.get(pk["symbol"]), ts, pk.get("buffer", 25.0))


SIP_DELAY_MIN = 16   # the free plan may read the full-market (SIP) feed only this far back
SIP_MAX_AGE_MIN = 25


def sip_fallback(api, ctx, now_utc, symbols):
    """For held and planned symbols whose IEX price is stale or missing, use the last bar of the
    delayed full-market feed if it is at most SIP_MAX_AGE_MIN old. Returns {sym: bar time}."""
    want = sorted(s for s in symbols if s not in ctx["prices"])
    if not want:
        return {}
    end = now_utc - dt.timedelta(minutes=SIP_DELAY_MIN)
    try:
        raw = api.bars(want, "1Min", utc_iso(end - dt.timedelta(minutes=30)), utc_iso(end), feed="sip", adjustment="raw")
    except Exception as e:  # a failed fallback must not stop the tick
        print("sip fallback failed:", repr(e), file=sys.stderr)
        return {}
    out = {}
    for s, bs in raw.items():
        if not bs:
            continue
        b = bs[-1]
        t = dt.datetime.fromisoformat(str(b["t"]).replace("Z", "+00:00"))
        if now_utc - t <= dt.timedelta(minutes=SIP_MAX_AGE_MIN) and b.get("c"):
            ctx["prices"][s] = float(b["c"])
            out[s] = b["t"]
    return out


def effective(t, day):
    """A trader as it trades on `day`: from plan_from on, the researched-plan executor with its own
    plan_params (the trader's own caps)."""
    if t.get("plan_from") and day >= t["plan_from"]:
        return dict(t, strategy="research_plan", params=t.get("plan_params"))
    return t


def tick(root=ROOT, api=None, now_utc=None):
    api = api or Alpaca()
    cfg = load_cfg(root)
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    clock = api.clock()
    if not clock.get("is_open"):
        print("market closed:", clock.get("timestamp"))
        maybe_report(root, api, cfg, now_utc)
        return
    today = now_utc.astimezone(NY).date().isoformat()
    rule = [effective(t, today) for t in cfg["traders"]]
    rule = [t for t in rule if t["kind"] == "rule" or t.get("strategy") == "research_plan"]
    ids = {t["id"] for t in rule}
    pfs = {t["id"]: Portfolio.load(root, t["id"]) for t in rule}
    others = {t["id"]: Portfolio.load(root, t["id"]) for t in cfg["traders"] if t["id"] not in ids}
    held = set().union(*[set(p.positions) for p in list(pfs.values()) + list(others.values())]) | {"QQQ", "TQQQ"}
    if any(t["strategy"] == "research_plan" for t in rule):
        held |= plans.symbols(root, now_utc.astimezone(NY).date().isoformat())
    rotating = any(t["strategy"] == "core_rotation" for t in rule)
    if rotating:
        held |= set(strategies.rotation_symbols())
    now = now_utc.astimezone(NY)
    orb_window = now.hour < 12  # 5-minute bars for the whole universe only in the morning
    ctx = market_context(api, root, now_utc, include_orb_universe=orb_window, extra_symbols=held)
    if not ctx:
        print("no session today")
        return
    ctx["root"] = root
    ctx["delayed"] = sip_fallback(api, ctx, now_utc, (held | plans.symbols(root, today)) - {"QQQ", "TQQQ"})
    if rotating:
        ctx["etf_closes"] = etf_closes(api, root, now.date())
    manager.attach(root, cfg, pfs, ctx["rows"], ctx["prices"], now, ctx["ts"], extra=others)
    if now >= now.replace(hour=9, minute=35, second=0, microsecond=0):   # the manager's own sales
        for tid, pf in manager.execute_orders(root, {**others, **pfs}, ctx["prices"], ctx["ts"],
                                              now.date().isoformat()).items():
            if tid in others:
                pf.mark(ctx["prices"])
                pf.save(root)
    for t in rule:
        pf = pfs[t["id"]]
        if t.get("slippage"):
            pf.slip = float(t["slippage"])
        ctx["plan_switch"] = t.get("plan_from") == today
        knobs = PARAMS.get(t["strategy"], {})
        saved = dict(knobs)
        parked = park_unpark(cfg, pf, ctx["prices"])
        try:
            knobs.update(t.get("params") or {})     # a hire's own settings, for this call only
            STRATEGIES[t["strategy"]](pf, ctx)
        except Exception as e:  # one trader's bug must not stop the others
            pf.note(ctx["ts"], "ERROR %s: %s" % (type(e).__name__, e))
            print("trader", t["id"], "error:", repr(e), file=sys.stderr)
        finally:
            knobs.clear()
            knobs.update(saved)
        if parked:
            park_repark(cfg, pf, ctx["prices"], ctx["ts"])
        pf.mark(ctx["prices"])
        pf.save(root)
        append_equity(root, t["id"], ctx["ts"], pf.equity(ctx["prices"]))
    build_dashboard(root, cfg, ctx["prices"], ctx["ts"])
    print("tick done", ctx["ts"], {k: round(v.equity(ctx["prices"]), 2) for k, v in pfs.items()})


def maybe_report(root, api, cfg, now_utc):
    """After the close of a trading day, write the day's evaluation once."""
    now = now_utc.astimezone(NY)
    sess = session_times(api, now.date())
    if not sess or now < sess[1]:
        return
    day = now.date().isoformat()
    if os.path.exists(os.path.join(root, "reports", day + ".json")):
        return
    report(root, api, cfg, day)


def report(root=ROOT, api=None, cfg=None, day=None):
    api = api or Alpaca()
    cfg = cfg or load_cfg(root)
    day = day or dt.datetime.now(NY).date().isoformat()
    pfs = {t["id"]: Portfolio.load(root, t["id"]) for t in cfg["traders"]}
    syms = sorted(set().union(*[set(p.positions) for p in pfs.values()]) | {"QQQ"})
    snaps = api.snapshots(syms)
    prices = {}
    for s, v in snaps.items():
        db = v.get("dailyBar") or {}
        if db.get("t", "")[:10] == day and db.get("c"):
            prices[s] = float(db["c"])
        elif last_price(v):
            prices[s] = last_price(v)
    for tid, pf in pfs.items():
        metrics.write_daily_point(root, tid, day, pf.equity(prices), pf.park_pnl(prices))
    m = metrics.evaluate(root, cfg, pfs)
    metrics.save_report(root, day, m)
    build_dashboard(root, cfg, prices, day + "T21:00:00Z", m)
    print("report", day, json.dumps({k: v["rank"] for k, v in m.items()}))


def build_dashboard(root, cfg, prices, ts, evaluation=None):
    if evaluation is None:
        rp = os.path.join(root, "reports")
        days = sorted(d for d in os.listdir(rp) if d.endswith(".json")) if os.path.isdir(rp) else []
        if days:
            with open(os.path.join(rp, days[-1])) as f:
                evaluation = json.load(f)
    traders = []
    for t in cfg["traders"]:
        pf = Portfolio.load(root, t["id"])
        pf.mark(prices)
        intraday = []
        p = os.path.join(root, "state", "equity", t["id"] + ".csv")
        if os.path.exists(p):
            with open(p) as f:
                intraday = [l.strip().split(",") for l in f if l.strip()][-400:]
        traders.append({
            **{k: t[k] for k in ("id", "name", "kind", "style", "summary", "source")},
            "cash": round(pf.cash, 2), "equity": round(pf.equity(prices), 2),
            "positions": [{"sym": s, **{k: p.get(k) for k in
                                        ("qty", "entry", "last", "stop", "target", "opened", "reason")}}
                          for s, p in pf.positions.items()],
            "closed": pf.closed[-50:], "log": pf.log[-30:],
            "daily": metrics.read_daily(root, t["id"]),
            "intraday": [[a, float(b)] for a, b in intraday],
            "eval": (evaluation or {}).get(t["id"]),
        })
    doc = {"updated": ts, "starting_cash": cfg["starting_cash"], "ranking": cfg["ranking"],
           "traders": traders}
    out = os.path.join(root, "state", "dashboard.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    return doc


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "tick"
    if cmd == "tick":
        tick()
    elif cmd == "report":
        report(day=argv[2] if len(argv) > 2 else None)
    elif cmd == "dashboard":
        build_dashboard(ROOT, load_cfg(), {}, utc_iso(dt.datetime.now(dt.timezone.utc)))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
