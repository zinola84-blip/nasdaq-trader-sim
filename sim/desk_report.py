"""Numbers for the desk manager's daily report, computed from the saved state.

  python -m sim.desk_report [YYYY-MM-DD]     # writes reports/desk/<day>.json and prints it

Run after `python -m sim.run report` for the same day (it needs the day's closing points).
Claude writes the words (reports/desk/<day>.md); every number comes from this file.
"""
import datetime as dt
import json
import os
import sys

from . import manager, metrics, run
from .portfolio import Portfolio


def _close_on(series, day):
    before = [e for d, e in series if d < day]
    on = [e for d, e in series if d == day]
    return (before[-1] if before else None), (on[-1] if on else None)


def build(root=run.ROOT, day=None):
    cfg = run.load_cfg(root)
    day = day or dt.datetime.now(run.NY).date().isoformat()
    start = float(cfg["starting_cash"])
    rules = cfg.get("desk", {}).get("rules", {})
    traders, trades = [], []
    room_prev = room_now = 0.0
    qqq_day = None
    for t in cfg["traders"]:
        tid = t["id"]
        series = metrics.read_daily(root, tid)
        prev, now = _close_on(series, day)
        oprev, onow = _close_on(metrics.read_daily_own(root, tid), day)
        prev = prev if prev is not None else start
        if now is None:
            continue
        peak = max([start] + [e for d, e in series if d <= day])
        dd = now / peak - 1
        if tid == "qqq":
            qqq_day = now / prev - 1
            qqq_total = now / start - 1
        else:
            room_prev += prev
            room_now += now
        pf = Portfolio.load(root, tid)
        m = t.get("manager") or {}
        status = m.get("status", "")
        if tid != "qqq":
            bt = m.get("bt_max_dd")
            if -dd >= (bt or rules.get("dd_freeze", 0.15)):
                status = "מומלץ לפיטורים"
        traders.append({
            "id": tid, "name": t["name"], "persona": (t.get("persona") or {}).get("name"),
            "day_pnl": round(now - prev, 2), "day_return": round(now / prev - 1, 5),
            "own_day_pnl": round(onow - (oprev if oprev is not None else start), 2) if onow is not None else None,
            "parked_day_pnl": round((now - prev) - (onow - (oprev if oprev is not None else start)), 2) if onow is not None else None,
            "equity": round(now, 2), "total_return": round(now / start - 1, 5),
            "drawdown": round(dd, 5), "status": status, "manager_note": m.get("note", ""),
            "buys_today": sum(1 for p in pf.positions.values() if p["opened"][:10] == day)
                          + sum(1 for c in pf.closed if c["opened"][:10] == day),
            "closed_today": sum(1 for c in pf.closed if (c["closed"] or "")[:10] == day),
        })
        for c in pf.closed:
            if (c["closed"] or "")[:10] == day:
                trades.append({"trader": tid, "persona": (t.get("persona") or {}).get("name") or t["name"],
                               "sym": c["sym"], "pnl": c["pnl"], "ret": c["ret"],
                               "trigger": c.get("trigger") or c.get("entry_reason"),
                               "exit": c["reason"], "opened": c["opened"]})
    trades.sort(key=lambda c: c["pnl"], reverse=True)
    log = manager.read_log(root, day)
    out = {
        "day": day,
        "room": {"pnl": round(room_now - room_prev, 2),
                 "return": round(room_now / room_prev - 1, 5) if room_prev else None,
                 "equity": round(room_now, 2)},
        "qqq": {"day_return": round(qqq_day, 5) if qqq_day is not None else None,
                "total_return": round(qqq_total, 5) if qqq_day is not None else None},
        "best": [c for c in trades if c["pnl"] > 0][:2],
        "worst": [c for c in trades[::-1] if c["pnl"] <= 0][:2],
        "closed_trades": len(trades),
        "manager_actions": log,
        "manager_actions_count": {a: sum(1 for l in log if l["action"] == a) for a in ("block", "shrink")},
        "traders": traders,
    }
    if out["qqq"]["day_return"] is not None and out["room"]["return"] is not None:
        out["room"]["vs_qqq"] = round(out["room"]["return"] - out["qqq"]["day_return"], 5)
    trial = cfg.get("desk", {}).get("trial")
    if trial:
        rp = os.path.join(root, "reports")
        days = sorted(f[:-5] for f in os.listdir(rp) if f.endswith(".json")) if os.path.isdir(rp) else []
        n = sum(1 for d in days if trial["start"] <= d <= day)
        since = {}
        for tid in trial["on_trial"] + trial["challengers"]:
            series = metrics.read_daily_own(root, tid)
            st = (trial.get("starts") or {}).get(tid, trial["start"])   # a later challenger counts from its own start
            base = [e for d, e in series if d < st]
            base = base[-1] if base else start
            now = [e for d, e in series if d <= day]
            since[tid] = round(now[-1] / base - 1, 5) if now else None
        bar = min((v for k, v in since.items() if k in trial["challengers"] and v is not None), default=None)
        out["trial"] = {"day": n, "of": trial["days"], "due": n >= trial["days"], "return_since_start": since,
                        "behind": [k for k in trial["on_trial"] if bar is not None and since.get(k) is not None and since[k] < bar],
                        "rule": trial.get("rule"), "note": trial.get("note"),
                        "starts": {k: {"start": v, "day": sum(1 for d in days if v <= d <= day)}
                                   for k, v in (trial.get("starts") or {}).items()}}
    p = os.path.join(root, "reports", "desk", day + ".json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


if __name__ == "__main__":
    print(json.dumps(build(day=sys.argv[1] if len(sys.argv) > 1 else None), ensure_ascii=False, indent=1))
