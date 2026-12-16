"""Daily evaluation: end-of-day equity per trader, rolling risk metrics and the ranking."""
import csv
import json
import os

from .indicators import max_drawdown, sharpe, sortino


def daily_path(root, tid):
    return os.path.join(root, "state", "daily", tid + ".csv")


def read_daily(root, tid):
    p = daily_path(root, tid)
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [(r[0], float(r[1])) for r in csv.reader(f) if r]


def write_daily_point(root, tid, day, equity):
    rows = [r for r in read_daily(root, tid) if r[0] != day] + [(day, equity)]
    rows.sort()
    p = daily_path(root, tid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", newline="") as f:
        csv.writer(f).writerows([(d, "%.2f" % e) for d, e in rows])


def evaluate(root, cfg, portfolios):
    start = float(cfg["starting_cash"])
    rk = cfg["ranking"]
    win = rk["window_days"]
    out = {}
    for t in cfg["traders"]:
        tid = t["id"]
        series = read_daily(root, tid)
        eq = [start] + [e for _, e in series]
        rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
        last = rets[-win:]
        pf = portfolios[tid]
        closed = pf.closed
        wins = [c for c in closed if c["pnl"] > 0]
        out[tid] = {
            "equity": round(eq[-1], 2),
            "day_return": rets[-1] if rets else 0.0,
            "total_return": eq[-1] / start - 1,
            "sortino20": sortino(last), "sharpe20": sharpe(last),
            "max_drawdown": max_drawdown(eq),
            "trades": len(closed),
            "win_rate": len(wins) / len(closed) if closed else None,
            "avg_trade": sum(c["ret"] for c in closed) / len(closed) if closed else None,
            "days": len(series),
        }
    bench = out.get(rk["benchmark"], {}).get("total_return", 0.0)
    ranking = []
    for t in cfg["traders"]:
        m = out[t["id"]]
        m["vs_benchmark"] = m["total_return"] - bench
        reasons = []
        if t["id"] != rk["benchmark"]:
            if m["max_drawdown"] <= rk["dq_max_drawdown"]:
                reasons.append("ירידה מקסימלית מעבר ל-15%")
            if m["trades"] < rk["dq_min_trades"]:
                reasons.append("פחות מ-%d עסקאות סגורות" % rk["dq_min_trades"])
        m["disqualified"] = reasons
        score = m[rk["metric"] + "20"]
        ranking.append((0 if reasons or t["id"] == rk["benchmark"] else 1,
                        score if score is not None else -1e9, t["id"]))
    ranking.sort(reverse=True)
    for i, (_, _, tid) in enumerate(ranking, 1):
        out[tid]["rank"] = i
    return out


def save_report(root, day, metrics):
    p = os.path.join(root, "reports", day + ".json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(metrics, f, indent=1, ensure_ascii=False)
