"""Hire and fire traders.

  python -m sim.roster candidates                       # the hiring pool (config/candidates.json)
  python -m sim.roster fire <trader_id> <candidate_id> [--reason "..."] [--offline]
  python -m sim.roster hire <candidate_id>              # add a trader without firing anyone

Firing sells every position at the live price (or the last mark with --offline), moves the
trader's state, equity and daily files to state/archive/<id>_<date>/, writes the record to
config/roster.json, and puts the candidate in the same seat with a fresh $10,000.
The benchmark cannot be fired. A rule candidate must name a strategy that exists.
"""
import datetime as dt
import json
import os
import shutil
import sys

from . import metrics, run
from .alpaca import Alpaca, last_price
from .portfolio import Portfolio
from .strategies import STRATEGIES, PARAMS

CANDIDATE_KEYS = ("id", "name", "kind", "style", "summary", "persona")


def _path(root, name):
    return os.path.join(root, "config", name)


def _load(root, name, default):
    p = _path(root, name)
    if not os.path.exists(p):
        return default
    with open(p) as f:
        return json.load(f)


def _save(root, name, obj):
    with open(_path(root, name), "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")


def validate_candidate(c, cfg):
    missing = [k for k in CANDIDATE_KEYS if not c.get(k)]
    if missing:
        return "candidate %s is missing %s" % (c.get("id"), ", ".join(missing))
    if c["kind"] == "rule":
        if c.get("strategy") not in STRATEGIES:
            return "strategy %r is not implemented yet" % c.get("strategy")
        if c.get("strategy") == "benchmark":
            return "the benchmark is not a hire"
        bad = set(c.get("params") or {}) - set(PARAMS.get(c["strategy"], {}))
        if bad:
            return "unknown params for %s: %s" % (c["strategy"], ", ".join(sorted(bad)))
    elif c["kind"] != "claude":
        return "kind must be rule or claude"
    if any(t["id"] == c["id"] for t in cfg["traders"]):
        return "id %s is already on the desk" % c["id"]
    return None


def fire(trader_id, candidate_id, root=run.ROOT, api=None, reason="", offline=False, today=None):
    cfg = run.load_cfg(root)
    seat = next((i for i, t in enumerate(cfg["traders"]) if t["id"] == trader_id), None)
    if seat is None:
        raise SystemExit("no trader %s" % trader_id)
    old = cfg["traders"][seat]
    if old.get("strategy") == "benchmark":
        raise SystemExit("the benchmark cannot be fired")
    pool = _load(root, "candidates.json", {"pool": []})
    cand = next((c for c in pool["pool"] if c["id"] == candidate_id), None)
    if not cand:
        raise SystemExit("no candidate %s in config/candidates.json" % candidate_id)
    err = validate_candidate(cand, cfg)
    if err:
        raise SystemExit(err)

    now = dt.datetime.now(dt.timezone.utc)
    ts = run.utc_iso(now)
    today = today or now.astimezone(run.NY).date().isoformat()
    pf = Portfolio.load(root, trader_id)
    prices = {}
    if pf.positions and not offline:
        api = api or Alpaca()
        for s, v in api.snapshots(sorted(pf.positions)).items():
            px = last_price(v)
            if px:
                prices[s] = px
    for sym in list(pf.positions):
        pf.sell(sym, prices.get(sym) or pf.positions[sym]["last"], ts, "fired: liquidated")
    pf.save(root)
    final = pf.cash
    start = float(cfg["starting_cash"])
    wins = sum(1 for c in pf.closed if c["pnl"] > 0)

    arch = os.path.join(root, "state", "archive", "%s_%s" % (trader_id, today))
    os.makedirs(arch, exist_ok=True)
    for sub in ("traders", "equity", "daily"):
        for ext in (".json", ".csv"):
            src = os.path.join(root, "state", sub, trader_id + ext)
            if os.path.exists(src):
                shutil.move(src, os.path.join(arch, sub + ext))

    roster = _load(root, "roster.json", {"history": []})
    roster["history"].append({
        "id": trader_id, "name": old["name"], "persona": old.get("persona"),
        "strategy": old.get("strategy") or old["kind"], "hired": old.get("hired"),
        "fired": today, "final_equity": round(final, 2), "total_return": round(final / start - 1, 5),
        "trades": len(pf.closed), "wins": wins, "reason": reason, "replaced_by": cand["id"],
        "archive": os.path.relpath(arch, root)})
    _save(root, "roster.json", roster)

    new = {k: v for k, v in cand.items() if k not in ("pitch",)}
    new["hired"] = today
    new["replaced"] = trader_id
    new.setdefault("source", "הוצע בגיוס")
    cfg["traders"][seat] = new
    _save(root, "traders.json", cfg)
    pool["pool"] = [c for c in pool["pool"] if c["id"] != candidate_id]
    pool["seats"] = {k: [c for c in v if c != candidate_id] for k, v in (pool.get("seats") or {}).items()}
    _save(root, "candidates.json", pool)
    # the new trader's first daily point is the starting cash, so its series starts clean
    metrics.write_daily_point(root, new["id"], today, start)
    return {"fired": trader_id, "final_equity": round(final, 2), "hired": new["id"],
            "archive": os.path.relpath(arch, root)}


def hire(candidate_id, root=run.ROOT, today=None, note=""):
    """Add a candidate as an extra trader (nobody fired) with a fresh $10,000."""
    cfg = run.load_cfg(root)
    pool = _load(root, "candidates.json", {"pool": []})
    cand = next((c for c in pool["pool"] if c["id"] == candidate_id), None)
    if not cand:
        raise SystemExit("no candidate %s in config/candidates.json" % candidate_id)
    err = validate_candidate(cand, cfg)
    if err:
        raise SystemExit(err)
    today = today or dt.datetime.now(run.NY).date().isoformat()
    new = {k: v for k, v in cand.items() if k != "pitch"}
    new["hired"] = today
    if note:
        new["hire_note"] = note
    bench = next((i for i, t in enumerate(cfg["traders"]) if t.get("strategy") == "benchmark"), None)
    cfg["traders"].insert(bench if bench is not None else len(cfg["traders"]), new)
    _save(root, "traders.json", cfg)
    pool["pool"] = [c for c in pool["pool"] if c["id"] != candidate_id]
    pool["seats"] = {k: [c for c in v if c != candidate_id] for k, v in (pool.get("seats") or {}).items()}
    _save(root, "candidates.json", pool)
    return {"hired": new["id"], "date": today}


def main(argv):
    if argv[:1] == ["candidates"]:
        cfg = run.load_cfg(run.ROOT)
        for c in _load(run.ROOT, "candidates.json", {"pool": []})["pool"]:
            print(c["id"], "-", c["name"], "-", validate_candidate(c, cfg) or "ready")
        return
    if len(argv) >= 3 and argv[0] == "fire":
        reason = argv[argv.index("--reason") + 1] if "--reason" in argv else ""
        print(json.dumps(fire(argv[1], argv[2], reason=reason, offline="--offline" in argv),
                         ensure_ascii=False))
        return
    if len(argv) >= 2 and argv[0] == "hire":
        print(json.dumps(hire(argv[1]), ensure_ascii=False))
        return
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
