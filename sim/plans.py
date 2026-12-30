"""Researched trading plans: one file per trading day, state/plans/YYYY-MM-DD.json.

{"made": iso, "by": "...", "plans": {"<trader_id>": [entry, ...]}}
entry: {"sym", "side": "buy", "why", "sources": [{"title", "url", "kind", "strength": 1-3}],
        "entry": {"type": "open"|"limit"|"above", "price", "until": "HH:MM" (ET)},
        "stop", "target", "size_pct", "max_price", "exit_by": "YYYY-MM-DD", "against"}
top level "final": true is required before anything trades; type "keep" keeps a holding under the plan.
"notes": {"<trader_id>": {"headline", "summary", "learned": [{"what", "source": {...}, "led_to"}], "skipped": [...]}}
The research runs write these files; sim.strategies.research_plan carries them out.
"""
import json
import os
import re

KINDS = {"news", "analyst", "forum", "filing", "other"}
TYPES = {"open", "limit", "above", "keep"}


def path(root, day):
    return os.path.join(root, "state", "plans", "%s.json" % day)


def load(root, day):
    p = path(root, day)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def problems(entry):
    """Why an entry can't be traded, or [] when it is fine."""
    out = []
    if not re.fullmatch(r"[A-Z][A-Z.]{0,6}", str(entry.get("sym") or "")):
        out.append("bad sym")
    if entry.get("side", "buy") != "buy":
        out.append("only buy plans are supported")
    e = entry.get("entry") or {}
    if e.get("type") not in TYPES:
        out.append("entry.type must be open, limit or above")
    if e.get("type") != "keep" and not (entry.get("max_price") or 0) > 0:
        out.append("max_price missing")
    if e.get("type") in ("limit", "above") and not (e.get("price") or 0) > 0:
        out.append("entry.price missing")
    if e.get("until") and not re.fullmatch(r"\d{1,2}:\d{2}", str(e["until"])):
        out.append("entry.until must be HH:MM")
    stop, target = entry.get("stop"), entry.get("target")
    if not (stop or 0) > 0 or not (target or 0) > 0 or stop >= target:
        out.append("stop and target must be positive, stop below target")
    sp = entry.get("size_pct")
    if e.get("type") == "keep":
        return out
    if not (isinstance(sp, (int, float)) and 0 < sp <= 1):
        out.append("size_pct must be in (0, 1]")
    if not entry.get("why"):
        out.append("why missing")
    return out


def for_trader(root, day, tid):
    return (load(root, day).get("plans") or {}).get(tid) or []


def symbols(root, day):
    return {e["sym"] for es in (load(root, day).get("plans") or {}).values() for e in es if e.get("sym")}
