"""Export the dashboard's four datasets as JSON row files.

  python -m sim.export <out_dir> [--prices prices.json]

Writes traders.json, equity.json, positions.json, trades.json (each {"rows": [...], "meta": [...]}).
Reads state/ and reports/ only; prices default to each position's last mark.
"""
import json
import os
import sys

from . import metrics, run
from .portfolio import Portfolio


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
        })
        equity += _equity_rows(root, tid)
        for sym, p in pf.positions.items():
            last = p.get("last") or p["entry"]
            positions.append({"trader": tid, "sym": sym, "qty": p["qty"], "entry": p["entry"],
                              "last": last, "pnl_pct": round(last / p["entry"] - 1, 5),
                              "value": round(last * p["qty"], 2), "stop": p.get("stop"),
                              "target": p.get("target"), "opened": p["opened"],
                              "reason": p.get("reason", "")})
        for c in pf.closed[-100:]:
            trades.append({"trader": tid, **{k: c.get(k) for k in
                           ("sym", "qty", "entry", "exit", "pnl", "ret", "opened", "closed",
                            "reason", "entry_reason")}})
    trades.sort(key=lambda r: r["closed"] or "", reverse=True)
    os.makedirs(out_dir, exist_ok=True)
    meta = [{"label": "Source", "value": "nasdaq-trader-sim repo: state/ and reports/"}]
    for name, rows in (("traders", traders), ("equity", equity), ("positions", positions),
                       ("trades", trades[:200])):
        with open(os.path.join(out_dir, name + ".json"), "w") as f:
            json.dump({"rows": rows, "meta": meta}, f, ensure_ascii=False)
    return {k: len(v) for k, v in (("traders", traders), ("equity", equity),
                                   ("positions", positions), ("trades", trades))}


if __name__ == "__main__":
    print(export(run.ROOT, sys.argv[1] if len(sys.argv) > 1 else "export"))
