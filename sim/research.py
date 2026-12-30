"""Helpers for the research runs (RESEARCH.md). Reads Alpaca only; never trades.

python -m sim.research pack <out.json>    candidates, market, holdings and dated headlines per trader
python -m sim.research check <day>        validate state/plans/<day>.json before pushing it
python -m sim.research score              score past plans (entries and skipped) -> state/plan_scores.json
"""
import datetime as dt
import json
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

from . import plans as P
from .alpaca import Alpaca, DATA_URL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ET = ZoneInfo("America/New_York")
TRADERS = ("claude_news", "claude_discretionary", "oversold", "momentum")
MARKET = {"QQQ": "נאסד״ק 100", "SPY": "S&P 500", "IWM": "קטנות", "SMH": "שבבים", "XLK": "טכנולוגיה", "IGV": "תוכנה",
          "XBI": "ביוטק", "XLV": "בריאות", "XLF": "פיננסים", "XLE": "אנרגיה", "XLI": "תעשייה", "XLY": "צריכה",
          "XLP": "צריכה בסיסית", "XLU": "תשתיות", "GLD": "זהב", "TLT": "אג״ח ארוך"}
NOISE = re.compile(r"class action|investigat|law firm|shareholder alert|levi & korsinsky|deadline alert|opening bell|"
                   r"annual meeting|movers|shares are trading|stocks moving", re.I)
HORIZONS = (1, 3, 5)


def _iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _sip_end(now):
    return _iso(now - dt.timedelta(minutes=16))  # the free plan serves SIP bars with a 15-minute delay


def news(api, start, end, max_pages=60):
    out, token = [], None
    for _ in range(max_pages):
        d = api._get(DATA_URL, "/v1beta1/news", {"start": _iso(start), "end": _iso(end), "limit": 50,
                                                "sort": "desc", "page_token": token})
        out += d.get("news") or []
        token = d.get("next_page_token")
        if not token:
            return out, True
        time.sleep(0.3)
    return out, False


def rsi2(c):
    """Simple 2-day RSI, without the desk's smoothing: it only shortlists."""
    ch = [b - a for a, b in zip(c, c[1:])][-2:]
    up, dn = sum(x for x in ch if x > 0), -sum(x for x in ch if x < 0)
    return 100.0 * up / (up + dn) if up + dn else 50.0


def pack(out, api=None, now=None):
    api, now = api or Alpaca(), now or _now()
    with open(os.path.join(ROOT, "state", "features.json"), encoding="utf-8") as f:
        rows = json.load(f)["rows"]
    start = (now - dt.timedelta(days=95)).strftime("%Y-%m-%d")
    bars = api.bars(sorted(set(rows) | set(MARKET)), "1Day", start, _sip_end(now))
    # news: since the last completed close before today's date in New York
    days = [d["date"] for d in api.calendar((now - dt.timedelta(days=8)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"))]
    today = now.astimezone(ET).date().isoformat()
    prev = [d for d in days if d < today][-1]
    since = dt.datetime.fromisoformat(prev + "T16:00:00").replace(tzinfo=ET)
    items, complete = news(api, since, now)
    heads = {}
    for x in items:
        if len(x["symbols"]) > 3 or NOISE.search(x["headline"]):
            continue
        for s in x["symbols"]:
            if s in rows and len(heads.setdefault(s, [])) < 6:
                heads[s].append({"at": x["created_at"], "title": x["headline"], "url": x.get("url"),
                                 "source": x.get("source")})
    table = {}
    for s, b in bars.items():
        if len(b) < 21:
            continue
        c = [k["c"] for k in b]
        table[s] = {"sym": s, "bar_date": b[-1]["t"][:10], "close": c[-1], "day": round(c[-1] / c[-2] - 1, 4),
                    "r5": round(c[-1] / c[-6] - 1, 4), "r20": round(c[-1] / c[-21] - 1, 4),
                    "sma5": round(sum(c[-5:]) / 5, 3), "sma20": round(sum(c[-20:]) / 20, 3), "rsi2": round(rsi2(c), 1),
                    "low10": min(k["l"] for k in b[-10:]), "high10": max(k["h"] for k in b[-10:]),
                    "off_high60": round(c[-1] / max(k["h"] for k in b[-60:]) - 1, 4),
                    "relvol": round(b[-1]["v"] / max(1, sum(k["v"] for k in b[-21:-1]) / 20), 2)}
    pick = []
    for s, r in rows.items():
        t = table.get(s)
        if not t or r.get("fund") or t["close"] < 1 or (r.get("adv20") or 0) < 5e6:
            continue
        t.update(adv20_musd=round(r["adv20"] / 1e6, 1), above_sma200=bool(r.get("sma200") and t["close"] > r["sma200"]),
                 trend=bool(r.get("sma50") and r.get("sma150") and r.get("sma200")
                            and t["close"] > r["sma50"] > r["sma150"] > r["sma200"]), r63=round(r.get("r63") or 0, 3),
                 news=heads.get(s, []))
        pick.append(t)
    calm = [t for t in pick if t["day"] < 0.15]
    cand = {
        "claude_news": sorted((t for t in calm if t["news"]), key=lambda t: -t["relvol"])[:100],
        "claude_discretionary": sorted((t for t in calm if t["r5"] > 0 and t["off_high60"] > -0.2 and t["above_sma200"]),
                                       key=lambda t: -t["relvol"])[:40],
        "oversold": sorted((t for t in pick if t["above_sma200"] and t["rsi2"] < 10 and t["close"] >= 5),
                           key=lambda t: t["r5"])[:40],
        "momentum": sorted((t for t in calm if t["trend"] and t["off_high60"] > -0.1 and t["close"] >= 5),
                           key=lambda t: -t["r63"])[:40]}
    held = {}
    for tid in TRADERS:
        with open(os.path.join(ROOT, "state", "traders", tid + ".json"), encoding="utf-8") as f:
            pos = json.load(f)["positions"]
        held[tid] = [dict(table.get(s) or {"sym": s}, entry_price=p["entry"], stop=p.get("stop"), target=p.get("target"),
                          exit_by=(p.get("meta") or {}).get("exit_by"), news=heads.get(s, [])) for s, p in pos.items()]
    doc = {"made": _iso(now), "news_since": _iso(since), "news_complete": complete, "news_items": len(items),
           "market": [dict(table[s], name=n) for s, n in MARKET.items() if s in table], "holdings": held, "candidates": cand}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print("bars to", table["QQQ"]["bar_date"], "| news", len(items), "complete" if complete else "CUT OFF",
          "|", {k: len(v) for k, v in cand.items()})


def _latest(api, syms, now):
    """Last SIP price per symbol, pre-market included."""
    b = api.bars(sorted(syms), "15Min", _iso(now - dt.timedelta(days=5)), _sip_end(now), adjustment="raw") if syms else {}
    return {s: v[-1]["c"] for s, v in b.items() if v}


def check_doc(doc, closes=None, day=None):
    """Problems that break RESEARCH.md. closes: {sym: latest price}, optional."""
    bad, owner = [], {}
    for tid, es in (doc.get("plans") or {}).items():
        new = [e for e in es if (e.get("entry") or {}).get("type") != "keep"]
        if len(new) > 3:
            bad.append("%s: more than 3 new entries" % tid)
        for e in es:
            s, k = e.get("sym", "?"), (e.get("entry") or {}).get("type") == "keep"
            say = lambda m: bad.append("%s %s: %s" % (tid, s, m))
            for m in P.problems(e):
                say(m)
            src = e.get("sources") or []
            if not any((x.get("strength") or 0) >= 2 and x.get("url") and x.get("date") for x in src):
                say("needs a dated source with a link and strength 2 or 3")
            for f in ("why", "against", "exit_by"):
                if not e.get(f):
                    say(f + " missing")
            if day and (e.get("exit_by") or day) < day:
                say("exit_by is in the past")
            if k:
                continue
            if s in owner and owner[s] != tid:
                say("also planned by " + owner[s])
            owner[s] = tid
            mp, st, tg = e.get("max_price") or 0, e.get("stop") or 0, e.get("target") or 0
            if mp > st > 0 and (tg - mp) / (mp - st) < (1 if tid == "oversold" else 1.5) - 0.01:
                say("reward to risk too low at max_price")
            c = (closes or {}).get(s)
            if c and mp > c * 1.05 + 0.005:
                say("max_price more than 5%% above the last price %.2f" % c)
    for tid in TRADERS:
        n = (doc.get("notes") or {}).get(tid) or {}
        if tid not in (doc.get("plans") or {}):
            bad.append(tid + ": no list in plans (use [] for no trades)")
        if not n.get("headline") or not n.get("summary") or not n.get("learned"):
            bad.append(tid + ": notes need headline, summary and learned")
        for x in n.get("learned") or []:
            q = x.get("source") or {}
            if not (q.get("url") and q.get("date")):
                bad.append("%s: learned item without link or date: %s" % (tid, str(x.get("what"))[:40]))
    return bad


def check(day, api=None):
    doc = P.load(ROOT, day)
    if not doc:
        print("no plan file for", day)
        return 1
    syms = {e.get("sym") for es in doc["plans"].values() for e in es if e.get("sym")}
    bad = check_doc(doc, _latest(api or Alpaca(), syms, _now()), day)
    print("\n".join(bad) if bad else "ok: %d entries, final=%s" % (sum(map(len, doc["plans"].values())), doc.get("final")))
    return 1 if bad else 0


def score(api=None, now=None):
    """Return minus QQQ from the 09:45 ET price on the plan day to the close 1, 3 and 5 sessions on
    (1 = the plan day's own close). Skipped stocks are scored the same way, for comparison."""
    api, now = api or Alpaca(), now or _now()
    d = os.path.join(ROOT, "state", "plans")
    out = {"made": _iso(now), "rows": []}
    days = sorted(f[:-5] for f in os.listdir(d) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f)) if os.path.isdir(d) else []
    today = now.astimezone(ET)
    for day in days:
        doc = P.load(ROOT, day)
        if not doc.get("final"):
            continue
        cal = [c["date"] for c in api.calendar(day, (dt.date.fromisoformat(day) + dt.timedelta(days=12)).isoformat())]
        cal = [c for c in cal if c < today.date().isoformat() or (c == today.date().isoformat() and today.hour >= 17)][:5]
        if not cal or cal[0] != day:
            continue
        items = [(t, e["sym"], "keep" if e["entry"]["type"] == "keep" else "pick")
                 for t, es in doc["plans"].items() for e in es]
        items += [(t, x["sym"], "skipped") for t, n in (doc.get("notes") or {}).items() for x in n.get("skipped") or []
                  if x.get("sym")]
        if not items:
            continue
        syms = {s for _, s, _ in items} | {"QQQ"}
        bars = api.bars(sorted(syms), "15Min", day + "T13:00:00Z", _iso(min(now - dt.timedelta(minutes=16),
                        dt.datetime.fromisoformat(cal[-1] + "T23:00:00+00:00"))))
        px = {}
        for s, b in bars.items():
            first, last = None, {}
            for k in b:
                t = dt.datetime.fromisoformat(k["t"].replace("Z", "+00:00")).astimezone(ET)
                m = t.hour * 60 + t.minute
                if not 570 <= m < 960:
                    continue
                if t.date().isoformat() == day and m >= 585 and first is None:
                    first = k["o"]
                last[t.date().isoformat()] = k["c"]
            if first:
                px[s] = (first, last)
        for t, s, kind in items:
            row = {"day": day, "trader": t, "sym": s, "kind": kind}
            for h in HORIZONS:
                if len(cal) >= h and s in px and "QQQ" in px and cal[h - 1] in px[s][1] and cal[h - 1] in px["QQQ"][1]:
                    row["d%d" % h] = round((px[s][1][cal[h - 1]] / px[s][0] - px["QQQ"][1][cal[h - 1]] / px["QQQ"][0]) * 100, 2)
            out["rows"].append(row)
    summ = {}
    for r in out["rows"]:
        for h in HORIZONS:
            if "d%d" % h in r:
                summ.setdefault(r["trader"], {}).setdefault(r["kind"], {}).setdefault("d%d" % h, []).append(r["d%d" % h])
    out["summary"] = {t: {k: {h: {"n": len(v), "avg": round(sum(v) / len(v), 2)} for h, v in hs.items()}
                          for k, hs in ks.items()} for t, ks in summ.items()}
    with open(os.path.join(ROOT, "state", "plan_scores.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out["summary"], ensure_ascii=False))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["pack"] and len(a) == 2:
        pack(a[1])
    elif a[:1] == ["check"] and len(a) == 2:
        sys.exit(check(a[1]))
    elif a[:1] == ["score"]:
        score()
    else:
        sys.exit(__doc__)
