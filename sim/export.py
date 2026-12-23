"""Export the dashboard's four datasets as JSON row files.

  python -m sim.export <out_dir> [--prices prices.json]

Writes traders.json, equity.json, positions.json, trades.json (each {"rows": [...], "meta": [...]}).
Reads state/ and reports/ only; prices default to each position's last mark.
"""
import json
import os
import re
import sys

from . import case, metrics, run
from .portfolio import Portfolio


def _json(root, rel, default):
    p = os.path.join(root, rel)
    if not os.path.exists(p):
        return default
    with open(p) as f:
        return json.load(f)


def _equity_rows(root, tid):
    rows = [{"trader": tid, "t": d, "equity": e, "kind": "close"} for d, e in metrics.read_daily(root, tid)]
    p = os.path.join(root, "state", "equity", tid + ".csv")
    if os.path.exists(p):
        with open(p) as f:
            pts = [l.strip().split(",") for l in f if l.strip()]
        closed_days = {r["t"] for r in rows}
        last_by_day = {}
        for ts, eq in pts:
            last_by_day[ts[:10]] = (ts, float(eq))
        for day, (ts, eq) in sorted(last_by_day.items()):
            if day not in closed_days:      # an open day: latest intraday mark
                rows.append({"trader": tid, "t": ts, "equity": eq, "kind": "intraday"})
    return rows


DIALS = (("סיכון", "dial_risk"), ("סבלנות", "dial_patience"), ("משמעת", "dial_discipline"),
         ("קצב", "dial_pace"))


def _persona_cols(t):
    pr = t.get("persona") or {}
    out = {"persona": pr.get("name"), "nickname": pr.get("nickname"),
           "traits": " · ".join(pr.get("traits") or []) or None, "bio": pr.get("bio")}
    for he, col in DIALS:
        out[col] = (pr.get("dials") or {}).get(he)
    return out


def _fallback_info(p):
    """Positions bought before INFO existed: rebuild what we can from the stored fields."""
    lines = [["סיבת כניסה (מקור)", p.get("reason") or "—"]]
    m = p.get("meta") or {}
    if m.get("range_high"):
        lines.append(["טווח פתיחה", "%.2f – %.2f" % (m["range_low"], m["range_high"])])
    e = p["entry"]
    if p.get("stop"):
        lines.append(["סטופ", "%.2f (%+.1f%%)" % (p["stop"], (p["stop"] / e - 1) * 100)])
    if p.get("target"):
        lines.append(["יעד", "%.2f (%+.1f%%)" % (p["target"], (p["target"] / e - 1) * 100)])
    lines.append(["הערה", "נקנתה לפני שנשמרו נתוני הטריגר המלאים"])
    return lines


_LEGACY = ((r"^RS score ([\d.]+)$", "ציון חוזק יחסי {0} (מקום בטופ 10 השבועי)"),
           (r"^RSI2 ([\d.]+)$", "ירידה חדה (RSI2 {0}) בתוך מגמה עולה"),
           (r"^VCP breakout over ([\d.]+)$", "פריצה מעל בסיס צר של 10 ימים ({0}$) במגמה עולה"),
           (r"^chase \+([\d.]+)% today$", "עלתה {0}%+ היום ונסחרת ליד השיא היומי"),
           (r"^ORB ([\d.]+)-([\d.]+)$", "פריצה מעל טווח הפתיחה {0}–{1}$"),
           (r"^benchmark$", "מדד ייחוס: קנייה חד-פעמית של QQQ והחזקה"))


def _legacy_trigger(reason):
    for pat, he in _LEGACY:
        m = re.match(pat, reason or "")
        if m:
            return he.format(*m.groups())
    return reason


def _info_cols(src, fallback):
    m = src.get("meta") or {}
    trig = src.get("trigger") or m.get("trigger")
    info = src.get("info") or m.get("info")
    if not info:
        info = fallback
    return {"trigger": trig or _legacy_trigger(src.get("reason") if "exit" not in src else src.get("entry_reason")) or "",
            "info": json.dumps(info, ensure_ascii=False)}


def export(root, out_dir, prices=None):
    cfg = run.load_cfg(root)
    prices = prices or {}
    rp = os.path.join(root, "reports")
    days = sorted(d for d in os.listdir(rp) if d.endswith(".json")) if os.path.isdir(rp) else []
    ev, ev_day = {}, None
    if days:
        ev_day = days[-1][:-5]
        with open(os.path.join(rp, days[-1])) as f:
            ev = json.load(f)
    start = float(cfg["starting_cash"])
    traders, equity, positions, trades = [], [], [], []
    for t in cfg["traders"]:
        tid = t["id"]
        pf = Portfolio.load(root, tid)
        pf.mark(prices)
        eq = pf.equity(prices)
        e = ev.get(tid, {})
        traders.append({
            "id": tid, "name": t["name"], "kind": "Claude" if t["kind"] == "claude" else
            ("ייחוס" if t.get("strategy") == "benchmark" else "חוקים"),
            "style": t["style"], "summary": t["summary"], "source": t["source"],
            "equity": round(eq, 2), "cash": round(pf.cash, 2),
            "total_return": round(eq / start - 1, 5),
            "day_return": e.get("day_return"), "sortino20": e.get("sortino20"),
            "sharpe20": e.get("sharpe20"), "max_drawdown": e.get("max_drawdown"),
            "trades": len(pf.closed),
            "win_rate": (sum(1 for c in pf.closed if c["pnl"] > 0) / len(pf.closed)) if pf.closed else None,
            "vs_benchmark": e.get("vs_benchmark"), "rank": e.get("rank"),
            "disqualified": "; ".join(e.get("disqualified") or []),
            "open_positions": len(pf.positions), "eval_day": ev_day,
            "park_value": round(pf.park_value(prices), 2), "park_pnl": round(pf.park_pnl(prices), 2),
            "own_return": round((eq - pf.park_pnl(prices)) / start - 1, 5),
            "invested_own": round(sum((p.get("last") or p["entry"]) * p["qty"] for p in pf.positions.values()), 2),
            "hired": t.get("hired"), "replaced": t.get("replaced"),
            "params": json.dumps(t.get("params"), ensure_ascii=False) if t.get("params") else None,
            "fireable": t.get("strategy") not in ("benchmark", "vacant"),
            **_persona_cols(t),
        })
        row = traders[-1]
        m = t.get("manager") or {}
        if t.get("strategy") not in ("benchmark", "vacant"):
            row["mood"], row["mood_label"], row["mood_why"] = case.mood(row, m.get("status"))
            row["case_keep"], row["case_expect"], row["case_view"] = case.trader_case(t, row, m.get("note") or "")
        else:
            row.update(mood=None, mood_label=None, mood_why=None, case_keep=None, case_expect=None, case_view=None)
        equity += _equity_rows(root, tid)
        for sym, p in pf.positions.items():
            last = p.get("last") or p["entry"]
            positions.append({"trader": tid, "sym": sym, "qty": p["qty"], "entry": p["entry"],
                              "last": last, "pnl_pct": round(last / p["entry"] - 1, 5),
                              "value": round(last * p["qty"], 2), "stop": p.get("stop"),
                              "target": p.get("target"), "opened": p["opened"],
                              "reason": p.get("reason", ""),
                              **_info_cols(p, _fallback_info(p))})
        for c in pf.closed[-100:]:
            trades.append({"trader": tid, **{k: c.get(k) for k in
                           ("sym", "qty", "entry", "exit", "pnl", "ret", "opened", "closed",
                            "reason", "entry_reason")},
                           **_info_cols(c, [["סיבת כניסה (מקור)", c.get("entry_reason") or "—"],
                                            ["הערה", "נקנתה לפני שנשמרו נתוני הטריגר המלאים"]])})
    trades.sort(key=lambda r: r["closed"] or "", reverse=True)
    roster = []
    for h in _json(root, "config/roster.json", {"history": []})["history"]:
        roster.append({"row": "fired", "id": h["id"], "name": h["name"],
                       "date": h["fired"], "hired": h.get("hired"), "strategy": h.get("strategy"),
                       "equity": h["final_equity"], "total_return": h["total_return"],
                       "trades": h["trades"], "wins": h["wins"], "reason": h.get("reason"),
                       "replaced_by": h.get("replaced_by"), "seats": None, "style": None, "summary": None,
                       "pitch": None, "kind": None, **_persona_cols(h)})
    cands = _json(root, "config/candidates.json", {"pool": []})
    seats_of = {}
    for seat, ids in (cands.get("seats") or {}).items():
        for cid in ids:
            seats_of.setdefault(cid, []).append(seat)
    for c in cands["pool"]:
        roster.append({"row": "candidate", "seats": ",".join(seats_of.get(c["id"], [])), "id": c["id"], "name": c["name"], "date": None,
                       "hired": None, "strategy": c.get("strategy") or c["kind"], "equity": None,
                       "total_return": None, "trades": None, "wins": None, "reason": None,
                       "replaced_by": None, "style": c.get("style"), "summary": c.get("summary"),
                       "pitch": c.get("pitch"), "kind": {"claude": "Claude", "manager": "מנהל"}.get(c["kind"], "חוקים"),
                       **_persona_cols(c)})
    desk = cfg.get("desk", {})
    mgr_rows = []
    mp = desk.get("manager") or {}
    last_desk = {}
    jd = sorted(x for x in os.listdir(os.path.join(root, "reports", "desk")) if x.endswith(".json")) \
        if os.path.isdir(os.path.join(root, "reports", "desk")) else []
    if jd:
        last_desk = _json(root, "reports/desk/" + jd[-1], {})
    md = os.path.join(root, "state", "manager")
    actions = 0
    for f in os.listdir(md) if os.path.isdir(md) else []:
        if f.endswith(".jsonl"):
            with open(os.path.join(md, f)) as fh:
                actions += sum(1 for l in fh if l.strip())
    me, ml, mw = case.manager_mood(last_desk.get("room"))
    mk, mx = case.manager_case(actions, last_desk.get("room"), last_desk.get("trial"))
    mgr_rows.append({"row": "manager", "key": "manager", "title": mp.get("name"), "text": mp.get("bio"),
                     "extra": " · ".join(mp.get("traits") or []), "day": None, "trader": None,
                     "mood": me, "mood_label": ml, "mood_why": mw, "case_keep": mk, "case_expect": mx,
                     "case_view": None})
    sw = desk.get("swap") or {}
    if sw.get("replace"):
        mgr_rows.append({"row": "swap", "key": "swap", "title": sw.get("decided"), "text": sw.get("reason"),
                         "extra": sw.get("waiting"), "day": None, "trader": sw["replace"]})
    for i, r in enumerate(desk.get("rules_text") or []):
        mgr_rows.append({"row": "rule", "key": "rule%d" % (i + 1), "title": str(i + 1), "text": r,
                         "extra": None, "day": None, "trader": None})
    for t in cfg["traders"]:
        m = t.get("manager") or {}
        mgr_rows.append({"row": "status", "key": t["id"], "title": m.get("status"), "text": m.get("note"),
                         "extra": None, "day": None, "trader": t["id"]})
    dd = os.path.join(root, "reports", "desk")
    for f in sorted(x for x in os.listdir(dd) if x.endswith(".md"))[-10:] if os.path.isdir(dd) else []:
        day = f[:-3]
        with open(os.path.join(dd, f)) as fh:
            text = fh.read().strip()
        nums = _json(root, "reports/desk/%s.json" % day, {})
        mgr_rows.append({"row": "report", "key": day, "title": day, "text": text,
                         "extra": json.dumps({"pnl": (nums.get("room") or {}).get("pnl"),
                                              "ret": (nums.get("room") or {}).get("return"),
                                              "qqq": (nums.get("qqq") or {}).get("day_return"),
                                              "blocks": nums.get("manager_actions_count")}),
                         "day": day, "trader": None})
    cols = {k for r in mgr_rows for k in r}
    mgr_rows = [{k: r.get(k) for k in sorted(cols)} for r in mgr_rows]
    os.makedirs(out_dir, exist_ok=True)
    meta = [{"label": "Source", "value": "nasdaq-trader-sim repo: state/ and reports/"}]
    for name, rows in (("traders", traders), ("equity", equity), ("positions", positions),
                       ("trades", trades[:200]), ("roster", roster), ("manager", mgr_rows)):
        with open(os.path.join(out_dir, name + ".json"), "w") as f:
            json.dump({"rows": rows, "meta": meta}, f, ensure_ascii=False)
    return {k: len(v) for k, v in (("traders", traders), ("equity", equity),
                                   ("positions", positions), ("trades", trades), ("roster", roster), ("manager", mgr_rows))}


if __name__ == "__main__":
    print(export(run.ROOT, sys.argv[1] if len(sys.argv) > 1 else "export"))
